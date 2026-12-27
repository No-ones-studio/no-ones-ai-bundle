"""The settings: the file, the command, the screen, and what a change does to the installed pieces."""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from notostack import agent_models, free_models, gateway, handoff, settings
from notostack.agents import AGENTS, HERMES
from notostack.catalog import is_light, is_small, load_models
from notostack.settings import DEFAULTS, SETTINGS, SettingsError
from test_setup import OFFERS_GATEWAY, Sandbox

MODELS = [
    {"id": "home", "tier": "local", "provider": "litellm", "context_tokens": 65536},
    {"id": "free", "tier": "free", "provider": "litellm", "context_tokens": 128000},
]


class SettingsSandbox(Sandbox):
    uses_settings = True

    def models(self, entries=MODELS):
        self.home.mkdir(exist_ok=True)
        (self.home / "models.json").write_text(json.dumps(entries), encoding="utf-8")

    def values(self):
        return settings.read(self.home)

    def stored(self):
        path = self.home / settings.SETTINGS_FILENAME
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


class FileTests(SettingsSandbox):
    def test_every_default_passes_its_own_check(self):
        for setting in SETTINGS:
            with self.subTest(setting.name):
                self.assertEqual(settings.check(setting.name, setting.default), setting.default)
                typed = settings.text(setting.name, setting.default)
                self.assertEqual(settings.check(setting.name, typed), setting.default)

    def test_only_what_differs_is_stored(self):
        self.assertEqual(settings.save(self.home, {"compact-at": "200,000", "lead": "local-first"})["compact-at"], 200000)
        self.assertEqual(self.stored(), {"compact-at": 200000, "lead": "local-first"})
        settings.save(self.home, {"compact-at": 300000, "lead": None})
        self.assertIsNone(self.stored())

    def test_wrong_values_are_refused_and_nothing_is_written(self):
        for name, value in (("compact-at", "9"), ("compact-at", True), ("handoff-at", 100), ("spread", "maybe"),
                            ("local-server", "vllm"), ("lead", ""), ("lead", 'a"b'), ("local-check", "a 'b"), ("nope", 1)):
            with self.subTest(name=name, value=value), self.assertRaises(SettingsError):
                settings.save(self.home, {"idle-minutes": 30, name: value})
        self.assertIsNone(self.stored())

    def test_a_broken_file_is_named_in_the_error(self):
        self.home.mkdir()
        for text in ("", "[]", '{"lead": 5}', '{"unknown": 1}'):
            (self.home / settings.SETTINGS_FILENAME).write_text(text, encoding="utf-8")
            with self.subTest(text), self.assertRaisesRegex(SettingsError, "settings.json"):
                self.values()

    def test_the_description_is_json_and_marks_what_runs_a_command(self):
        listed = {entry["name"]: entry for entry in json.loads(json.dumps(settings.describe(self.home)))}
        self.assertEqual(set(listed), set(DEFAULTS))
        self.assertEqual([name for name, entry in listed.items() if entry["runs_a_command"]], ["local-check"])


class CatalogTests(SettingsSandbox):
    def test_a_local_model_is_added_and_others_are_skipped(self):
        self.models()
        settings.save(self.home, {"local-model": "qwen:32b", "local-context": 131072, "skip-models": "free"})
        self.assertEqual([(m.id, m.tier, m.context_tokens) for m in load_models(self.home)],
                         [("home", "local", 65536), ("qwen:32b", "local", 131072)])
        settings.save(self.home, {"local-model": "home"})
        self.assertEqual([m.id for m in load_models(self.home)], ["home"], "the entry in models.json wins")

    def test_the_size_in_a_name(self):
        small = ["lfm-3-1.7b", "gemma-3-4b-it", "nemotron-3.5-bolt-e4b"]
        self.assertEqual([name for name in (*small, "nemotron-30b-a3b", "gemma-4-31b-it", "glm-5.3") if is_small(name)], small)

    def test_the_quick_edition_in_a_name(self):
        light = ["glm-4.5-flash", "inkling-2-mini", "nano-omni"]
        self.assertEqual([name for name in (*light, "nemotron-3.5-lightning-30b-a3b", "glm-5.3", "minimax-m2") if is_light(name)], light)

    def test_ollama_is_asked_for_the_window(self):
        self.models()
        entry = gateway.render_config(load_models(self.home), "laptop", set()).config["model_list"][0]
        self.assertEqual(entry["litellm_params"]["num_ctx"], 65536)

    def test_the_rules_decide_which_models_stand_behind_the_default(self):
        self.models()
        catalog = load_models(self.home)
        found = {rule: gateway.auto_model(catalog, rule) for rule in ("free-first", "free-only", "local-only", "home")}
        self.assertEqual({rule: (m.tier, m.context_tokens) for rule, m in found.items()}, {
            "free-first": ("local", 65536), "free-only": ("free", 128000), "local-only": ("local", 65536), "home": ("local", 65536)})
        self.assertIsNone(gateway.auto_model(catalog[:1]))
        self.assertIsNone(gateway.auto_model((catalog[1], catalog[1]), "local-only"))


class CommandTests(SettingsSandbox):
    def test_change_show_and_reset(self):
        code, out, _ = self.run_cli("settings", "idle-minutes", "30")
        self.assertEqual((code, self.values()["idle-minutes"]), (0, 30))
        self.assertIn("idle-minutes: 50 -> 30", out)
        self.assertIn("(yours)", self.run_cli("settings", "idle-minutes")[1])
        self.assertIn("(default: 50)", self.run_cli("settings")[1])
        self.assertIn("nothing changed", self.run_cli("settings", "idle-minutes", "30")[1])
        self.run_cli("settings", "--reset")
        self.assertIsNone(self.stored())

    def test_a_wrong_value_is_an_error(self):
        code, _, err = self.run_cli("settings", "idle-minutes", "90")
        self.assertEqual((code, self.stored()), (1, None))
        self.assertIn("from 1 to 55", err)

    def test_json_lists_everything(self):
        self.assertEqual(len(json.loads(self.run_cli("settings", "--json")[1])), len(SETTINGS))

    def test_a_setting_that_cannot_work_gets_a_warning(self):
        self.models(MODELS[1:])
        self.assertIn("there is no model 'gone'", self.run_cli("settings", "lead", "gone")[2])

    def test_the_screen_changes_what_is_picked_until_enter(self):
        self.models()
        code, out, _ = self.run_cli("settings", tty=True, answers=("2", "4", "99", "1", "", ""))
        self.assertEqual((code, self.stored()), (0, {"helpers": "local-only"}))
        self.assertIn("helpers: local-first -> local-only", out)

    def test_the_details_are_behind_one_more_number(self):
        shown = [setting for setting in SETTINGS if not setting.is_advanced]
        place = [setting.name for setting in SETTINGS].index("rest-seconds") + 1
        self.run_cli("settings", tty=True, answers=(str(len(shown) + 1), str(place), "x", "60", ""))
        self.assertEqual(self.stored(), {"rest-seconds": 60})

    def test_a_named_model_can_lead_and_a_local_leader_can_be_tested_first(self):
        self.models()
        tested = free_models.Tested("local", "home", 200, 9.0, True, 2)
        with mock.patch("notostack.settings_cli.test_local", return_value=tested) as test:
            _, out, _ = self.run_cli("settings", tty=True, answers=("1", "5", "y", ""))
        self.assertEqual((self.stored(), test.call_count), ({"lead": "home"}, 1))
        self.assertIn("home: 2 of 5 right in 9 s", out)
        self.assertIn("weak for leading", out)


@OFFERS_GATEWAY
class InstallTests(SettingsSandbox):
    def test_the_screen_is_part_of_the_install_and_a_no_undoes_it(self):
        change = ("7", "200000", "")  # compact-at: the seventh of the ones that are not details
        with mock.patch("notostack.handoff.has_claude_command", lambda: True), \
                mock.patch("notostack.handoff.shutil.which", lambda name: name), \
                mock.patch("notostack.setup_cli.MODELS_ITEM", "agent-models"):
            names = [s.name for s in SETTINGS if not s.is_advanced and s.group in (settings.SESSIONS, settings.LIMITS)]
            change = (str(names.index("compact-at") + 1), "200000", "")
            code, out, _ = self.run_cli("install", "--accept-license", "auto-handoff", tty=True, answers=("", *change, "n"))
        self.assertEqual((code, self.stored()), (1, None))
        self.assertIn("setting compact-at: 300000 -> 200000", out)
        self.assertIn("set autoCompactWindow to 200000", out)

    def test_set_works_without_a_terminal_and_a_dry_run_keeps_nothing(self):
        self.assertIn("setting lead: free-first -> local-first", self.install("--set", "lead=local-first", "--dry-run"))
        self.assertIsNone(self.stored())
        self.install("--set", "lead=local-first", "--set", "idle-minutes=40")
        self.assertEqual(self.stored(), {"lead": "local-first", "idle-minutes": 40})
        code, _, err = self.run_cli("install", "--yes", "--set", "lead")
        self.assertEqual((code, "NAME=VALUE" in err), (1, True))

    def test_a_computer_with_only_a_local_model_is_asked_about_it_first(self):
        AGENTS[HERMES].root().mkdir(parents=True)
        with mock.patch("notostack.settings_cli.local_models", lambda port: ["qwen:32b", "tiny"]):
            _, out, _ = self.run_cli("install", "--agent", "hermes", "--dry-run", tty=True)
            self.assertNotIn("serves local models", out, "a dry run asks nothing")
            _, out, _ = self.run_cli("install", "--agent", "hermes", tty=True, answers=("2", "131072", "", "", "n"))
        self.assertIn("serves local models", out)
        self.assertIn("gateway models for Codex", out)
        self.assertIsNone(self.stored(), "nothing was applied")


class ApplyTests(SettingsSandbox):
    """What a change does to an installed handoff and to the agents' files."""

    def setUp(self):
        super().setUp()
        self.calls = []
        patch = mock.patch("notostack.handoff.shutil.which", lambda name: name)
        patch.start()
        self.addCleanup(patch.stop)

    def context(self, tty=False, answers=()):
        from dataclasses import replace
        return replace(super().context(tty, answers), claude_run=lambda args: self.calls.append(" ".join(args[2:])))

    def test_the_handoff_follows_and_uninstall_still_finds_its_value(self):
        self.install("--only", "handoff", "--accept-license", "auto-handoff", "--set", "idle-minutes=30")
        self.assertIn("install auto-handoff@notostack --config minutes=30", self.calls)
        self.assertIn("install handoff-move@notostack", self.calls)
        self.calls.clear()
        self.run_cli("settings", "compact-at", "200000")
        self.assertEqual((json.loads(self.settings.read_text())[handoff.WINDOW_KEY], self.calls), (200000, []))
        self.run_cli("settings", "handoff-at", "150000")
        self.assertEqual(self.calls, ["install handoff-move@notostack --config context_tokens=150000"])
        self.uninstall()
        self.assertNotIn(handoff.WINDOW_KEY, json.loads(self.settings.read_text()))

    def test_a_window_the_user_changed_in_claude_code_stays(self):
        self.install("--only", "handoff", "--accept-license", "auto-handoff")
        self.settings.write_text(json.dumps({handoff.WINDOW_KEY: 500000}), encoding="utf-8")
        out = self.run_cli("settings", "compact-at", "200000")[1]
        self.assertEqual(json.loads(self.settings.read_text())[handoff.WINDOW_KEY], 500000)
        self.assertIn("not changed: autoCompactWindow", out)

    def test_a_plugin_of_the_users_own_is_left_alone_and_that_is_said(self):
        self.settings.write_text(json.dumps({"enabledPlugins": {"auto-handoff@mine": True}}), encoding="utf-8")
        self.assertIn("waits until you install", self.run_cli("settings", "idle-minutes", "45")[1])
        self.install("--only", "handoff", "--accept-license", "auto-handoff")
        self.calls.clear()
        out = self.run_cli("settings", "idle-minutes", "40")[1]
        self.assertIn("not changed: auto-handoff is your own copy", out)
        self.assertEqual(self.calls, [])

    @OFFERS_GATEWAY
    def test_the_agents_files_follow(self):
        self.models()
        codex = self.root / ".codex"
        codex.mkdir()
        self.install("--only", "agent-models", "--agent", "codex")
        self.run_cli("settings", "gateway-port", "4100")
        self.assertIn("http://127.0.0.1:4100/v1", (codex / agent_models.CODEX_PROFILE).read_text(encoding="utf-8"))


class LocalTestTests(unittest.TestCase):
    def test_a_local_model_gets_the_questions_and_an_endless_answer_is_left(self):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200)
                self.end_headers()
                if asked["model"] == "endless":
                    try:
                        while True:
                            self.wfile.write(b" ")
                            self.wfile.flush()
                            threading.Event().wait(0.01)
                    except OSError:
                        return
                call = {"name": "save_answers", "arguments": json.dumps({"numbers": [30, -1, 1, 12, 0]})}
                self.wfile.write(json.dumps({"choices": [{"message": {"tool_calls": [{"function": call}]}}]}).encode())

            def log_message(self, *_):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        found = free_models.test_local(server.server_port, "home")
        self.assertEqual((found.has_tools, found.score), (True, 4))
        with mock.patch.object(free_models, "LOCAL_SECONDS", 0.2):
            found = free_models.test_local(server.server_port, "endless")
        self.assertEqual((found.status, found.has_tools), (0, False))


if __name__ == "__main__":
    unittest.main()
