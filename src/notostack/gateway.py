"""LiteLLM gateway: install into its own venv, generate its config, start, stop, status, uninstall.

LiteLLM is installed and configured, never vendored or modified. notostack binds 127.0.0.1:4000
itself and hands that socket to a small launcher in the gateway venv, which serves LiteLLM's app on
it with a scrubbed environment, a fresh random master key per start, and its own process group so
stop leaves no stray processes. The key is sent only over a connection made while the recorded
process (pid and start time) is still alive. Subscription OAuth never goes through the gateway:
Claude tiers are refused in the config.
"""

import hashlib
import json
import os
import platform
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from importlib.resources import files
from pathlib import Path
from typing import Any

from notostack import gateway_docker
from notostack.adapters import local_opener
from notostack.catalog import CLAUDE_TIERS, LOCAL_TIER, CatalogError, Model, billions, is_light, is_small, read_found
from notostack.consent import Ask, Clock, Write, grant_consent
from notostack.fileio import atomic_write_text, make_private_dir
from notostack.manifest import Manifest, read_manifest, update_manifest
from notostack.private import MARK, PATTERN
from notostack.registry import ToolSpec
from notostack.router import FREE_TIER
from notostack.settings import BY_TASK, DEFAULTS, FREE_FIRST, FREE_ONLY, LOCAL_FIRST, LOCAL_ONLY, read

TOOL = "litellm"
GATEWAY_DIRNAME = "gateway"
VENV_DIRNAME = "venv"
LOCK_COPY_FILENAME = "lock.txt"
CONFIG_FILENAME = "config.yaml"  # JSON text, which YAML readers accept
KEY_FILENAME = "master.key"
LOCAL_KEY_FILENAME = "local.key"  # opens the local models only: for an agent in a project not listed for free models
PID_FILENAME = "proxy.pid"
LOG_FILENAME = "proxy.log"
HOST = "127.0.0.1"
PORT: int = DEFAULTS["gateway-port"]
GATEWAY_PYTHON = "3.12"
LOCAL_PORTS = {"laptop": 11434, "pc": 8080}  # profile to its local server's default port: Ollama, llama-swap
PROFILES = tuple(LOCAL_PORTS)
MAX_PORT = 65535
GATEWAY_BINARY = "litellm-gateway"
HEALTH_PATH = "/health/liveliness"
SECRET_ENV_PREFIX = "NOTOSTACK_SECRET_"
GUARD_ENV = "NOTOSTACK_GUARD"  # read by gateway_launcher.py
DOCKER_SETTING = "gateway-docker"
ROTATION_FILENAME = "rotation.json"  # which free models work, written by gateway_launcher.Rotation
ROTATING_MODEL = "notostack-free"  # the gateway's own model: whichever free model works
AUTO_MODEL = "notostack-auto"  # the same, and the local models after it: the one that works in every project
HELPER_MODEL = "notostack-helper"  # the local models first, then the free ones: for an agent's own subagents
CHECK_ENV = ("HOME", "PATH", "USER", "LANG", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_STATE_HOME")  # for that command
OWN_MODELS = (ROTATING_MODEL, AUTO_MODEL, HELPER_MODEL)
AGENT_CONTEXT_TOKENS = 64_000  # Hermes refuses a smaller window, and Codex's own prompt is about 10,000 tokens
START_TIMEOUT_SECONDS = 120.0
STOP_TIMEOUT_SECONDS = 10.0
POLL_SECONDS = 0.2
HEALTH_TIMEOUT_SECONDS = 2.0
LOG_TAIL_CHARS = 2000
PRIVATE_FILE_MODE = 0o600
PRIVATE_DIR_MODE = 0o700
LISTEN_BACKLOG = 128
PROBE_TIMEOUT_SECONDS = 1.0
LAUNCHER = Path(__file__).with_name("gateway_launcher.py")
LOCKS = {("linux", "x86_64"): "lock-linux-x86_64.txt", ("darwin", "arm64"): "lock-macos-arm64.txt"}
UNSUPPORTED_HINT = (
    "the gateway is supported on Linux x86_64 and macOS arm64 only. It is not supported on Windows (O12): "
    "pywin32, which LiteLLM needs there, installs a .pth file"
)

Run = Callable[[Sequence[str]], None]
# Proxies started by this process, kept so stop can reap them. A CLI run exits right after start.
_CHILDREN: dict[int, subprocess.Popen] = {}
GetSecret = Callable[[str], "str | None"]


class GatewayError(Exception):
    pass


@dataclass(frozen=True)
class GatewayConfig:
    config: dict
    secrets: tuple[str, ...]  # secret names whose values the proxy needs in its environment
    skipped: tuple[str, ...]  # human-readable reasons for models left out


@dataclass(frozen=True)
class _Record:
    """What the state file says about the proxy that was started."""

    pid: int
    port: int
    started: str | None  # the process start time; None in a file written before 0.9.1
    container: str | None = None  # its id, for a gateway in Docker; the pid is 0 then


@dataclass(frozen=True)
class Status:
    running: bool
    healthy: bool
    pid: int | None  # None for one in Docker
    port: int | None

    @property
    def where(self) -> str:
        return f"pid {self.pid}" if self.pid else "in Docker"


def gateway_dir(home: Path) -> Path:
    return home / GATEWAY_DIRNAME


def _venv(home: Path) -> Path:
    return gateway_dir(home) / VENV_DIRNAME


def _bin_dir(venv: Path) -> Path:
    return venv / ("Scripts" if os.name == "nt" else "bin")


def _python(venv: Path) -> Path:
    return _bin_dir(venv) / ("python.exe" if os.name == "nt" else "python")


def lock_name(system: str | None = None, machine: str | None = None) -> str:
    system = sys.platform if system is None else system
    machine = platform.machine() if machine is None else machine
    arch = {"amd64": "x86_64", "aarch64": "arm64"}.get(machine.lower(), machine.lower())
    name = LOCKS.get((system, arch))
    if name is None:
        raise GatewayError(f"no gateway lock for {system} {machine}: {UNSUPPORTED_HINT}")
    return name


def is_supported() -> bool:
    """Whether the gateway runs here without Docker."""
    return os.name != "nt"


def uses_docker(home: Path) -> bool:
    return read(home)[DOCKER_SETTING]


def is_usable(home: Path) -> bool:
    """Whether the gateway is installed and can run, with or without Docker."""
    return can_run(home) and is_installed(home)


def can_run(home: Path) -> bool:
    return is_supported() or uses_docker(home)


def _require_support(home: Path) -> None:
    if not can_run(home):
        raise GatewayError(UNSUPPORTED_HINT)


def run_command(args: Sequence[str]) -> None:
    result = subprocess.run(list(args), capture_output=True, text=True)
    if result.returncode != 0:
        detail = result.stderr.strip()[-LOG_TAIL_CHARS:]
        raise GatewayError(f"{args[0]} {args[1]} failed (exit {result.returncode}): {detail}")


def _pth_files(venv: Path) -> set[str]:
    return {str(path.relative_to(venv)) for path in venv.rglob("*.pth")}


def install_gateway(home: Path, run: Run = run_command, uv: str = "uv", lock_text: str | None = None) -> None:
    """Create the venv and install the hash-pinned lock. Refuses an install that adds a .pth file."""
    venv = _venv(home)
    if venv.exists():
        raise GatewayError(f"{venv} already exists; uninstall the gateway first")
    if lock_text is None:
        lock_text = files("notostack").joinpath("data", "gateway", lock_name()).read_text("utf-8")
    target = gateway_dir(home)
    created = not target.exists()
    make_private_dir(home)
    target.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        target.chmod(PRIVATE_DIR_MODE)
    lock_copy = target / LOCK_COPY_FILENAME
    try:
        atomic_write_text(lock_copy, lock_text)
        run([uv, "venv", "--python", GATEWAY_PYTHON, str(venv)])
        before = _pth_files(venv)
        run([uv, "pip", "install", "--python", str(_python(venv)), "--no-deps", "--require-hashes",
             "--only-binary", ":all:", "-r", str(lock_copy)])
        added = _pth_files(venv) - before
        if added:
            raise GatewayError(f"refusing the install: it added .pth files {sorted(added)}")
        for binary in _bin_dir(venv).glob(GATEWAY_BINARY + "*"):
            # The prebuilt Rust gateway is not used by the Python proxy and cannot be traced to the tag.
            binary.unlink()
    except BaseException:
        shutil.rmtree(venv, ignore_errors=True)
        lock_copy.unlink(missing_ok=True)
        if created:
            shutil.rmtree(target, ignore_errors=True)
        raise


def _installed_entry(manifest: Manifest, spec: ToolSpec):
    return next((e for e in manifest.tools if e.tool == spec.tool and e.pinned_version == spec.pinned_version), None)


def is_installed(home: Path) -> bool:
    return _is_there(home) and is_recorded(home)


def is_recorded(home: Path) -> bool:
    return any(entry.tool == TOOL for entry in read_manifest(home).tools)


def _is_there(home: Path) -> bool:
    return gateway_docker.is_built(gateway_dir(home)) if uses_docker(home) else _venv(home).exists()


def _build_image(home: Path) -> None:
    make_private_dir(home)
    gateway_dir(home).mkdir(exist_ok=True)
    gateway_dir(home).chmod(PRIVATE_DIR_MODE)
    if problem := gateway_docker.problem():
        raise GatewayError(problem)
    try:
        gateway_docker.build(gateway_dir(home))
    except gateway_docker.DockerError as exc:
        raise GatewayError(str(exc)) from None


def move(home: Path, run: Run = run_command) -> list[str]:
    """After the setting changed: install the gateway where it now belongs, and only then take the old one away."""
    is_docker = uses_docker(home)
    if not _is_there(home):
        _build_image(home) if is_docker else install_gateway(home, run)
    record = _read_record(home)
    if record is not None and bool(record.container) != is_docker:
        stop(home)
    has_old = _venv(home).exists() if is_docker else gateway_docker.is_built(gateway_dir(home))
    if is_docker:
        shutil.rmtree(_venv(home), ignore_errors=True)
    else:
        _remove_image(home)
    return [f"moved the gateway {'into' if is_docker else 'out of'} Docker"] if has_old else []


def _remove_image(home: Path) -> None:
    try:
        gateway_docker.remove(gateway_dir(home))
    except gateway_docker.DockerError as exc:
        print(f"warning: {exc}", file=sys.stderr)


def install(
    home: Path, spec: ToolSpec, *, accepted: frozenset[str], ask: Ask | None, write: Write, clock: Clock,
    run: Run = run_command,
) -> bool:
    """Consent, install, record in the manifest. Idempotent. False when consent is declined."""
    manifest = read_manifest(home)
    if _installed_entry(manifest, spec) is not None and _is_there(home):
        return True
    with_consent, granted = grant_consent(manifest, spec, accepted=accepted, ask=ask, write=write, clock=clock)
    if not granted:
        return False
    _build_image(home) if uses_docker(home) else install_gateway(home, run)
    entry = replace(_installed_entry(with_consent, spec), files_touched=(str(gateway_dir(home)),))

    def record(current: Manifest) -> Manifest:
        kept = tuple(e for e in current.tools if e.tool != spec.tool)
        return replace(current, tools=(*kept, entry))

    update_manifest(home, record)
    return True


def uninstall(home: Path) -> bool:
    """Stop the proxy, remove <home>/gateway and the manifest entry. False when nothing was installed."""
    present = gateway_dir(home).exists() or any(e.tool == TOOL for e in read_manifest(home).tools)
    if not present:
        return False
    if can_run(home):
        stop(home)
    _remove_image(home)
    if gateway_dir(home).exists():
        shutil.rmtree(gateway_dir(home))
    update_manifest(home, lambda m: replace(m, tools=tuple(e for e in m.tools if e.tool != TOOL)))
    return True


def secret_env_name(name: str) -> str:
    return SECRET_ENV_PREFIX + name.upper().replace(".", "_").replace("-", "_")


def _local_base(profile: str, local_port: int | None, own_port: int) -> str:
    if profile not in PROFILES:
        raise GatewayError(f"unknown profile {profile!r}; expected one of {list(PROFILES)}")
    port = LOCAL_PORTS[profile] if local_port is None else local_port
    if not 1 <= port <= MAX_PORT or port == own_port:
        raise GatewayError(f"local port {port} must be 1 to {MAX_PORT} and not {own_port}, the gateway's own port")
    return f"http://{HOST}:{port}"


def render_config(
    catalog: Sequence[Model], profile: str, secret_names: Collection[str], local_port: int | None = None,
    own_port: int = PORT,
) -> GatewayConfig:
    """LiteLLM config for every catalog model with provider "litellm". ``local_port`` is where Ollama or
    llama-swap listens, when it is not that program's default."""
    local_base = _local_base(profile, local_port, own_port)
    entries, needed, skipped = [], [], []
    for model in catalog:
        if model.provider != TOOL:
            continue
        if model.id in OWN_MODELS:
            raise GatewayError(f"model {model.id!r}: this id is the gateway's own; rename the entry in models.json")
        if model.tier in CLAUDE_TIERS:
            raise GatewayError(f"model {model.id!r}: Claude tiers never go through the gateway (subscription OAuth)")
        upstream = model.upstream or model.id
        if model.local_port == own_port:
            skipped.append(f"{model.id}: it was found on port {own_port}, which is the gateway's own now (notostack models --check)")
            continue
        is_ollama = model.server.startswith("ollama:") if model.server else profile == "laptop"
        base = _local_base(profile, model.local_port, own_port) if model.server else local_base
        if model.tier == "local" and is_ollama:
            params = {"model": f"ollama_chat/{upstream}", "api_base": base}
            if model.context_tokens:  # else Ollama takes a window of its own choice and cuts a longer prompt
                params["num_ctx"] = model.context_tokens
        elif model.tier == "local":
            params = {"model": f"openai/{upstream}", "api_base": f"{base}/v1", "api_key": "none"}
        elif model.secret is None:
            params = {"model": upstream}
        elif model.secret in secret_names:
            params = {"model": upstream, "api_key": f"os.environ/{secret_env_name(model.secret)}"}
            needed.append(model.secret)
        else:
            skipped.append(f"{model.id}: secret {model.secret!r} is not stored (notostack secret set {model.secret})")
            continue
        if model.effort:  # as an extra field: LiteLLM drops or refuses its own parameter for providers it does not know it for
            params["extra_body"] = {"reasoning_effort": model.effort}
        # Codex CLI speaks only the Responses API. LiteLLM answers it from Chat Completions, which every upstream has.
        params["use_chat_completions_api"] = True
        # The mark is for gateway_resume.last_options: LiteLLM keeps it and does nothing with it.
        mark = {"model_info": {"server": model.server}} if model.server else {}
        entries.append({"model_name": model.id, "litellm_params": params, **mark})
    # Without retries of LiteLLM's own, a busy model fails at once and the rotation goes on to the next one.
    settings = {"router_settings": {"num_retries": 0}}
    return GatewayConfig({"model_list": entries, **settings}, tuple(dict.fromkeys(needed)), tuple(skipped))


def is_agent_sized(model: Model) -> bool:
    return model.context_tokens is None or model.context_tokens >= AGENT_CONTEXT_TOKENS


def _agent_sized(catalog: Sequence[Model], *tiers: str) -> list[Model]:
    return [m for m in catalog if m.provider == TOOL and m.tier in tiers and is_agent_sized(m)]


def _smallest_window(models: Sequence[Model]) -> int | None:
    return min((model.context_tokens for model in models if model.context_tokens), default=None)


def rotating_model(catalog: Sequence[Model]) -> Model | None:
    """The model that stands for every free one with room for an agent, or None when there is none."""
    free = _agent_sized(catalog, FREE_TIER)
    if not free:
        return None
    return Model(id=ROTATING_MODEL, tier=FREE_TIER, provider=TOOL, limits=None, context_tokens=_smallest_window(free))


def auto_model(catalog: Sequence[Model], rule: str = FREE_FIRST) -> Model | None:
    """The model that stands for all of them, in the order the setting ``lead`` gives. None unless there are two to
    choose from. It counts as local when a local one is among them, because it then answers without the free ones."""
    if len(_agent_sized(catalog, FREE_TIER, LOCAL_TIER)) < 2:
        return None
    tiers = {FREE_ONLY: (FREE_TIER,), LOCAL_ONLY: (LOCAL_TIER,)}.get(rule, (FREE_TIER, LOCAL_TIER))
    able = _agent_sized(catalog, *tiers)
    if not able:
        return None
    return Model(id=AUTO_MODEL, tier=LOCAL_TIER if any(m.tier == LOCAL_TIER for m in able) else FREE_TIER, provider=TOOL,
                 limits=None, context_tokens=_smallest_window(able))


def helper_model(catalog: Sequence[Model], rule: str = LOCAL_FIRST) -> Model | None:
    """The same for an agent's own subagents, with an order of its own: the setting ``helpers``."""
    auto = auto_model(catalog, rule)
    return replace(auto, id=HELPER_MODEL) if auto else None


@dataclass(frozen=True)
class Health:
    """How a model behaved since the gateway started."""

    served: int
    retry_at: float
    error: str | None


def rotation_path(home: Path) -> Path:
    base = gateway_dir(home)
    return (gateway_docker.state_dir(base) if uses_docker(home) else base) / ROTATION_FILENAME


def model_health(home: Path) -> dict[str, Health]:
    """Empty when the gateway does not run, or has not been asked anything yet."""
    try:
        data = json.loads(rotation_path(home).read_text(encoding="utf-8"))
        return {name: Health(int(entry["served"]), float(entry["retry_at"]), entry["error"])
                for name, entry in data["models"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def served_models(
    catalog: Sequence[Model], rendered: GatewayConfig, settings: Mapping[str, Any] = DEFAULTS,
) -> list[dict]:
    """What the launcher needs to list the models and to keep the local key to the local ones."""
    names = {entry["model_name"] for entry in rendered.config["model_list"]}
    served = [model for model in catalog if model.id in names]
    own = [model for model in (rotating_model(served), auto_model(served, settings["lead"]),
                               helper_model(served, settings["helpers"])) if model]
    return [
        {"id": model.id, "local": model.tier == LOCAL_TIER, "context_tokens": model.context_tokens}
        for model in (*served, *own)
    ]


def free_facts(home: Path, catalog: Sequence[Model]) -> dict[str, dict]:
    """Per free model: its provider, whether that allows only a few requests a day, and how the model did in the last
    check (free_models.py)."""
    from notostack.free_providers import load_free_providers  # imported here: that module imports this one

    try:
        scarce = {provider.secret for provider in load_free_providers(home) if provider.is_scarce}
    except CatalogError:
        scarce = set()
    tested = {item["model"]["upstream"]: item for item in read_found(home).get("models", ())}
    return {model.id: {"provider": model.secret, "is_scarce": model.secret in scarce,
                       "score": 0 if is_small(model.upstream or model.id) else tested.get(model.upstream, {}).get("score", 0),
                       "seconds": tested.get(model.upstream, {}).get("seconds", 99), "billions": billions(model.upstream or model.id),
                       "is_light": is_light(model.upstream or model.id)}
            for model in catalog if model.tier == FREE_TIER}


def _best_local(home: Path, models: Sequence[Model]) -> list[Model]:
    """The strongest first, by size and by the last check. Without a check they stay as models.json has them."""
    tested = {item["model"]["upstream"]: item for item in read_found(home).get("models", ()) if item["model"]["tier"] == LOCAL_TIER}

    def place(model: Model) -> tuple[bool, int]:
        found = tested.get(model.upstream or model.id, {})
        return is_small(found.get("name") or model.upstream or model.id), -found.get("score", 0)

    return sorted(models, key=place)


def guard_settings(home: Path, catalog: Sequence[Model], rendered: GatewayConfig) -> dict:
    """What gateway_launcher.Guard is told, except the local key."""
    settings = read(home)
    models = served_models(catalog, rendered, settings)
    served = {model["id"] for model in models}
    return {
        "models": models, "rotating": ROTATING_MODEL, "state": f"{gateway_docker.CONTAINER_STATE}/{ROTATION_FILENAME}" if settings[DOCKER_SETTING] else str(rotation_path(home)),
        "rotate": [m.id for m in _agent_sized(catalog, FREE_TIER) if m.id in served],
        "efforts": [m.id for m in catalog if m.effort and m.id in served] if settings["thinking"] == BY_TASK else [],
        "facts": free_facts(home, catalog), "auto": AUTO_MODEL, "helper": HELPER_MODEL,
        "auto_local": [m.id for m in _best_local(home, _agent_sized(catalog, LOCAL_TIER)) if m.id in served],
        "lead": settings["lead"], "helpers": settings["helpers"], "is_spread": settings["spread"],
        "private": PATTERN, "mark": MARK, "own_keys": [secret_env_name(name) for name in sorted(rendered.secrets)],
        "check": list(settings["local-check"]), "port": settings["gateway-port"],
        "limits": {"patience": settings["patience-seconds"], "answer": settings["answer-seconds"],
                   "whole": settings["whole-answer-seconds"], "rest": settings["rest-seconds"]},
    }


def fingerprint(home: Path, catalog: Sequence[Model], rendered: GatewayConfig) -> str:
    """Changes when a gateway started now would behave differently: its code, its models or its settings."""
    settings = json.dumps([rendered.config, guard_settings(home, catalog, rendered)], sort_keys=True)
    return hashlib.sha256(LAUNCHER.read_bytes() + settings.encode("utf-8")).hexdigest()


def running_fingerprint(home: Path) -> str | None:
    """The fingerprint of the gateway that was started last; None for one started before v0.12.0."""
    try:
        return json.loads((gateway_dir(home) / PID_FILENAME).read_text(encoding="utf-8")).get("fingerprint")
    except (OSError, ValueError, AttributeError):
        return None


def scrubbed_env(home: Path, master_key: str, secret_values: Mapping[str, str]) -> dict[str, str]:
    """Only what the proxy needs. HOME points at the gateway dir, so nothing is read from the user's home."""
    return {
        "PATH": os.pathsep.join([str(_bin_dir(_venv(home))), "/usr/bin", "/bin"]),
        "HOME": str(gateway_dir(home)),
        "CONFIG_FILE_PATH": str(gateway_dir(home) / CONFIG_FILENAME),
        **container_env(master_key, secret_values),
    }


def container_env(master_key: str, secret_values: Mapping[str, str]) -> dict[str, str]:
    """The part that is the same in Docker, where container.py sets the paths."""
    return {
        "LANG": "C.UTF-8",
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",  # no cost-map download at start
        "LITELLM_MASTER_KEY": master_key,
        **secret_values,
    }


def _read_record(home: Path) -> _Record | None:
    try:
        data = json.loads((gateway_dir(home) / PID_FILENAME).read_text(encoding="utf-8"))
        started = data.get("started")
        return _Record(int(data["pid"]), int(data["port"]), started if isinstance(started, str) else None, data.get("container"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def process_start(pid: int) -> str | None:
    """When the process began, as an opaque string; None when it is gone or a zombie. With the pid
    it names one process, so a reused pid is not mistaken for the proxy."""
    if sys.platform.startswith("linux"):
        try:
            text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
            boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
        except OSError:
            return None
        fields = text[text.rindex(")") + 2:].split()  # from field 3 (state); field 22 is the start time
        return None if fields[0] == "Z" else f"{boot}:{fields[19]}"
    result = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
        env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
    )
    return result.stdout.strip() or None


def _alive(pid: int) -> bool:
    child = _CHILDREN.get(pid)
    if child is not None and child.poll() is not None:
        del _CHILDREN[pid]  # reaped, so a zombie leader does not count; strays still answer killpg below
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _is_ours(pid: int, home: Path) -> bool:
    """The pid leads its own group and runs from our venv, so a reused pid is never signalled."""
    try:
        if os.getpgid(pid) != pid:
            return False
    except ProcessLookupError:
        return False
    command = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
    return str(_venv(home)) in command


def _same_process(home: Path, record: _Record) -> bool:
    """Our proxy, or the one a 0.9.0 state file points at (which may be stopped but never trusted)."""
    if record.container:
        return gateway_docker.started_at(record.container) == record.started
    if not is_supported() or not _is_ours(record.pid, home):
        return False
    return record.started is None or process_start(record.pid) == record.started


def _proxy_alive(home: Path, record: _Record) -> bool:
    """Strict: the check that must pass before the master key is sent."""
    return record.started is not None and _same_process(home, record)


def _healthy(port: int) -> bool:
    try:
        with local_opener().open(f"http://{HOST}:{port}{HEALTH_PATH}", timeout=HEALTH_TIMEOUT_SECONDS) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _clear_run_files(home: Path) -> None:
    for name in (KEY_FILENAME, LOCAL_KEY_FILENAME, PID_FILENAME, ROTATION_FILENAME):
        (gateway_dir(home) / name).unlink(missing_ok=True)
    (gateway_docker.state_dir(gateway_dir(home)) / ROTATION_FILENAME).unlink(missing_ok=True)


def _discard_dead(home: Path, record: _Record) -> None:
    """Delete the key and state of a proxy that is gone, unless a new start has replaced them."""
    if _read_record(home) == record:
        _clear_run_files(home)


def status(home: Path, healthy: Callable[[int], bool] = _healthy) -> Status:
    """Whether our proxy runs. Removes the key and state files of one that has died."""
    _require_support(home)
    record = _read_record(home)
    if record is not None and not _same_process(home, record):
        _discard_dead(home, record)
        record = None
    if record is None:
        return Status(running=False, healthy=False, pid=None, port=None)
    ok = record.started is not None and healthy(record.port)
    return Status(running=True, healthy=ok, pid=record.pid or None, port=record.port)


def key_for(
    home: Path, host: str, port: int | None, filename: str = KEY_FILENAME
) -> tuple[str, Callable[[], bool]]:
    """The master key (or the other key file named) for a request to host:port, and the check to run after connecting and before
    sending anything. The proxy holds the port for its whole life, so if it is still alive after the
    connect, the connection reached it."""
    _require_support(home)
    record = _read_record(home)
    if record is None or not _proxy_alive(home, record):
        if record is not None and not _same_process(home, record):
            _discard_dead(home, record)
        raise GatewayError("the gateway is not running (is the gateway running? notostack gateway start)")
    if (host, port) != (HOST, record.port):
        raise GatewayError(f"refusing to send the gateway key to {host}:{port}; the gateway is {HOST}:{record.port}")
    try:
        key = (gateway_dir(home) / filename).read_text(encoding="utf-8").strip()
    except OSError:
        raise GatewayError("no gateway key (is the gateway running?)") from None
    return key, lambda: _read_record(home) == record and _proxy_alive(home, record)


def _port_in_use(port: int) -> bool:
    for family, host in ((socket.AF_INET, HOST), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.settimeout(PROBE_TIMEOUT_SECONDS)
                if probe.connect_ex((host, port)) == 0:
                    return True
        except OSError:
            continue  # no IPv6 on this machine
    return False


def _claim_port(port: int) -> socket.socket:
    """Bind and listen before any key exists, or refuse. Only 127.0.0.1 is bound; a server on ::1 is
    a reason to refuse because "localhost" could reach it. SO_REUSEPORT is never set. SO_REUSEADDR
    only allows a restart past old closed connections; it does not let anyone share a listener."""
    refusal = (f"port {port} on this machine is in use by another program (another LiteLLM or a dev server?). "
               "The gateway was not started; stop that program first")
    if _port_in_use(port):
        raise GatewayError(refusal)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((HOST, port))
        listener.listen(LISTEN_BACKLOG)  # at once: a bound socket that is not listening can be shared
    except OSError as exc:
        listener.close()
        raise GatewayError(f"{refusal} ({exc.strerror})") from None
    return listener


def _open_private(path: Path):
    """A new file readable only by the user, whatever the umask or an older file's mode."""
    path.unlink(missing_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, PRIVATE_FILE_MODE)
    return os.fdopen(fd, "w", encoding="utf-8")


def _log_tail(home: Path) -> str:
    try:
        return (gateway_dir(home) / LOG_FILENAME).read_text(encoding="utf-8", errors="replace")[-LOG_TAIL_CHARS:]
    except OSError:
        return ""


def _spawn(home: Path, listener: socket.socket, env: Mapping[str, str]) -> subprocess.Popen:
    base, venv, fd = gateway_dir(home), _venv(home), listener.fileno()
    with _open_private(base / LOG_FILENAME) as log:
        return subprocess.Popen(
            # The venv path is passed too, so the process is recognisable as ours in `ps` everywhere.
            [str(_python(venv)), "-I", str(LAUNCHER), str(fd), str(venv)],
            env=env,
            cwd=base,  # LiteLLM loads a .env from its working directory
            pass_fds=[fd],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def _start_container(home: Path, port: int, config: dict, env: Mapping[str, str]) -> _Record:
    try:
        name, started = gateway_docker.up(gateway_dir(home), port, config, env, f"http://{HOST}")
    except gateway_docker.DockerError as exc:
        raise GatewayError(str(exc)) from None
    return _Record(0, port, started, name)


def _stop_container(home: Path) -> None:
    try:
        gateway_docker.down(gateway_dir(home))
    except gateway_docker.DockerError as exc:
        raise GatewayError(str(exc)) from None
    _clear_run_files(home)


def start(
    home: Path,
    catalog: Sequence[Model],
    profile: str,
    get_secret: GetSecret,
    *,
    port: int | None = None,
    local_port: int | None = None,
    timeout: float = START_TIMEOUT_SECONDS,
    healthy: Callable[[int], bool] = _healthy,
) -> tuple[Status, GatewayConfig]:
    """Claim the port (default: the setting), write the config and a fresh master key, start the proxy, wait until healthy."""
    _require_support(home)
    is_docker = uses_docker(home)
    if not is_docker and not (_bin_dir(_venv(home)) / "litellm").exists():
        raise GatewayError("the gateway is not installed")
    if status(home, healthy).running:
        raise GatewayError("the gateway is already running")
    if is_docker and read(home)["local-check"]:
        raise GatewayError("the setting `local-check` runs a command of this computer, which a gateway in Docker cannot do: "
                           "empty it, or set `gateway-docker` to off")
    port = read(home)["gateway-port"] if port is None else port
    base = gateway_dir(home)
    base.chmod(PRIVATE_DIR_MODE)
    with _claim_port(port) as listener:
        _clear_run_files(home)  # only with the port in hand: a start that lost it must not touch the winner's files
        manifest = read_manifest(home)
        rendered = render_config(catalog, profile, {entry.name for entry in manifest.secrets}, local_port, port)
        values = {}
        for name in rendered.secrets:
            value = get_secret(name)
            if not value:
                raise GatewayError(f"secret {name!r} is in the manifest but its backend returned nothing")
            values[secret_env_name(name)] = value
        atomic_write_text(base / CONFIG_FILENAME, json.dumps(rendered.config, indent=2) + "\n")
        key = "sk-" + secrets.token_hex(32)
        local_key = "sk-" + secrets.token_hex(32)
        guard = {"local_key": local_key, "check_env": {name: os.environ[name] for name in CHECK_ENV if name in os.environ},
                 **guard_settings(home, catalog, rendered)}
        process = None if is_docker else _spawn(home, listener, {**scrubbed_env(home, key, values), GUARD_ENV: json.dumps(guard)})
    # Our copy of the socket is closed now: only the launcher holds the port.
    if process is None:
        record = _start_container(home, port, rendered.config, {**container_env(key, values), GUARD_ENV: json.dumps(guard)})
    else:
        _CHILDREN[process.pid] = process
        record = _Record(process.pid, port, process_start(process.pid))
    with _open_private(base / PID_FILENAME) as handle:  # state before key: a key never exists without it
        json.dump({"pid": record.pid, "port": record.port, "started": record.started, "container": record.container,
                   "fingerprint": fingerprint(home, catalog, rendered)}, handle)
    for name, value in ((LOCAL_KEY_FILENAME, local_key), (KEY_FILENAME, key)):
        with _open_private(base / name) as handle:
            handle.write(value)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        # Health first, then liveness: an answer counts only if our process is still there after it.
        answered = healthy(port)
        if process is None and not _same_process(home, record):
            reason = gateway_docker.logs(record.container)
            stop(home)
            raise GatewayError(f"the gateway in Docker ended:\n{reason}")
        if process is not None and process.poll() is not None:
            _CHILDREN.pop(process.pid, None)
            _clear_run_files(home)
            raise GatewayError(f"the gateway exited with code {process.returncode}:\n{_log_tail(home)}")
        if answered and _proxy_alive(home, record):
            return Status(running=True, healthy=True, pid=record.pid or None, port=port), rendered
        time.sleep(POLL_SECONDS)
    reason = gateway_docker.logs(record.container) if record.container else _log_tail(home)
    stop(home)
    raise GatewayError(f"the gateway was not healthy after {timeout:g}s:\n{reason}")


def stop(home: Path, timeout: float = STOP_TIMEOUT_SECONDS) -> bool:
    """Stop the whole process group. False when nothing of ours was running."""
    record = _read_record(home)
    if record is None or not record.container:
        _require_support(home)
    if record is None or not _same_process(home, record):
        _clear_run_files(home)
        return False
    for name in (KEY_FILENAME, LOCAL_KEY_FILENAME):  # before signalling: no new requests
        (gateway_dir(home) / name).unlink(missing_ok=True)
    if record.container:
        _stop_container(home)
        return True
    pid = record.pid
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            break
        deadline = time.monotonic() + timeout
        while _alive(pid) and time.monotonic() < deadline:
            time.sleep(POLL_SECONDS)
        if not _alive(pid):
            break
    _clear_run_files(home)
    return True
