"""The install items that connect Codex CLI and Hermes to the gateway, and Claude Code and Hermes to each other."""

import ast
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from helpers_routing import model
from notostack.private import MARK
from notostack.agent_models import CODEX_PROFILE, HERMES_PLUGIN, codex_profile, gateway_models, hermes_choice, hermes_plugin, reload_hermes
from notostack.gateway import GatewayError
from notostack.manifest import read_manifest
from notostack.gateway import HELPER_MODEL
from notostack.settings import save
from test_agents import SOUL, AgentSandbox
from test_setup import OFFERS_GATEWAY

SMALL = {"id": "small", "tier": "local", "provider": "litellm", "upstream": "s", "context_tokens": 16000}
BIG = {"id": "big", "tier": "local", "provider": "litellm", "upstream": "b", "context_tokens": 131072}
FREE = {"id": "fre", "tier": "free", "provider": "litellm", "upstream": "zai/x", "secret": "zai"}
HAIKU = {"id": "haiku", "tier": "haiku", "provider": "anthropic"}
AWKWARD_HOME = Path('/tmp/a "b" \\ é')


class ContentTests(unittest.TestCase):
    def test_only_gateway_models_with_room_are_offered_the_one_that_tries_them_all_first(self):
        catalog = [model("free", "free", provider="litellm"), model("small", "local", 32000, provider="litellm"),
                   model("big", "local", 64000, provider="litellm"), model("direct", "local", provider="ollama"),
                   model("haiku", "haiku", provider="anthropic")]
        self.assertEqual([m.id for m in gateway_models(catalog)], [
            "notostack-auto", "big", "notostack-free", "free", "notostack-helper"])

    @unittest.skipIf(sys.version_info < (3, 11), "tomllib came with Python 3.11")
    def test_the_codex_profile_is_valid_toml_with_no_key_in_it(self):
        import tomllib

        data = tomllib.loads(codex_profile(AWKWARD_HOME, model("big", "local", 131072), "/py"))
        self.assertEqual((data["model"], data["model_provider"], data["model_context_window"]),
                         ("big", "notostack", 131072))
        provider = data["model_providers"]["notostack"]
        self.assertEqual(provider["wire_api"], "responses")
        self.assertEqual(provider["base_url"], "http://127.0.0.1:4000/v1")
        self.assertEqual([provider["auth"]["command"], *provider["auth"]["args"]],
                         ["/py", "-I", "-m", "notostack.gateway_key", "--home", str(AWKWARD_HOME)])

    def test_the_hermes_plugin_is_valid_python_that_asks_for_the_key(self):
        text = hermes_plugin(AWKWARD_HOME, [model("big", "local")], "/py")
        lists = [ast.literal_eval(node) for node in ast.walk(ast.parse(text)) if isinstance(node, ast.List)]
        self.assertEqual(lists, [["/py", "-I", "-m", f"notostack.{name}", "--home", str(AWKWARD_HOME)]
                                 for name in ("gateway_key", "free_cli")])
        self.assertNotIn("sk-", text)

    def test_hermes_is_told_the_window_of_a_model_with_a_colon_in_its_name(self):
        text = hermes_plugin(AWKWARD_HOME, [model("qwen3:4b", "local", 65536), model(HELPER_MODEL, "local", 131072)], "/py")
        base = types.SimpleNamespace(ProviderProfile=type("ProviderProfile", (), {
            "__init__": lambda self, **options: None, "resolve_api_key_secret": None}))
        made = []
        with mock.patch.dict(sys.modules, {"providers": types.SimpleNamespace(register_provider=made.append), "providers.base": base}):
            exec(compile(text, "plugin", "exec"), {})
        windows = [made[0].get_model_context_length(name) for name in ("qwen3:4b", f"{HELPER_MODEL}:free", "other", None)]
        self.assertEqual(windows, [65536, 131072, None, None])

    def test_an_idle_background_hermes_is_stopped_and_a_service_or_a_busy_one_is_not(self):
        def answers(service, stop):
            replies = {("gateway", "service-status"): service, ("gateway", "stop"): stop}
            with mock.patch("notostack.agent_models._run_hermes", lambda *args: replies[args]):
                return reload_hermes()

        self.assertIn("was stopped", answers('{"installed": false}', "done"))
        self.assertIn("close every", answers('{"installed": false}', None))
        self.assertIn("close every", answers(None, "never asked"))
        self.assertIn("gateway restart", answers('{"installed": true}', "never asked"))

    def test_the_plugin_that_offers_the_models_is_valid_python_and_names_the_file(self):
        tree = ast.parse(hermes_choice(AWKWARD_HOME))
        texts = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)]
        self.assertIn(str(AWKWARD_HOME / "found_models.json"), texts)
        self.assertIn("\n", texts)

    def test_the_agent_can_choose_local_models_with_room_by_their_real_names(self):
        def found(name, tier="free", **more):
            return {"model": {"id": name, "tier": tier, **more}, "name": more.get("name"), "tools": True, "score": 5, "seconds": 2}

        with tempfile.TemporaryDirectory() as directory:
            home, names = Path(directory), {}
            (home / "found_models.json").write_text(json.dumps({"models": [
                *(found(f"f{n}", secret="zai") for n in range(12)), found("small", "local", context_tokens=8192),
                {**found("big", "local", context_tokens=65536), "name": "Qwen3.6-35B"}]}), encoding="utf-8")
            fakes = {"agent": types.ModuleType("agent"), "agent.delegation_provider": types.SimpleNamespace(DelegationProvider=object)}
            with mock.patch.dict(sys.modules, fakes):
                exec(compile(hermes_choice(home), "plugin", "exec"), names)
            choice = names["Choice"]()
            shown = choice.task_parameters({})["run_on"]["enum"]
            self.assertEqual((shown[:3], "small" in shown), (["any", "big", "f0"], False))
            self.assertIn("big (Qwen3.6-35B): 5 of 5 in the test, 2 s, provider this computer", choice.description({}))
            self.assertEqual(choice.task_parameters({})["thinking"]["enum"], ["short", "long"])
            self.assertEqual([choice.route_task(task, {}).get("reasoning_effort") for task in ({}, {"thinking": "long"})], ["low", "high"])
            save(home, {"thinking": "high"})
            with mock.patch.dict(sys.modules, fakes):
                exec(compile(hermes_choice(home), "plugin", "exec"), names)
            choice = names["Choice"]()
            self.assertNotIn("thinking", choice.task_parameters({}))
            self.assertNotIn("reasoning_effort", choice.route_task({"thinking": "long"}, {}))

    def test_hermes_is_asked_once_to_check_its_work_and_told_of_files_outside_the_project(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        home, project = Path(directory.name) / "home", Path(directory.name) / "project"
        project.mkdir()
        inside, stray = project / "a.py", Path(directory.name) / "b.py"
        inside.touch(), stray.touch()
        fakes = {"agent": types.ModuleType("agent"), "agent.delegation_provider": types.SimpleNamespace(DelegationProvider=object),
                 "agent.runtime_cwd": types.SimpleNamespace(scoped_session_cwd=lambda: str(project))}
        for is_on in (True, False):
            save(home, {"final-check": is_on, "claude-review": False})
            hooks, names = {}, {}
            ctx = mock.Mock(register_hook=lambda name, call: hooks.setdefault(name, []).append(call))
            with mock.patch.dict(sys.modules, fakes):
                exec(compile(hermes_choice(home), "plugin", "exec"), names)
                names["register"](ctx)
                self.assertEqual(sorted(hooks), ["pre_llm_call", "pre_tool_call", "pre_verify"] if is_on else ["pre_tool_call"])
                [keep_keys] = hooks["pre_tool_call"]
                self.assertEqual(keep_keys(tool_name="write_file", args={"content": f"a\n{MARK}"})["action"], "block")
                self.assertIsNone(keep_keys(tool_name="write_file", args={"content": "a"}))
                if not is_on:
                    continue
                ask, paths = names["check"], [str(inside), str(stray), str(project / "gone.py")]
                found = ask(model="notostack-auto", attempt=0, changed_paths=paths, coding=True)
                self.assertEqual(found["action"], "continue")
                self.assertIn(str(stray), found["message"])
                self.assertNotIn("a.py", found["message"])
                self.assertNotIn("outside", ask(model="notostack-auto", changed_paths=paths[:1])["message"])
                self.assertIsNone(ask(model="notostack-auto", attempt=1, changed_paths=paths))
                self.assertIsNone(ask(model="claude-opus", changed_paths=paths))


    def test_after_its_own_check_the_plugin_asks_for_a_review_until_that_says_it_was_the_last(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        home, said, asked = Path(directory.name), [], []
        fakes = {"agent": types.ModuleType("agent"), "agent.delegation_provider": types.SimpleNamespace(DelegationProvider=object),
                 "agent.runtime_cwd": types.SimpleNamespace(scoped_session_cwd=lambda: directory.name)}

        def ask(request, limit):
            asked.append(request)
            return json.loads(said.pop(0))

        for is_checked in (True, False):
            save(home, {"final-check": is_checked})
            hooks, names = {"pre_verify": []}, {}
            asked.clear()
            said[:] = ['{"message": "repair", "is_last": false}', '{"message": "repaired", "is_last": true}']
            with mock.patch.dict(sys.modules, fakes), mock.patch.dict(os.environ):
                os.environ.pop("NOTOSTACK_DELEGATED", None)
                exec(compile(hermes_choice(home), "plugin", "exec"), names)
                names["ask"] = ask
                names["register"](mock.Mock(register_hook=lambda name, call: hooks.setdefault(name, []).append(call)))
                remember = hooks["pre_llm_call"][0]

                def verify(attempt, **call):
                    """As Hermes does: every callback, one after the other. The first one that is free answers."""
                    found = [answer for answer in (one(attempt=attempt, **call) for one in hooks["pre_verify"]) if answer]
                    self.assertLess(len(found), 2)
                    return found[0] if found else None

                call = {"model": "notostack-auto", "session_id": "s", "changed_paths": ["a.py"]}
                remember(session_id="s", user_message="build it")
                messages = [(verify(attempt=n, **call) or {}).get("message") for n in range(is_checked, 3 + is_checked)]
                self.assertEqual(messages, ["repair", "repaired", None])
                self.assertEqual([item["step"] for item in asked], [0, 1])
                self.assertEqual((asked[0]["task"], asked[0]["files"]), ("build it", ["a.py"]))
                said[:] = ["not json"]
                remember(session_id="s", user_message="more")
                self.assertIsNone(verify(attempt=is_checked, **call))
                os.environ["NOTOSTACK_DELEGATED"] = "1"
                hooks.clear()
                names["register"](mock.Mock(register_hook=lambda name, call: hooks.setdefault(name, []).append(call)))
                self.assertEqual((sorted(hooks), len(asked)), (["pre_tool_call"], 3), "whoever handed a task over checks it")


    def test_a_review_ends_when_the_user_stops_hermes_or_the_time_is_over(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        agent = types.SimpleNamespace(_interrupt_requested=False)
        fakes = {"agent": types.ModuleType("agent"), "agent.delegation_provider": types.SimpleNamespace(DelegationProvider=object),
                 "agent.subagent_lifecycle": types.SimpleNamespace(get_active_subagent_parent=lambda: agent)}
        stand_in = Path(directory.name) / "python.py"
        stand_in.write_text("import sys\nif 'answer' in sys.stdin.readline(): print('{}')\nelse: sys.stdin.read()\n")
        text = hermes_choice(Path(directory.name)).replace(json.dumps(sys.executable) + ', "-I", "-m", "notostack.reviews"',
                                                          json.dumps(sys.executable) + ", " + json.dumps(str(stand_in)))
        names = {}
        with mock.patch.dict(sys.modules, fakes):
            exec(compile(text, "plugin", "exec"), names)
            self.assertEqual(names["ask"]("answer", 20), {})
            self.assertIsNone(names["ask"]("wait", 0.2))
            agent._interrupt_requested = True
            started = time.monotonic()
            self.assertIsNone(names["ask"]("wait", 20))
            self.assertLess(time.monotonic() - started, 10)


class HermesPluginTests(unittest.TestCase):
    """The generated plugin, run beside a stand-in for the few Hermes names it uses."""

    def load(self, profile, session_cwd="", **modules):
        def run(command, cwd, **options):
            self.asked.append(cwd)
            return subprocess.CompletedProcess(command, 0, f"key for {cwd}\n", "")

        self.asked, registered = [], []
        fakes = {
            "providers": types.SimpleNamespace(register_provider=registered.append),
            "providers.base": types.SimpleNamespace(ProviderProfile=profile),
            "agent": types.ModuleType("agent"), "hermes_cli": mock.Mock(__path__=[]),
            "agent.runtime_cwd": types.SimpleNamespace(scoped_session_cwd=lambda: session_cwd), **modules}
        for patch in (mock.patch.dict(sys.modules, fakes), mock.patch.dict(os.environ), mock.patch("subprocess.run", run)):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("NOTOSTACK_GATEWAY_KEY", None)
        exec(compile(hermes_plugin(Path("/h"), [model("big", "local", 65536)], "/py"), "plugin", "exec"), {})
        return registered[0]

    class OldProfile:
        def __init__(self, **fields):
            self.fields = fields

    class NewProfile(OldProfile):
        def resolve_api_key_secret(self):
            return None

    def test_a_shared_hermes_gets_the_key_of_each_sessions_project(self):
        plugin = self.load(self.NewProfile, "/work/a")
        self.assertEqual(self.asked, [])
        self.assertNotIn("NOTOSTACK_GATEWAY_KEY", os.environ)
        self.assertEqual(plugin.resolve_api_key_secret(), ("key for /work/a", "notostack"))

    def test_hermes_is_told_the_window_of_each_model(self):
        plugin = self.load(self.NewProfile)
        self.assertEqual((plugin.get_model_context_length("big"), plugin.get_model_context_length("x")),
                         (65536, None))

    def test_a_session_without_a_known_project_gets_the_key_of_no_project(self):
        self.assertEqual(self.load(self.NewProfile).resolve_api_key_secret()[0], f"key for {os.path.abspath(os.sep)}")
        plugin = self.load(self.NewProfile, **{"agent.runtime_cwd": None})
        self.assertEqual(plugin.resolve_api_key_secret()[0], f"key for {os.path.abspath(os.sep)}")

    def test_an_older_hermes_gets_the_key_of_the_directory_it_was_started_in(self):
        self.load(self.OldProfile)
        self.assertEqual((self.asked, os.environ["NOTOSTACK_GATEWAY_KEY"]), ([None], "key for None"))

    def test_a_shared_hermes_that_asks_for_no_key_gets_the_key_of_no_project(self):
        startup = types.ModuleType("startup")
        startup.__spec__ = mock.Mock()
        self.load(self.OldProfile, **{"hermes_cli.gateway_chat_startup": startup})
        self.assertEqual(self.asked, [os.path.abspath(os.sep)])


class ItemSandbox(AgentSandbox):
    def setUp(self):
        super().setUp()
        OFFERS_GATEWAY.start()
        self.addCleanup(OFFERS_GATEWAY.stop)

    def catalog(self, *models):
        self.home.mkdir(exist_ok=True)
        (self.home / "models.json").write_text(json.dumps(models), encoding="utf-8")


class AgentModelsItemTests(ItemSandbox):
    ONLY = ("--only", "agent-models")

    def setUp(self):
        super().setUp()
        self.with_codex()
        self.with_hermes()
        (self.codex / "config.toml").write_bytes(b"model = 'mine'  # keep\r\n")
        self.catalog(SMALL, FREE, BIG, HAIKU)

    def test_the_round_trip_restores_every_file(self):
        before = self.snapshot()
        self.assertIn("close every open Hermes window", self.install(*self.ONLY))
        self.assertIn('model = "notostack-auto"', (self.codex / CODEX_PROFILE).read_text(encoding="utf-8"))
        self.assertIn('"big"', (self.hermes / HERMES_PLUGIN / "__init__.py").read_text(encoding="utf-8"))
        cache = self.hermes / HERMES_PLUGIN / "__pycache__"
        cache.mkdir()
        (cache / "x.pyc").write_bytes(b"")
        self.uninstall()
        self.assertEqual(self.snapshot(), before)

    def test_an_installed_gateway_is_started_and_a_failure_keeps_the_rest(self):
        with mock.patch("notostack.setup_cli.gateway.is_supported", lambda: True), \
                mock.patch("notostack.setup_cli.is_outdated", lambda home: True), \
                mock.patch("notostack.setup_cli.bring_up", return_value="started the gateway") as bring_up:
            self.assertIn("will be started", self.run_cli("install", "--dry-run", *self.ONLY)[1])
            bring_up.assert_not_called()
            for _ in range(2):  # the second time only the gateway is outdated
                self.assertIn("applied: started the gateway", self.install(*self.ONLY))
            self.uninstall()
            bring_up.side_effect = GatewayError("port 4000 is in use")
            code, _, err = self.run_cli("install", "--yes", *self.ONLY)
        self.assertEqual(code, 0)
        self.assertIn("port 4000 is in use", err)
        self.assertTrue((self.codex / CODEX_PROFILE).exists())

    def check_models(self):
        with mock.patch("notostack.models_cli.run_check", return_value=1), mock.patch("notostack.models_cli.run_local_check", return_value=0):
            return self.run_cli("models", "--check")

    def test_a_model_check_brings_the_new_list_to_the_agents(self):
        plugin = self.hermes / HERMES_PLUGIN / "__init__.py"
        self.catalog(SMALL, FREE)
        self.assertEqual(self.check_models()[0], 0)
        self.assertFalse(plugin.exists(), "only where the item is installed")
        self.install(*self.ONLY)
        self.assertNotIn('"big"', plugin.read_text(encoding="utf-8"))
        self.catalog(SMALL, FREE, BIG)
        code, _, err = self.check_models()
        self.assertEqual((code, "applied: agent-models (Hermes" in err), (0, True), err)
        self.assertIn('"big"', plugin.read_text(encoding="utf-8"))
        self.assertNotIn("applied", self.check_models()[2], "nothing changed since")

    def test_a_model_check_counts_even_when_an_agent_cannot_get_the_new_list(self):
        with mock.patch("notostack.setup_cli.refresh_agent_models", side_effect=OSError("read-only")):
            code, _, err = self.check_models()
        self.assertEqual((code, "still have their old list" in err), (0, True), err)

    def test_uninstall_keeps_another_provider_plugin(self):
        other = self.hermes / HERMES_PLUGIN.parent / "mine" / "plugin.yaml"
        other.parent.mkdir(parents=True)
        other.write_text("name: mine\n", encoding="utf-8")
        before = self.snapshot()
        self.install(*self.ONLY)
        self.uninstall()
        self.assertEqual(self.snapshot(), before)

    def test_a_second_install_does_nothing_and_a_new_model_is_picked_up(self):
        self.install(*self.ONLY)
        before = self.snapshot()
        self.install(*self.ONLY)
        self.assertEqual(self.snapshot(), before)
        self.catalog(FREE, HAIKU)
        self.install()  # chosen once, so a plain --yes keeps it up to date
        self.assertIn('model = "notostack-free"', (self.codex / CODEX_PROFILE).read_text(encoding="utf-8"))

    def test_a_plain_yes_does_not_add_it(self):
        self.install()
        self.assertFalse((self.codex / CODEX_PROFILE).exists())

    def test_a_file_that_is_not_ours_stops_it(self):
        (self.codex / CODEX_PROFILE).write_text("mine\n", encoding="utf-8")
        before = self.snapshot()
        code, _, err = self.run_cli("install", "--yes", *self.ONLY)
        self.assertEqual((code, self.snapshot()), (1, before))
        self.assertIn("not notostack's", err)

    def test_a_catalog_without_a_fitting_model_says_what_to_do(self):
        self.catalog(SMALL, HAIKU)
        code, _, err = self.run_cli("install", "--yes", *self.ONLY)
        self.assertEqual(code, 1)
        self.assertIn("notostack keys", err)

    def test_windows_has_no_gateway_to_connect_to(self):
        with mock.patch("notostack.setup_cli.GATEWAY_SUPPORTED", False):
            code, _, err = self.run_cli("install", "--yes", *self.ONLY)
        self.assertEqual(code, 1)
        self.assertIn("Windows", err)


class CooperationItemTests(ItemSandbox):
    ONLY = ("--only", "cooperate")

    def test_both_agents_get_a_block_and_uninstall_restores_the_files(self):
        self.with_hermes()
        self.rules.write_bytes(b"mine\r\n")
        before = self.snapshot()
        self.install(*self.ONLY)
        self.assertIn("--to hermes", self.rules.read_text(encoding="utf-8"))
        self.assertIn("--to claude-code", (self.hermes / "SOUL.md").read_text(encoding="utf-8"))
        self.assertEqual({block.block_id for block in read_manifest(self.home).blocks}, {"cooperation"})
        self.uninstall()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual((self.hermes / "SOUL.md").read_bytes(), SOUL.encode("utf-8"))

    def test_it_sits_beside_the_rules_block(self):
        self.with_hermes()
        before = self.snapshot()
        self.install("--agent", "claude-code", "--agent", "hermes")
        self.install(*self.ONLY)
        text = (self.hermes / "SOUL.md").read_text(encoding="utf-8")
        self.assertTrue(":begin routing" in text and ":begin cooperation" in text)
        installed = self.snapshot()
        self.install()
        self.assertEqual(self.snapshot(), installed)
        self.uninstall()
        self.assertEqual(self.snapshot(), before)

    def test_a_plain_yes_does_not_add_it(self):
        self.with_hermes()
        self.install("--agent", "claude-code", "--agent", "hermes")
        self.assertNotIn("delegate", self.rules.read_text(encoding="utf-8"))

    def test_it_needs_both_agents(self):
        before = self.snapshot()
        self.assertEqual(self.run_cli("install", "--yes", *self.ONLY)[0], 1)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
