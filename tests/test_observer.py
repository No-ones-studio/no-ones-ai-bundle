"""The web app for the settings: its installation, its command, and the server (which needs FastAPI, see CONTRIBUTING.md)."""

import importlib.util
import io
import json
import re
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.resources import files
from pathlib import Path
from unittest import mock

from notostack import gateway, observer
from notostack.manifest import read_manifest
from notostack.secretstore import SecretStore
from test_settings import SettingsSandbox

HAS_FASTAPI = importlib.util.find_spec("fastapi") is not None and importlib.util.find_spec("uvicorn") is not None
LICENSE = ("--accept-license", "fastapi")


class ObserverSandbox(SettingsSandbox):
    def setUp(self):
        super().setUp()
        self.commands, self.fails, self.opened = [], False, []

    def context(self, tty=False, answers=()):
        def run(args):
            self.commands.append(list(args))
            Path(args[args.index("--target") + 1]).mkdir()
            if self.fails:
                raise gateway.GatewayError("uv pip failed")

        base = super().context(tty, answers)
        return type(base)(**{**base.__dict__, "gateway_run": run, "open_page": lambda home, view: self.opened.append(view)})

    def install(self):
        return self.run_cli("install", "--yes", "--only", "observer", *LICENSE)

    def tools(self):
        return [entry.tool for entry in read_manifest(self.home).tools]


class InstallTests(ObserverSandbox):
    def test_install_is_pinned_recorded_and_undone(self):
        code, _, err = self.install()
        self.assertEqual(code, 0, err)
        command = self.commands[0]
        self.assertIn("--require-hashes", command)
        self.assertEqual(command[command.index("--python") + 1], sys.executable)
        self.assertTrue(observer.is_installed(self.home))
        self.assertIn("observer: installed at", self.install()[1])
        self.assertEqual(len(self.commands), 1)
        self.assertEqual(self.run_cli("uninstall", "--yes")[0], 0)
        self.assertFalse((self.home / observer.DIRNAME).exists())

    def test_without_its_license_nothing_is_installed(self):
        out = self.run_cli("install", "--yes", "--only", "observer")[1]
        self.assertIn("--accept-license fastapi", out)
        self.assertEqual(self.commands, [])

    def test_a_failed_install_leaves_nothing_and_a_failed_update_keeps_the_old_one(self):
        self.fails = True
        self.assertEqual(self.install()[0], 1)
        self.assertFalse((self.home / observer.DIRNAME).exists())
        self.assertEqual(self.tools(), [])
        self.fails = False
        self.install()
        lock = self.home / observer.DIRNAME / observer.LOCK_FILENAME
        lock.write_text("an older lock", encoding="utf-8")
        self.fails = True
        self.assertEqual(self.install()[0], 1)
        self.assertEqual(lock.read_text(encoding="utf-8"), "an older lock")
        self.assertTrue(observer.lib_dir(self.home).is_dir())
        self.assertFalse(observer.is_installed(self.home))

    def test_every_pin_has_a_hash(self):
        pins = [block for block in observer.lock_text().split("\n") if "==" in block]
        self.assertGreater(len(pins), 10)
        self.assertTrue(all(pin.rstrip().endswith("\\") for pin in pins))


class QuestionTests(ObserverSandbox):
    uses_page = True

    def ask_for_it(self, *answers):
        return self.run_cli("install", tty=True, answers=answers)

    def test_yes_installs_and_opens_it(self):
        code, out, err = self.ask_for_it("1", "", "y", "y", "n", "n", "n")
        self.assertEqual(code, 0, err)
        self.assertIn("in the browser", self.asked[1])
        self.assertTrue(observer.is_installed(self.home), out)
        self.assertEqual(self.opened, ["settings"])
        self.ask_for_it("1", "y", "n", "n", "n")
        self.assertFalse(any("in the browser" in prompt for prompt in self.asked))
        self.assertEqual(self.opened, ["settings"])

    def test_no_leaves_it_out(self):
        code, _, err = self.ask_for_it("1", "n", "y", "n", "n", "n")
        self.assertEqual(code, 0, err)
        self.assertEqual((self.commands, self.opened), ([], []))


class PageTests(unittest.TestCase):
    def test_no_id_is_used_twice(self):
        page = files("notostack").joinpath("data", "observer", "web", "index.html").read_text(encoding="utf-8")
        ids = re.findall(r' id="([^"]+)"', page)
        self.assertEqual(sorted(ids), sorted(set(ids)))


class CommandTests(ObserverSandbox):
    def test_it_says_how_to_install_it(self):
        code, _, err = self.run_cli("observe", "--no-browser")
        self.assertEqual(code, 1)
        self.assertIn("notostack install --only observer", err)

    def test_it_opens_the_page_on_the_project_and_gives_the_terminal_back(self):
        self.install()
        root = self.home.parent / "code" / "my shop"
        (root / ".git").mkdir(parents=True)
        (root / "src").mkdir()
        shown = observer.observer_app.project_view(root.resolve())
        with mock.patch.object(observer.free_tier, "current_project", return_value=root / "src"):
            for args in ((), ("--all",), (str(root),)):
                self.assertEqual(self.run_cli("observe", *args)[0], 0)
        self.assertEqual(self.opened, [shown, "", shown])
        self.assertIn("my%20shop", shown)
        code, _, err = self.run_cli("observe", str(root / "gone"))
        self.assertEqual(code, 1)
        self.assertIn("there is no folder", err)

    def test_the_home_directory_is_not_one_project(self):
        self.install()
        with mock.patch.object(observer.free_tier, "current_project", return_value=Path.home()):
            self.run_cli("observe")
        self.assertEqual(self.opened, [""])

    def test_a_taken_port_is_an_error_only_when_it_was_asked_for(self):
        with observer.listen(0) as first:
            port = first.getsockname()[1]
            self.assertEqual(first.getsockname()[0], "127.0.0.1")
            with self.assertRaises(observer.ObserverError):
                observer.listen(port)
            with mock.patch.object(observer, "PORT", port), observer.listen(None) as second:
                self.assertNotEqual(second.getsockname()[1], port)
        with self.assertRaises(observer.ObserverError):
            observer.listen(70_000)


@unittest.skipUnless(HAS_FASTAPI, "needs FastAPI")
class ServerTests(ObserverSandbox):
    HOST = "127.0.0.1:4600"

    def setUp(self):
        super().setUp()
        from notostack import observer_server

        self.module = observer_server
        self.models()
        self.keys = observer_server.Keys()
        self.app = observer_server.create_app(observer_server.without_terminal(self.context()), self.keys, 4600)

    def call(self, method, path, body=None, key=None, host=HOST):
        """One request, straight into the app: (status, headers, body)."""
        import asyncio

        headers = [(b"host", host.encode()), (b"content-type", b"application/json")]
        headers += [(b"authorization", f"Bearer {self.keys.session if key is None else key}".encode())]
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "path": path,
                 "raw_path": path.encode(), "root_path": "", "scheme": "http", "query_string": b"", "headers": headers,
                 "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 4600)}
        sent, is_read = [], False

        async def receive():
            nonlocal is_read
            if is_read:
                await asyncio.sleep(3600)
            is_read = True
            return {"type": "http.request", "body": b"" if body is None else json.dumps(body).encode(), "more_body": False}

        async def send(message):
            sent.append(message)

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            asyncio.run(self.app(scope, receive, send))
        content = b"".join(message.get("body", b"") for message in sent[1:])
        found = {name.decode(): value.decode() for name, value in sent[0]["headers"]}
        return sent[0]["status"], found, json.loads(content) if "json" in found["content-type"] else content

    def test_the_page_is_open_and_the_settings_need_the_key(self):
        for path in self.module.PAGES:
            status, headers, _ = self.call("GET", path, key="")
            self.assertEqual(status, 200, path)
            self.assertIn("default-src 'none'", headers["content-security-policy"])
        for method, path in (("GET", "/api/settings"), ("GET", "/api/local-models"), ("GET", "/api/step/1"), ("PATCH", "/api/settings"),
                             ("GET", "/api/setup"), ("GET", "/api/addons"), ("PUT", "/api/keys/zai"), ("DELETE", "/api/keys/zai"),
                             ("POST", "/api/keys/zai/test"), ("PUT", "/api/projects"), ("POST", "/api/addons/rtk/on"),
                             ("POST", "/api/addons/rtk/on/plan")):
            self.assertEqual(self.call(method, path, {"idle-minutes": 40}, key="wrong")[0], 401)
        self.assertIsNone(self.stored())

    def test_the_live_stream_starts_with_everything_and_ends_with_the_page(self):
        import asyncio

        self.assertEqual(self.call("GET", "/api/live", key="wrong")[0], 401)
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "path": "/api/live",
                 "raw_path": b"/api/live", "root_path": "", "scheme": "http", "query_string": b"since=0", "client": ("127.0.0.1", 1),
                 "server": ("127.0.0.1", 4600), "headers": [
                     (b"host", self.HOST.encode()), (b"authorization", f"Bearer {self.keys.session}".encode())]}
        lines = []

        async def listen():
            has_line, is_read = asyncio.Event(), False

            async def receive():
                nonlocal is_read
                if not is_read:
                    is_read = True
                    return {"type": "http.request", "body": b"", "more_body": False}
                await has_line.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                if message.get("body"):
                    lines.append(message["body"])
                    has_line.set()

            await asyncio.wait_for(self.app(scope, receive, send), 20)

        asyncio.run(listen())
        self.assertEqual(json.loads(lines[0]).keys(), {"number", "agents", "gone", "events", "server"})

    def test_each_server_has_an_id_of_its_own_in_the_stream(self):
        import asyncio

        def server_id():
            with mock.patch.object(self.module, "Feed") as feed:
                feed.return_value.since.return_value = {"number": 1}
                app = self.module.create_app(self.module.without_terminal(self.context()), self.keys, 4600)
            route = next(route for route in app.routes if getattr(route, "path", "") == "/api/live")

            async def first():
                stream = route.endpoint(0).body_iterator
                line = await stream.__anext__()
                await stream.aclose()
                return line

            return json.loads(asyncio.run(first()))["server"]

        self.assertNotEqual(server_id(), server_id())

    def test_the_live_stream_gives_a_sign_and_takes_half_an_emoji(self):
        import asyncio

        news = [{"number": 1, "agents": [], "gone": [], "events": [{"text": "a\ud83d"}]}] + [{"number": 1}] * 3
        with mock.patch.object(self.module, "Feed") as feed, mock.patch.object(self.module, "SIGN_SECONDS", 0), \
                mock.patch.object(self.module, "POLL_SECONDS", 0):
            feed.return_value.since.side_effect = lambda _: news.pop(0)
            app = self.module.create_app(self.module.without_terminal(self.context()), self.keys, 4600, lambda: not news)
        route = next(route for route in app.routes if getattr(route, "path", "") == "/api/live")

        async def read():
            with mock.patch.object(self.module, "SIGN_SECONDS", 0), mock.patch.object(self.module, "POLL_SECONDS", 0):
                return [part async for part in route.endpoint(0).body_iterator]

        lines = asyncio.run(read())
        self.assertEqual(json.loads(lines[0].encode())["events"], [{"text": "a\ud83d"}])
        self.assertEqual(lines[1:], ["\n"] * 3)

    def test_a_step_that_is_not_kept_is_said(self):
        status, _, body = self.call("GET", "/api/step/12345")
        self.assertEqual((status, body["detail"]), (404, "the details of this step are not kept any more"))

    def test_another_name_for_this_computer_is_refused(self):
        for host in ("evil.example:4600", "127.0.0.1:80", "evil.example"):
            self.assertEqual(self.call("GET", "/api/settings", host=host)[0], 421)
        self.assertEqual(self.call("GET", "/api/settings", host="localhost:4600")[0], 200)

    def test_the_key_for_the_browser_works_once(self):
        once = self.keys.once()
        self.assertEqual(self.call("POST", "/api/session", {"key": "wrong"}, key="")[0], 401)
        self.assertEqual(self.call("POST", "/api/session", {"key": once}, key="")[2], {"key": self.keys.session})
        self.assertEqual(self.call("POST", "/api/session", {"key": once}, key="")[0], 401)

    def test_the_view_has_the_settings_and_the_models(self):
        _, _, body = self.call("GET", "/api/settings")
        self.assertEqual(len(body["settings"]), len(self.values()))
        self.assertEqual(body["models"], [{"id": "home", "local": True, "can_lead": True},
                                          {"id": "free", "local": False, "can_lead": True}])

    def test_a_change_is_saved_and_null_goes_back_to_the_default(self):
        status, _, body = self.call("PATCH", "/api/settings", {"lead": "local-first", "idle-minutes": 40})
        self.assertEqual((status, body["problem"]), (200, None))
        self.assertEqual(self.stored(), {"lead": "local-first", "idle-minutes": 40})
        self.assertEqual(len(body["changed"]), 2)
        self.call("PATCH", "/api/settings", {"lead": None})
        self.assertEqual(self.stored(), {"idle-minutes": 40})

    def test_one_wrong_value_changes_nothing(self):
        for wrong in ({"idle-minutes": 99}, {"no-such": 1}, {"local-check": ["touch", "x"]}, {"local-check": None}):
            self.assertEqual(self.call("PATCH", "/api/settings", {"lead": "local-first", **wrong})[0], 400, wrong)
        self.assertIsNone(self.stored())

    def test_what_did_not_take_effect_is_said(self):
        with mock.patch("notostack.settings_cli.apply", side_effect=gateway.GatewayError("no gateway")):
            _, _, body = self.call("PATCH", "/api/settings", {"idle-minutes": 40})
        self.assertEqual((body["problem"], len(body["changed"])), ("no gateway", 1))

    def test_a_broken_file_is_named(self):
        (self.home / "settings.json").write_text("{", encoding="utf-8")
        status, _, body = self.call("GET", "/api/settings")
        self.assertGreaterEqual(status, 400)
        self.assertIn("settings.json", body["detail"])

    def test_a_key_goes_in_and_never_comes_out(self):
        with mock.patch.object(self.module, "open_store", lambda home, passphrase: SecretStore(home=home, backend=self.backend)):
            status, _, body = self.call("PUT", "/api/keys/zai", {"value": "abc-secret-123"})
        self.assertEqual((status, body["problem"]), (200, None))
        self.assertTrue(next(key for key in body["keys"] if key["name"] == "zai")["is_stored"])
        self.assertNotIn("abc-secret-123", json.dumps([body, self.call("GET", "/api/setup")[2]]))
        self.assertIn("no provider", self.call("PUT", "/api/keys/nobody", {"value": "abc"})[2]["problem"])

    def test_a_project_is_allowed_only_with_what_was_shown(self):
        project = self.root / "app"
        (project / ".git").mkdir(parents=True)
        shown = self.call("GET", "/api/setup")[2]["receivers"]
        body = self.call("PUT", "/api/projects", {"folder": str(project), "answer": True, "shown": [*shown, "x"]})[2]
        self.assertIn("changed", body["problem"])
        body = self.call("PUT", "/api/projects", {"folder": str(project), "answer": True, "shown": shown})[2]
        self.assertEqual([(entry["path"], entry["allowed"]) for entry in body["projects"]], [(str(project), True)])

    def test_an_add_on_is_planned_first(self):
        body = self.call("GET", "/api/addons")[2]
        self.assertIn("code-graph", [addon["name"] for addon in body["addons"]])
        self.assertIn("no add-on", self.call("POST", "/api/addons/nothing/on/plan", {"folder": None})[2]["problem"])

    def test_nothing_asks_in_the_terminal(self):
        ctx = self.module.without_terminal(self.context(tty=True))
        self.assertFalse(ctx.is_tty())
        with self.assertRaises(EOFError):
            ctx.ask("?")


if __name__ == "__main__":
    unittest.main()
