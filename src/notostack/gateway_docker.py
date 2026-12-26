"""The gateway in Docker, for the setting ``gateway-docker``. gateway.py decides when; this module talks to `docker`.

The image has the same hash-pinned LiteLLM and the same launcher. The keys go into the running container through a pipe in
memory. On Linux the container shares the network of the computer; with Docker Desktop, which runs containers in a virtual
machine, the port is passed on to 127.0.0.1 only, and local models are reached as ``host.docker.internal``.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from importlib.resources import files
from pathlib import Path
from typing import Any

from notostack.fileio import atomic_write_text

COMPOSE_FILES = ("compose.yaml", "compose.host.yaml", "compose.port.yaml")
OWN_FILES = ("Dockerfile", "container.py", *COMPOSE_FILES)
LOCK = "lock-linux-x86_64.txt"  # the image is always linux/amd64
LAUNCHER = "gateway_launcher.py"
DIRNAME = "docker"
STATE_DIRNAME = "state"
IMAGE = "notostack-gateway"
CONTAINER_STATE = "/state"
COMPUTER = "host.docker.internal"  # this computer, seen from a container of Docker Desktop
ASK_SECONDS = 15
GIVE_SECONDS = 30
BUILD_SECONDS = 1_800
# Waits for the pipe, else the shell would make a plain file of that name.
GIVE = 'i=0; while [ ! -p /run/notostack/start ]; do i=$((i+1)); [ $i -gt 200 ] && exit 9; sleep 0.1; done; cat > /run/notostack/start'
TAIL = 600


class DockerError(Exception):
    pass


def _docker(args: Sequence[str], timeout: float, env: Mapping[str, str] | None = None, given: str | None = None) -> str:
    # Without a window: the page and the agents call this from the background on Windows too.
    hidden = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        done = subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                              env={**os.environ, **(env or {})}, **({"input": given} if given is not None else {"stdin": subprocess.DEVNULL}),
                              **hidden)
    except FileNotFoundError:
        raise DockerError("Docker is not installed") from None
    except (OSError, subprocess.SubprocessError) as exc:
        raise DockerError(f"docker {args[0]}: {type(exc).__name__}") from None
    if done.returncode:
        raise DockerError(f"docker {args[0]} failed: {(done.stderr or done.stdout).strip()[-TAIL:]}")
    return done.stdout.strip()


def problem() -> str | None:
    """Why Docker cannot be used now, or None."""
    if shutil.which("docker") is None:
        return "Docker is not installed"
    try:
        _docker(["info", "--format", "{{.ServerVersion}}"], ASK_SECONDS)
        _docker(["compose", "version", "--short"], ASK_SECONDS)
    except DockerError as exc:
        text = str(exc)
        if "permission denied" in text:
            return "your user may not use Docker (on Linux: the group `docker`, then log in again)"
        if "compose" in text:
            return "Docker has no `docker compose` (the package docker-compose-v2 or docker-compose-plugin)"
        return f"Docker does not run; start it first ({text.splitlines()[-1][-200:]})"
    return None


def shares_network() -> bool:
    """Whether a container can use this computer's own network: not in Docker Desktop's machine, not with rootless Docker."""
    if not sys.platform.startswith("linux"):
        return False
    facts = _docker(["info", "--format", "{{.OperatingSystem}} {{.SecurityOptions}}"], ASK_SECONDS)
    return "Docker Desktop" not in facts and "rootless" not in facts


def folder(base: Path) -> Path:
    return base / DIRNAME


def state_dir(base: Path) -> Path:
    return base / STATE_DIRNAME


def _contents() -> dict[str, str]:
    data = files("notostack").joinpath("data", "gateway")
    return {**{name: data.joinpath(DIRNAME, name).read_text("utf-8") for name in OWN_FILES},
            "lock.txt": data.joinpath(LOCK).read_text("utf-8"),
            LAUNCHER: Path(__file__).with_name(LAUNCHER).read_text("utf-8")}


def _image() -> str:
    text = json.dumps(_contents(), sort_keys=True)
    return f"{IMAGE}:{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}"


def _project(base: Path) -> str:
    """One Compose project per home, so that two of them do not replace each other's container."""
    return f"notostack-{hashlib.sha256(str(base).encode('utf-8')).hexdigest()[:8]}"


def _compose(base: Path, args: Sequence[str], timeout: float, port: int = 0, is_shared: bool = True, given: str | None = None) -> str:
    where = folder(base)
    command = ["compose", "--project-name", _project(base), "--project-directory", str(where)]
    for name in (COMPOSE_FILES[0], COMPOSE_FILES[1 if is_shared else 2]):
        command += ["--file", str(where / name)]
    user = f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else "1000:1000"
    env = {"NOTOSTACK_IMAGE": _image(), "NOTOSTACK_USER": user, "NOTOSTACK_STATE": str(state_dir(base)), "NOTOSTACK_PORT": str(port)}
    return _docker([*command, *args], timeout, env, given)


def build(base: Path) -> None:
    """Write the build files and make the image, unless there is one of the same files."""
    folder(base).mkdir(parents=True, exist_ok=True)
    state_dir(base).mkdir(exist_ok=True)
    for name, text in _contents().items():
        atomic_write_text(folder(base) / name, text)
    try:
        _docker(["image", "inspect", _image()], ASK_SECONDS)
    except DockerError:
        _compose(base, ["build"], BUILD_SECONDS)
        _remove_images(besides=_image())


def _remove_images(besides: str = "") -> None:
    for name in _docker(["image", "ls", "--format", "{{.Repository}}:{{.Tag}}", IMAGE], ASK_SECONDS).split():
        if name != besides:
            try:
                _docker(["image", "rm", name], ASK_SECONDS)
            except DockerError:  # another container uses it
                pass


def is_built(base: Path) -> bool:
    return (folder(base) / COMPOSE_FILES[0]).exists()


def _for_container(config: Any, local_base: str) -> Any:
    """The same config, with the address of this computer as Docker Desktop's machine knows it."""
    return json.loads(json.dumps(config).replace(f"{local_base}:", f"http://{COMPUTER}:"))


def up(base: Path, port: int, config: Any, env: Mapping[str, str], local_base: str) -> tuple[str, str]:
    """Start the container and give it its config and keys. Returns its id and start time."""
    build(base)
    is_shared = shares_network()
    _compose(base, ["up", "--detach", "--no-build", "--force-recreate"], BUILD_SECONDS, port, is_shared)
    name = ""
    try:
        name = _compose(base, ["ps", "--all", "--quiet", "gateway"], ASK_SECONDS, port, is_shared)
        given = {"port": port, "host": "127.0.0.1" if is_shared else "0.0.0.0", "env": dict(env),
                 "config": config if is_shared else _for_container(config, local_base)}
        _compose(base, ["exec", "--no-TTY", "gateway", "sh", "-c", GIVE], GIVE_SECONDS, port, is_shared, json.dumps(given))
        started = started_at(name)
        if started is None:
            raise DockerError("the container ended at once")
    except DockerError as exc:
        reason = logs(name) if name else ""
        down(base)
        raise DockerError(f"{exc}\n{reason}".strip()) from None
    return name, started


def started_at(container: str) -> str | None:
    """When the container started, or None when it does not run. With the id, this names one run."""
    try:
        is_running, started = _docker(["inspect", "--format", "{{.State.Running}} {{.State.StartedAt}}", container], ASK_SECONDS).split()
    except (DockerError, ValueError):
        return None
    return started if is_running == "true" else None


def logs(container: str) -> str:
    try:
        done = subprocess.run(["docker", "logs", "--tail", "40", container], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=ASK_SECONDS)
        return (done.stdout + done.stderr)[-2000:]
    except (OSError, subprocess.SubprocessError):
        return ""


def down(base: Path) -> None:
    if is_built(base):
        _compose(base, ["down", "--timeout", "5"], 60)


def remove(base: Path) -> None:
    """The container, the image and the build files."""
    if not is_built(base):
        return
    try:
        down(base)
        _remove_images()
    finally:
        shutil.rmtree(folder(base), ignore_errors=True)
        shutil.rmtree(state_dir(base), ignore_errors=True)
