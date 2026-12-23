"""The Ollama adapter's check of the real context window: a wrong context_tokens fails, it is never an answer."""

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from notostack.adapters import AdapterError, Completion, build_adapters
from notostack.ledger import LEDGER_FILENAME, load_ledger
from notostack.ollama import OllamaError, checked, configured_window
from notostack.runner import TaskFailed, run_task

NOW = 1_700_000_000.0
MODEL = "coder:7b-16k"


def shown(num_ctx=None, trained=32768):
    reply = {"model_info": {"qwen2.context_length": trained, "qwen2.rope": 1}}
    return {**reply, "parameters": f"stop x\nnum_ctx    {num_ctx}"} if num_ctx else reply


class FakeOllama:
    """Answers /api/show and /api/ps. ``loaded`` is the window the model has once it was called."""

    def __init__(self, show, loaded=None, tokens=10):
        self.show, self.loaded, self.tokens = show, loaded, tokens
        self.asked, self.calls = [], 0

    def fetch(self, url, payload):
        self.asked.append(url.rsplit("/", 1)[1])
        if url.endswith("/api/show"):
            if isinstance(self.show, Exception):
                raise self.show
            return self.show
        running = self.calls and self.loaded
        return {"models": [{"name": MODEL, "context_length": self.loaded}] if running else []}

    def complete(self, model_id, prompt):
        self.calls += 1
        return Completion("answer", model_id, self.tokens)

    def adapter(self, declared):
        return checked(self.complete, "http://127.0.0.1:11434/v1", {MODEL: declared}, self.fetch)


class CheckedAdapterTests(unittest.TestCase):
    def refused(self, server, declared):
        with self.assertRaises(AdapterError) as caught:
            server.adapter(declared)(MODEL, "hi")
        return caught.exception

    def test_32000_declared_for_a_16384_model_is_refused_before_the_call(self):
        server = FakeOllama(shown(16384))
        error = self.refused(server, 32000)
        self.assertEqual(server.calls, 0)
        for part in ("32000", "16384", "context_tokens", "models.json"):
            self.assertIn(part, str(error))
        self.assertIsNone(error.headers)  # nothing was sent, so nothing is counted

    def test_an_equal_or_smaller_declaration_is_answered(self):
        for declared in (16384, 8000):
            self.assertEqual(FakeOllama(shown(16384)).adapter(declared)(MODEL, "hi").text, "answer")

    def test_num_ctx_above_what_the_model_was_trained_for_does_not_count(self):
        self.assertIn("32768", str(self.refused(FakeOllama(shown(65536)), 65536)))

    def test_without_num_ctx_the_loaded_window_is_checked_before_answering(self):
        server = FakeOllama(shown(), loaded=4096)
        error = self.refused(server, 32000)
        self.assertIn("4096", str(error))
        self.assertEqual(error.completion.tokens, 10)  # the call was made, so it is counted
        self.assertEqual(FakeOllama(shown(), loaded=4096).adapter(4096)(MODEL, "hi").text, "answer")

    def test_a_window_that_cannot_be_confirmed_is_a_failure(self):
        self.assertIn("num_ctx", str(self.refused(FakeOllama(shown(), loaded=None), 4096)))
        self.assertIn("cannot ask", str(self.refused(FakeOllama(OllamaError("refused")), 4096)))

    def test_without_a_declaration_a_cut_prompt_is_still_a_failure(self):
        self.assertIn("part of the prompt was lost", str(self.refused(FakeOllama(shown(4096), tokens=4098), None)))
        self.assertEqual(FakeOllama(shown(4096)).adapter(None)(MODEL, "hi").text, "answer")

    def test_the_window_is_looked_up_once_per_process(self):
        for server, asked in ((FakeOllama(shown(16384)), ["show"]), (FakeOllama(shown(), loaded=4096), ["show", "ps"])):
            adapter = server.adapter(4096)
            for _ in range(3):
                adapter(MODEL, "hi")
            self.assertEqual((server.asked, server.calls), (asked, 3))

    def test_odd_replies_give_no_window(self):
        for reply in ({}, [], None, {"parameters": 5}, {"model_info": []}, shown(trained="x"), shown(trained=True)):
            with self.subTest(reply=reply):
                self.assertIsNone(configured_window("http://x", MODEL, lambda url, payload, reply=reply: reply))


class StubHandler(BaseHTTPRequestHandler):
    def _reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.server.paths.append(self.path)
        self._reply(shown(16384) if self.path == "/api/show" else {
            "choices": [{"message": {"content": "local"}, "finish_reason": "stop"}], "usage": {"total_tokens": 5}})

    def log_message(self, *args):
        pass


class RunTests(unittest.TestCase):
    """`run` with the real adapters against a stub Ollama over HTTP."""

    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), StubHandler)
        self.server.paths = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        url = f"http://127.0.0.1:{self.server.server_port}/v1"
        (self.home / "providers.json").write_text(json.dumps({"ollama": url}), encoding="utf-8")
        self.warnings = []

    def run_declaring(self, context_tokens, *others):
        local = {"id": MODEL, "tier": "local", "provider": "ollama", "context_tokens": context_tokens}
        (self.home / "models.json").write_text(json.dumps([local, *others]), encoding="utf-8")
        adapters = {**build_adapters(self.home), "anthropic": lambda m, p: Completion("paid", m, 1)}
        return run_task("hi", "trivial", home=self.home, adapters=adapters, clock=lambda: NOW,
                        warn=self.warnings.append)

    def test_a_wrong_declaration_goes_to_the_next_tier_with_a_warning(self):
        result = self.run_declaring(32000, {"id": "haiku", "tier": "haiku", "provider": "anthropic"})
        self.assertEqual((result.tier, result.text), ("haiku", "paid"))
        self.assertIn("declares 32000", self.warnings[0])
        self.assertEqual(self.server.paths, ["/api/show"])  # the prompt was never sent
        self.assertNotIn(MODEL, load_ledger(self.home / LEDGER_FILENAME).models)

    def test_a_wrong_declaration_with_no_higher_tier_fails(self):
        with self.assertRaises(TaskFailed):
            self.run_declaring(32000)

    def test_a_right_declaration_is_answered_locally(self):
        self.assertEqual(self.run_declaring(16384).text, "local")
        self.assertEqual(self.warnings, [])


if __name__ == "__main__":
    unittest.main()
