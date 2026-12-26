"""The gateway in Docker: with a stand-in for `docker`, and once with the real one where NOTOSTACK_DOCKER_TEST is set."""

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from contextlib import redirect_stdout
from dataclasses import replace
from importlib.resources import files
from pathlib import Path
from unittest import mock

from notostack import docker_setup, gateway, gateway_docker, settings, settings_cli
from notostack.catalog import load_models
from notostack.gateway import GatewayError
from notostack.manifest import SecretEntry, read_manifest, update_manifest
from notostack.registry import find_tool, load_bundled_registry
from test_setup import OFFERS_GATEWAY, Sandbox

MODELS = [{"id": "home", "tier": "local", "provider": "litellm", "context_tokens": 65536},
          {"id": "cloud", "tier": "free", "provider": "litellm", "upstream": "zai/x", "secret": "zai"}]
SECRET = "top-secret-value"


class FakeDocker:
    """Knows one container and one image."""

    def __init__(self):
        self.calls, self.given, self.images, self.is_running, self.runs, self.fails = [], None, set(), False, 0, ""

    def __call__(self, args, timeout, env=None, given=None):
        args = list(args)
        self.calls.append((args, dict(env or {})))
        words = " ".join(args)
        if self.fails and self.fails in words:
            raise gateway_docker.DockerError(f"{self.fails} failed")
        if args[:2] == ["image", "inspect"] and args[2] not in self.images:
            raise gateway_docker.DockerError("no such image")
        if args[:2] == ["image", "ls"]:
            return "\n".join(self.images)
        if args[:2] == ["image", "rm"]:
            self.images.discard(args[2])
        if args[-1] == "build":
            self.images.add(env["NOTOSTACK_IMAGE"])
        if " up " in words:
            self.is_running, self.runs = True, self.runs + 1
        if " down " in words:
            self.is_running = False
        if given is not None:
            self.given = json.loads(given)
        if " ps " in words:
            return "c0ffee"
        if args[0] == "inspect":
            if not self.runs:
                raise gateway_docker.DockerError("no such container")
            return f"{'true' if self.is_running else 'false'} 2026-12-25T00:00:{self.runs:02}Z"
        return ""

    def named(self, word):
        return [call for call in self.calls if word in call[0]]


class DockerSandbox(Sandbox):
    uses_docker = True

    def setUp(self):
        super().setUp()
        self.docker, self.is_shared = FakeDocker(), True
        for name, value in {"_docker": self.docker, "problem": lambda: None, "shares_network": lambda: self.is_shared,
                            "logs": lambda container: "the log"}.items():
            patch = mock.patch.object(gateway_docker, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.home.mkdir()
        (self.home / "models.json").write_text(json.dumps(MODELS), encoding="utf-8")
        settings.save(self.home, {"gateway-docker": True, "gateway-port": 45_551})

    def install(self):
        return gateway.install(self.home, find_tool(load_bundled_registry(), "litellm"), accepted=frozenset({"litellm"}), ask=None,
                               write=lambda line: None, clock=self.context().clock)

    def start(self, healthy=lambda port: True, **more):
        update_manifest(self.home, lambda m: replace(m, secrets=(SecretEntry("zai", "x"),)))
        return gateway.start(self.home, load_models(self.home), "pc", lambda name: SECRET, healthy=healthy, **more)[0]


class GatewayTests(DockerSandbox):
    def test_the_image_is_built_once_and_uninstall_takes_everything(self):
        self.assertTrue(self.install())
        self.assertTrue(gateway.is_usable(self.home))
        self.assertEqual(len(self.docker.named("build")), 1)
        gateway_docker.build(gateway.gateway_dir(self.home))
        self.assertEqual(len(self.docker.named("build")), 1)
        with mock.patch.object(gateway_docker, "_image", lambda: "notostack-gateway:newer"):
            gateway_docker.build(gateway.gateway_dir(self.home))
        self.assertEqual(self.docker.images, {"notostack-gateway:newer"})
        self.assertTrue(gateway.uninstall(self.home))
        self.assertEqual((self.docker.images, gateway.gateway_dir(self.home).exists()), (set(), False))

    def test_a_failed_build_records_nothing(self):
        self.docker.fails = "build"
        with self.assertRaisesRegex(GatewayError, "build failed"):
            self.install()
        self.assertEqual(read_manifest(self.home).tools, ())

    def test_the_keys_go_only_through_the_pipe(self):
        self.install()
        state = self.start()
        self.assertEqual((state.running, state.healthy, state.pid, state.port), (True, True, None, 45_551))
        self.assertEqual(self.docker.given["env"]["NOTOSTACK_SECRET_ZAI"], SECRET)
        self.assertEqual((self.docker.given["host"], self.docker.given["port"]), ("127.0.0.1", 45_551))
        self.assertIn("http://127.0.0.1:8080/v1", json.dumps(self.docker.given["config"]))
        self.assertEqual(json.loads(self.docker.given["env"][gateway.GUARD_ENV])["state"], "/state/rotation.json")
        key, is_ours = gateway.key_for(self.home, gateway.HOST, 45_551)
        self.assertTrue(is_ours())
        for secret in (SECRET, key):
            self.assertNotIn(secret, json.dumps(self.docker.calls))
        self.assertFalse([path for path in self.home.rglob("*") if path.is_file() and SECRET.encode() in path.read_bytes()])

    def test_docker_desktop_reaches_this_computer_by_its_name(self):
        self.is_shared = False
        self.install()
        self.start()
        self.assertEqual(self.docker.given["host"], "0.0.0.0")
        self.assertIn("http://host.docker.internal:8080/v1", json.dumps(self.docker.given["config"]))
        self.assertTrue(any("compose.port.yaml" in " ".join(args) for args, _ in self.docker.calls))
        config = json.loads((gateway.gateway_dir(self.home) / "config.yaml").read_text(encoding="utf-8"))
        self.assertIn("http://127.0.0.1:8080/v1", json.dumps(config))

    def test_another_run_of_the_container_is_not_trusted_with_the_key(self):
        self.install()
        self.start()
        self.docker.runs += 1
        with self.assertRaisesRegex(GatewayError, "not running"):
            gateway.key_for(self.home, gateway.HOST, 45_551)
        self.assertFalse((gateway.gateway_dir(self.home) / gateway.KEY_FILENAME).exists())

    def test_stop_removes_the_container_and_the_keys(self):
        self.install()
        self.start()
        self.assertTrue(gateway.stop(self.home))
        self.assertFalse(self.docker.is_running)
        self.assertFalse(gateway.status(self.home).running)
        self.assertFalse(list(gateway.gateway_dir(self.home).glob("*.key")))
        self.assertFalse(gateway.stop(self.home))

    def test_one_that_ends_says_why(self):
        self.install()

        def healthy(port):
            self.docker.is_running = False
            return False

        with self.assertRaisesRegex(GatewayError, "the log"):
            self.start(healthy)
        self.assertFalse(list(gateway.gateway_dir(self.home).glob("*.key")))

    def test_one_that_never_takes_its_keys_says_why(self):
        self.install()
        self.docker.fails = "exec"
        with self.assertRaisesRegex(GatewayError, "exec failed\nthe log"):
            self.start()
        self.assertFalse(self.docker.is_running)

    def test_a_command_of_this_computer_is_refused(self):
        self.install()
        settings.save(self.home, {"local-check": ["true"]})
        with self.assertRaisesRegex(GatewayError, "local-check"):
            self.start()

    def test_only_this_computer_reaches_it(self):
        text = files("notostack").joinpath("data", "gateway", "docker", "compose.port.yaml").read_text("utf-8")
        self.assertIn('ports: ["127.0.0.1:', text)


class MoveTests(DockerSandbox):
    def setUp(self):
        super().setUp()
        settings.save(self.home, {"gateway-docker": False})
        self.ctx = replace(self.context(), gateway_run=self.uv)
        with mock.patch.object(gateway, "run_command", self.uv), mock.patch.object(gateway, "lock_name", lambda: "lock-linux-x86_64.txt"):
            gateway.install(self.home, find_tool(load_bundled_registry(), "litellm"), accepted=frozenset({"litellm"}), ask=None,
                            write=lambda line: None, clock=self.ctx.clock, run=self.uv)
        patch = mock.patch("notostack.settings_cli.bring_up", lambda home, store: None)
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_setting_moves_it_and_back(self):
        venv = gateway.gateway_dir(self.home) / "venv"
        self.assertEqual(settings_cli.change(self.ctx, {"gateway-docker": True}), ["moved the gateway into Docker"])
        self.assertEqual((venv.exists(), len(self.docker.images)), (False, 1))
        with mock.patch.object(gateway, "lock_name", lambda: "lock-linux-x86_64.txt"):
            self.assertEqual(settings_cli.change(self.ctx, {"gateway-docker": False}), ["moved the gateway out of Docker"])
        self.assertEqual((venv.exists(), self.docker.images), (True, set()))

    def test_without_docker_the_old_one_stays(self):
        with mock.patch.object(gateway_docker, "problem", lambda: "Docker is not installed"):
            with self.assertRaisesRegex(GatewayError, "not installed"):
                settings_cli.change(self.ctx, {"gateway-docker": True})
        self.assertFalse(settings.read(self.home)["gateway-docker"])
        self.assertTrue((gateway.gateway_dir(self.home) / "venv").exists())


class InstallTests(DockerSandbox):
    def setUp(self):
        super().setUp()
        settings.save(self.home, {"gateway-docker": False})

    @OFFERS_GATEWAY
    def test_install_asks_and_builds_the_image(self):
        with mock.patch("notostack.setup_cli.bring_up", lambda home, store: None), \
                mock.patch.object(docker_setup.shutil, "which", lambda name: name):
            code, out, err = self.run_cli("install", tty=True, answers=("3", "y", "y", "y"))
        self.assertEqual(code, 0, err)
        self.assertIn("Docker", self.asked[1])
        self.assertEqual((len(self.docker.images), self.uv.calls), (1, []), out)
        self.assertTrue(gateway.is_usable(self.home))

    def test_on_windows_the_question_comes_first_and_no_leaves_it_out(self):
        with mock.patch("notostack.setup_cli.GATEWAY_SUPPORTED", False), \
                mock.patch.object(docker_setup.shutil, "which", lambda name: name):
            self.run_cli("install", tty=True, answers=("n", "1", "n"))
            self.assertIn("On Windows", self.asked[0])
            self.assertFalse(settings.read(self.home)["gateway-docker"])


class OfferTests(DockerSandbox):
    def setUp(self):
        super().setUp()
        settings.save(self.home, {"gateway-docker": False})
        self.ran = []

    def offer(self, *answers, has_docker=True, problem=None, platform="linux", found=("apt-get", "systemctl")):
        replies = iter(answers)

        def run(command):
            self.ran.append(command)
            return True

        with mock.patch.object(gateway_docker, "problem", lambda: problem), redirect_stdout(io.StringIO()) as out, \
                mock.patch.object(docker_setup.shutil, "which", lambda name: name if has_docker else None), \
                mock.patch.object(docker_setup, "install_commands", lambda: self.commands(platform, found)):
            docker_setup.offer(self.home, lambda prompt: next(replies), is_needed=False, run=run)
        return out.getvalue()

    commands = staticmethod(lambda platform, found, original=docker_setup.install_commands: original(
        platform, lambda name: name if name in found else None))

    def is_on(self):
        return settings.read(self.home)["gateway-docker"]

    def test_no_is_the_default(self):
        self.offer("")
        self.assertFalse(self.is_on())

    def test_yes_with_docker_there(self):
        self.offer("y")
        self.assertEqual((self.is_on(), self.ran), (True, []))

    def test_docker_is_installed_only_after_its_own_yes(self):
        out = self.offer("y", "n", has_docker=False, problem="Docker is not installed")
        self.assertIn("sudo apt-get install", out)
        self.assertEqual((self.is_on(), self.ran), (False, []))
        self.offer("y", "y", has_docker=False, problem="your user may not use Docker")
        self.assertEqual((self.is_on(), len(self.ran)), (False, 3))
        self.offer("y", "y", has_docker=False)
        self.assertTrue(self.is_on())

    def test_a_system_without_a_known_way_gets_the_address(self):
        for platform in ("linux", "darwin", "win32"):
            self.assertIn("docs.docker.com", self.offer("y", has_docker=False, problem="Docker is not installed", platform=platform, found=()))
        self.assertEqual(self.ran, [])


@unittest.skipIf(os.name == "nt", "the container is always Linux")
class ContainerTests(unittest.TestCase):
    def test_it_waits_for_its_start_and_hands_over(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = files("notostack").joinpath("data", "gateway", "docker", "container.py").read_text("utf-8")
            (folder / "container.py").write_text(source.replace("/run/notostack", str(folder / "run")), encoding="utf-8")
            (folder / "run").mkdir()
            (folder / "gateway_launcher.py").write_text(
                "import os, socket\ndef main(fd, host):\n    print(host, socket.socket(fileno=fd).getsockname()[0], os.environ['KEY'], "
                "open(os.environ['CONFIG_FILE_PATH']).read(), os.listdir('.'))\n", encoding="utf-8")
            process = subprocess.Popen([sys.executable, "-I", str(folder / "container.py")], stdout=subprocess.PIPE, text=True)
            given = json.dumps({"host": "127.0.0.1", "port": 0, "env": {"KEY": SECRET}, "config": {"a": 1}})
            command = gateway_docker.GIVE.replace("/run/notostack", str(folder / "run"))
            subprocess.run(["sh", "-c", command], input=given, text=True, check=True, timeout=30)
            self.assertEqual(process.communicate(timeout=30)[0].strip(), f"127.0.0.1 127.0.0.1 {SECRET} {{\"a\": 1}} ['config.yaml']")


@unittest.skipUnless(os.environ.get("NOTOSTACK_DOCKER_TEST"), "needs Docker, the network and a few minutes")
class RealTests(unittest.TestCase):
    def test_a_local_model_answers_through_the_container(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class Model(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["content-length"]))
                body = json.dumps({"id": "1", "object": "chat.completion", "created": 1, "model": "home", "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": "hello"}, "finish_reason": "stop"}]}).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            (home / "models.json").write_text(json.dumps(MODELS[:1]), encoding="utf-8")
            settings.save(home, {"gateway-docker": True, "gateway-port": 45_552})
            spec = find_tool(load_bundled_registry(), "litellm")
            self.addCleanup(lambda: gateway.uninstall(home) if home.exists() else None)
            from notostack.cli import default_context

            gateway.install(home, spec, accepted=frozenset({"litellm"}), ask=None, write=lambda line: None, clock=default_context().clock)
            begun = time.monotonic()
            state, _ = gateway.start(home, load_models(home), "pc", lambda name: None, local_port=server.server_address[1])
            print(f"\nstarted in {time.monotonic() - begun:.0f} s", file=sys.stderr)
            self.assertTrue(state.healthy)
            key, _ = gateway.key_for(home, gateway.HOST, 45_552)
            request = urllib.request.Request(
                "http://127.0.0.1:45552/v1/chat/completions", headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                data=json.dumps({"model": "home", "messages": [{"role": "user", "content": "hi"}]}).encode())
            with urllib.request.urlopen(request, timeout=60) as answer:
                self.assertEqual(json.load(answer)["choices"][0]["message"]["content"], "hello")
            gateway.uninstall(home)
            self.assertFalse(gateway.gateway_dir(home).exists())


if __name__ == "__main__":
    unittest.main()
