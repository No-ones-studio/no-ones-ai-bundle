"""ccusage, optional: the usage of agents other than Claude Code, for ``notostack report``.

A third-party native binary (MIT), downloaded from the npm registry after license consent, checked against a
SHA-512 pinned here and kept in ``<home>/ccusage``. It runs offline, with its telemetry off and none of the
user's ccusage settings. Without it the report is what it is without it: nothing here is required.
"""

import hashlib
import http.client
import io
import json
import os
import platform
import shutil
import subprocess
import tarfile
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from notostack.agents import AGENTS, CLAUDE_CODE, Agent
from notostack.consent import Ask, Clock, Write, grant_consent
from notostack.fileio import make_private_dir
from notostack.manifest import ToolEntry, read_manifest, update_manifest
from notostack.registry import ToolSpec

TOOL = "ccusage"
DIRNAME = "ccusage"
CONFIG_FILENAME = "empty-config.json"  # passed with --config, so ccusage does not look for the user's own
URL = "https://registry.npmjs.org/@ccusage/ccusage-{target}/-/ccusage-{target}-{version}.tgz"
# SHA-512 of the npm package of each platform, for the version pinned in data/tools.json.
CHECKSUMS = {
    "linux-x64": (
        "9b9c78e9ffac0a6b3a1082b1f90227b39c9172c5d005e9d0554ef71fc7dc5c8b"
        "4106c496fd6e7cd653aa081071da0f7b247e20ae608f4e8bb54c808063ef2ecb"
    ),
    "linux-arm64": (
        "6b47225629cd31ccdb428ea461e8207eb065e6325b5e4907bc46516f7b86f4d8"
        "d5e62a39f60ab70be41efc7171c4cfcbdae020ea3409e6478318ccca2e8d4f39"
    ),
    "darwin-x64": (
        "a1e6e8e257c49b5103a07a74011e963ff0842c6576c4260f6fd96ffd5f8716ca"
        "21081553988b21e2eb8ad332456569a094695521d4bee2a07b3947abfde90c55"
    ),
    "darwin-arm64": (
        "f93d3930873892c425e6689ecbf794358310a75c8c8466af98baa1d5bc249d51"
        "efcabb2aa671216c6574b2c1f2ba896cae2607a38823cd1cefda1408aaf6f53a"
    ),
    "win32-x64": (
        "74646c92651c1412a2ca49f48c2d4441fa3dffb157f1b7a0902665dcb7e7711b"
        "3047f1048ffbfd0a20352aef39ecf50dc8307e87f3444102bea85b54181e951c"
    ),
    "win32-arm64": (
        "8f23a6d32d34d70258920a934f143688913932a6a6b6ee86c28200c19095fa60"
        "1e504d50f46e0f9a0948f707a7c7804d246b1ee6f0429fbd8f1e6525fc1a3270"
    ),
}
SYSTEMS = {"Linux": "linux", "Darwin": "darwin", "Windows": "win32"}
MACHINES = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}
MAX_DOWNLOAD_BYTES = 50_000_000
DOWNLOAD_TIMEOUT_SECONDS = 60
RUN_TIMEOUT_SECONDS = 60
NO_TELEMETRY = {"CCUSAGE_TELEMETRY_DISABLED": "1", "DO_NOT_TRACK": "1"}
PASSED_VARIABLES = ("HOME", "USERPROFILE", "PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR")
HOME_VARIABLES = {"codex": "CODEX_HOME", "hermes": "HERMES_HOME"}

Fetch = Callable[[str], bytes]
RunReport = Callable[[list[str], Mapping[str, str], Path], str]


class CcusageError(Exception):
    pass


@dataclass(frozen=True)
class ModelUsage:
    model: str
    input: int
    output: int
    cache_write: int
    cache_read: int


@dataclass(frozen=True)
class AgentUsage:
    agent: str
    models: tuple[ModelUsage, ...]
    cost_usd: float | None  # None when a model has no price, or on an error
    unpriced: tuple[str, ...]
    error: str | None = None


def download(url: str) -> bytes:
    try:
        with urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
            return response.read(MAX_DOWNLOAD_BYTES)
    except (OSError, http.client.HTTPException) as exc:
        raise CcusageError(f"cannot download {url}: {exc}") from exc


def target() -> str:
    system, machine = platform.system(), platform.machine()
    found = f"{SYSTEMS.get(system)}-{MACHINES.get(machine.lower())}"
    if found not in CHECKSUMS:
        raise CcusageError(f"ccusage has no build for {system} {machine}")
    return found


def binary(home: Path) -> Path:
    return home / DIRNAME / ("ccusage.exe" if os.name == "nt" else "ccusage")


def _entry(home: Path) -> ToolEntry | None:
    return next((entry for entry in read_manifest(home).tools if entry.tool == TOOL), None)


def is_installed(home: Path, version: str | None = None) -> bool:
    entry = _entry(home)
    return entry is not None and version in (None, entry.pinned_version) and binary(home).is_file()


def plan_line(home: Path, spec: ToolSpec) -> str:
    return (f"ccusage: not installed; will download {URL.format(target=target(), version=spec.pinned_version)} "
            f"(about 4 MB, SHA-512 pinned) into {home / DIRNAME}")


def _unpack(archive: bytes, directory: Path, name: str) -> None:
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as package:
            files = {out: package.extractfile(f"package/{member}").read()
                     for out, member in ((name, f"bin/{name}"), ("LICENSE", "LICENSE"))}
    except (tarfile.TarError, KeyError, AttributeError, EOFError) as exc:
        raise CcusageError(f"the ccusage package does not have the expected files: {exc}") from exc
    make_private_dir(directory.parent)
    make_private_dir(directory)
    for out, content in files.items():
        part = directory / f"{out}.part"
        part.write_bytes(content)
        part.chmod(0o700 if out == name else 0o600)
        os.replace(part, directory / out)
    (directory / CONFIG_FILENAME).write_text("{}\n", encoding="utf-8")


def install(
    home: Path, spec: ToolSpec, *, accepted: frozenset[str], ask: Ask | None, write: Write, clock: Clock, fetch: Fetch,
) -> bool:
    """Consent, download, check, unpack, record in the manifest. False when consent is declined."""
    platform_target = target()
    with_consent, granted = grant_consent(
        read_manifest(home), spec, accepted=accepted, ask=ask, write=write, clock=clock)
    if not granted:
        return False
    url = URL.format(target=platform_target, version=spec.pinned_version)
    archive = fetch(url)
    if hashlib.sha512(archive).hexdigest() != CHECKSUMS[platform_target]:
        raise CcusageError(f"{url} does not have the pinned SHA-512; nothing was installed")
    was_there = (home / DIRNAME).exists()
    try:
        _unpack(archive, home / DIRNAME, binary(home).name)
    except OSError:
        if not was_there:
            shutil.rmtree(home / DIRNAME, ignore_errors=True)
        raise
    entry = replace(
        next(e for e in with_consent.tools if (e.tool, e.pinned_version) == (spec.tool, spec.pinned_version)),
        files_touched=(str(home / DIRNAME),),
    )
    update_manifest(home, lambda m: replace(m, tools=(*(e for e in m.tools if e.tool != TOOL), entry)))
    return True


def uninstall(home: Path) -> None:
    if _entry(home) is None:
        return
    if (home / DIRNAME).exists():
        shutil.rmtree(home / DIRNAME)
    update_manifest(home, lambda m: replace(m, tools=tuple(e for e in m.tools if e.tool != TOOL)))


def run_report(argv: list[str], env: Mapping[str, str], cwd: Path) -> str:
    try:
        result = subprocess.run(argv, env=dict(env), cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                                encoding="utf-8", errors="replace", timeout=RUN_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise CcusageError(str(exc)) from exc
    if result.returncode != 0:
        raise CcusageError(f"exit {result.returncode}: {result.stderr.strip()[:300]}")
    return result.stdout


def _environment(agent: Agent, directory: Path) -> dict[str, str]:
    passed = {name: os.environ[name] for name in PASSED_VARIABLES if name in os.environ}
    return {**passed, **NO_TELEMETRY, "LOG_LEVEL": "0", "XDG_CONFIG_HOME": str(directory),
            HOME_VARIABLES[agent.name]: str(agent.root().absolute())}


def _parse(agent: str, text: str) -> AgentUsage:
    """Codex names its fields differently from the other agents: ``models`` and ``costUSD``."""
    data = json.loads(text)
    counts: dict[str, list[int]] = {}
    for day in data["daily"]:
        rows = day["models"].items() if "models" in day else [(r["modelName"], r) for r in day["modelBreakdowns"]]
        for model, row in rows:
            values = [int(row[key]) for key in ("inputTokens", "outputTokens", "cacheCreationTokens", "cacheReadTokens")]
            counts[model] = [a + b for a, b in zip(counts.get(model, [0] * len(values)), values)]
    totals: dict[str, Any] = data["totals"]
    unpriced = tuple(str(name) for name in totals.get("unpricedModels", ()))
    cost = float(totals["costUSD"] if "costUSD" in totals else totals["totalCost"])
    models = tuple(ModelUsage(model, *values) for model, values in sorted(counts.items()))
    return AgentUsage(agent, models, None if unpriced else cost, unpriced)


def _usage(home: Path, agent: Agent, since: str, run: RunReport) -> AgentUsage:
    directory = home / DIRNAME
    argv = [str(binary(home)), agent.name, "daily", "--json", "--offline", "--since", since, "--timezone", "UTC",
            "--config", str(directory / CONFIG_FILENAME)]
    try:
        return _parse(agent.name, run(argv, _environment(agent, directory), directory))
    except CcusageError as exc:
        return AgentUsage(agent.name, (), None, (), error=str(exc))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return AgentUsage(agent.name, (), None, (), error=f"unexpected output from ccusage: {exc!r}")


def agent_usage(home: Path, since: str, run: RunReport = run_report) -> tuple[AgentUsage, ...] | None:
    """Usage from ``since`` (YYYY-MM-DD, UTC) of every agent found except Claude Code. None without ccusage."""
    if not is_installed(home):
        return None
    others = [agent for agent in AGENTS.values() if agent.name != CLAUDE_CODE and agent.root().is_dir()]
    return tuple(_usage(home, agent, since, run) for agent in others)
