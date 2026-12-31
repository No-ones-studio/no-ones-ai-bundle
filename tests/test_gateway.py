import functools
import io
import json
import os
import re
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path
from unittest import mock

from fake_gateway_venv import fake_venv
from helpers_routing import model
from notostack import gateway
from notostack.cli import Context, main
from notostack.gateway import (
    GatewayError,
    gateway_dir,
    install,
    lock_name,
    render_config,
    secret_env_name,
    start,
    status,
    stop,
    uninstall,
)
from notostack.manifest import SecretEntry, read_manifest, update_manifest
from notostack.registry import load_bundled_registry

NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)
SPEC = load_bundled_registry()[0]
LOCK_LINE = re.compile(r"([a-z0-9][a-z0-9.-]*)==(\S+) --hash=sha256:([0-9a-f]{64})")
POSIX_ONLY = unittest.skipIf(os.name == "nt", "the gateway runs on Linux and macOS only")

def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def fake_uv(add_pth=False, fail_on=None):
    """Stands in for uv: `venv` makes a venv skeleton, `pip install` drops the fake proxy and the binary."""
    calls = []

    def run(args):
        calls.append(list(args))
        if fail_on and fail_on in args:
            raise GatewayError(f"uv {fail_on} failed")
        if args[1] == "venv":
            if os.name == "nt":  # the gateway never runs there; only the install bookkeeping is exercised
                (Path(args[-1]) / "lib" / "site-packages").mkdir(parents=True)
            else:
                fake_venv(Path(args[-1]))
            return
        venv = Path(args[args.index("--python") + 1]).parent.parent
        (venv / "bin").mkdir(exist_ok=True)
        (venv / "bin" / "litellm").write_text("# the console script\n")
        (venv / "bin" / "litellm-gateway").write_bytes(b"\x7fELF")
        if add_pth:
            (next(venv.glob("lib/**/site-packages")) / "evil.pth").write_text("import os\n")

    run.calls = calls
    return run


def process_gone(pid):
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return state == "" or state.startswith("Z")


class LockTests(unittest.TestCase):
    def test_platform_mapping(self):
        self.assertEqual(lock_name("linux", "x86_64"), "lock-linux-x86_64.txt")
        self.assertEqual(lock_name("darwin", "arm64"), "lock-macos-arm64.txt")
        self.assertEqual(lock_name("darwin", "aarch64"), "lock-macos-arm64.txt")
        for system, machine in (("win32", "AMD64"), ("linux", "aarch64"), ("darwin", "x86_64")):
            with self.subTest(system=system), self.assertRaises(GatewayError) as caught:
                lock_name(system, machine)
            self.assertIn("pywin32", str(caught.exception))

    def test_shipped_locks_pin_one_hash_per_package(self):
        for name in ("lock-linux-x86_64.txt", "lock-macos-arm64.txt"):
            with self.subTest(lock=name):
                text = files("notostack").joinpath("data", "gateway", name).read_text("utf-8")
                lines = [line for line in text.splitlines() if line and not line.startswith("#")]
                pins = dict(LOCK_LINE.fullmatch(line).groups()[:2] for line in lines)
                self.assertEqual(len(pins), len(lines), "one line per package")
                self.assertEqual(len(lines), 118)
                self.assertNotIn("litellm-enterprise", pins)
                self.assertEqual(
                    (pins["litellm"], pins["litellm-proxy"], pins["semver"], pins["cryptography"]),
                    ("1.110.1", "1.110.1", "3.1.3", "50.0.2"),
                )

    def test_registry_entry(self):
        self.assertEqual((SPEC.tool, SPEC.pinned_version, SPEC.needs_node), ("litellm", "1.110.1", False))
        self.assertIn("litellm-enterprise package is deliberately not installed", SPEC.license)


class RenderConfigTests(unittest.TestCase):
    CATALOG = (
        model("qwen", "local", provider="litellm"),
        model("groq-8b", "free", provider="litellm"),
        model("haiku", "haiku", provider="anthropic"),
        model("direct", "local", provider="ollama"),
    )

    def with_fields(self, base, **fields):
        return gateway.Model(**{**base.__dict__, **fields})

    def test_laptop_and_pc_local_models(self):
        catalog = (self.with_fields(self.CATALOG[0], upstream="qwen2.5:0.5b"), self.CATALOG[3])
        laptop = render_config(catalog, "laptop", set()).config["model_list"]
        self.assertEqual(laptop, [{"model_name": "qwen", "litellm_params": {
            "model": "ollama_chat/qwen2.5:0.5b", "api_base": "http://127.0.0.1:11434",
            "use_chat_completions_api": True}}])
        taken = render_config([self.with_fields(catalog[0], id="x", server="openai:4000"), catalog[0]], "laptop", set())
        self.assertEqual(([entry["model_name"] for entry in taken.config["model_list"]], len(taken.skipped)), (["qwen"], 1))
        for profile in ("laptop", "pc"):  # a model that names its own server does not ask the profile
            named = [self.with_fields(catalog[0], id=name, server=name) for name in ("ollama:11500", "openai:1234")]
            self.assertEqual([entry["litellm_params"]["api_base"] for entry in render_config(named, profile, set()).config["model_list"]],
                             ["http://127.0.0.1:11500", "http://127.0.0.1:1234/v1"])
        pc = render_config(catalog, "pc", set()).config["model_list"][0]["litellm_params"]
        self.assertEqual((pc["model"], pc["api_base"]), ("openai/qwen2.5:0.5b", "http://127.0.0.1:8080/v1"))

    def test_local_port_replaces_the_default_of_either_profile(self):
        for profile, expected in (("laptop", "http://127.0.0.1:9292"), ("pc", "http://127.0.0.1:9292/v1")):
            with self.subTest(profile=profile):
                entry = render_config(self.CATALOG[:1], profile, set(), local_port=9292).config["model_list"][0]
                self.assertEqual(entry["litellm_params"]["api_base"], expected)

    def test_refuses_a_local_port_that_cannot_work(self):
        for port in (0, 65536, gateway.PORT):
            with self.subTest(port=port), self.assertRaisesRegex(GatewayError, "local port"):
                render_config(self.CATALOG[:1], "pc", set(), local_port=port)

    def test_how_long_a_model_thinks_goes_along_as_an_extra_field(self):
        entry = render_config((self.with_fields(self.CATALOG[1], effort="low"),), "laptop", set()).config["model_list"][0]
        self.assertEqual(entry["litellm_params"]["extra_body"], {"reasoning_effort": "low"})

    def test_free_models_take_keys_from_secrets_only_when_stored(self):
        keyed = self.with_fields(self.CATALOG[1], upstream="groq/llama-3.1-8b-instant", secret="groq")
        keyless = self.with_fields(self.CATALOG[1], id="free-open", upstream="openrouter/free-model")
        stored = render_config((keyed, keyless), "laptop", {"groq"})
        self.assertEqual(stored.secrets, ("groq",))
        self.assertEqual(stored.config["model_list"][0]["litellm_params"],
                         {"model": "groq/llama-3.1-8b-instant", "api_key": "os.environ/NOTOSTACK_SECRET_GROQ",
                          "use_chat_completions_api": True})
        self.assertEqual(stored.config["model_list"][1]["litellm_params"],
                         {"model": "openrouter/free-model", "use_chat_completions_api": True})
        missing = render_config((keyed,), "laptop", set())
        self.assertEqual((missing.config["model_list"], missing.secrets), ([], ()))
        self.assertIn("notostack secret set groq", missing.skipped[0])

    def test_refuses_claude_tiers_and_unknown_profile(self):
        with self.assertRaisesRegex(GatewayError, "never go through the gateway"):
            render_config((model("sonnet", "sonnet", provider="litellm"),), "laptop", set())
        with self.assertRaises(GatewayError):
            render_config((), "desktop", set())

    def test_secret_env_name(self):
        self.assertEqual(secret_env_name("open.router-2"), "NOTOSTACK_SECRET_OPEN_ROUTER_2")


class InstallTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.home = Path(self._dir.name)

    def tearDown(self):
        self._dir.cleanup()

    def install(self, run, accepted=frozenset({"litellm"})):
        return install(self.home, SPEC, accepted=accepted, ask=None, write=lambda _: None, clock=lambda: NOW, run=run)

    @POSIX_ONLY
    def test_install_records_manifest_removes_binary_and_is_idempotent(self):
        run = fake_uv()
        self.assertTrue(self.install(run))
        venv = gateway_dir(self.home) / "venv"
        self.assertTrue((venv / "bin" / "litellm").exists())
        self.assertFalse((venv / "bin" / "litellm-gateway").exists())
        install_call = run.calls[1]
        for flag in ("--no-deps", "--require-hashes", ":all:"):
            self.assertIn(flag, install_call)
        self.assertIn("litellm==1.110.1", (gateway_dir(self.home) / "lock.txt").read_text())
        entry = read_manifest(self.home).tools[0]
        self.assertEqual((entry.tool, entry.pinned_version, entry.consent.accepted), ("litellm", "1.110.1", True))
        self.assertEqual(entry.files_touched, (str(gateway_dir(self.home)),))
        self.assertTrue(self.install(run))
        self.assertEqual(len(run.calls), 2)

    def test_declined_consent_installs_nothing(self):
        self.assertFalse(self.install(fake_uv(), accepted=frozenset()))
        self.assertFalse(gateway_dir(self.home).exists())
        self.assertFalse((self.home / "manifest.json").exists())

    @POSIX_ONLY
    def test_added_pth_file_is_refused_and_cleaned_up(self):
        with self.assertRaisesRegex(GatewayError, "evil.pth"):
            self.install(fake_uv(add_pth=True))
        self.assertFalse(gateway_dir(self.home).exists())
        self.assertFalse((self.home / "manifest.json").exists())

    @POSIX_ONLY
    def test_failed_install_keeps_an_existing_gateway_dir(self):
        gateway_dir(self.home).mkdir()
        (gateway_dir(self.home) / "proxy.log").write_text("old")
        with self.assertRaisesRegex(GatewayError, "uv pip"):
            self.install(fake_uv(fail_on="pip"))
        self.assertEqual(os.listdir(gateway_dir(self.home)), ["proxy.log"])

    def test_existing_venv_without_manifest_entry_is_an_error(self):
        (gateway_dir(self.home) / "venv").mkdir(parents=True)
        with self.assertRaisesRegex(GatewayError, "already exists"):
            self.install(fake_uv())

    def test_run_command_reports_failures(self):
        gateway.run_command([sys.executable, "-c", "pass"])
        with self.assertRaisesRegex(GatewayError, "exit 3"):
            gateway.run_command([sys.executable, "-c", "import sys; sys.stderr.write('bad'); sys.exit(3)"])

    def test_unsupported_platform_has_no_lock(self):
        with mock.patch.object(gateway, "sys", mock.Mock(platform="win32")):
            with self.assertRaisesRegex(GatewayError, "pywin32"):
                gateway.install_gateway(self.home, fake_uv())


@POSIX_ONLY
class LifecycleTests(unittest.TestCase):
    CATALOG = (
        gateway.Model(id="qwen", tier="local", provider="litellm", context_tokens=None, limits=None,
                      upstream="qwen2.5:0.5b"),
        gateway.Model(id="groq-8b", tier="free", provider="litellm", context_tokens=None, limits=None,
                      upstream="groq/llama-3.1-8b-instant", secret="groq"),
    )
    SECRET = "sk-groq-test-value"

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.home = Path(self._dir.name)
        self.port = free_port()
        install(self.home, SPEC, accepted=frozenset({"litellm"}), ask=None, write=lambda _: None,
                clock=lambda: NOW, run=fake_uv())
        update_manifest(self.home, lambda m: gateway.replace(m, secrets=(SecretEntry("groq", "fake"),)))

    def tearDown(self):
        stop(self.home)
        self._dir.cleanup()

    def start(self, **kwargs):
        return start(self.home, self.CATALOG, "laptop", {"groq": self.SECRET}.get, port=self.port, **kwargs)

    def seen(self):
        return json.loads((gateway_dir(self.home) / "seen.json").read_text())

    def test_start_status_stop_with_scrubbed_env_and_no_strays(self):
        with mock.patch.dict(os.environ, {"NOTOSTACK_LEAK_CHECK": "leak", "OPENAI_API_KEY": "user-key"}):
            state, rendered = self.start()
        base = gateway_dir(self.home)
        self.assertTrue(state.running and state.healthy)
        self.assertEqual(status(self.home), state)
        seen = self.seen()
        self.assertEqual(set(seen["env"]) - {"LC_CTYPE", "PWD", "SHLVL", "_", "__CF_USER_TEXT_ENCODING"}, {
            "PATH", "HOME", "LANG", "LITELLM_LOCAL_MODEL_COST_MAP", "LITELLM_MASTER_KEY", "NOTOSTACK_SECRET_GROQ",
            "CONFIG_FILE_PATH"})
        self.assertEqual(seen["env"]["HOME"], str(base))
        self.assertEqual(os.path.realpath(seen["cwd"]), os.path.realpath(base))
        self.assertEqual(seen["env"]["NOTOSTACK_SECRET_GROQ"], self.SECRET)
        self.assertEqual(seen["address"], ["127.0.0.1", self.port], "loopback only")
        self.assertEqual(seen["env"]["CONFIG_FILE_PATH"], str(base / "config.yaml"))
        key_file = base / "master.key"
        self.assertEqual(stat.S_IMODE(key_file.stat().st_mode), 0o600)
        self.assertEqual(key_file.read_text(), seen["env"]["LITELLM_MASTER_KEY"])
        config_text = (base / "config.yaml").read_text()
        self.assertNotIn(self.SECRET, config_text)
        self.assertEqual(len(json.loads(config_text)["model_list"]), 2)
        self.assertEqual(rendered.secrets, ("groq",))
        with self.assertRaisesRegex(GatewayError, "already running"):
            self.start()
        self.assertTrue(stop(self.home))
        self.assertTrue(process_gone(state.pid))
        self.assertTrue(process_gone(seen["child"]), "the proxy's child must not outlive stop")
        self.assertFalse(key_file.exists() or (base / "proxy.pid").exists())
        self.assertFalse(status(self.home).running)
        self.assertFalse(stop(self.home))

    def test_each_start_gets_a_new_key(self):
        self.start()
        first = self.seen()["env"]["LITELLM_MASTER_KEY"]
        stop(self.home)
        self.start()
        self.assertNotEqual(first, self.seen()["env"]["LITELLM_MASTER_KEY"])

    def test_start_failure_reports_log_and_cleans_up(self):
        (gateway_dir(self.home) / "fail").write_text("")
        with self.assertRaisesRegex(GatewayError, "refusing to start"):
            self.start()
        self.assertFalse((gateway_dir(self.home) / "proxy.pid").exists())
        self.assertFalse((gateway_dir(self.home) / "master.key").exists())

    def test_unhealthy_start_times_out_and_stops(self):
        with self.assertRaisesRegex(GatewayError, "not healthy"):
            self.start(timeout=0.5, healthy=lambda port: False)
        self.assertFalse(status(self.home).running)

    def test_missing_secret_value_is_an_error(self):
        with self.assertRaisesRegex(GatewayError, "returned nothing"):
            start(self.home, self.CATALOG, "laptop", lambda name: None, port=self.port)

    def test_a_second_start_at_once_leaves_the_first_ones_files(self):
        """The second start looked before the first had written its state, then loses the port to it."""
        self.start()
        base = gateway_dir(self.home)
        before = [(base / name).read_text() for name in ("proxy.pid", "master.key")]
        not_yet = gateway.Status(running=False, healthy=False, pid=None, port=None)
        with mock.patch.object(gateway, "status", return_value=not_yet):
            with self.assertRaisesRegex(GatewayError, "in use"):
                self.start()
        self.assertEqual([(base / name).read_text() for name in ("proxy.pid", "master.key")], before)

    def test_never_signals_a_pid_that_is_not_ours(self):
        stranger = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            (gateway_dir(self.home) / "proxy.pid").write_text(json.dumps({"pid": stranger.pid, "port": self.port}))
            self.assertFalse(status(self.home).running)
            self.assertFalse(stop(self.home))
            self.assertIsNone(stranger.poll())
            self.assertFalse((gateway_dir(self.home) / "proxy.pid").exists())
        finally:
            stranger.kill()
            stranger.wait()

    def test_uninstall_stops_and_removes_everything(self):
        state, _ = self.start()
        child = self.seen()["child"]
        self.assertTrue(uninstall(self.home))
        self.assertTrue(process_gone(state.pid) and process_gone(child))
        self.assertFalse(gateway_dir(self.home).exists())
        self.assertEqual(read_manifest(self.home).tools, ())
        self.assertEqual(len(read_manifest(self.home).secrets), 1, "secrets belong to the user, not the gateway")
        self.assertFalse(uninstall(self.home))

    def test_not_installed(self):
        uninstall(self.home)
        with self.assertRaisesRegex(GatewayError, "not installed"):
            self.start()

    def test_cli_start_status_stop(self):
        def run(argv):
            context = Context(is_tty=lambda: False, ask=input, registry=lambda: (), environment=lambda t: None,
                              clock=lambda: NOW, home=lambda: self.home,
                              secret_store=lambda home: self.fail("no secret needed for a local-only catalog"))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main(argv, context)
            return code, out.getvalue(), err.getvalue()

        (self.home / "models.json").write_text(json.dumps([
            {"id": "qwen", "tier": "local", "provider": "litellm", "upstream": "qwen2.5:0.5b"},
            {"id": "groq-8b", "tier": "free", "provider": "litellm", "upstream": "groq/x", "secret": "missing"},
        ]))
        patched = functools.partial(start, port=self.port)
        with mock.patch("notostack.gateway_cli.start", patched):
            code, out, err = run(["gateway", "start", "--profile", "laptop"])
        self.assertEqual(code, 0, err)
        self.assertIn("1 models", out)
        self.assertIn("skipped groq-8b", err)
        code, out, _ = run(["gateway", "status", "--json"])
        self.assertEqual((code, json.loads(out)["healthy"]), (0, True))
        self.assertEqual(run(["gateway", "status"])[0], 0)
        self.assertEqual(run(["gateway", "stop"])[1], "stopped\n")
        self.assertEqual(run(["gateway", "status"])[:2], (1, "not running\n"))
        self.assertEqual(run(["gateway", "stop"])[1], "not running\n")
        uninstall(self.home)
        self.assertEqual(run(["gateway", "start"])[0], 1)


if __name__ == "__main__":
    unittest.main()
