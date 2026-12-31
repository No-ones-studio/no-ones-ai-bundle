"""Local servers are found by themselves, several at once, and a window that a server does not tell stays unknown."""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from notostack import local_servers
from notostack.local_servers import Server, find, window

ANSWERS = {
    11434: {"/v1/models": {"data": [{"id": "qwen", "owned_by": "library"}, {"id": "cold"}, {"id": "far"}, {"id": "big:cloud"}]},
            "/api/tags": {"models": [{"name": "qwen"}, {"name": "far", "remote_host": "https://ollama.com:443"}]}, "/api/version": {"version": "0.21.2"},
            "/api/ps": {"models": [{"name": "qwen:latest", "context_length": 32768}]}},
    8080: {"/v1/models": {"data": [{"id": "one.gguf", "owned_by": "llamacpp", "meta": {"n_ctx_train": 262144}}]},
           "/props": {"default_generation_settings": {"n_ctx": 65536}}},
    1234: {"/v1/models": {"data": [{"id": "a"}, {"id": "b"}]}, "/api/version": {"error": "Unexpected endpoint"},
           "/api/v0/models": {"data": [{"id": "a", "state": "loaded", "max_context_length": 131072, "loaded_context_length": 70000},
                                       {"id": "b", "state": "not-loaded", "max_context_length": 131072}]}},
    8000: {"/v1/models": {"data": [{"id": "m", "owned_by": "vllm", "max_model_len": 40960}]}},
    9292: {"/v1/models": {"data": [{"id": "boss"}]}, "/api/version": {"version": "v1"}, "/running": {"running": []}},
    7000: {"/v1/models": {"data": [{"id": "x"}]}},
    7001: {"/v1/models": ["not a list of models"]},
}


def ask(port, path):
    return ANSWERS.get(port, {}).get(path)


class LocalServerTests(unittest.TestCase):
    def test_all_that_answer_are_found_and_named(self):
        self.assertEqual([(s.kind, s.address, s.names) for s in find((9292, 7000, 7001, 8080), ask)], [
            ("llama-swap", "openai:9292", ("boss",)), ("another server", "openai:7000", ("x",)), ("llama.cpp", "openai:8080", ("one.gguf",)),
            ("ollama", "ollama:11434", ("qwen", "cold")), ("LM Studio", "openai:1234", ("a", "b")), ("vLLM", "openai:8000", ("m",))])
        self.assertEqual(find(ask=lambda port, path: None), [])

    def test_the_window_is_the_real_one_or_unknown(self):
        servers = {server.port: server for server in find((9292, 7000), ask)}
        for port, name, expected in ((11434, "qwen", 32768), (11434, "cold", None), (8080, "one.gguf", 65536), (1234, "a", 70000),
                                     (1234, "b", None), (8000, "m", 40960), (7000, "x", None), (9292, "boss", None)):
            with self.subTest(port=port, name=name):
                self.assertEqual(window(servers[port], name, ask), expected)
        for broken in (None, [], {"models": 3}, {"data": [{"id": "a", "max_model_len": True}]}):
            for kind in ("ollama", "LM Studio", "vLLM", "llama.cpp"):
                self.assertIsNone(window(Server(kind, 1, ("a",)), "a", lambda port, path: broken))

    def test_a_real_server_is_asked_and_a_broken_one_does_no_harm(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"data": [{"id": "m"}]}).encode() if self.path == "/v1/models" else b"<html>"
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_port
        self.assertEqual([s for s in find((port,)) if s.port == port], [Server("another server", port, ("m",))])
        self.assertIsNone(local_servers.get(port, "/x"))
