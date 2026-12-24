"""The gateway's second key opens the local models only, and what Codex CLI and Hermes run to get a key."""

import asyncio
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from helpers_routing import model
from notostack import gateway, gateway_key, gateway_launcher
from notostack.free_tier import allow_project
from notostack.gateway import GatewayError, gateway_dir, render_config, served_models, status
from notostack.gateway_launcher import Guard
from test_gateway import POSIX_ONLY, LifecycleTests

MASTER, LOCAL = "sk-master", "sk-local"
MODELS = [
    {"id": "qwen", "local": True, "context_tokens": 65536},
    {"id": "groq", "local": False, "context_tokens": None},
]
CHAT = "/v1/chat/completions"


class GuardTests(unittest.TestCase):
    def request(self, key, path=CHAT, method="POST", data=None, body=None, headers=None, kind="http"):
        """The status sent (None: the app got the request) and what the app or the client received."""
        passed, sent = [], []
        parts = [body if body is not None else json.dumps(data or {}).encode()]
        parts = [parts[0][:5], parts[0][5:]]

        async def app(scope, receive, send):
            message = await receive() if scope["type"] == "http" else {}
            passed.append((dict(scope["headers"]), message.get("body")))

        async def receive():
            return {"type": "http.request", "body": parts.pop(0), "more_body": bool(parts)}

        async def send(message):
            sent.append(message)

        if headers is None:
            headers = [(b"Authorization", f"Bearer {key}".encode())]
        scope = {"type": kind, "method": method, "path": path, "headers": headers}
        asyncio.run(Guard(app, MASTER, LOCAL, MODELS)(scope, receive, send))
        if passed:
            return None, passed[0]
        if kind != "http":
            return sent[0]["code"], None
        return sent[0]["status"], json.loads(sent[1]["body"])

    def test_the_local_key_reaches_a_local_model_as_the_master_key(self):
        for path in gateway_launcher.CHAT_PATHS:
            with self.subTest(path=path):
                code, (headers, body) = self.request(LOCAL, path, data={"model": "qwen", "x": 1})
                self.assertIsNone(code)
                self.assertEqual(headers, {b"authorization": b"Bearer sk-master"})
                self.assertEqual(json.loads(body), {"model": "qwen", "x": 1})

    def test_the_local_key_is_refused_everywhere_else(self):
        cases = {
            "free model": {"data": {"model": "groq"}},
            "no model": {"data": {"x": 1}},
            "a list as model": {"data": {"model": ["qwen"]}},
            "not an object": {"body": b'["qwen"]'},
            "not JSON": {"body": b"model=qwen"},
            "fallbacks": {"data": {"model": "qwen", "fallbacks": ["groq"]}},
            "context fallbacks": {"data": {"model": "qwen", "context_window_fallbacks": []}},
            "another endpoint": {"path": "/v1/messages", "data": {"model": "qwen"}},
            "the admin API": {"path": "/model/info", "method": "GET"},
        }
        for name, case in cases.items():
            with self.subTest(name):
                code, answer = self.request(LOCAL, **case)
                self.assertEqual(code, 403)
                self.assertNotIn(MASTER, json.dumps(answer))
        self.assertEqual(self.request(LOCAL, kind="websocket")[0], 1008)

    def test_every_other_key_is_left_to_litellm(self):
        for headers in ([], [(b"authorization", b"Basic x")], [(b"x-api-key", LOCAL.encode())],
                        [(b"authorization", b"Bearer sk-local"), (b"authorization", b"Bearer sk-local")]):
            with self.subTest(headers=headers):
                self.assertIsNone(self.request("", headers=headers, data={"model": "groq"})[0])
        self.assertIsNone(self.request(MASTER, data={"model": "groq"})[0])
        self.assertIsNone(self.request("sk-wrong", "/v1/models", "GET")[0])

    def test_the_model_list_names_context_windows_and_hides_free_models_from_the_local_key(self):
        def listed(key):
            code, answer = self.request(key, "/v1/models", "GET")
            self.assertEqual(code, 200)
            return {entry["id"]: entry.get("context_length") for entry in answer["data"]}

        self.assertEqual(listed(MASTER), {"qwen": 65536, "groq": None})
        self.assertEqual(listed(LOCAL), {"qwen": 65536})

    def test_the_launcher_and_the_gateway_agree(self):
        self.assertEqual(gateway_launcher.GUARD_ENV, gateway.GUARD_ENV)
        catalog = (model("qwen", "local", 65536, provider="litellm"), model("open", "free", provider="litellm"),
                   model("other", "local", provider="ollama"))
        self.assertEqual(served_models(catalog, render_config(catalog, "laptop", set())), [
            {"id": "qwen", "local": True, "context_tokens": 65536},
            {"id": "open", "local": False, "context_tokens": None},
        ])


@POSIX_ONLY
class AgentKeyTests(unittest.TestCase):
    CATALOG, SECRET = LifecycleTests.CATALOG, LifecycleTests.SECRET
    setUp, tearDown, start = LifecycleTests.setUp, LifecycleTests.tearDown, LifecycleTests.start

    def run_module(self, project):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {gateway_key.PROJECT_ENV: str(project)}), \
                redirect_stdout(out), redirect_stderr(err):
            code = gateway_key.main([gateway_key.HOME_FLAG, str(self.home)])
        return code, out.getvalue().strip(), err.getvalue()

    def test_a_listed_project_gets_the_master_key_and_any_other_the_local_key(self):
        self.start()
        with tempfile.TemporaryDirectory() as listed, tempfile.TemporaryDirectory() as other:
            allow_project(self.home, Path(listed))
            keys = [self.run_module(path)[1] for path in (listed, other)]
        base = gateway_dir(self.home)
        self.assertEqual(keys, [(base / name).read_text() for name in ("master.key", "local.key")])
        self.assertNotEqual(*keys)
        self.assertEqual((base / "local.key").stat().st_mode & 0o777, 0o600)
        gateway.stop(self.home)
        self.assertFalse((base / "local.key").exists())

    def test_without_a_running_gateway_it_fails_and_prints_no_key(self):
        code, out, err = self.run_module(self.home)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("error:", err)

    def test_a_gateway_that_stops_meanwhile_gives_no_key(self):
        self.start()
        with mock.patch("notostack.gateway_key.key_for", return_value=("sk", lambda: False)), \
                self.assertRaises(GatewayError):
            gateway_key.agent_key(self.home, None)
        self.assertTrue(status(self.home).running)


class UsageTests(unittest.TestCase):
    def test_wrong_arguments_are_a_usage_error(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(gateway_key.main([]), 2)


if __name__ == "__main__":
    unittest.main()
