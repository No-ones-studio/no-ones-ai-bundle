"""The gateway starts by itself after a reboot and after an install, and stays stopped when the user stopped it."""

import functools
import io
import json
import os
import signal
import socket
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from notostack import agent_models, gateway, gateway_key, gateway_resume
from notostack.cli import Context, main
from notostack.gateway import GatewayError, gateway_dir, status
from test_gateway import NOW, POSIX_ONLY, LifecycleTests

LOCAL = {"id": "qwen", "tier": "local", "provider": "litellm", "upstream": "q", "context_tokens": 65536}
OTHER = {**LOCAL, "id": "gemma"}


def no_secrets(home):
    raise AssertionError("no secret is needed for local models")


@POSIX_ONLY
class ResumeTests(unittest.TestCase):
    CATALOG, SECRET = LifecycleTests.CATALOG, LifecycleTests.SECRET
    tearDown = LifecycleTests.tearDown

    def setUp(self):
        LifecycleTests.setUp(self)
        self.catalog(LOCAL)
        start = functools.partial(gateway.start, port=self.port)
        for target in ("notostack.gateway_resume.start", "notostack.gateway_cli.start"):
            patch = mock.patch(target, start)
            patch.start()
            self.addCleanup(patch.stop)

    def catalog(self, *models):
        (self.home / "models.json").write_text(json.dumps(models), encoding="utf-8")

    def cli(self, *argv):
        context = Context(is_tty=lambda: False, ask=input, registry=lambda: (), environment=lambda t: None,
                          clock=lambda: NOW, home=lambda: self.home, secret_store=no_secrets)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return main(["gateway", *argv], context)

    def reboot(self):
        pid = status(self.home).pid
        os.killpg(pid, signal.SIGKILL)
        gateway._CHILDREN.pop(pid).wait()

    def test_after_a_reboot_it_starts_with_the_options_of_the_last_start(self):
        self.assertEqual(self.cli("start", "--profile", "pc", "--local-port", "9292"), 0)
        self.reboot()
        self.assertFalse(status(self.home).running)
        with mock.patch("notostack.gateway_resume.find_options", side_effect=AssertionError("not to be guessed")):
            state = gateway_resume.resume(self.home)
        self.assertTrue(state.healthy)
        self.assertEqual(gateway_resume.last_options(self.home), ("pc", 9292))
        self.assertEqual(gateway_resume.resume(self.home), state)

    def test_two_callers_start_it_once(self):
        states = []
        threads = [threading.Thread(target=lambda: states.append(gateway_resume.resume(self.home))) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len({state.pid for state in states}), 1)
        self.assertEqual(len(states), 2)

    def test_a_gateway_that_was_stopped_stays_stopped_until_it_is_started(self):
        self.cli("start")
        self.cli("stop")
        self.assertFalse(gateway_resume.resume(self.home).running)
        self.assertIsNone(gateway_resume.bring_up(self.home, no_secrets))
        self.cli("start")
        self.reboot()
        self.assertTrue(gateway_resume.resume(self.home).running)

    def test_a_start_without_a_profile_uses_the_last_one(self):
        self.cli("start", "--profile", "pc", "--local-port", "9292")
        self.cli("stop")
        self.assertEqual(self.cli("start"), 0)
        self.assertEqual(gateway_resume.last_options(self.home), ("pc", 9292))
        self.assertEqual(gateway_resume.choose_options(self.home, None, 9393), ("pc", 9393))
        self.assertEqual(gateway_resume.choose_options(self.home, "laptop", None), ("laptop", None))

    def test_a_model_with_its_own_server_says_nothing_about_the_options(self):
        config = {"model_list": [{"model_name": "a", "litellm_params": {"model": "openai/a", "api_base": "http://127.0.0.1:1234/v1"},
                                  "model_info": {"server": "openai:1234"}}]}
        path = gateway.gateway_dir(self.home) / gateway.CONFIG_FILENAME
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config), encoding="utf-8")
        self.assertIsNone(gateway_resume.last_options(self.home))

    def test_a_settings_file_with_a_mistake_is_an_error_message(self):
        (self.home / "settings.json").write_text('{"lead": 3}', encoding="utf-8")
        self.assertEqual(self.cli("start"), 1)
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(gateway_key.main(["--home", str(self.home)]), 1)
        self.assertIn("lead must be", err.getvalue())

    def test_without_an_installed_gateway_nothing_starts(self):
        gateway.uninstall(self.home)
        self.assertFalse(gateway_resume.resume(self.home).running)
        self.assertIsNone(gateway_resume.bring_up(self.home, no_secrets))
        self.assertFalse(gateway_dir(self.home).exists())

    def test_an_install_starts_it_then_restarts_it_only_when_it_would_behave_differently(self):
        with mock.patch("notostack.gateway_resume.find_options", return_value=("pc", 8080)):
            self.assertIn("started the gateway", gateway_resume.bring_up(self.home, no_secrets))
        self.assertIsNone(gateway_resume.bring_up(self.home, no_secrets))
        for models in ((LOCAL, OTHER), ({**LOCAL, "context_tokens": 131072}, OTHER)):
            self.catalog(*models)
            self.assertIn("restarted the gateway", gateway_resume.bring_up(self.home, no_secrets))
            self.assertIsNone(gateway_resume.bring_up(self.home, no_secrets))
        newer = self.home / "launcher.py"
        newer.write_bytes(gateway.LAUNCHER.read_bytes() + b"# newer\n")
        with mock.patch("notostack.gateway.LAUNCHER", newer):
            self.assertIn("restarted the gateway", gateway_resume.bring_up(self.home, no_secrets))
        self.assertEqual(gateway_resume.last_options(self.home), ("pc", 8080))

    def test_an_install_leaves_out_a_model_whose_secret_is_missing(self):
        self.catalog({**LOCAL, "tier": "free", "secret": "none-stored"})
        self.assertIsNone(gateway_resume.bring_up(self.home, no_secrets))

    def test_a_start_that_fails_is_reported(self):
        with mock.patch("notostack.gateway_resume.start", side_effect=GatewayError("port 4000 is in use")), \
                self.assertRaisesRegex(GatewayError, "in use"):
            gateway_resume.resume(self.home)


class OptionTests(unittest.TestCase):
    def test_the_program_that_answers_decides_the_profile(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data": [{"id": "resident"}]}')

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), thread.join(), server.server_close()))
        ports = {"laptop": gateway.PORT, "pc": server.server_port}
        with mock.patch.dict(gateway_resume.LOCAL_PORTS, ports), \
                mock.patch("notostack.gateway_resume.PROBE_TIMEOUT_SECONDS", 0.5):
            self.assertEqual(gateway_resume.find_options(), ("pc", server.server_port))

    def test_a_program_that_speaks_no_http_serves_no_models(self):
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def serve():
            connection, _ = server.accept()
            with connection:
                connection.recv(65536)
                connection.sendall(b"SSH-2.0-other\r\n")

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.assertEqual(gateway_resume.local_models(server.getsockname()[1]), [])
        thread.join()

    def test_an_agent_waits_longer_for_its_key_than_a_start_may_take(self):
        self.assertGreater(agent_models.KEY_TIMEOUT_SECONDS, gateway_resume.RESUME_TIMEOUT_SECONDS)


if __name__ == "__main__":
    unittest.main()
