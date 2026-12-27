"""`notostack keys`: with a stand-in key store and gateway, and no network."""

import json
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from notostack.adapters import AdapterError, Completion
from notostack.catalog import CatalogError, load_models
from notostack.free_tier import allow_project, is_allowed
from notostack.gateway import Status
from notostack.keys_cli import add_model, load_free_providers
from notostack.manifest import read_manifest
from test_setup import Sandbox

KEY = "sk-typed-by-the-user"


class KeysTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.typed, self.sent, self.failing = [], [], set()
        self.project = self.root / "project"
        self.project.mkdir()
        self.running = False
        for name, value in {
            "gateway.is_supported": lambda: True, "gateway.is_installed": lambda home: True,
            "gateway.status": lambda home: Status(self.running, self.running, None, None),
            "gateway.start": self.start, "gateway.stop": lambda home: self.sent.append("stop"),
            "run_check": lambda ctx, home: self.sent.append("check"),
            "choose_options": lambda home, profile, port: (profile or "laptop", port),
        }.items():
            patch = mock.patch(f"notostack.keys_cli.{name}", value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch("notostack.free_cli.current_project", lambda: self.project)
        patch.start()
        self.addCleanup(patch.stop)

    def start(self, home, catalog, profile, read, local_port=None):
        self.sent.append((profile, local_port, read("zai")))

    def ask_model(self, model, prompt):
        self.sent.append(model)
        if model in self.failing:
            raise AdapterError("HTTP 401")
        return Completion("ok", model, 7)

    def context(self, tty=False, answers=()):
        typed = iter(self.typed)
        return replace(super().context(tty, answers), read_secret=lambda prompt: next(typed),
                       adapters=lambda home: {"litellm": self.ask_model}, epoch=lambda: 1000.0)

    def keys(self, *answers, args=()):
        return self.run_cli("keys", *args, tty=True, answers=answers)

    def test_the_list_needs_no_terminal_and_writes_nothing(self):
        before = self.snapshot()
        code, out, _ = self.run_cli("keys", "--list")
        self.assertEqual((code, self.snapshot()), (0, before))
        for provider in load_free_providers(self.home):
            self.assertIn(provider.key_url, out)
            self.assertIn(provider.data_note, out)

    def test_without_a_terminal_it_changes_nothing(self):
        self.assertEqual(self.run_cli("keys")[0], 1)
        self.assertFalse(self.home.exists())

    def test_a_key_a_model_a_project_and_a_test(self):
        self.typed = [f" {KEY}\n"]
        code, out, err = self.keys("1", "y", "y", "y", args=("--profile", "pc", "--local-port", "8234"))
        self.assertEqual(code, 0, err)
        self.assertNotIn(KEY, out + err)
        self.assertEqual([secret.name for secret in read_manifest(self.home).secrets], ["zai"])
        self.assertIn("zai-glm-4.7-flash", [model.id for model in load_models(self.home)])
        self.assertTrue(is_allowed(self.home, self.project, self.fail))
        self.assertEqual(self.sent, ["check", ("pc", 8234, KEY), "zai-glm-4.7-flash"])
        self.assertIn("works (7 tokens)", out)
        self.assertNotIn(KEY.encode(), b"".join(p.read_bytes() for p in self.home.rglob("*") if p.is_file()))

    def test_every_no_is_respected(self):
        self.typed = [KEY]
        code, out, _ = self.keys("1", "", "", "")
        self.assertEqual((code, self.sent), (0, []))
        self.assertFalse(is_allowed(self.home, self.project, self.fail))
        self.assertIn("gateway start --profile laptop", out)

    def test_an_empty_key_skips_the_provider_or_keeps_the_stored_key(self):
        self.typed = [""]
        code, out, _ = self.keys("1")
        self.assertEqual((code, self.home.joinpath("models.json").exists()), (0, False))
        self.assertIn("nothing was added", out)
        self.typed = [KEY]
        self.keys("1", "y", "", "")
        self.typed = [""]
        self.assertEqual(self.keys("1", "", "y")[0], 0)
        self.assertEqual(self.sent, [("laptop", None, KEY), "zai-glm-4.7-flash"])

    def test_a_running_gateway_is_restarted_to_get_the_new_key(self):
        self.running, self.typed = True, [KEY]
        self.assertIn("restarts", self.keys("1", "", "", "y")[1])
        self.assertEqual(self.sent[0], "stop")

    def test_a_failed_test_is_a_failure_that_says_where_to_look(self):
        self.failing, self.typed = {"zai-glm-4.7-flash"}, [KEY]
        code, out, _ = self.keys("1", "", "", "y")
        self.assertEqual(code, 1)
        self.assertIn("zai-glm-4.7-flash: failed: HTTP 401", out)
        self.assertIn("proxy.log", out)

    def test_the_test_flag_tries_every_free_model_and_asks_nothing(self):
        self.assertIn("no free model", self.run_cli("keys", "--test")[2])
        for provider in load_free_providers(self.home)[:2]:
            add_model(self.home, provider.models[0])
        self.assertIn("does not run", self.run_cli("keys", "--test")[2])
        self.running, self.failing = True, {"zai-glm-4.7-flash"}
        code, out, _ = self.run_cli("keys", "--test")
        self.assertEqual((code, len(self.sent)), (1, 2))
        self.assertIn("nvidia-nemotron-3.5-super-vl-120b-a12b: works", out)

    def test_end_of_input_keeps_what_was_added(self):
        self.typed = [KEY]
        with mock.patch("notostack.keys_cli.ask_once", side_effect=EOFError):
            self.assertEqual(self.keys("1")[0], 1)
        self.assertEqual([secret.name for secret in read_manifest(self.home).secrets], ["zai"])


class CatalogTests(Sandbox):
    def test_every_shipped_provider_fits_an_empty_catalog(self):
        providers = load_free_providers(self.home)
        models = [model for provider in providers for model in provider.models]
        self.assertEqual([add_model(self.home, model) for model in models], [True] * len(models))
        self.assertEqual(add_model(self.home, models[0]), False)
        self.assertTrue({model["id"] for model in models} <= {m.id for m in load_models(self.home)})

    def test_the_users_own_entries_stay(self):
        self.home.mkdir()
        mine = {"id": "mine", "tier": "local", "provider": "ollama", "context_tokens": 9}
        (self.home / "models.json").write_text(json.dumps([mine]), encoding="utf-8")
        add_model(self.home, load_free_providers(self.home)[0].models[0])
        entries = json.loads((self.home / "models.json").read_text(encoding="utf-8"))
        self.assertEqual((entries[0], len(entries)), (mine, 2))

    def test_a_provider_that_is_not_a_free_gateway_model_is_refused(self):
        good = load_free_providers(self.home)[0]
        self.home.mkdir()
        for change in ({"tier": "local"}, {"secret": "other"}, {"provider": "ollama", "secret": None}):
            entry = {**good.__dict__, "models": [good.models[0], {**good.models[0], "id": "second", **change}]}
            (self.home / "free_providers.json").write_text(json.dumps([entry]), encoding="utf-8")
            with self.subTest(change=change), self.assertRaises(CatalogError):
                load_free_providers(self.home)

    def test_a_list_with_one_model_per_provider_still_works(self):
        good = load_free_providers(self.home)[0]
        self.home.mkdir()
        entry = {**{k: v for k, v in good.__dict__.items() if k != "models"}, "model": good.models[0]}
        (self.home / "free_providers.json").write_text(json.dumps([entry]), encoding="utf-8")
        self.assertEqual(load_free_providers(self.home)[0].models, (good.models[0],))


class AllowProjectTests(Sandbox):
    def test_it_adds_to_the_list_and_refuses_a_broken_file(self):
        one, two = self.root / "one", self.root / "two"
        allow_project(self.home, one)
        allow_project(self.home, two)
        self.assertTrue(all(is_allowed(self.home, path, self.fail) for path in (one, two)))
        self.assertFalse(is_allowed(self.home, self.root, self.fail))
        path = Path(self.home, "free_tier.json")
        path.write_text('{"allowed_projects": "x"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            allow_project(self.home, one)
        self.assertEqual(path.read_text(encoding="utf-8"), '{"allowed_projects": "x"}')


if __name__ == "__main__":
    unittest.main()
