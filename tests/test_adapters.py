import json
import os
import socket
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from notostack.adapters import (
    AdapterError,
    Provider,
    ProviderConfigError,
    build_adapters,
    is_loopback_url,
    load_providers,
    openai_compatible,
    parse_providers,
)
from notostack.settings import save

OK_BODY = {"model": "qwen-actual", "choices": [{"message": {"content": "hi"}}], "usage": {"total_tokens": 12}}


class _Handler(BaseHTTPRequestHandler):
    # The test sets server.reply = (status, headers, body bytes) and reads server.seen.
    def do_POST(self):
        length = int(self.headers["Content-Length"])
        self.server.seen.append((self.path, json.loads(self.rfile.read(length))))
        self.server.auth.append(self.headers.get("Authorization"))
        status, headers, body = self.server.reply
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class OpenAICompatibleTests(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), _Handler)
        self.server.seen = []
        self.server.auth = []
        self.server.reply = (200, {"x-ratelimit-remaining-requests": "9"}, json.dumps(OK_BODY).encode())
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}/v1"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_success_returns_text_model_tokens_headers(self):
        result = openai_compatible(self.base)("qwen", "hello")
        self.assertEqual((result.text, result.model, result.tokens), ("hi", "qwen-actual", 12))
        self.assertEqual(result.headers["x-ratelimit-remaining-requests"], "9")
        path, payload = self.server.seen[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(payload["model"], "qwen")
        self.assertEqual(payload["messages"], [{"role": "user", "content": "hello"}])

    def test_litellm_header_names_the_actual_model(self):
        self.server.reply = (200, {"X-LiteLLM-Model-Name": "ollama_chat/qwen2.5:0.5b"}, json.dumps(OK_BODY).encode())
        self.assertEqual(openai_compatible(self.base)("alias", "p").model, "ollama_chat/qwen2.5:0.5b")

    def test_api_key_file_is_read_per_call(self):
        with tempfile.TemporaryDirectory() as home:
            key = Path(home, "master.key")
            adapter = openai_compatible(self.base, api_key_file=key)
            with self.assertRaises(AdapterError) as caught:
                adapter("m", "p")
            self.assertIsNone(caught.exception.headers)
            self.assertIn("is the gateway running", str(caught.exception))
            key.write_text("sk-one\n", encoding="utf-8")
            adapter("m", "p")
            key.write_text("sk-two", encoding="utf-8")
            adapter("m", "p")
            key.write_text("  ", encoding="utf-8")
            with self.assertRaises(AdapterError):
                adapter("m", "p")
        self.assertEqual(self.server.auth, ["Bearer sk-one", "Bearer sk-two"])
        openai_compatible(self.base)("m", "p")
        self.assertIsNone(self.server.auth[-1])

    def test_missing_usage_and_model_fall_back(self):
        body = {"choices": [{"message": {"content": "x"}}]}
        self.server.reply = (200, {}, json.dumps(body).encode())
        result = openai_compatible(self.base)("qwen", "p")
        self.assertEqual((result.model, result.tokens), ("qwen", 0))

    def test_http_error_carries_headers(self):
        self.server.reply = (429, {"retry-after": "30"}, b"{}")
        with self.assertRaises(AdapterError) as caught:
            openai_compatible(self.base)("qwen", "p")
        self.assertEqual(caught.exception.headers["retry-after"], "30")
        self.assertIn("429", str(caught.exception))

    def test_redirect_is_not_followed(self):
        self.server.reply = (302, {"Location": "http://example.com/"}, b"")
        with self.assertRaises(AdapterError) as caught:
            openai_compatible(self.base)("qwen", "p")
        self.assertIn("302", str(caught.exception))
        self.assertEqual(len(self.server.seen), 1)

    def test_malformed_body_is_error_with_headers(self):
        for body in (b"not json", b"{}", json.dumps({"choices": [{"message": {"content": 5}}]}).encode()):
            with self.subTest(body=body):
                self.server.reply = (200, {"a": "b"}, body)
                with self.assertRaises(AdapterError) as caught:
                    openai_compatible(self.base)("qwen", "p")
                self.assertIsNotNone(caught.exception.headers)

    def test_environment_proxy_is_ignored(self):
        bogus = {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9", "no_proxy": "", "NO_PROXY": ""}
        with mock.patch.dict(os.environ, bogus):
            self.assertEqual(openai_compatible(self.base)("qwen", "p").text, "hi")

    def test_unreachable_has_no_headers(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with self.assertRaises(AdapterError) as caught:
            openai_compatible(f"http://127.0.0.1:{port}/v1", timeout=2)("qwen", "p")
        self.assertIsNone(caught.exception.headers)


class ProviderConfigTests(unittest.TestCase):
    def test_loopback_detection(self):
        for url in ("http://127.0.0.1:11434/v1", "http://localhost:4000", "https://[::1]:8080/v1", "http://127.5.0.1"):
            self.assertTrue(is_loopback_url(url), url)
        for url in ("http://example.com", "http://10.0.0.2:11434", "ftp://127.0.0.1", "127.0.0.1:80", "http://"):
            self.assertFalse(is_loopback_url(url), url)

    def test_parse_rejects_bad_config(self):
        for text in ("[]", "not json", '{"x": 1}', '{"x": "http://192.168.1.5:11434"}', '{"x": {"api_key_file": "k"}}',
                     '{"x": {"base_url": "http://localhost:1", "extra": 1}}',
                     '{"x": {"base_url": "http://localhost:1", "api_key_file": ""}}'):
            with self.subTest(text=text), self.assertRaises(ProviderConfigError):
                parse_providers(text)

    def test_key_file_must_stay_inside_home_on_every_os(self):
        bad = ("/abs/key", "//server/share/key", "C:\\abs\\key", "C:/abs/key", "C:key", "\\abs\\key",
               "\\\\server\\share\\key", "..", "../key", "a/../../key", "a\\..\\key", "..\\key")
        for key_file in bad:
            text = json.dumps({"x": {"base_url": "http://localhost:1", "api_key_file": key_file}})
            with self.subTest(key_file=key_file), self.assertRaises(ProviderConfigError):
                parse_providers(text)

    def test_relative_key_files_are_accepted_on_every_os(self):
        for key_file in ("key", "gateway/master.key", "gateway\\master.key", "a.b/c..d", "./key"):
            text = json.dumps({"x": {"base_url": "http://localhost:1", "api_key_file": key_file}})
            with self.subTest(key_file=key_file):
                self.assertEqual(parse_providers(text)["x"].api_key_file, key_file)

    def test_parse_strips_trailing_slash(self):
        self.assertEqual(parse_providers('{"o": "http://localhost:1/v1/"}'), {"o": Provider("http://localhost:1/v1")})
        self.assertEqual(
            parse_providers('{"g": {"base_url": "http://localhost:4000/v1", "api_key_file": "gateway/k"}}'),
            {"g": Provider("http://localhost:4000/v1", "gateway/k")},
        )

    def test_refuses_remote_adapter(self):
        with self.assertRaises(ProviderConfigError):
            openai_compatible("https://api.example.com/v1")

    def test_the_gateway_is_asked_at_the_port_of_the_settings(self):
        with tempfile.TemporaryDirectory() as home:
            save(Path(home), {"gateway-port": 4100})
            urls = {name: provider.base_url for name, provider in load_providers(Path(home)).items()}
            self.assertEqual(urls, {"ollama": "http://127.0.0.1:11434/v1", "litellm": "http://127.0.0.1:4100/v1"})
            Path(home, "providers.json").write_text(
                '{"gw": {"base_url": "http://127.0.0.1:5000/v1", "api_key_file": "gateway/master.key"}, '
                '"mine": "http://127.0.0.1:4000/v1"}', encoding="utf-8")
            urls = [provider.base_url for provider in load_providers(Path(home)).values()]
            self.assertEqual(urls, ["http://127.0.0.1:5000/v1", "http://127.0.0.1:4000/v1"], "what the user wrote stays")

    def test_shipped_and_override(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(
                load_providers(Path(home)),
                {
                    "ollama": Provider("http://127.0.0.1:11434/v1"),
                    "litellm": Provider("http://127.0.0.1:4000/v1", "gateway/master.key"),
                },
            )
            Path(home, "providers.json").write_text('{"gw": "http://localhost:4000/v1"}', encoding="utf-8")
            self.assertEqual(list(build_adapters(Path(home))), ["gw", "anthropic"])


if __name__ == "__main__":
    unittest.main()
