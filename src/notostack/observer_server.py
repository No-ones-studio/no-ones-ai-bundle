"""The web app of ``notostack observe``. It needs FastAPI, so only observer.run imports it.

Three things keep other people and other web pages out: it listens on 127.0.0.1 only, it answers only to its own
address (a page elsewhere that points its name at this computer gets nothing), and every call needs a key that is new at
each start. The key comes in the part of the address after #, which browsers do not send. Other users of this computer
can see the command line that opens the browser, so the key in that address works once.
"""

import asyncio
import json
import secrets
import threading
import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import replace
from importlib.resources import files
from pathlib import Path
from socket import socket
from typing import TYPE_CHECKING, Any

import uvicorn
from fastapi import Body, FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from notostack import __version__, gateway, observer_app, page_actions
from notostack.activity import POLL_SECONDS, Feed
from notostack.agents import AGENTS, HERMES
from notostack.catalog import LOCAL_TIER, load_models
from notostack.claude_hooks import claude_dir
from notostack.gateway_resume import choose_options, local_models
from notostack.ledger import LedgerTooNew
from notostack.secretstore import default_passphrase, open_store
from notostack.settings import COMMAND, SETTINGS_FILENAME, SettingsError, check, describe, find, read
from notostack.settings_cli import change, differences, shown, warnings
from notostack.setup_cli import HANDLED_ERRORS

if TYPE_CHECKING:
    from notostack.cli import Context

WEB = files("notostack").joinpath("data", "observer", "web")
MEDIA_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".woff2": "font/woff2"}
PAGES = {"/" if name == "index.html" else f"/{name}": (name, MEDIA_TYPES[Path(name).suffix]) for name in (
    "index.html", "style.css", "app.js", "diff.js", "dom.js", "scene.js", "server.js", "settings.js", "setup.js", "steps.js", "three.module.min.js",
    "inter.woff2", "jetbrains-mono.woff2",
)}
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; "
                               "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

REST_SECONDS = 600  # without an open page, a server in the background ends
REST_POLL_SECONDS = 15
SIGN_SECONDS = 5  # after so long without news the stream sends an empty line, so that the page knows it is still connected


class Pages:
    """Whether a page still uses the server: it holds the live stream open as long as it is there."""

    def __init__(self) -> None:
        self.streams, self.seen = 0, time.monotonic()

    def is_quiet(self, seconds: float) -> bool:
        return self.streams == 0 and time.monotonic() - self.seen > seconds


class Keys:
    def __init__(self, session: str | None = None) -> None:
        self.session = session or secrets.token_urlsafe(32)
        self._once: str | None = None

    def once(self) -> str:
        self._once = secrets.token_urlsafe(32)
        return self._once

    def is_session(self, header: str) -> bool:
        return secrets.compare_digest(header.encode(), f"Bearer {self.session}".encode())

    def exchange(self, key: str) -> str | None:
        if self._once is None or not secrets.compare_digest(key.encode(), self._once.encode()):
            return None
        self._once = None
        return self.session


def view(home: Path) -> dict[str, Any]:
    models = [model for model in load_models(home) if model.provider == gateway.TOOL]
    return {
        "version": __version__, "file": str(home / SETTINGS_FILENAME), "settings": describe(home), "warnings": warnings(home),
        "models": [{"id": m.id, "local": m.tier == LOCAL_TIER, "can_lead": gateway.is_agent_sized(m)} for m in models],
    }


def apply_changes(ctx: "Context", changes: Mapping[str, Any]) -> dict[str, Any]:
    """Check everything first, so a wrong value changes nothing. Raises SettingsError then."""
    for name, value in changes.items():
        if find(name).kind == COMMAND:
            raise SettingsError(f"{name} holds a command, so it can be changed only with `notostack settings {name}`")
        if value is not None:
            check(name, value)
    before, problem, done = read(ctx.home()), None, []
    try:
        done = [shown(line) for line in change(ctx, changes)]
    except HANDLED_ERRORS as exc:
        problem = str(exc)
    changed = differences(before, read(ctx.home()))
    return {"changed": changed, "done": done, "problem": problem, **view(ctx.home())}


def without_terminal(ctx: "Context") -> "Context":
    """Nobody looks at the terminal while they use the page, so nothing may ask there."""
    def no_one(_: str) -> str:
        raise EOFError

    return replace(ctx, is_tty=lambda: False, ask=no_one, read_secret=no_one,
                   secret_store=lambda home: open_store(home, default_passphrase(is_tty=lambda: False)))


def create_app(
    ctx: "Context", keys: Keys, port: int, is_stopping: Callable[[], bool] = lambda: False, stop: Callable[[], None] = lambda: None,
    pages: Pages | None = None,
) -> FastAPI:
    app = FastAPI(title="notostack observer", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    lock, pages, own_id = threading.Lock(), pages or Pages(), secrets.token_hex(8)
    feed = Feed(ctx.home(), claude_dir(), AGENTS[HERMES].root())

    def answer(request: Request) -> Response | None:
        """What to refuse before any route runs."""
        if request.headers.get("host") not in hosts:
            return JSONResponse({"detail": "wrong address"}, 421)
        path = request.url.path
        if path.startswith("/api/") and path != "/api/session" and not keys.is_session(request.headers.get("authorization", "")):
            return JSONResponse({"detail": "this page is from an earlier start; open notostack again"}, 401)
        return None

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable) -> Response:
        response = answer(request) or await call_next(request)
        pages.seen = time.monotonic()
        response.headers.update(HEADERS)
        return response

    async def refused(_: Request, exc: Exception) -> Response:
        return JSONResponse({"detail": str(exc)}, 400 if isinstance(exc, SettingsError) else 500)

    for kind in (SettingsError, ValueError, OSError):  # a wrong value, a broken settings or models file, a file that cannot be read
        app.add_exception_handler(kind, refused)

    @app.post("/api/session")
    def session(key: str = Body(embed=True)) -> Response:
        found = keys.exchange(key)
        return JSONResponse({"key": found}) if found else JSONResponse({"detail": "this address was already used"}, 401)

    @app.post("/api/once")
    def once() -> dict[str, str]:
        """For a second start of the observer, which knows the key from the file of the one that runs."""
        return {"once": keys.once()}

    @app.post("/api/quit")
    def quit_() -> dict[str, bool]:
        stop()
        return {"stops": True}

    @app.get("/api/settings")
    def settings() -> dict[str, Any]:
        return view(ctx.home())

    @app.get("/api/local-models")
    def names() -> list[str]:
        profile, local_port = choose_options(ctx.home(), None, None)
        return local_models(local_port or gateway.LOCAL_PORTS[profile])

    def seen() -> list[str]:
        return sorted({agent["folder"] for agent in feed.since(0)["agents"] if agent["folder"]})

    def setup_view() -> dict[str, Any]:
        return {"keys": page_actions.keys_view(ctx.home()), "keys_problem": page_actions.keys_problem(),
                "other_keys": page_actions.other_keys(ctx.home()),
                **page_actions.projects_view(ctx.home(), seen())}

    def act(call: Callable[[], Any], look: Callable[[], dict[str, Any]] = setup_view) -> dict[str, Any]:
        """Do it, and answer with how things are now, because a part can have worked when the rest failed."""
        done, problem = None, None
        with lock:
            try:
                done = call()
            except (*HANDLED_ERRORS, LedgerTooNew) as exc:
                problem = str(exc)
        return {"done": done or [], "problem": problem, **look()}

    @app.get("/api/setup")
    def setup() -> dict[str, Any]:
        return setup_view()

    @app.put("/api/keys/{name}")
    def store_key(name: str, value: str = Body(embed=True)) -> dict[str, Any]:
        return act(lambda: page_actions.store_key(ctx, name, value))

    @app.delete("/api/keys/{name}")
    def remove_key(name: str) -> dict[str, Any]:
        return act(lambda: page_actions.remove_key(ctx, name))

    @app.post("/api/keys/{name}/test")
    def test_key(name: str) -> dict[str, Any]:
        return act(lambda: page_actions.test_key(ctx, name), dict)

    @app.put("/api/projects")
    def answer_project(folder: str = Body(), answer: bool | None = Body(None), shown: list[str] = Body([])) -> dict[str, Any]:
        return act(lambda: page_actions.answer_project(ctx.home(), folder, answer, shown))

    def addons_view() -> dict[str, Any]:
        return page_actions.addons_view(ctx, [p["path"] for p in page_actions.projects_view(ctx.home(), seen())["projects"]])

    @app.get("/api/addons")
    def list_addons() -> dict[str, Any]:
        return addons_view()

    @app.post("/api/addons/{name}/{action}/plan")
    def plan_addon(name: str, action: str, folder: str | None = Body(None, embed=True)) -> dict[str, Any]:
        return act(lambda: page_actions.plan_addon(ctx, name, action, folder), dict)

    @app.post("/api/addons/{name}/{action}")
    def change_addon(name: str, action: str, folder: str | None = Body(None), shown: dict[str, Any] = Body()) -> dict[str, Any]:
        return act(lambda: page_actions.change_addon(ctx, name, action, folder, shown), addons_view)

    @app.patch("/api/settings")
    def update(changes: dict[str, Any] = Body()) -> dict[str, Any]:
        with lock:
            return apply_changes(ctx, changes)

    async def follow(number: int) -> AsyncIterator[str]:
        is_first, told = True, time.monotonic()
        pages.streams += 1
        try:
            while not is_stopping():  # else the open stream would hold up the end
                news = await asyncio.to_thread(feed.since, number)
                if is_first or news["number"] > number:
                    told = time.monotonic()
                    yield json.dumps({**news, "server": own_id}) + "\n"  # only ASCII: a log can hold half an emoji, which UTF-8 cannot
                elif time.monotonic() - told >= SIGN_SECONDS:
                    told = time.monotonic()
                    yield "\n"
                is_first, number = False, news["number"]
                await asyncio.sleep(POLL_SECONDS)
        finally:
            pages.streams -= 1
            pages.seen = time.monotonic()

    @app.get("/api/live")
    def live(since: int = 0) -> Response:
        """One line of JSON for each moment in which something happened, as long as the page listens. See docs/OBSERVER.md."""
        return StreamingResponse(follow(since), media_type="application/x-ndjson")

    @app.get("/api/step/{number}")
    def step(number: int) -> Response:
        """All of one event, which the stream tells in one line."""
        try:
            return JSONResponse({"full": feed.step(number)})
        except LookupError:
            return JSONResponse({"detail": "the details of this step are not kept any more"}, 404)

    def page(name: str, media_type: str) -> Callable[[], Response]:
        return lambda: Response(WEB.joinpath(name).read_bytes(), media_type=media_type)

    for path, (name, media_type) in PAGES.items():
        app.get(path, include_in_schema=False)(page(name, media_type))
    return app


def serve(ctx: "Context", listener: socket, open_browser: Callable[[str], bool] | None, ends_alone: bool = False, view: str = "") -> None:
    """``ends_alone``: it runs in the background, so it says nothing and ends when nobody uses the page any more."""
    port, pages, home = listener.getsockname()[1], Pages(), ctx.home()
    keys = Keys(observer_app.kept_key(home) if ends_alone else None)

    def stop() -> None:
        server.should_exit = True

    def rest() -> None:
        while not pages.is_quiet(REST_SECONDS):
            time.sleep(REST_POLL_SECONDS)
        stop()

    app = create_app(without_terminal(ctx), keys, port, lambda: server.should_exit, stop, pages)
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, server_header=False,
                                           timeout_graceful_shutdown=1))
    base = f"http://127.0.0.1:{port}/#"
    if ends_alone:
        observer_app.keep_key(home, keys.session)
        threading.Thread(target=rest, daemon=True).start()
    else:
        print(f"observer: {base}key={keys.session}{view}\nThis address opens your settings, so do not share it. Ctrl+C stops the observer.", flush=True)
    observer_app.note_running(home, port, keys.session)
    try:
        if open_browser is not None:
            open_browser(f"{base}once={keys.once()}{view}")
        server.run(sockets=[listener])
    except KeyboardInterrupt:  # uvicorn raises it again after a clean stop
        pass
    finally:
        if ends_alone and (home / observer_app.DIRNAME).is_dir():
            observer_app.keep_key(home, keys.session)
        observer_app.note_stopped(home, keys.session)
