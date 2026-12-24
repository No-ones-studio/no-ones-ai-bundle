"""The gateway key goes only to the proxy that notostack started: port ownership and process identity."""

import errno
import io
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest import mock

from notostack import gateway
from notostack.adapters import AdapterError, build_adapters
from notostack.cli import Context, main
from notostack.gateway import GatewayError, gateway_dir, start, status, stop
from notostack.registry import load_bundled_registry
from test_gateway import NOW, POSIX_ONLY, SPEC, fake_uv, free_port, process_gone

CATALOG = (gateway.Model(id="qwen", tier="local", provider="litellm", context_tokens=None, limits=None),)


class Impostor:
    """Whatever else might listen on the port. Records every byte it receives and says 200 to all of it."""

    def __init__(self, port, host="127.0.0.1"):
        self.received = b""
        self.connections = 0
        self.socket = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.socket.bind((host, port))
            self.socket.listen()
        except OSError:
            self.socket.close()
            raise
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while True:
            try:
                connection, _ = self.socket.accept()
            except OSError:
                return
            self.connections += 1
            with connection:
                connection.settimeout(1)
                try:
                    data = connection.recv(65536)
                    self.received += data
                    if data:
                        connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
                except OSError:
                    pass

    def close(self):
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.socket.close()
        self.thread.join(5)


def can_bind(port, host="127.0.0.1", options=("SO_REUSEADDR",)):
    """Whether another process-like socket could listen there now."""
    with socket.socket() as probe:
        for name in options:
            probe.setsockopt(socket.SOL_SOCKET, getattr(socket, name), 1)
        try:
            probe.bind((host, port))
            probe.listen()
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            return False
    return True


@POSIX_ONLY
class Gateway(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.port = free_port()
        gateway.install(self.home, SPEC, accepted=frozenset({"litellm"}), ask=None, write=lambda _: None,
                        clock=lambda: NOW, run=fake_uv())
        self.base = gateway_dir(self.home)
        self.write_providers(f"http://127.0.0.1:{self.port}/v1")
        (self.home / "models.json").write_text(json.dumps([{"id": "qwen", "tier": "local", "provider": "litellm"}]))
        self.addCleanup(stop, self.home)

    def write_providers(self, url, name="litellm", key_file="gateway/master.key"):
        (self.home / "providers.json").write_text(json.dumps({name: {"base_url": url, "api_key_file": key_file}}))

    def start(self, **kwargs):
        return start(self.home, CATALOG, "laptop", lambda name: None, port=self.port, **kwargs)[0]

    def key(self):
        return (self.base / "master.key").read_text()

    def state_files(self):
        return sorted(name for name in ("master.key", "proxy.pid") if (self.base / name).exists())

    def impostor(self, host="127.0.0.1", port=None):
        fake = Impostor(port or self.port, host)
        self.addCleanup(fake.close)
        return fake

    def seen(self):
        return json.loads((self.base / "seen.json").read_text())

    def kill_proxy(self, pid):
        child = self.seen()["child"]
        os.kill(pid, signal.SIGKILL)  # only the leader: the port must not survive in its children
        self.addCleanup(subprocess.run, ["kill", "-9", str(child)], capture_output=True)
        deadline = time.monotonic() + 10
        while not (process_gone(pid) and can_bind(self.port)) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(can_bind(self.port))

    def ask(self, name="litellm"):
        return build_adapters(self.home)[name]("qwen", "CANARY")

    def context(self):
        return Context(is_tty=lambda: False, ask=input, registry=lambda: (), environment=lambda t: None,
                       clock=lambda: NOW, home=lambda: self.home)

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(argv), self.context())
        return code, out.getvalue(), err.getvalue()


class PortOwnershipTests(Gateway):
    def test_refuses_a_port_that_already_has_a_server(self):
        for host in ("127.0.0.1", "0.0.0.0", "::1"):
            with self.subTest(host=host):
                try:
                    fake = Impostor(self.port, host)
                except OSError:
                    continue  # no IPv6 here
                try:
                    with self.assertRaisesRegex(GatewayError, "in use"):
                        self.start(timeout=5)
                    self.assertEqual(self.state_files(), [], "no key may exist after a refusal")
                    self.assertFalse(status(self.home).running)
                    self.assertNotIn(b"Authorization", fake.received)
                finally:
                    fake.close()

    def test_cli_exits_1_and_never_reports_healthy(self):
        self.impostor()
        with mock.patch("notostack.gateway_cli.start", lambda *a, **k: start(*a, **k, port=self.port, timeout=5)):
            code, out, err = self.cli("gateway", "start")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("in use", err)

    def test_nothing_can_bind_the_port_while_the_proxy_lives(self):
        self.start()
        self.assertFalse(can_bind(self.port))
        if hasattr(socket, "SO_REUSEPORT"):
            self.assertFalse(can_bind(self.port, options=("SO_REUSEADDR", "SO_REUSEPORT")))
        if sys.platform.startswith("linux"):
            # Linux refuses a wildcard bind too. BSD systems may allow it; the next test covers that.
            self.assertFalse(can_bind(self.port, "0.0.0.0"))

    def test_a_wildcard_listener_added_later_gets_no_loopback_traffic(self):
        self.start()
        try:
            fake = self.impostor("0.0.0.0")
        except OSError:
            return  # refused outright (Linux)
        self.assertEqual(self.ask().text, "hi")
        self.assertEqual(fake.received, b"")

    def test_port_stays_held_after_the_server_closes_its_listener(self):
        (self.base / "close_listener").write_text("")
        self.start(healthy=lambda port: True)
        deadline = time.monotonic() + 10
        while not (self.base / "seen.json").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.3)
        self.assertFalse(can_bind(self.port))

    def test_the_port_is_usable_again_right_after_stop(self):
        self.start()
        self.ask()
        stop(self.home)
        self.start()
        self.assertEqual(self.ask().text, "hi")


class KeyDisclosureTests(Gateway):
    def assert_nothing_sent(self, fake, key):
        time.sleep(0.2)
        self.assertNotIn(key.encode(), fake.received)
        self.assertEqual(fake.received, b"")

    def test_the_real_proxy_gets_the_key_and_answers(self):
        self.start()
        self.assertEqual(self.ask().text, "hi")

    def test_dead_proxy_and_a_fake_on_the_port_run_sends_nothing(self):
        state = self.start()
        key = self.key()
        self.kill_proxy(state.pid)
        fake = self.impostor()
        code, _, err = self.cli("run", "--task-type", "trivial", "CANARY")
        self.assertEqual(code, 1, err)
        self.assert_nothing_sent(fake, key)
        self.assertEqual(self.state_files(), [])

    def test_proxy_replaced_between_the_first_check_and_the_connect(self):
        state = self.start()
        key = self.key()
        real_connect, fakes = socket.create_connection, []

        def swap_then_connect(*args, **kwargs):
            self.kill_proxy(state.pid)
            fakes.append(self.impostor())
            return real_connect(*args, **kwargs)

        with mock.patch("socket.create_connection", swap_then_connect):
            with self.assertRaisesRegex(AdapterError, "not sent"):
                self.ask()
        self.assertEqual(len(fakes), 1, "the connection must really have been attempted")
        self.assert_nothing_sent(fakes[0], key)
        self.assertEqual(fakes[0].connections, 1)

    def test_proxy_dies_between_connect_and_send(self):
        state = self.start()
        key = self.key()
        real_alive, calls, fakes = gateway._proxy_alive, [], []

        def die_after_the_check_that_follows_connect(home, recorded):
            alive = real_alive(home, recorded)
            calls.append(alive)
            if len(calls) == 2:
                self.kill_proxy(state.pid)
                fakes.append(self.impostor())
            return alive

        with mock.patch.object(gateway, "_proxy_alive", die_after_the_check_that_follows_connect):
            with self.assertRaises(AdapterError):
                self.ask()
        self.assertEqual(calls, [True, True])
        self.assert_nothing_sent(fakes[0], key)

    def test_unresponsive_proxy_times_out_and_keeps_the_port(self):
        state = self.start()
        os.kill(state.pid, signal.SIGSTOP)
        try:
            quick = (replace(CATALOG[0], timeout_seconds=1),)
            with mock.patch("notostack.adapters.load_models", lambda home: quick):
                with self.assertRaisesRegex(AdapterError, "cannot reach"):
                    self.ask()
            self.assertFalse(can_bind(self.port))
        finally:
            os.kill(state.pid, signal.SIGCONT)

    def test_reused_pid_with_another_start_time_gets_no_key(self):
        state = self.start()
        self.addCleanup(subprocess.run, ["kill", "-9", "--", f"-{state.pid}"], capture_output=True)
        path = self.base / "proxy.pid"
        recorded = json.loads(path.read_text())
        path.write_text(json.dumps({**recorded, "started": recorded["started"] + "x"}))
        with mock.patch("socket.create_connection", side_effect=AssertionError("must not connect")):
            with self.assertRaisesRegex(AdapterError, "not running"):
                self.ask()
        self.assertEqual(self.state_files(), [])

    def test_stop_never_signals_a_reused_pid(self):
        # Same venv path in its command line and its own process group: only the start time tells it apart.
        stranger = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)", str(self.base / "venv")], start_new_session=True
        )
        self.addCleanup(stranger.wait)
        self.addCleanup(stranger.kill)
        (self.base / "proxy.pid").write_text(json.dumps({"pid": stranger.pid, "port": self.port, "started": "old"}))
        self.assertFalse(stop(self.home))
        self.assertIsNone(stranger.poll())

    def test_a_state_file_without_a_start_time_gets_no_key_but_can_be_stopped(self):
        state = self.start()
        (self.base / "proxy.pid").write_text(json.dumps({"pid": state.pid, "port": self.port}))  # what 0.9.0 wrote
        with self.assertRaisesRegex(AdapterError, "not running"):
            self.ask()
        self.assertEqual((status(self.home).running, status(self.home).healthy), (True, False))
        self.assertTrue(stop(self.home))
        self.assertTrue(process_gone(state.pid))

    def test_key_is_refused_for_any_other_address(self):
        self.start()
        other = free_port()
        fake = self.impostor(port=other)
        cases = (
            ("litellm", f"http://127.0.0.1:{other}/v1", "gateway/master.key"),
            ("renamed", f"http://127.0.0.1:{other}/v1", "gateway/./Master.key"),
            ("litellm", f"http://localhost:{self.port}/v1", "gateway/master.key"),
            ("litellm", f"https://127.0.0.1:{self.port}/v1", "gateway/master.key"),
        )
        for name, url, key_file in cases:
            with self.subTest(url=url, key_file=key_file):
                self.write_providers(url, name, key_file)
                with self.assertRaisesRegex(AdapterError, "refusing"):
                    self.ask(name)
        self.assert_nothing_sent(fake, self.key())


class RunFileTests(Gateway):
    def test_permissions_and_the_key_stays_out_of_argv_log_and_our_environment(self):
        old = os.umask(0o002)
        self.addCleanup(os.umask, old)
        state = self.start()
        for name in ("master.key", "proxy.pid", "proxy.log"):
            self.assertEqual(stat.S_IMODE((self.base / name).stat().st_mode), 0o600, name)
        self.assertEqual(stat.S_IMODE(self.base.stat().st_mode), 0o700)
        key = self.key()
        command = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(state.pid)],
                                 capture_output=True, text=True).stdout
        self.assertNotIn(key, command)
        self.assertNotIn(key, (self.base / "proxy.log").read_text())
        self.assertNotIn(key, (self.base / "proxy.pid").read_text())
        self.assertNotIn(key, os.environ.values())

    def test_stop_crash_and_restart_leave_no_stale_files(self):
        self.start()
        first = self.key()
        stop(self.home)
        self.assertEqual(self.state_files(), [])
        state = self.start()
        self.kill_proxy(state.pid)
        self.assertFalse(status(self.home).running)
        self.assertEqual(self.state_files(), [], "status clears a crashed proxy's files")
        state = self.start()
        self.kill_proxy(state.pid)
        stale = self.key()
        state = self.start()  # a second start straight after a crash
        self.assertNotIn(self.key(), (first, stale))
        self.assertEqual(json.loads((self.base / "proxy.pid").read_text())["pid"], state.pid)
        with self.assertRaisesRegex(GatewayError, "already running"):
            self.start()
        self.assertEqual(self.ask().text, "hi", "a refused second start leaves the running one usable")

    def test_a_refused_start_after_a_crash_removes_the_old_key(self):
        state = self.start()
        self.kill_proxy(state.pid)
        self.impostor()
        with self.assertRaisesRegex(GatewayError, "in use"):
            self.start()
        self.assertEqual(self.state_files(), [])


class LauncherTests(Gateway):
    def site(self):
        return next((self.base / "venv").glob("lib/python*/site-packages"))

    def test_missing_litellm_internals_give_a_clear_message(self):
        (self.site() / "litellm" / "proxy" / "proxy_server.py").write_text("other = 1\n")
        with self.assertRaisesRegex(GatewayError, "LiteLLM 1.110.1 internals"):
            self.start()
        self.assertEqual(self.state_files(), [])

    def test_another_litellm_version_is_refused(self):
        (self.site() / "litellm-1.110.1.dist-info" / "METADATA").write_text("Name: litellm\nVersion: 9.0\n")
        with self.assertRaisesRegex(GatewayError, "found 9.0"):
            self.start()

    def test_launcher_refuses_a_socket_that_is_not_loopback(self):
        with socket.socket() as wide:
            wide.bind(("0.0.0.0", 0))
            wide.listen()
            result = subprocess.run(
                [str(self.base / "venv" / "bin" / "python"), "-I", str(gateway.LAUNCHER), str(wide.fileno())],
                pass_fds=[wide.fileno()], capture_output=True, text=True, timeout=30, cwd=self.base,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("127.0.0.1", result.stderr)


class PinTests(unittest.TestCase):
    def test_launcher_pin_follows_the_registry(self):
        # Upgrading LiteLLM must update the launcher and rerun the live handoff check (DECISIONS).
        from notostack import gateway_launcher

        self.assertEqual(gateway_launcher.LITELLM_VERSION, load_bundled_registry()[0].pinned_version)
        self.assertEqual((gateway_launcher.APP_MODULE, gateway_launcher.APP_NAME),
                         ("litellm.proxy.proxy_server", "app"))


if __name__ == "__main__":
    unittest.main()
