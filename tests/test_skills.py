"""Ponytail, Caveman and the handoff skill for Claude Code and Hermes, and Hermes's default model: a stand-in for git,
`claude plugin` and `hermes`, in a throwaway home."""

import json
import re
import subprocess
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from notostack import agent_models, skills
from notostack.gateway import GatewayError
from notostack.registry import find_tool, load_bundled_registry
from notostack.settings import save
from test_agent_models import BIG, FREE, HAIKU, ItemSandbox

CAVEMAN = ("--only", "caveman", "--accept-license", "caveman")
PONYTAIL = ("--only", "ponytail", "--accept-license", "ponytail")
HANDOFF = ("--only", "handoff-skill", "--accept-license", "auto-handoff")
BOTH = ("--agent", "claude-code", "--agent", "hermes")


class SkillsSandbox(ItemSandbox):
    def setUp(self):
        super().setUp()
        self.with_hermes()
        self.calls, self.fail_on, self.fetched = [], None, []
        for patch in (mock.patch("notostack.skills.shutil.which", lambda name: f"/bin/{name}"),
                      mock.patch.object(skills.install, "__kwdefaults__", {"fetch": self.fetch})):
            patch.start()
            self.addCleanup(patch.stop)

    def fetch(self, repo, commit, target):
        self.fetched.append(repo)
        for source, _ in next(s for s in skills.SETS.values() if s.repo == repo).copies:
            path = target / source
            if source.startswith("skills"):
                path.mkdir(parents=True)
                path /= "SKILL.md"
            path.write_text(f"{source} at {commit}", encoding="utf-8")

    def run_command(self, args):
        self.calls.append(" ".join([Path(args[0]).name, *args[1:]]))
        if self.fail_on and self.fail_on in self.calls[-1]:
            raise GatewayError("exit 1")
        if args[1:3] in (["plugin", "enable"], ["plugin", "disable"], ["plugin", "install"]):
            data = json.loads(self.settings.read_text(encoding="utf-8")) if self.settings.exists() else {}
            data.setdefault("enabledPlugins", {})[args[3]] = args[2] != "disable"
            self.settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def context(self, tty=False, answers=()):
        return replace(super().context(tty, answers), claude_run=self.run_command)


class InstallTests(SkillsSandbox):
    def test_a_plugin_that_is_switched_off_is_switched_on_and_uninstall_switches_it_off(self):
        self.settings.write_text('{\n  "enabledPlugins": {\n    "caveman@caveman": false\n  }\n}\n', encoding="utf-8")
        before = self.snapshot()
        self.assertIn("switched off", self.install(*CAVEMAN))
        self.assertEqual(self.calls, ["claude plugin enable caveman@caveman"])
        self.uninstall()
        self.assertEqual((self.calls[-1], self.snapshot()), ("claude plugin disable caveman@caveman", before))

    def test_a_plugin_that_is_missing_comes_from_the_pinned_catalog(self):
        self.install(*PONYTAIL)
        catalog = self.home / "skills" / "catalog"
        self.assertEqual(self.calls, [f"claude plugin marketplace add {catalog}",
                                      "claude plugin install ponytail@notostack-skills"])
        self.assertEqual(self.fetched, [])
        self.uninstall()
        self.assertEqual(self.calls[-1], "claude plugin marketplace remove notostack-skills")
        self.assertFalse(catalog.exists())

    def test_our_plugin_that_was_switched_off_is_still_removed_by_uninstall(self):
        self.install(*PONYTAIL)
        self.settings.write_text('{"enabledPlugins": {"ponytail@notostack-skills": false}}', encoding="utf-8")
        self.install(*PONYTAIL)
        self.assertEqual(self.calls[-1], "claude plugin enable ponytail@notostack-skills")
        self.uninstall()
        self.assertEqual(self.calls[-1], "claude plugin marketplace remove notostack-skills")

    def test_a_plugin_in_use_is_left_alone(self):
        self.settings.write_text('{"enabledPlugins": {"ponytail@ponytail": true}}', encoding="utf-8")
        self.assertIn("nothing to change", self.install(*PONYTAIL))
        self.assertEqual(self.calls, [])

    def test_hermes_round_trip(self):
        before = self.snapshot()
        for item in (PONYTAIL, CAVEMAN, HANDOFF):
            self.install(*item, "--agent", "hermes")
        self.assertEqual(self.calls, ["hermes plugins enable ponytail"])
        self.assertTrue((self.hermes / "plugins" / "ponytail" / "plugin.yaml").is_file())
        self.assertTrue((self.hermes / "skills" / "productivity" / "caveman" / "SKILL.md").is_file())
        self.assertTrue((self.hermes / "skills" / "software-development" / "handoff" / "LICENSE").is_file())
        self.assertIn("`caveman` skill", (self.hermes / "SOUL.md").read_text(encoding="utf-8"))
        after = self.snapshot()
        for item in (PONYTAIL, CAVEMAN, HANDOFF):
            self.assertIn("nothing to change", self.install(*item, "--agent", "hermes"))
        self.assertEqual((self.snapshot(), len(self.fetched)), (after, 3))
        self.uninstall()
        self.assertEqual(self.calls[-1], "hermes plugins disable ponytail")
        self.assertEqual({k: v for k, v in self.snapshot().items() if v is not None},
                         {k: v for k, v in before.items() if v is not None})

    def test_what_hermes_already_has_is_kept(self):
        mine = self.hermes / "skills" / "productivity" / "caveman" / "SKILL.md"
        mine.parent.mkdir(parents=True)
        mine.write_text("mine", encoding="utf-8")
        self.assertIn("not notostack's", self.install(*CAVEMAN, "--agent", "hermes"))
        self.uninstall()
        self.assertEqual([p.name for p in mine.parent.iterdir()], ["SKILL.md"])
        self.assertEqual(mine.read_text(encoding="utf-8"), "mine")

    def test_a_new_commit_replaces_the_copies(self):
        self.install(*HANDOFF, "--agent", "hermes")
        newer = replace(skills.SETS["handoff-skill"], commit="f" * 40)
        with mock.patch.dict(skills.SETS, {"handoff-skill": newer}):
            self.install(*HANDOFF, "--agent", "hermes")
        text = (self.hermes / "skills" / "software-development" / "handoff" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("f" * 40, text)

    def test_an_install_that_stops_halfway_can_be_repeated_and_undone(self):
        before = (self.hermes / "SOUL.md").read_bytes()
        self.fail_on = "plugins enable"
        code, _, err = self.run_cli("install", "--yes", *PONYTAIL, "--agent", "hermes")
        self.assertEqual(code, 1, err)
        self.fail_on = None
        self.install(*PONYTAIL, "--agent", "hermes")
        self.assertEqual(self.calls, ["hermes plugins enable ponytail"] * 2)
        self.uninstall()
        self.assertFalse((self.hermes / "plugins" / "ponytail").exists())
        self.assertEqual((self.hermes / "SOUL.md").read_bytes(), before)

    def test_without_the_license_nothing_is_fetched(self):
        code, out, _ = self.run_cli("install", "--yes", "--only", "caveman", *BOTH)
        self.assertIn("--accept-license caveman", out)
        self.assertEqual((self.calls, self.fetched), ([], []))
        self.run_cli("install", "--only", "caveman", *BOTH, tty=True, answers=("y", "n"))
        self.assertEqual((self.calls, self.fetched), ([], []))

    def test_a_dry_run_changes_nothing(self):
        before = self.snapshot()
        code, out, _ = self.run_cli("install", "--dry-run", *CAVEMAN, *BOTH)
        self.assertEqual((code, self.snapshot(), self.calls), (0, before, []))
        self.assertIn("License: Apache-2.0", out)

    def test_uninstall_says_what_to_do_when_a_command_fails(self):
        self.install(*PONYTAIL)
        self.fail_on = "marketplace remove"
        code, _, err = self.run_cli("uninstall", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("claude plugin marketplace remove notostack-skills", err)


class PinTests(unittest.TestCase):
    def test_the_catalog_the_registry_and_the_code_name_the_same_commits(self):
        catalog = json.loads((skills.SHIPPED / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(catalog["name"], skills.MARKETPLACE)
        listed = {entry["name"]: (entry["source"]["repo"], entry["source"]["sha"]) for entry in catalog["plugins"]}
        plugins = [found for found in skills.SETS.values() if found.has_claude_plugin]
        self.assertEqual(listed, {found.tool: (found.repo, found.commit) for found in plugins})
        for found in skills.SETS.values():
            self.assertRegex(found.commit, re.compile(r"^[0-9a-f]{40}$"))
            self.assertIn(f"{found.repo}/blob/{found.commit}/", find_tool(load_bundled_registry(), found.tool).license_url)


class FetchTests(unittest.TestCase):
    def test_a_failed_fetch_names_the_repository(self):
        with mock.patch("notostack.skills.subprocess.run",
                        lambda *args, **options: subprocess.CompletedProcess(args, 128, "", "no network")), \
                self.assertRaisesRegex(skills.SkillsError, "a/b: no network"):
            skills.fetch_commit("a/b", "0" * 40, Path("."))


class HermesDefaultTests(ItemSandbox):
    ONLY = ("--only", "agent-models", "--agent", "hermes")
    STOCK = {"model.provider": "auto", "model.default": "anthropic/x", "model.base_url": "https://stock"}

    OURS = {"model.provider": "notostack", "delegation.provider": "notostack", "delegation.model": "notostack-helper"}

    def setUp(self):
        super().setUp()
        self.with_hermes()
        self.catalog(BIG, FREE, HAIKU)
        self.config = dict(self.STOCK)
        patch = mock.patch("notostack.agent_models._hermes", self.hermes_config)
        patch.start()
        self.addCleanup(patch.stop)

    def hermes_config(self, action, key, value=None):
        if action == "get":
            return self.config.get(key)
        if action == "unset":
            return "" if self.config.pop(key, None) else None
        if key == "model.provider":  # Hermes drops the address of the provider before
            self.config.pop("model.base_url", None)
        self.config[key] = value
        return ""

    def test_a_hermes_without_a_provider_gets_ours_and_uninstall_puts_back_what_it_had(self):
        for stock in (self.STOCK, {}):
            self.config = dict(stock)
            before = self.snapshot()
            self.assertIn("+model.provider: notostack", self.install(*self.ONLY))
            self.assertEqual(self.config, {**self.OURS, "model.default": "notostack-auto"})
            self.assertIn("`delegate_task`", (self.hermes / "SOUL.md").read_text(encoding="utf-8"))
            self.assertIn("nothing to change", self.install(*self.ONLY))
            self.uninstall()
            self.assertEqual((self.config, self.snapshot()), (stock, before))

    def with_backends(self, backend):
        """A Hermes that lets a plugin choose the model of each subagent."""
        self.config, self.steps = {**self.STOCK, "delegation.backend": backend}, []

        def run(*args):
            if args[0] == "gateway":
                return None
            self.steps.append(args)
            return "" if args[0] == "plugins" else self.hermes_config(*args[1:])

        patch = mock.patch("notostack.agent_models._run_hermes", run)
        patch.start()
        self.addCleanup(patch.stop)

    def test_hermes_may_choose_a_model_for_each_subagent(self):
        self.with_backends("default")
        self.install(*self.ONLY)
        self.assertEqual(self.config["delegation.backend"], "notostack")
        self.assertEqual([step[:3] for step in self.steps], [("plugins", "enable", "notostack"),
                                                             ("config", "set", "delegation.backend")])
        self.assertTrue((self.hermes / "plugins" / "notostack" / "plugin.yaml").exists())
        self.assertIn("nothing to change", self.install(*self.ONLY))
        self.steps.clear()
        self.uninstall()
        self.assertEqual([step[:2] for step in self.steps], [("config", "unset"), ("plugins", "disable")])
        self.assertFalse((self.hermes / "plugins" / "notostack").exists())

    def test_a_way_to_choose_that_the_user_set_up_stays(self):
        self.with_backends("model_map")
        self.install(*self.ONLY)
        self.uninstall()
        self.assertEqual((self.config["delegation.backend"], self.steps), ("model_map", []))

    def test_uninstall_takes_the_choice_of_models_away_from_a_hermes_with_another_provider_too(self):
        self.with_backends("default")
        self.install(*self.ONLY)
        self.config["model.provider"] = "openrouter"
        self.uninstall()
        self.assertNotIn("delegation.backend", self.config)

    def test_hermes_no_longer_shortens_a_conversation_in_the_background(self):
        key, get = agent_models.SHORTENING_KEY, self.hermes_config

        def with_its_default(action, name, value=None):
            return self.config.get(key, "true") if (action, name) == ("get", key) else get(action, name, value)

        with mock.patch("notostack.agent_models._hermes", with_its_default):
            self.assertIn(f"+{key}: false", self.install(*self.ONLY))
            self.assertEqual(self.config[key], "false")
            self.config[key] = "true"
            saved = self.home / agent_models.DEFAULT_FILENAME
            saved.write_text(json.dumps({"set": "notostack-auto", "before": self.STOCK}), encoding="utf-8")
            self.assertIn("close every open Hermes window", self.install(*self.ONLY), "an older install, only this changed")
            self.assertEqual(self.config[key], "false")
            self.assertIn("nothing to change", self.install(*self.ONLY))
            self.config[key] = "true"  # by the user
            self.assertIn("nothing to change", self.install(*self.ONLY))
            self.config[key] = "false"
            self.uninstall()
            self.assertEqual(self.config, self.STOCK)
            self.config |= {key: "false"}  # by the user, before the install
            self.install(*self.ONLY)
            self.uninstall()
            self.assertEqual(self.config, {**self.STOCK, key: "false"})

    def test_hermes_waits_long_enough_for_the_review(self):
        key, get = agent_models.WAIT_KEY, self.hermes_config

        def with_its_default(action, name, value=None):
            return self.config.get(key, "30") if (action, name) == ("get", key) else get(action, name, value)

        with mock.patch("notostack.agent_models._hermes", with_its_default):
            self.assertIn(f"+{key}: 600", self.install(*self.ONLY))
            self.assertEqual(self.config[key], "600")
            self.assertIn("nothing to change", self.install(*self.ONLY))
            self.config[key] = "90"  # by the user
            self.assertIn("nothing to change", self.install(*self.ONLY))
            self.config[key] = "600"
            save(self.home, {"claude-review": False})
            self.install(*self.ONLY)
            self.assertEqual(self.config[key], "30")
            save(self.home, {"claude-review": True})
            self.install(*self.ONLY)
            self.uninstall()
            self.assertEqual(self.config, self.STOCK)
            for mine in ("0", "120"):
                self.config = {**self.STOCK, key: mine}
                self.install(*self.ONLY)
                self.assertEqual(self.config[key], "0" if mine == "0" else "600")
                self.uninstall()
                self.assertEqual(self.config, {**self.STOCK, key: mine})

    def test_a_provider_the_user_chose_stays(self):
        for config in ({"model.provider": "openrouter"}, {"model.provider": "notostack", "model.default": "big"}):
            self.config = dict(config)
            self.assertIn("stays its default", self.install(*self.ONLY))
            self.uninstall()
            self.assertEqual(self.config, config)

    def test_a_provider_the_user_chose_later_stays(self):
        self.install(*self.ONLY)
        self.config["model.provider"] = "openrouter"
        self.uninstall()
        self.assertEqual(self.config, {"model.provider": "openrouter", "model.default": "notostack-auto"},
                         "its subagents must not stay on a provider that is gone")
        self.assertFalse((self.home / agent_models.DEFAULT_FILENAME).exists())

    def test_a_new_catalog_changes_the_default_and_keeps_the_first_values(self):
        self.install(*self.ONLY)
        self.catalog(FREE, HAIKU)
        self.install(*self.ONLY)
        self.assertEqual(self.config, {"model.provider": "notostack", "model.default": "notostack-free"})
        self.uninstall()
        self.assertEqual(self.config, self.STOCK)

    def test_subagents_the_user_configured_stay(self):
        mine = {"delegation.provider": "openrouter", "delegation.model": "small"}
        self.config |= mine
        self.install(*self.ONLY)
        self.assertEqual(self.config, {"model.provider": "notostack", "model.default": "notostack-auto", **mine})
        self.assertNotIn("delegate_task", (self.hermes / "SOUL.md").read_text(encoding="utf-8"))
        self.uninstall()
        self.assertEqual(self.config, {**self.STOCK, **mine})

    def test_an_older_install_gets_the_subagents_too(self):
        self.install(*self.ONLY)
        saved = self.home / agent_models.DEFAULT_FILENAME
        saved.write_text(json.dumps({"set": "notostack-auto", "before": self.STOCK}), encoding="utf-8")
        del self.config["delegation.provider"], self.config["delegation.model"]
        self.install(*self.ONLY)
        self.assertEqual(self.config, {**self.OURS, "model.default": "notostack-auto"})
        self.uninstall()
        self.assertEqual(self.config, self.STOCK)

    def test_without_the_hermes_command_the_rest_is_still_installed(self):
        with mock.patch("notostack.agent_models._hermes", side_effect=agent_models.AgentModelsError("not on PATH")):
            self.assertIn("not looked at", self.install(*self.ONLY))
        self.assertTrue((self.hermes / agent_models.HERMES_PLUGIN / "__init__.py").exists())


if __name__ == "__main__":
    unittest.main()
