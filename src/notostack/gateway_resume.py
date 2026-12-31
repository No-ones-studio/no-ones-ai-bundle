"""Start the gateway without being asked: after a reboot, when an agent wants a key, and at the end of an install.

The profile and the port of the local models come from the config of the last start. `notostack gateway stop` leaves a
mark, and the gateway then stays stopped until `notostack gateway start`.
"""

import http.client
import json
import sys
import urllib.request
from collections.abc import Callable
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

from notostack.catalog import load_models
from notostack.fileio import file_lock
from notostack.gateway import (
    CONFIG_FILENAME,
    HOST,
    LOCAL_PORTS,
    PROFILES,
    Status,
    gateway_dir,
    is_installed,
    fingerprint,
    render_config,
    running_fingerprint,
    start,
    status,
    stop,
)
from notostack.manifest import read_manifest
from notostack.secretstore import SecretStore, default_passphrase, get_secret, open_store
from notostack.settings import read

STOPPED_FILENAME = "stopped"
LOCK_FILENAME = "resume.lock"
RESUME_TIMEOUT_SECONDS = 50.0  # below the time an agent waits for its key (agent_models.KEY_TIMEOUT_SECONDS)
PROBE_TIMEOUT_SECONDS = 1.0
OLLAMA_PREFIX = "ollama_chat/"
PROGRAMS = dict(zip(("ollama", "llama-swap"), PROFILES))  # the setting `local-server`

OpenStore = Callable[[Path], SecretStore]


def mark_stopped(home: Path, is_stopped: bool) -> None:
    mark = gateway_dir(home) / STOPPED_FILENAME
    if not is_stopped:
        mark.unlink(missing_ok=True)
    elif mark.parent.is_dir():
        mark.touch()


def local_models(port: int) -> list[str]:
    """The names of the models that a server on this port of this machine lists; empty when none answers."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{HOST}:{port}/v1/models", timeout=PROBE_TIMEOUT_SECONDS) as answer:
            return [str(model["id"]) for model in json.load(answer)["data"]]
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):  # the last one: it speaks no HTTP
        return []


def last_options(home: Path) -> tuple[str, int] | None:
    """The profile and local port of the last start; None when it had no local model or there was none. A model that names
    its own server says nothing about them."""
    try:
        config = json.loads((gateway_dir(home) / CONFIG_FILENAME).read_text(encoding="utf-8"))
        for params in (entry["litellm_params"] for entry in config["model_list"] if "server" not in entry.get("model_info", {})):
            base = urlsplit(params.get("api_base") or "")
            if base.hostname == HOST and base.port:
                return PROFILES[0 if params["model"].startswith(OLLAMA_PREFIX) else 1], base.port
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def find_options() -> tuple[str, int]:
    """The profile whose program answers at its default port, else the default profile."""
    found = next((name for name in PROFILES if local_models(LOCAL_PORTS[name])), PROFILES[0])
    return found, LOCAL_PORTS[found]


def choose_options(home: Path, profile: str | None, local_port: int | None) -> tuple[str, int | None]:
    """What the user named, in the command or in the settings; else the last one used or the one found, with its port."""
    settings = read(home)
    local_port = local_port or settings["local-port"] or None
    profile = profile or PROGRAMS.get(settings["local-server"])
    if profile:
        return profile, local_port
    found, port = last_options(home) or find_options()
    return found, port if local_port is None else local_port


def _open_quietly(home: Path) -> SecretStore:
    return open_store(home, default_passphrase(is_tty=lambda: False))


def _start(home: Path, open_secrets: OpenStore) -> Status:
    profile, port = choose_options(home, None, None)
    store = cache(lambda: open_secrets(home))
    state, rendered = start(home, load_models(home), profile, lambda name: get_secret(store(), name), local_port=port,
                            timeout=RESUME_TIMEOUT_SECONDS)
    for reason in rendered.skipped:
        print(f"warning: skipped {reason}", file=sys.stderr)
    return state


def resume(home: Path, open_secrets: OpenStore = _open_quietly) -> Status:
    """The running gateway, started first when it is not and the user did not stop it. Two callers start it once."""
    state = status(home)
    if state.running or not is_installed(home):
        return state
    with file_lock(gateway_dir(home) / LOCK_FILENAME, RESUME_TIMEOUT_SECONDS):
        state = status(home)
        if state.running or (gateway_dir(home) / STOPPED_FILENAME).exists():
            return state
        return _start(home, open_secrets)


def is_outdated(home: Path) -> bool:
    """Whether an installed gateway with models to serve does not run, or runs older code or other models. Never for one
    the user stopped."""
    if not is_installed(home) or (gateway_dir(home) / STOPPED_FILENAME).exists():
        return False
    catalog, stored = load_models(home), {entry.name for entry in read_manifest(home).secrets}
    profile, local_port = choose_options(home, None, None)
    rendered = render_config(catalog, profile, stored, local_port, read(home)["gateway-port"])
    if not rendered.config["model_list"]:
        return False
    return not status(home).running or running_fingerprint(home) != fingerprint(home, catalog, rendered)


def bring_up(home: Path, open_secrets: OpenStore) -> str | None:
    """After an install: start or restart a gateway that is outdated. Returns what it did, or None."""
    if not is_outdated(home):
        return None
    with file_lock(gateway_dir(home) / LOCK_FILENAME, RESUME_TIMEOUT_SECONDS):
        was_running = stop(home)
        fresh = _start(home, open_secrets)
    return f"{'restarted' if was_running else 'started'} the gateway on {HOST}:{fresh.port} ({fresh.where})"
