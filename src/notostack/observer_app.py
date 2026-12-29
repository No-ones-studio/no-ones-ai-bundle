"""The observer without a terminal: an entry in the app menu that opens the page, and a server in the background.

The entry runs ``python -I -m notostack.observer_app --home <home>``. It starts the server when none runs, and opens the
page. The server ends by itself when no page was open for a while, so nothing has to start at login.

``<home>/observer/running.json`` (owner-only) holds the port and the key of the server that runs, for a second start.
"""

import hashlib
import json
import os
import plistlib
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import webbrowser
from collections.abc import Callable, Mapping
from functools import lru_cache
from html import escape
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import quote

from notostack import __version__
from notostack.fileio import atomic_write_text, file_lock, make_private_dir

MODULE = "notostack.observer_app"
NAME = "notostack"
DIRNAME = "observer"
STATE_FILENAME = "running.json"
LAUNCH_FILENAME = "launch.json"
LOG_FILENAME = "server.log"
PROBLEM_FILENAME = "problem.html"
LOCK_FILENAME = "start.lock"
KEPT_ENV = ("PATH", "HERMES_HOME", "CODEX_HOME")  # an app menu starts programs without what the shell sets up
KEY_FILENAME = "page.key"
KEY_SECONDS = 86_400  # so long after the last server a page that is still open can go on with the next one
START_SECONDS = 20.0
KEY_LENGTH = 43  # of token_urlsafe(32)
CALL_SECONDS = 3.0
POLL_SECONDS = 0.1


class AppError(OSError):
    pass


# ---- the server that runs ----

@lru_cache(maxsize=1)
def build() -> str:
    """The version with a hash of its files, so that a server of another build with the same number is replaced too."""
    found, root = hashlib.sha256(), Path(__file__).parent
    for path in sorted([*root.glob("*.py"), *(root / "data" / "observer").rglob("*.*")]):
        if path.is_file() and path.suffix != ".pyc":
            found.update(path.name.encode() + path.read_bytes())
    return f"{__version__}-{found.hexdigest()[:12]}"


def note_running(home: Path, port: int, key: str) -> None:
    atomic_write_text(home / DIRNAME / STATE_FILENAME, json.dumps(
        {"port": port, "key": key, "build": build(), "pid": os.getpid()}))


def keep_key(home: Path, key: str) -> None:
    atomic_write_text(home / DIRNAME / KEY_FILENAME, key)


def kept_key(home: Path) -> str | None:
    """The key of the server before this one: a page stays connected when a new version replaces the server."""
    path = home / DIRNAME / KEY_FILENAME
    try:
        key = path.read_text(encoding="ascii") if time.time() - path.stat().st_mtime < KEY_SECONDS else ""
    except (OSError, ValueError):
        return None
    return key if len(key) >= KEY_LENGTH else None


def note_stopped(home: Path, key: str) -> None:
    """Forget the server with this key; a newer one keeps its note."""
    if (_running(home) or {}).get("key") == key:
        (home / DIRNAME / STATE_FILENAME).unlink(missing_ok=True)


def _running(home: Path) -> dict[str, Any] | None:
    try:
        state = json.loads((home / DIRNAME / STATE_FILENAME).read_text(encoding="utf-8"))
        return state if isinstance(state["port"], int) and isinstance(state["key"], str) else None
    except (OSError, ValueError, LookupError, TypeError):
        return None


def _call(state: Mapping[str, Any], path: str) -> dict[str, Any]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{state['port']}{path}", data=b"", headers={"Authorization": f"Bearer {state['key']}"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=CALL_SECONDS) as response:
        return json.loads(response.read())


def view_part(view: str) -> str:
    return f"&view={quote(view)}" if view else ""


def project_view(folder: Path) -> str:
    """The view of one project, for ``open_page``."""
    return f"live/{quote(str(folder), safe='')}"


def address(home: Path, view: str = "") -> str | None:
    """The page of the server that runs, with a key that works once. None when none runs, or one of another build."""
    state = _running(home)
    if state is None or state.get("build") != build():
        return None
    try:
        once = _call(state, "/api/once")["once"]
    except (OSError, ValueError, LookupError, TypeError):
        return None
    return f"http://127.0.0.1:{state['port']}/#once={once}{view_part(view)}"


def _wait_for_end(pid: Any) -> None:
    """On Windows, the files of a program can't be deleted until its process has ended."""
    if os.name != "nt" or not isinstance(pid, int) or pid == os.getpid():
        return
    import ctypes

    kernel, may_wait = ctypes.WinDLL("kernel32"), 0x00100000
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(may_wait, False, pid)
    if handle:
        kernel.WaitForSingleObject(ctypes.c_void_p(handle), 10_000)
        kernel.CloseHandle(ctypes.c_void_p(handle))


def stop(home: Path, sleep: Callable[[float], None] = time.sleep) -> None:
    """End the server that runs, so that its files can be replaced or deleted."""
    state = _running(home)
    if state is None:
        return
    try:
        _call(state, "/api/quit")
        end = time.monotonic() + START_SECONDS
        while _running(home) == state and time.monotonic() < end:
            sleep(POLL_SECONDS)
        _wait_for_end(state.get("pid"))
    except (OSError, ValueError):
        note_stopped(home, state["key"])  # it is gone already


# ---- start and open ----

def _python(is_silent: bool = False) -> str:
    silent = Path(sys.executable).with_name("pythonw.exe")
    return str(silent) if is_silent and os.name == "nt" and silent.exists() else sys.executable


def _command(home: Path, *more: str, is_silent: bool = False) -> list[str]:
    return [_python(is_silent), "-I", "-m", MODULE, "--home", str(home), *more]


def _log_tail(home: Path) -> str:
    try:
        return (home / DIRNAME / LOG_FILENAME).read_text(encoding="utf-8", errors="replace").strip()[-600:]
    except OSError:
        return ""


def _start(home: Path, sleep: Callable[[float], None]) -> None:
    log = os.open(home / DIRNAME / LOG_FILENAME, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    detached: dict[str, Any] = (
        {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
        else {"start_new_session": True})
    try:
        process = subprocess.Popen(_command(home, "--serve"), stdin=subprocess.DEVNULL, stdout=log, stderr=log, cwd=home, **detached)
    finally:
        os.close(log)
    end = time.monotonic() + START_SECONDS
    while (_running(home) or {}).get("build") != build():
        if process.poll() is not None:
            raise AppError(f"the page did not start: {_log_tail(home) or f'exit code {process.returncode}'}")
        if time.monotonic() > end:
            process.kill()
            raise AppError(f"the page did not start within {START_SECONDS:g} seconds. {_log_tail(home)}")
        sleep(POLL_SECONDS)
    process.returncode = 0  # it runs on without this process, which must not warn about it


def open_page(
    home: Path, view: str = "", open_browser: Callable[[str], bool] = webbrowser.open, sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Show the page in the browser, and start its server first when none runs."""
    with file_lock(home / DIRNAME / LOCK_FILENAME, timeout=2 * START_SECONDS):  # for a double click
        found = address(home, view)
        if found is None:
            stop(home, sleep)
            _start(home, sleep)
            found = address(home, view)
    if found is None:
        raise AppError("the page started, but does not answer")
    open_browser(found)


# ---- the entry in the app menu ----

def entry_path(platform: str = sys.platform, env: Mapping[str, str] | None = None) -> Path | None:
    """Where the entry goes. None where there is no app menu, such as on a server."""
    values = os.environ if env is None else env
    if platform == "win32":
        return Path(values["APPDATA"], "Microsoft", "Windows", "Start Menu", "Programs", f"{NAME}.lnk") if values.get("APPDATA") else None
    if platform == "darwin":
        return Path.home() / "Applications" / f"{NAME}.app"
    if not (values.get("DISPLAY") or values.get("WAYLAND_DISPLAY")):
        return None
    return Path(values.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "applications" / f"{NAME}.desktop"


def _icon() -> bytes:
    return files("notostack").joinpath("data", "observer", "icon.png").read_bytes()


def _quoted(argument: str) -> str:
    """One argument of Exec= in a .desktop file: quoted for the command, then escaped for the file."""
    for sign in '\\"`$':
        argument = argument.replace(sign, f"\\{sign}")
    return '"' + argument.replace("%", "%%").replace("\\", "\\\\") + '"'


def _write_linux(path: Path, home: Path) -> None:
    icon = home / DIRNAME / "icon.png"
    icon.write_bytes(_icon())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join([
        "[Desktop Entry]", "Type=Application", f"Name={NAME}", "Comment=Your agents and the settings of notostack",
        f"Exec={' '.join(map(_quoted, _command(home)))}", "Icon=" + str(icon).replace("\\", "\\\\"), "Terminal=false",
        "Categories=Development;", "",
    ]), encoding="utf-8")


def _write_macos(path: Path, home: Path) -> None:
    contents = path / "Contents"
    for name in ("MacOS", "Resources"):
        (contents / name).mkdir(parents=True, exist_ok=True)
    (contents / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleName": NAME, "CFBundleIdentifier": f"local.{NAME}", "CFBundleExecutable": NAME, "CFBundleIconFile": "icon",
        "CFBundlePackageType": "APPL", "CFBundleVersion": __version__, "CFBundleShortVersionString": __version__, "LSUIElement": True,
    }))
    image = _icon()
    (contents / "Resources" / "icon.icns").write_bytes(  # one picture of 256 pixels, as it is
        b"icns" + struct.pack(">I", len(image) + 16) + b"ic08" + struct.pack(">I", len(image) + 8) + image)
    script = contents / "MacOS" / NAME
    script.write_text(f"#!/bin/sh\nexec {shlex.join(_command(home))}\n", encoding="utf-8")
    script.chmod(0o755)


def _write_windows(path: Path, home: Path) -> None:
    image, icon, command = _icon(), home / DIRNAME / "icon.ico", _command(home, is_silent=True)
    icon.write_bytes(struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(image), 22) + image)
    path.parent.mkdir(parents=True, exist_ok=True)
    script = ("$ErrorActionPreference = 'Stop'; $s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:NS_PATH); "
              "$s.TargetPath = $env:NS_TARGET; $s.Arguments = $env:NS_ARGUMENTS; $s.IconLocation = $env:NS_ICON; "
              "$s.WorkingDirectory = $env:NS_HOME; $s.Save()")
    done = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True, errors="replace", timeout=60,
        env={**os.environ, "NS_PATH": str(path), "NS_TARGET": command[0], "NS_ARGUMENTS": subprocess.list2cmdline(command[1:]),
             "NS_ICON": str(icon), "NS_HOME": str(home)})
    if done.returncode:
        raise AppError(f"the Start menu entry was not made: {done.stderr.strip()[-300:]}")


def _lasting(path: str) -> str:
    """PATH without folders for temporary files, which are gone the next time."""
    temporary = Path(tempfile.gettempdir()).resolve()
    return os.pathsep.join(part for part in path.split(os.pathsep) if part and not Path(part).resolve().is_relative_to(temporary))


def add_entry(home: Path, recorded: tuple[str, ...] = (), platform: str = sys.platform) -> Path | None:
    """Put the page into the app menu. None when there is no menu, or a file that is not ours has the name."""
    path = entry_path(platform)
    if path is None or (path.exists() and str(path) not in recorded):
        return None
    make_private_dir(home / DIRNAME)
    kept = {name: os.environ[name] for name in KEPT_ENV if os.environ.get(name)}
    if "PATH" in kept:
        kept["PATH"] = _lasting(kept["PATH"])
    atomic_write_text(home / DIRNAME / LAUNCH_FILENAME, json.dumps(kept))
    try:
        {"win32": _write_windows, "darwin": _write_macos}.get(platform, _write_linux)(path, home)
    except BaseException:
        remove_entry(path)
        raise
    return path


def remove_entry(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


# ---- what the entry runs ----

def _use_kept_env(home: Path) -> None:
    try:
        kept = json.loads((home / DIRNAME / LAUNCH_FILENAME).read_text(encoding="utf-8"))
        for name in KEPT_ENV:
            if name == "PATH" and isinstance(kept.get(name), str):
                own = os.environ.get(name, "").split(os.pathsep)
                os.environ[name] = os.pathsep.join(dict.fromkeys(filter(None, [*kept[name].split(os.pathsep), *own])))
            elif isinstance(kept.get(name), str):
                os.environ.setdefault(name, kept[name])
    except (OSError, ValueError, AttributeError):
        pass


def _serve(home: Path) -> None:
    from notostack.cli import default_context
    from notostack.observer import listen, load_server

    server = load_server(home)
    with listen(None) as listener:
        server.serve(default_context(), listener, None, ends_alone=True)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    home = Path(args[args.index("--home") + 1])
    os.environ["NOTOSTACK_HOME"] = str(home)
    _use_kept_env(home)
    if "--serve" in args:
        _serve(home)
        return 0
    try:
        open_page(home)
    except Exception as exc:  # there is no terminal, so the browser has to say it
        page = home / DIRNAME / PROBLEM_FILENAME
        atomic_write_text(page, f"<!DOCTYPE html><meta charset='utf-8'><title>{NAME}</title><h1>The page of {NAME} did not open</h1>"
                                f"<pre>{escape(str(exc))}</pre><p>In a terminal, <code>notostack install --only observer</code> repairs it.")
        webbrowser.open(page.as_uri())
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
