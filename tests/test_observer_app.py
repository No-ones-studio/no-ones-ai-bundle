"""The observer without a terminal: the entry in the app menu, and the server that a second start finds again."""

import json
import os
import plistlib
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, unquote

from notostack import __version__, observer_app


class AppSandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "a home $5 100%"
        (self.home / observer_app.DIRNAME).mkdir(parents=True)
        patch = mock.patch.dict(os.environ, {
            "HOME": str(self.root), "USERPROFILE": str(self.root), "APPDATA": str(self.root / "AppData"),
            "XDG_DATA_HOME": str(self.root / "share"), "DISPLAY": ":0", "PATH": os.environ["PATH"],
        })
        patch.start()
        self.addCleanup(patch.stop)

    def state(self):
        return self.home / observer_app.DIRNAME / observer_app.STATE_FILENAME


class EntryTests(AppSandbox):
    def add(self, platform, recorded=()):
        return observer_app.add_entry(self.home, recorded, platform)

    def test_linux(self):
        path = self.add("linux")
        self.assertEqual(path, self.root / "share" / "applications" / "notostack.desktop")
        text = path.read_text(encoding="utf-8")
        self.assertIn("Terminal=false", text)
        if os.name != "nt":
            line = next(line for line in text.splitlines() if line.startswith("Exec="))
            # What a desktop does: undo the escapes of the file, then those of the command, then %%.
            command = line[5:].replace("\\\\", "\\")
            words = subprocess.run(["sh", "-c", f"printf '%s\\n' {command}"], capture_output=True, text=True, check=True).stdout.splitlines()
            self.assertEqual([word.replace("%%", "%") for word in words],
                             [sys.executable, "-I", "-m", observer_app.MODULE, "--home", str(self.home)])
        observer_app.remove_entry(path)
        self.assertFalse(path.exists())

    def test_no_entry_without_a_desktop(self):
        with mock.patch.dict(os.environ, {"DISPLAY": "", "WAYLAND_DISPLAY": ""}):
            self.assertIsNone(self.add("linux"))

    @unittest.skipIf(os.name == "nt", "a shell script")
    def test_macos(self):
        path = self.add("darwin")
        self.assertEqual(path, self.root / "Applications" / "notostack.app")
        about = plistlib.loads((path / "Contents" / "Info.plist").read_bytes())
        script = path / "Contents" / "MacOS" / about["CFBundleExecutable"]
        self.assertTrue(os.access(script, os.X_OK))
        self.assertEqual(shlex.split(script.read_text(encoding="utf-8").splitlines()[1])[-1], str(self.home))
        icon = (path / "Contents" / "Resources" / "icon.icns").read_bytes()
        self.assertEqual(int.from_bytes(icon[4:8], "big"), len(icon))
        observer_app.remove_entry(path)
        self.assertFalse(path.exists())

    @unittest.skipUnless(sys.platform == "win32", "needs Windows")
    def test_windows(self):
        path = self.add("win32")
        read = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "$l = (New-Object -ComObject WScript.Shell).CreateShortcut($env:NS_PATH); $l.TargetPath; $l.Arguments"],
            env={**os.environ, "NS_PATH": str(path)}, capture_output=True, text=True, check=True).stdout
        self.assertIn("python", read)
        self.assertIn(f'--home "{self.home}"', read)

    def test_a_file_that_is_not_ours_stays(self):
        path = observer_app.entry_path("linux")
        path.parent.mkdir(parents=True)
        path.write_text("theirs", encoding="utf-8")
        self.assertIsNone(self.add("linux"))
        self.assertEqual(path.read_text(encoding="utf-8"), "theirs")
        self.assertEqual(self.add("linux", (str(path),)), path)
        self.assertNotEqual(path.read_text(encoding="utf-8"), "theirs")

    def test_folders_for_temporary_files_are_not_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.pathsep.join([folder, str(Path(sys.executable).parent), ""])
            self.assertEqual(observer_app._lasting(path), str(Path(sys.executable).parent))

    def test_the_view_keeps_the_path_of_a_project_whole(self):
        found = parse_qs(observer_app.view_part(observer_app.project_view(Path("/w/a&b #1"))).lstrip("&"))
        self.assertEqual(unquote(found["view"][0].removeprefix("live/")), str(Path("/w/a&b #1")))

    def test_the_page_gets_the_path_of_the_shell(self):
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join(["/tools", "/usr/bin"])}):
            self.add("linux")
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join(["/usr/bin", "/menu"])}):
            observer_app._use_kept_env(self.home)
            self.assertEqual(os.environ["PATH"].split(os.pathsep), ["/tools", "/usr/bin", "/menu"])


class RunningTests(AppSandbox):
    def serve(self):
        calls = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                calls.append((self.path, self.headers["Authorization"]))
                if self.path == "/api/quit":
                    observer_app.note_stopped(outer.home, "k")
                body = json.dumps({"once": "o"}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        observer_app.note_running(self.home, server.server_port, "k")
        return server.server_port, calls

    def test_a_running_server_is_found_and_stopped(self):
        port, calls = self.serve()
        if os.name != "nt":
            self.assertEqual(self.state().stat().st_mode & 0o077, 0)
        opened = []
        observer_app.open_page(self.home, "settings", opened.append)
        self.assertEqual(opened, [f"http://127.0.0.1:{port}/#once=o&view=settings"])
        observer_app.stop(self.home)
        self.assertEqual(calls, [("/api/once", "Bearer k"), ("/api/quit", "Bearer k")])
        self.assertFalse(self.state().exists())

    def test_what_does_not_answer_is_not_running(self):
        for text in (None, "", "[]", '{"port": 1}', json.dumps({"port": 1, "key": "k", "build": observer_app.build()})):
            if text is not None:
                self.state().write_text(text, encoding="utf-8")
            self.assertIsNone(observer_app.address(self.home))
        observer_app.stop(self.home)
        self.assertFalse(self.state().exists())

    def test_a_server_of_another_build_is_replaced(self):
        port, calls = self.serve()
        self.state().write_text(json.dumps({"port": port, "key": "k", "build": f"{__version__}-other"}), encoding="utf-8")
        self.assertIsNone(observer_app.address(self.home))
        with mock.patch.object(observer_app, "_start", side_effect=lambda *_: observer_app.note_running(self.home, port, "k")):
            observer_app.open_page(self.home, open_browser=lambda _: True)
        self.assertEqual([path for path, _ in calls], ["/api/quit", "/api/once"])

    def test_a_page_goes_on_with_the_next_server(self):
        self.assertIsNone(observer_app.kept_key(self.home))
        key = "k" * observer_app.KEY_LENGTH
        observer_app.keep_key(self.home, key)
        self.assertEqual(observer_app.kept_key(self.home), key)
        path = self.home / observer_app.DIRNAME / observer_app.KEY_FILENAME
        if os.name != "nt":
            self.assertEqual(path.stat().st_mode & 0o077, 0)
        os.utime(path, (1, 1))
        self.assertIsNone(observer_app.kept_key(self.home))
        observer_app.keep_key(self.home, "short")
        self.assertIsNone(observer_app.kept_key(self.home))

    def test_another_server_keeps_its_note(self):
        observer_app.note_running(self.home, 1, "new")
        observer_app.note_stopped(self.home, "old")
        self.assertTrue(self.state().exists())

    def test_a_server_that_fails_says_why(self):
        with self.assertRaisesRegex(observer_app.AppError, "not installed"):
            observer_app.open_page(self.home, open_browser=lambda _: True)

    def test_a_failure_of_the_menu_entry_is_shown_in_the_browser(self):
        with mock.patch.object(observer_app.webbrowser, "open") as shown:
            self.assertEqual(observer_app.main(["--home", str(self.home)]), 1)
        self.assertIn(observer_app.PROBLEM_FILENAME, shown.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
