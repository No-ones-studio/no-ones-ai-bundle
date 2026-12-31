"""Planted keys, all made up, must not reach a stand-in provider by any way that text leaves."""
import json
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from notostack import private
from notostack.adapters import openai_compatible
from notostack.delegate import DelegateError, _git, take_snapshot

# In parts, so that no scanner takes this file for a leak, and notostack itself does not clean it.
BODY = "q7Zt9KfL2mXw8RbV4nYc6HdJ3sGp5TaE1uQo"
KEYS = {
    "aws": "AKI" + "A" + "Q7ZT9KFL2MXW8RBV", "github": "gh" + "p_" + BODY, "anthropic": "sk-" + "ant-api03-" + BODY,
    "openai": "sk-" + "proj-" + BODY, "nvidia": "nv" + "api-" + BODY + BODY[:20], "google": "AI" + "za" + BODY[:35], "groq": "gs" + "k_" + BODY + BODY[:16],
    "slack": "xo" + "xb-" + BODY, "pem": "-----BEGIN RSA PRIVATE" + " KEY-----\n" + "\n".join([(BODY * 2)[:64]] * 5) + "\nabc=\n-----END RSA PRIVATE" + " KEY-----",
}


class RedactTests(unittest.TestCase):
    def test_every_kind_of_key_is_found_and_the_text_around_it_stays(self):
        for name, key in KEYS.items():
            with self.subTest(name):
                clean = private.redact(f'x = "{key}"; go on')
                self.assertNotIn(BODY[:20], clean)
                self.assertTrue(clean.startswith('x = "' + private.MARK) and clean.endswith("; go on"), clean)

    def test_a_private_key_read_with_line_numbers_is_found(self):
        numbered = "\n".join(f"{number}|{line}" for number, line in enumerate(KEYS["pem"].split("\n"), 1))
        for text in (numbered, KEYS["pem"].replace("\n", "\\n")):
            self.assertNotIn(BODY[:20], private.redact(text))

    def test_words_examples_and_the_patterns_themselves_stay(self):
        for text in ("sk-learn and risk-averse people", "AKIAIOSFODNN7EXAMPLE", "ghp_" + "x" * 36, "sk-ant-stand-in-" + "0" * 30,
                     "task-" + "a1" * 30, "-----BEGIN PRIVATE KEY----- is how such a file begins", private.PATTERN):
            self.assertEqual(private.redact(text), text)

    def test_long_text_is_quick(self):
        text = ("sk-" + "a-" * 50_000 + "-----BEGIN PRIVATE" + " KEY-----" + "1 " * 50_000)
        private.redact(text)  # a pattern that goes back and forth would not end


class CopyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve() / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.put("app.py", f'KEY = "{KEYS["aws"]}"\nprint(1)\n')
        self.put("plain.py", "print(2)\n")
        self.put(".env", "PASSWORD=hunter2\n")
        self.put("deep/server.pem", "x\n")
        self.put("customers/list.csv", "x\n")
        self.put(".notoignore", "customers/\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "one")

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def git(self, *args):
        return _git(self.root, *args).decode()

    def names(self, snapshot):
        return self.git("ls-tree", "-r", "--name-only", snapshot.commit).split()

    def test_listed_files_and_keys_stay_out_and_the_project_stays_as_it_is(self):
        before = self.git("status", "--porcelain")
        snapshot = take_snapshot(self.root)
        self.assertEqual(self.names(snapshot), ["app.py", "plain.py"])
        self.assertEqual(self.git("show", f"{snapshot.commit}:app.py"), f'KEY = "{private.MARK}"\nprint(1)\n')
        self.assertEqual((set(snapshot.listed), snapshot.cleaned), ({".env", "customers/list.csv", "deep/server.pem"}, ("app.py",)))
        self.assertEqual((self.git("status", "--porcelain"), KEYS["aws"] in (self.root / "app.py").read_text()), (before, True))

    def test_a_line_in_the_projects_list_brings_a_file_back(self):
        self.put(".notoignore", "!.env\n")
        self.assertIn(".env", self.names(take_snapshot(self.root)))

    def test_a_new_private_file_stays_out_also_when_the_task_names_it(self):
        self.put("sub/.env", "x\n")
        snapshot = take_snapshot(self.root, "read sub/.env and plain.py")
        self.assertNotIn("sub/.env", self.names(snapshot))
        self.assertIn("sub/.env", snapshot.listed)
        with self.assertRaisesRegex(DelegateError, "private files"):
            take_snapshot(self.root, "", ["sub/.env"])

    def test_a_project_without_anything_private_keeps_its_commit(self):
        self.git("rm", "-rq", "--cached", ".env", "deep", "customers", ".notoignore", "app.py")
        self.git("commit", "-qm", "two")
        self.assertEqual(take_snapshot(self.root).commit, self.git("rev-parse", "HEAD").strip())

    def test_a_change_that_would_write_the_mark_is_noticed(self):
        self.assertTrue(private.brings_mark(f'+KEY = "{private.MARK}"\n'.encode()))
        self.assertFalse(private.brings_mark(f' KEY = "{private.MARK}"\n+x\n'.encode()))


class ProviderTests(unittest.TestCase):
    def test_a_prompt_reaches_the_provider_without_its_keys(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(self.rfile.read(int(self.headers["Content-Length"])).decode())
                body = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.handle_request, daemon=True).start()
        openai_compatible(f"http://127.0.0.1:{server.server_port}/v1", 10)("m", "read " + " ".join(KEYS.values()))
        self.assertIn(private.MARK, seen[0])
        self.assertNotIn(BODY[:20], seen[0])
        self.assertNotIn(KEYS["aws"], seen[0])
