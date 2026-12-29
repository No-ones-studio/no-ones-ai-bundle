"""Environment checks for `notostack doctor`. They change nothing, except that the gateway check, like
`notostack gateway status`, removes the leftover key and state files of a gateway that has died.
The local model check asks Ollama on localhost about the catalog's models. It never loads one."""

import json
import platform
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from notostack import gateway
from notostack.adapters import OLLAMA_PROVIDER, ProviderConfigError, load_providers
from notostack.catalog import LOCAL_TIER, CatalogError, Model, load_models
from notostack.claude_adapter import CLAUDE_COMMAND, REQUIRED_FLAGS
from notostack.claude_hooks import HooksError, remove_group
from notostack.markers import block_style, remove_block
from notostack.hook_log import SORTED_FIELD, read_records
from notostack.jsonkey import JsonKeyError, parse_object
from notostack.manifest import HookEntry, ManifestError, read_manifest
from notostack.ollama import (
    Fetch,
    OllamaError,
    api_base,
    configured_window,
    fetch_json,
    full_name,
    loaded_models,
)
from notostack.registry import ToolSpec

MIN_PYTHON = (3, 10)
KNOWN_SYSTEMS = frozenset({"Linux", "Darwin", "Windows"})
PROBE_TIMEOUT_SECONDS = 10
UV_COMMAND = "uv"
NODE_COMMAND = "node"
NOTOSTACK_COMMAND = "notostack"
CLAUDE_NAME = "claude"
HOOK_NAME = "hook"
RULES_NAME = "rules"
GATEWAY_NAME = "gateway"
# A flag as Claude Code's help prints it: "-p", "--print", with any trailing comma or value left out.
FLAG_PATTERN = re.compile(r"--?[A-Za-z][\w-]*")
OK = "OK"
WARN = "WARN"
FAIL = "FAIL"

Which = Callable[[str], str | None]
Runner = Callable[[list[str]], str]
GatewayStatus = Callable[[Path], gateway.Status]


class ProbeError(Exception):
    pass


SORTINGS_SEEN = 3


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    reason: str


@dataclass(frozen=True)
class DoctorInputs:
    system: str
    machine: str
    python_version: tuple[int, ...]
    which: Which
    runner: Runner
    tools: tuple[ToolSpec, ...]
    home: Path | None = None  # notostack's home; None skips the hook and gateway checks
    gateway_status: GatewayStatus = gateway.status
    fetch: Fetch = fetch_json


def _min_python_text() -> str:
    return ".".join(str(part) for part in MIN_PYTHON)


def check_platform(system: str, machine: str) -> Check:
    known = system in KNOWN_SYSTEMS and bool(machine)
    return Check("platform", OK if known else WARN, f"{system or 'unknown OS'} {machine or 'unknown arch'}")


def check_python(version: tuple[int, ...]) -> Check:
    text = ".".join(str(part) for part in version[:3])
    if tuple(version[:2]) >= MIN_PYTHON:
        return Check("python", OK, f"{text} (>= {_min_python_text()} required)")
    return Check("python", FAIL, f"{text} is below required {_min_python_text()}")


def check_uv(which: Which, runner: Runner) -> Check:
    if which(UV_COMMAND) is None:
        return Check("uv", WARN, "not found on PATH")
    try:
        output = runner([UV_COMMAND, "--version"])
    except ProbeError as exc:
        return Check("uv", WARN, f"version probe failed: {exc}")
    return Check("uv", OK, output)


def check_on_path(name: str, which: Which) -> Check:
    if which(name) is None:
        return Check(f"{name} on PATH", WARN, "not found on PATH")
    return Check(f"{name} on PATH", OK, "found")


def check_node(tools: tuple[ToolSpec, ...], which: Which, runner: Runner) -> Check | None:
    if not any(spec.needs_node for spec in tools):
        return None
    if which(NODE_COMMAND) is None:
        return Check("node", FAIL, "required by a registered tool but not found on PATH")
    try:
        output = runner([NODE_COMMAND, "--version"])
    except ProbeError as exc:
        return Check("node", FAIL, f"version probe failed: {exc}")
    return Check("node", OK, output)


def _flags_in(help_text: str) -> frozenset[str]:
    return frozenset(FLAG_PATTERN.findall(help_text))


def check_claude(which: Which, runner: Runner) -> Check:
    """Claude Code is optional, so this never fails. It checks the flags notostack uses are still offered."""
    if which(CLAUDE_COMMAND[0]) is None:
        return Check(CLAUDE_NAME, WARN, "not found on PATH (only the Claude tiers and the hook need it)")
    try:
        version = runner([CLAUDE_COMMAND[0], "--version"])
    except ProbeError as exc:
        return Check(CLAUDE_NAME, WARN, f"version probe failed: {exc}")
    try:
        help_text = runner([CLAUDE_COMMAND[0], "--help"])
    except ProbeError as exc:
        return Check(CLAUDE_NAME, WARN, f"help probe failed: {exc}")
    offered = _flags_in(help_text)
    missing = [flag for flag in REQUIRED_FLAGS if flag not in offered]
    if missing:
        return Check(
            CLAUDE_NAME, WARN,
            f"{version}; does not list {', '.join(missing)}, which notostack uses. "
            "The Claude tiers will fail until notostack is updated to match",
        )
    return Check(CLAUDE_NAME, OK, f"{version}; all {len(REQUIRED_FLAGS)} flags notostack uses are present")


def _group_command(group: dict) -> str:
    hooks = group.get("hooks")
    first = hooks[0] if isinstance(hooks, list) and hooks and isinstance(hooks[0], dict) else {}
    command = first.get("command")
    return command if isinstance(command, str) else ""


def _check_hook_entry(entry: HookEntry) -> Check:
    settings = Path(entry.path)
    try:
        data = parse_object(settings.read_text(encoding="utf-8")) if settings.exists() else {}
        _, found = remove_group(data, entry)
    except (OSError, JsonKeyError, HooksError) as exc:
        return Check(HOOK_NAME, WARN, f"cannot read {settings}: {exc}")
    if not found:
        return Check(
            HOOK_NAME, WARN,
            f"recorded in the manifest but no longer in {settings}; run notostack install",
        )
    command = _group_command(entry.group)
    if not command:
        return Check(HOOK_NAME, WARN, f"the recorded hook in {settings} has no command; run notostack install")
    if not Path(command).exists():
        return Check(
            HOOK_NAME, WARN,
            f"{command} no longer exists (Python or notostack was reinstalled?); "
            "run notostack install to rewrite the hook",
        )
    return Check(HOOK_NAME, OK, f"installed in {settings}; runs {command}")


def check_hook(home: Path) -> Check:
    """Whether the PreToolUse hook notostack recorded is still in Claude Code's settings and can run."""
    try:
        recorded = read_manifest(home).hooks
    except (ManifestError, OSError) as exc:
        return Check(HOOK_NAME, WARN, f"cannot read the manifest: {exc}")
    if not recorded:
        return Check(HOOK_NAME, OK, "not installed")
    checks = [_check_hook_entry(entry) for entry in recorded]
    return next((check for check in checks if check.status == WARN), checks[0])


def check_sorting(home: Path) -> list[Check]:
    """A sorter that fails says nothing in the conversation itself for long, so the last answers are looked at here."""
    records = [record for record in read_records(home)[0] if SORTED_FIELD in record][-SORTINGS_SEEN:]
    if len(records) < SORTINGS_SEEN or any(record[SORTED_FIELD] != "failed" for record in records):
        return []
    last = records[-1]
    return [Check("message sorting", WARN, f"the last {SORTINGS_SEEN} messages were not sorted; last: {last.get('model', 'unknown model')}, "
                  f"{last.get('why', 'no reason recorded')}. `notostack settings sort-seconds 25` waits longer")]


def check_rules(home: Path) -> list[Check]:
    """Whether each rules block notostack recorded is still in its agent's instructions file."""
    try:
        recorded = read_manifest(home).blocks
    except (ManifestError, OSError):
        return []  # check_hook reports an unreadable manifest
    checks = []
    for block in recorded:
        path = Path(block.path)
        try:
            text = path.read_bytes().decode("utf-8") if path.exists() else ""
            present = remove_block(text, block.block_id, block_style(path)) != text
        except (OSError, ValueError) as exc:
            checks.append(Check(RULES_NAME, WARN, f"cannot read {path}: {exc}"))
            continue
        checks.append(Check(RULES_NAME, OK, f"in {path}") if present else Check(
            RULES_NAME, WARN, f"recorded in the manifest but no longer in {path}; run notostack install"))
    return checks


def check_gateway(home: Path, status: GatewayStatus) -> Check | None:
    """None when the gateway is not installed (the check is then left out)."""
    try:
        if not gateway.is_installed(home):
            return None
        state = status(home)
    except (gateway.GatewayError, ManifestError, OSError, ValueError) as exc:
        return Check(GATEWAY_NAME, WARN, f"could not read the gateway state: {exc}")
    if not state.running:
        return Check(GATEWAY_NAME, OK, "installed, not running")
    if not state.healthy:
        return Check(GATEWAY_NAME, WARN, f"running on port {state.port} but not healthy")
    return Check(GATEWAY_NAME, OK, f"running on port {state.port}")


def _window_problem(model: Model, actual: int | None) -> str | None:
    if model.context_tokens is None:
        return "models.json declares no context_tokens for it, so run cannot tell when a prompt is too long"
    if actual is None:
        return (
            "it sets no num_ctx, so Ollama picks the context window when it loads it (4096 on a GPU with less than "
            f"24 GB) and models.json declares {model.context_tokens}; make a variant with num_ctx (docs/MODELS.md, Local models)"
        )
    if actual != model.context_tokens:
        return f"its context window is {actual}, but models.json declares {model.context_tokens}"
    return None


def _check_loaded(model: Model, state: dict) -> Check:
    name = f"local model {model.id}"
    size, vram, context = (state.get(key) for key in ("size", "size_vram", "context_length"))
    if not all(isinstance(value, int) for value in (size, vram, context)) or size <= 0:
        return Check(name, WARN, "loaded, but Ollama's reply does not say where or with what context window")
    problems = []
    if vram < size:
        problems.append(
            f"only {100 * vram // size}% of it is on the GPU, so it is slow; restart Ollama if it did not find "
            "the GPU, or use a smaller model or context window"
        )
    window = _window_problem(model, context)
    if window:
        problems.append(window)
    return Check(name, WARN if problems else OK, "; ".join(problems) or f"on the GPU, context window {context}")


def _check_unloaded(model: Model, base: str, fetch: Fetch) -> Check:
    name = f"local model {model.id}"
    try:
        window = configured_window(base, model.id, fetch)
    except OllamaError as exc:
        return Check(name, WARN, f"Ollama does not offer it ({exc}); ollama pull {model.id}")
    problem = _window_problem(model, window)
    if problem:
        return Check(name, WARN, problem)
    return Check(name, OK, f"context window {model.context_tokens}; not loaded, so GPU use is unknown")


def check_local_models(home: Path, fetch: Fetch) -> list[Check]:
    """One check per local model of the provider ``ollama``: on the GPU, and with the window models.json declares.

    ponytail: other local servers (llama-swap, or Ollama behind the gateway) are not asked."""
    try:
        models = [m for m in load_models(home) if m.tier == LOCAL_TIER and m.provider == OLLAMA_PROVIDER]
        provider = load_providers(home).get(OLLAMA_PROVIDER) if models else None
    except (CatalogError, ProviderConfigError, OSError) as exc:
        return [Check("local models", WARN, str(exc))]
    if provider is None:
        return []
    base = api_base(provider.base_url)
    try:
        loaded = loaded_models(base, fetch)
    except OllamaError as exc:
        return [Check(f"local model {m.id}", WARN, f"cannot ask Ollama at {base} ({exc})") for m in models]

    def check(model: Model) -> Check:
        state = loaded.get(full_name(model.id))
        return _check_loaded(model, state) if state else _check_unloaded(model, base, fetch)

    return [check(model) for model in models]


def _home_checks(inputs: DoctorInputs) -> list[Check]:
    if inputs.home is None:
        return []
    checks = [check_hook(inputs.home), *check_sorting(inputs.home), *check_rules(inputs.home)]
    gateway_check = check_gateway(inputs.home, inputs.gateway_status) if gateway.is_supported() or gateway.is_usable(inputs.home) else None
    checks += [gateway_check] if gateway_check is not None else []
    return checks + check_local_models(inputs.home, inputs.fetch)


def run_checks(inputs: DoctorInputs) -> tuple[Check, ...]:
    checks = [
        check_platform(inputs.system, inputs.machine),
        check_python(inputs.python_version),
        check_uv(inputs.which, inputs.runner),
        check_on_path(NOTOSTACK_COMMAND, inputs.which),
    ]
    node = check_node(inputs.tools, inputs.which, inputs.runner)
    if node is not None:
        checks.append(node)
    checks.append(check_claude(inputs.which, inputs.runner))
    return tuple(checks + _home_checks(inputs))


def exit_code(checks: tuple[Check, ...]) -> int:
    return 1 if any(check.status == FAIL for check in checks) else 0


def render_text(checks: tuple[Check, ...]) -> str:
    return "".join(f"{check.status:<4} {check.name}: {check.reason}\n" for check in checks)


def render_json(checks: tuple[Check, ...]) -> str:
    payload = {"ok": exit_code(checks) == 0, "checks": [asdict(check) for check in checks]}
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _run_probe(argv: list[str]) -> str:
    # The full path: on Windows, npm installs `claude` as claude.cmd, which a bare name does not start.
    call = [shutil.which(argv[0]) or argv[0], *argv[1:]]
    try:
        result = subprocess.run(call, capture_output=True, text=True, check=True, timeout=PROBE_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProbeError(str(exc)) from exc
    return result.stdout.strip()


def real_inputs(tools: tuple[ToolSpec, ...]) -> DoctorInputs:
    return DoctorInputs(
        system=platform.system(),
        machine=platform.machine(),
        python_version=tuple(sys.version_info[:3]),
        which=shutil.which,
        runner=_run_probe,
        tools=tools,
    )
