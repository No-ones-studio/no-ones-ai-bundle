"""Bubblewrap around an agent or a check (setting ``sandbox``, Linux only).

Inside there are the system's programs, the copy, and nothing else of the user: no home folder, no project, no keys of the
environment, and no network. An agent reaches the gateway, and only that, through a socket file (``Gateway``), so what it
sends has passed the gateway's filter. Bubblewrap was chosen over Docker and Podman because it uses the programs that are
installed here and needs neither an image nor a service that runs as root (docs/AGENTS.md)."""

import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from notostack.private import redact

PROGRAM = "bwrap"
SYSTEM = ("/usr", "/etc", "/opt", "/nix", "/bin", "/sbin", "/lib", "/lib32", "/lib64")
# Where programs of the user keep what they need to start. Folders with accounts in them do not belong here.
TOOLS = (".local/share/uv/python", ".local/share/uv/tools", ".local/share/pnpm", ".local/share/mise/installs", ".nvm/versions", ".pyenv",
         ".rustup", ".volta", ".bun/bin", ".deno/bin", ".sdkman/candidates", ".cargo/registry", ".cargo/git", "go/pkg/mod", ".m2/repository")
PRIVATE_ENV = re.compile(r"KEY|TOKEN|SECRET|PASS(?:WORD|WD|PHRASE)|CREDENTIAL|_AUTH|COOKIE|_SOCK$|^DBUS_|DISPLAY$|^XAUTHORITY$|^XDG_RUNTIME_DIR$|_(?:PWD|PAT|DSN)$|^CLAUDE|^ANTHROPIC|EMAIL",
                         re.IGNORECASE)
PRIVATE_VALUE = re.compile(r"://[^/\s@:]*:[^/\s@]+@")  # an address with a password in it
COPY_BYTES = 65536
SOCKET_NAME = "gateway"
# Runs inside: passes 127.0.0.1:PORT on to the socket file, and starts the command. Both ways end with the sandbox.
RELAY = """import socket, subprocess, sys, threading
path, port, command = sys.argv[1], int(sys.argv[2]), sys.argv[3:]
def copy(source, target):
    try:
        while data := source.recv(65536):
            target.sendall(data)
        target.shutdown(socket.SHUT_WR)
    except OSError:
        pass
def serve(here):
    with here, socket.socket(socket.AF_UNIX) as there:
        there.connect(path)
        back = threading.Thread(target=copy, args=(there, here), daemon=True)
        back.start()
        copy(here, there)
        back.join()
listener = socket.create_server(("127.0.0.1", port))
def accept():
    while True:
        threading.Thread(target=serve, args=(listener.accept()[0],), daemon=True).start()
threading.Thread(target=accept, daemon=True).start()
sys.exit(subprocess.run(command).returncode)
"""


class SandboxError(Exception):
    pass


def require() -> None:
    """Raises SandboxError with the reason when no sandbox can be made here."""
    program = shutil.which(PROGRAM)
    if program is None:
        raise SandboxError("the setting `sandbox` is on, and Bubblewrap (`bwrap`) is not installed; it works on Linux only")
    try:
        done = subprocess.run(wrap(["true"], Path("/"), {}, writable=()), capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SandboxError(f"the setting `sandbox` is on, and Bubblewrap does not start: {type(exc).__name__}") from None
    if done.returncode:
        raise SandboxError(f"the setting `sandbox` is on, and Bubblewrap does not work here: {done.stderr.strip()[-200:]}")


def clean_env(env: Mapping[str, str]) -> dict[str, str]:
    return {name: value for name, value in env.items()
            if not PRIVATE_ENV.search(name) and not PRIVATE_VALUE.search(value) and redact(value) == value}


def _tools(env: Mapping[str, str]) -> list[Path]:
    """The folders on PATH and of ``TOOLS`` that the empty home folder would hide."""
    home = Path.home()
    on_path = [Path(part) for part in env.get("PATH", "").split(os.pathsep) if part.startswith("/")]
    on_path = [path.parent if (path.parent / "pyvenv.cfg").is_file() else path for path in on_path]
    return [path for path in (*on_path, *(home / name for name in TOOLS)) if path.is_dir() and path != home and path.is_relative_to(home)]


def wrap(command: Sequence[str], folder: Path, env: Mapping[str, str], *, writable: Iterable[Path], readable: Iterable[Path] = ()) -> list[str]:
    """The command that runs ``command`` in ``folder``, with ``writable`` and ``readable`` at their usual places."""
    program = shutil.which(PROGRAM) or PROGRAM
    options = ["--unshare-all", "--die-with-parent", "--new-session", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for name in SYSTEM:
        if os.path.islink(name):
            options += ["--symlink", os.readlink(name), name]
        elif os.path.isdir(name):
            options += ["--ro-bind", name, name]
    options += ["--tmpfs", str(Path.home())]
    for path in (*_tools(env), *readable):
        options += ["--ro-bind-try", str(path), str(path)]
    for path in writable:
        options += ["--bind", str(path), str(path)]
        if (path / ".git").is_file():  # git runs programs that a repository's own files name
            options += ["--ro-bind", str(path / ".git"), str(path / ".git")]
    return [program, *options, "--chdir", str(folder), "--", *command]


class Gateway:
    """The way from inside a sandbox to the gateway: a socket file, passed on to its port on this computer."""

    def __init__(self, port: int) -> None:
        self.port = port

    def __enter__(self) -> "Gateway":
        self._directory = tempfile.TemporaryDirectory(prefix="notostack-", ignore_cleanup_errors=True)
        self.folder = Path(self._directory.name)
        self._listener = socket.socket(socket.AF_UNIX)
        self._listener.bind(str(self.folder / SOCKET_NAME))
        self._listener.listen()
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        try:
            self._listener.shutdown(socket.SHUT_RDWR)  # wakes ``accept``
        except OSError:
            pass
        self._listener.close()
        self._directory.cleanup()

    def _accept(self) -> None:
        while True:
            try:
                inside = self._listener.accept()[0]
            except OSError:
                return
            threading.Thread(target=self._serve, args=(inside,), daemon=True).start()

    def _serve(self, inside: socket.socket) -> None:
        with inside:
            try:
                outside = socket.create_connection(("127.0.0.1", self.port))
            except OSError:
                return
            with outside:
                back = threading.Thread(target=_copy, args=(outside, inside), daemon=True)
                back.start()
                _copy(inside, outside)
                back.join()

    def command(self, python: str, command: Sequence[str]) -> list[str]:
        return [python, "-I", "-c", RELAY, str(self.folder / SOCKET_NAME), str(self.port), *command]


def _copy(source: socket.socket, target: socket.socket) -> None:
    try:
        while data := source.recv(COPY_BYTES):
            target.sendall(data)
        target.shutdown(socket.SHUT_WR)
    except OSError:
        pass  # the other side hung up
