"""What the settings page does besides the settings: API keys, projects and add-ons."""

import io
import json
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from unittest import mock

from notostack import addons, free_tier, page_actions
from notostack.adapters import AdapterError, Completion
from notostack.catalog import load_models
from notostack.free_cli import receivers
from notostack.gateway import GatewayError, Status
from notostack.manifest import read_manifest
from notostack.secretstore import get_secret, set_secret
from test_setup import Sandbox

KEY = "abc-secret-123"


class PageSandbox(Sandbox):
    def setUp(self):
        super().setUp()
        self.project = self.root / "work" / "app"
        (self.project / ".git").mkdir(parents=True)
        self.ctx = self.context()

    def key(self, name):
        return next(key for key in page_actions.keys_view(self.home) if key["name"] == name)


class KeyTests(PageSandbox):
    def setUp(self):
        super().setUp()
        self.did, self.running, self.problem = [], True, None
        for name, value in {
            "gateway.is_supported": lambda: True, "gateway.is_installed": lambda home: True, "gateway.stop": self.stop,
            "gateway.status": lambda home: Status(self.running, self.running, None, None), "bring_up": self.bring_up,
        }.items():
            patch = mock.patch(f"notostack.page_actions.{name}", value)
            patch.start()
            self.addCleanup(patch.stop)

    def stop(self, home):
        self.did.append("stop")
        return self.running

    def bring_up(self, home, open_secrets):
        self.did.append("start")
        if self.problem:
            raise GatewayError(self.problem)
        return "started the gateway" if any(key["is_stored"] for key in page_actions.keys_view(home)) else None

    def test_a_key_is_stored_with_its_models_and_the_gateway_starts_again(self):
        self.assertFalse(self.key("zai")["is_stored"])
        self.assertEqual(page_actions.store_key(self.ctx, "zai", f" {KEY}\n"), ["started the gateway"])
        self.assertTrue(self.key("zai")["is_stored"])
        self.assertEqual(get_secret(self.ctx.secret_store(self.home), "zai"), KEY)
        self.assertIn(self.key("zai")["models"][0], [model.id for model in load_models(self.home)])
        self.assertEqual(self.did, ["stop", "start"])
        self.assertNotIn(KEY, json.dumps(page_actions.keys_view(self.home)))
        for path in self.home.rglob("*"):
            self.assertFalse(path.is_file() and KEY.encode() in path.read_bytes(), path)

    def test_what_is_no_key_or_no_provider_is_refused(self):
        for name, value in (("zai", ""), ("zai", "two words"), ("zai", "a\nb"), ("zai", "é"), ("zai", "x" * 2000), ("nobody", KEY)):
            with self.subTest(name=name, value=value[:10]), self.assertRaises(ValueError):
                page_actions.store_key(self.ctx, name, value)
        self.assertEqual((read_manifest(self.home).secrets, self.did), ((), []))

    def test_a_key_stays_stored_when_the_gateway_does_not_start(self):
        self.problem = "port taken"
        with self.assertRaisesRegex(GatewayError, "port taken"):
            page_actions.store_key(self.ctx, "zai", KEY)
        self.assertTrue(self.key("zai")["is_stored"])

    def test_the_gateway_does_not_go_on_with_a_removed_key(self):
        page_actions.store_key(self.ctx, "zai", KEY)
        self.did.clear()
        self.assertEqual(page_actions.remove_key(self.ctx, "zai"), ["stopped the gateway: it has no models left"])
        self.assertEqual(self.did, ["stop", "start"])
        self.assertFalse(self.key("zai")["is_stored"])

    def test_a_key_without_a_provider_is_listed_and_can_be_removed(self):
        page_actions.store_key(self.ctx, "zai", KEY)
        set_secret(self.ctx.secret_store(self.home), "sambanova", KEY)
        self.assertEqual(page_actions.other_keys(self.home), ["sambanova"])
        page_actions.remove_key(self.ctx, "sambanova")
        self.assertEqual(page_actions.other_keys(self.home), [])
        self.assertTrue(self.key("zai")["is_stored"])

    def test_a_missing_package_is_said_before_a_key_is_typed(self):
        with mock.patch("notostack.page_actions.find_spec", lambda name: None):
            self.assertIn("install.sh", page_actions.keys_problem())
        with mock.patch("notostack.page_actions.find_spec", lambda name: object()):
            self.assertIsNone(page_actions.keys_problem())

    def test_the_test_says_which_model_failed(self):
        page_actions.store_key(self.ctx, "zai", KEY)
        for problem in (None, "HTTP 401"):
            def ask(model, prompt):
                if problem:
                    raise AdapterError(problem)
                return Completion("ok", model, 7)

            ctx = replace(self.ctx, adapters=lambda home: {"litellm": ask}, epoch=lambda: 1000.0)
            self.assertEqual(page_actions.test_key(ctx, "zai"), [{"model": self.key("zai")["models"][0], "problem": problem}])
        self.running = False
        with self.assertRaisesRegex(ValueError, "does not run"):
            page_actions.test_key(self.ctx, "zai")


class ProjectTests(PageSandbox):
    def view(self, seen=()):
        return {entry["path"]: entry for entry in page_actions.projects_view(self.home, seen)["projects"]}

    def answer(self, folder, answer, shown=None):
        page_actions.answer_project(self.home, str(folder), answer, receivers(self.home) if shown is None else shown)

    def is_allowed(self):
        return free_tier.is_allowed(self.home, self.project, lambda _: None)

    def test_a_folder_where_an_agent_worked_is_listed_and_still_off(self):
        inside = self.project / "src"
        inside.mkdir()
        found = self.view([str(inside), str(self.root / "gone"), str(self.root), "relative"])
        self.assertEqual(list(found), [str(self.project)])
        self.assertEqual((found[str(self.project)]["answer"], found[str(self.project)]["allowed"]), (None, False))

    def test_yes_no_and_forget(self):
        self.answer(self.project, True)
        self.assertTrue(self.is_allowed())
        self.assertTrue(self.view()[str(self.project)]["answer"])
        self.answer(self.project, False)
        self.assertFalse(self.is_allowed())
        self.answer(self.project, None)
        self.assertEqual(self.view(), {})

    def test_yes_counts_only_for_the_receivers_that_were_shown(self):
        with self.assertRaisesRegex(ValueError, "changed"):
            self.answer(self.project, True, ["someone else"])
        self.assertFalse(self.is_allowed())

    def test_folders_that_are_no_project_are_refused(self):
        for folder in (self.root, self.root.parent, "app", "", self.root / "gone"):
            with self.subTest(folder), self.assertRaises(ValueError):
                self.answer(folder, True)
        self.assertEqual(self.view(), {})


class AddonTests(PageSandbox):
    uses_addons = True

    def setUp(self):
        super().setUp()
        folder = self.root / "mine"
        folder.mkdir()
        (folder / addons.FILENAME).write_text(json.dumps({
            "format": 1, "name": "mine", "title": "Mine", "about": "For a test", "version": "1.0", "license": "MIT",
            "license_url": "https://example.org/LICENSE",
            "parts": [{"kind": "command", "agent": "claude-code", "on": [["tool", "on"]], "off": [["tool", "off"]],
                       "check": {"file": "{root}/tool.txt", "contains": "on"}}]}), encoding="utf-8")
        self.home.mkdir(exist_ok=True)
        addons.add(self.home, folder)
        self.commands = []
        self.ctx = replace(self.ctx, addon_run=self.run_tool)
        patch = mock.patch("notostack.addons._command", lambda name: name)
        patch.start()
        self.addCleanup(patch.stop)

    def run_tool(self, args, cwd):
        self.commands.append(list(args))
        (self.claude / "tool.txt").write_text(args[1], encoding="utf-8")

    def state(self):
        listed = page_actions.addons_view(self.ctx, [str(self.project)])["addons"]
        return next(addon for addon in listed if addon["name"] == "mine")["places"][0]["state"]

    def change(self, action, shown):
        with redirect_stdout(io.StringIO()):
            return page_actions.change_addon(self.ctx, "mine", action, None, shown)

    def test_the_plan_does_nothing_and_the_same_plan_carries_it_out(self):
        plan = page_actions.plan_addon(self.ctx, "mine", "on", None)
        self.assertEqual((plan["license"]["license"], self.commands), ("MIT", []))
        for wrong in ({}, {**plan, "license": None}, {**plan, "lines": []}):
            with self.assertRaisesRegex(ValueError, "changed"):
                self.change("on", wrong)
        self.assertEqual((self.commands, read_manifest(self.home).tools), ([], ()))
        self.change("on", plan)
        self.assertEqual((self.commands, self.state()), ([["tool", "on"]], "on"))
        self.assertEqual([tool.tool for tool in read_manifest(self.home).tools], ["mine"])
        self.change("off", page_actions.plan_addon(self.ctx, "mine", "off", None))
        self.assertEqual(self.state(), "off")
        self.assertIsNone(page_actions.plan_addon(self.ctx, "mine", "on", None)["license"])

    def test_what_is_not_there_is_refused(self):
        for name, action in (("nothing", "on"), ("mine", "off"), ("mine", "explode")):
            with self.subTest(name=name, action=action), self.assertRaises(ValueError):
                page_actions.plan_addon(self.ctx, name, action, None)

    def test_an_add_on_per_repository_has_a_state_in_each(self):
        plain = self.root / "plain"
        plain.mkdir()
        listed = page_actions.addons_view(self.ctx, [str(self.project), str(plain), str(self.root / "gone")])["addons"]
        graph = next(addon for addon in listed if addon["name"] == "code-graph")
        self.assertEqual([place["project"] for place in graph["places"]], [str(self.project)])


if __name__ == "__main__":
    unittest.main()
