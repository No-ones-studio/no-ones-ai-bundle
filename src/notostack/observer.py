"""The observer: a web app on this computer for notostack's settings, opened with ``notostack observe``.

FastAPI and uvicorn are installed, hash-pinned, into ``<home>/observer/lib`` and are only on the path of the process that
serves the app, so notostack itself keeps no dependencies. The app is in observer_server.py, its page in data/observer/web.
"""

import argparse
import os
import shutil
import socket
import subprocess
import sys
import webbrowser
from collections.abc import Callable
from dataclasses import replace
from importlib.resources import files
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

from notostack import free_tier, observer_app
from notostack.consent import Ask, Clock, Write, grant_consent
from notostack.fileio import atomic_write_text, make_private_dir
from notostack.gateway import GatewayError, Run
from notostack.manifest import ToolEntry, read_manifest, update_manifest
from notostack.registry import ToolSpec

if TYPE_CHECKING:
    from notostack.cli import Context

TOOL = "fastapi"
DIRNAME = observer_app.DIRNAME
LIB_DIRNAME = "lib"
LOCK_FILENAME = "lock.txt"
HOST = "127.0.0.1"
PORT = 4_600
MAX_PORT = 65_535
FAILURE_EXIT_CODE = 1
REPAIR = "run `notostack install --only observer`"
NOT_INSTALLED = f"the observer is not installed for this version of notostack; {REPAIR}"


class ObserverError(Exception):
    pass


def lib_dir(home: Path) -> Path:
    return home / DIRNAME / LIB_DIRNAME


def lock_text() -> str:
    return files("notostack").joinpath("data", "observer", LOCK_FILENAME).read_text(encoding="utf-8")


def _python_tag() -> str:
    """The libraries have a compiled part, so they fit one Python version only."""
    return f"# installed for Python {sys.version_info[0]}.{sys.version_info[1]}, with an entry in the app menu\n"


def _entry(home: Path) -> ToolEntry | None:
    return next((entry for entry in read_manifest(home).tools if entry.tool == TOOL), None)


def is_installed(home: Path) -> bool:
    """With the libraries of this version of notostack, for this Python."""
    try:
        found = (home / DIRNAME / LOCK_FILENAME).read_text(encoding="utf-8")
    except OSError:
        return False
    return _entry(home) is not None and lib_dir(home).is_dir() and found == _python_tag() + lock_text()


def plan_line(home: Path) -> str:
    return (f"observer: not installed, or for another version; will install FastAPI and uvicorn (hash-pinned, about 12 MB) with uv "
            f"into {lib_dir(home)}; open it from the app menu or with `notostack observe`")


def install(
    home: Path, spec: ToolSpec, *, accepted: frozenset[str], ask: Ask | None, write: Write, clock: Clock, run: Run,
) -> bool:
    """Consent, install, record in the manifest. False when consent is declined."""
    with_consent, granted = grant_consent(read_manifest(home), spec, accepted=accepted, ask=ask, write=write, clock=clock)
    if not granted:
        return False
    previous = _entry(home)
    base, fresh = home / DIRNAME, home / DIRNAME / f"{LIB_DIRNAME}.new"
    was_there = base.exists()
    make_private_dir(home)
    make_private_dir(base)
    shutil.rmtree(fresh, ignore_errors=True)
    lock = base / LOCK_FILENAME
    before = lock.read_text(encoding="utf-8") if lock.exists() else None
    try:
        atomic_write_text(lock, _python_tag() + lock_text())
        run(["uv", "pip", "install", "--python", sys.executable, "--target", str(fresh), "--no-deps", "--require-hashes",
             "--only-binary", ":all:", "-r", str(lock)])
        observer_app.stop(home)
        if lib_dir(home).exists():
            shutil.rmtree(lib_dir(home))
        fresh.rename(lib_dir(home))
    except BaseException:
        shutil.rmtree(fresh, ignore_errors=True)
        if before is None:
            lock.unlink(missing_ok=True)
        else:
            atomic_write_text(lock, before)
        if not was_there:
            shutil.rmtree(base, ignore_errors=True)
        raise
    recorded = previous.files_touched if previous else ()
    in_menu = _add_to_menu(home, recorded, write)
    entry = replace(
        next(e for e in with_consent.tools if (e.tool, e.pinned_version) == (spec.tool, spec.pinned_version)),
        files_touched=(str(base), *([str(in_menu)] if in_menu else [f for f in recorded if f != str(base) and Path(f).exists()])),
    )
    update_manifest(home, lambda m: replace(m, tools=(*(e for e in m.tools if e.tool != TOOL), entry)))
    return True


def _add_to_menu(home: Path, recorded: tuple[str, ...], write: Write) -> Path | None:
    try:
        return observer_app.add_entry(home, recorded)
    except (OSError, subprocess.SubprocessError) as exc:
        write(f"note: the page is not in the app menu: {exc}")
        return None


def uninstall(home: Path) -> None:
    entry = _entry(home)
    if entry is None:
        return
    observer_app.stop(home)
    for path in map(Path, entry.files_touched):
        if path != home / DIRNAME:
            observer_app.remove_entry(path)
    if (home / DIRNAME).exists():
        shutil.rmtree(home / DIRNAME)
    update_manifest(home, lambda m: replace(m, tools=tuple(e for e in m.tools if e.tool != TOOL)))


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    parser = subcommands.add_parser("observe", help="open the web app: this project's agents live, and the settings")
    parser.add_argument("folder", nargs="?", default=None, help="the project to show (default: the one you are in)")
    parser.add_argument("--all", action="store_true", help="show the agents of all projects")
    parser.add_argument("--port", type=int, default=None, help=f"default: {PORT}, or a free one when it is taken")
    parser.add_argument("--no-browser", action="store_true", help="only print the address")


def listen(port: int | None) -> socket.socket:
    """A socket of our own, so nothing else can take the port before the server starts."""
    if port is not None and not 0 <= port <= MAX_PORT:
        raise ObserverError(f"--port must be from 0 to {MAX_PORT}")
    for wanted in (PORT, 0) if port is None else (port,):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((HOST, wanted))
            listener.listen()
            return listener
        except OSError as exc:
            listener.close()
            problem = exc
    raise ObserverError(f"cannot use port {port}: {problem.strerror}")


def load_server(home: Path) -> ModuleType:
    if not is_installed(home):
        raise ObserverError(NOT_INSTALLED)
    sys.path.append(str(lib_dir(home)))
    try:
        from notostack import observer_server
    except ImportError as exc:
        raise ObserverError(f"its libraries do not load ({exc}); {REPAIR}") from exc
    return observer_server


def _view(args: argparse.Namespace) -> str:
    """The project to show; "" shows all, also in a folder that holds more than one project, such as the home directory."""
    here = Path(args.folder).expanduser() if args.folder else free_tier.current_project()
    if args.folder and not here.is_dir():
        raise ObserverError(f"there is no folder {here}")
    if args.all or here is None:
        return ""
    root = free_tier.main_repository(here)
    return "" if free_tier.is_too_wide(root) else observer_app.project_view(root)


def run(args: argparse.Namespace, ctx: "Context", open_browser: Callable[[str], bool] = webbrowser.open) -> int:
    home = ctx.home()
    try:
        view = _view(args)
        if args.port is None and not args.no_browser:
            if not is_installed(home):
                raise ObserverError(NOT_INSTALLED)
            ctx.open_page(home, view)
            print("observer: its page opens in the browser. It runs in the background and ends 10 minutes after the last page is closed.\n"
                  "If no browser opened, `notostack observe --no-browser` prints the address.")
            return 0
        observer_server = load_server(home)
        found = observer_app.address(home, view) if args.port is None else None
        if found:
            print(f"observer: runs already at {found}\nThis address works once.")
            return 0
        listener = listen(args.port)
    except (ObserverError, GatewayError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    with listener:
        observer_server.serve(ctx, listener, None if args.no_browser else open_browser, view=observer_app.view_part(view))
    return 0
