"""The handoff item of install and uninstall: a stand-in for `claude plugin`, in a throwaway home."""

import json
import os
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from notostack import handoff
from notostack.gateway import GatewayError
from notostack.manifest import read_manifest
from test_setup import OFFERS_GATEWAY, REAL_SHAPE, Sandbox

ACCEPT = ("--accept-license", "auto-handoff")
ONLY = ("--only", "handoff")
KEY = handoff.WINDOW_KEY


class HandoffSandbox(Sandbox):
    def setUp(self):
        super().setUp()
        self.calls, self.fail_on = [], None
        patch = mock.patch("notostack.handoff.shutil.which", lambda name: name)
        patch.start()
        self.addCleanup(patch.stop)
        self.settings.write_bytes(REAL_SHAPE.encode("utf-8"))

    def run_claude(self, args):
        self.calls.append(" ".join(args[2:]))
        if self.fail_on and self.fail_on in self.calls[-1]:
            raise GatewayError("claude plugin failed (exit 1): boom")

    def context(self, tty=False, answers=()):
        return replace(super().context(tty, answers), claude_run=self.run_claude)

    def data(self):
        return json.loads(self.settings.read_text(encoding="utf-8"))

    def write(self, **extra):
        self.settings.write_text(json.dumps({**self.data(), **extra}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    @property
    def copy(self):
        return self.home / "handoff"


class InstallTests(HandoffSandbox):
    def test_yes_alone_does_not_install_it_and_says_how(self):
        self.assertIn("--accept-license auto-handoff", self.install())
        self.assertEqual((self.calls, KEY in self.data()), ([], False))

    def test_the_license_flag_installs_both_plugins_and_the_setting(self):
        out = self.install(*ONLY, *ACCEPT)
        self.assertIn("License: MIT", out)
        self.assertEqual(self.calls, [
            f"marketplace add {self.copy}", "install auto-handoff@notostack", "install handoff-move@notostack",
        ])
        self.assertEqual(self.data()[KEY], handoff.WINDOW_TOKENS)
        self.assertTrue((self.copy / "handoff-move" / "hooks" / "register.ts").is_file())
        self.assertEqual([t.tool for t in read_manifest(self.home).tools], ["auto-handoff"])

    def test_the_round_trip_restores_every_file(self):
        before = self.snapshot()
        self.install(*ACCEPT)
        self.uninstall()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.calls[-1], "marketplace remove notostack")

    def test_a_second_install_does_nothing(self):
        self.install(*ONLY, *ACCEPT)
        before, calls = self.snapshot(), list(self.calls)
        self.assertIn("handoff: installed", self.install(*ONLY, *ACCEPT))
        self.assertEqual((self.snapshot(), self.calls), (before, calls))

    def test_a_changed_shipped_plugin_is_refreshed_and_the_setting_stays_ours(self):
        self.install(*ONLY, *ACCEPT)
        register = self.copy / "handoff-move" / "hooks" / "register.ts"
        shipped = register.read_bytes()
        register.write_text("old", encoding="utf-8")
        self.install(*ONLY, *ACCEPT)
        self.assertEqual(register.read_bytes(), shipped)
        self.uninstall()
        self.assertNotIn(KEY, self.data())

    def test_the_dry_run_writes_and_runs_nothing(self):
        before = self.snapshot()
        code, out, _ = self.run_cli("install", "--dry-run", *ONLY, *ACCEPT)
        self.assertEqual((code, self.snapshot(), self.calls), (0, before, []))
        for text in ("obie/auto-handoff", KEY, "License: MIT"):
            self.assertIn(text, out)

    def test_a_failed_plugin_install_leaves_nothing_behind(self):
        before, self.fail_on = self.snapshot(), "install handoff-move"
        code, _, err = self.run_cli("install", "--yes", *ONLY, *ACCEPT)
        self.assertEqual((code, self.calls[-1]), (1, "marketplace remove notostack"))
        self.assertIn("boom", err)
        self.uninstall()
        self.assertEqual(self.snapshot(), before)

    def test_a_failed_refresh_keeps_the_working_plugins(self):
        self.install(*ONLY, *ACCEPT)
        (self.copy / "handoff-move" / "README.md").unlink()
        self.fail_on = "marketplace add"
        self.assertEqual(self.run_cli("install", "--yes", *ONLY, *ACCEPT)[0], 1)
        self.assertNotIn("marketplace remove notostack", self.calls)
        self.assertTrue((self.copy / "handoff-move" / "hooks" / "register.ts").is_file())

    def test_a_relative_home_is_passed_as_an_absolute_path(self):
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.root)
        self.home = Path("nshome")
        self.install(*ONLY, *ACCEPT)
        self.assertEqual(self.calls[0], f"marketplace add {self.root / 'nshome' / 'handoff'}")

    def test_without_the_claude_command_it_is_an_error_that_changes_nothing(self):
        before = self.snapshot()
        with mock.patch("notostack.handoff.shutil.which", lambda name: None):
            code, _, err = self.run_cli("install", "--yes", *ONLY, *ACCEPT)
        self.assertEqual((code, self.snapshot()), (1, before))
        self.assertIn("claude", err)


class ExistingSetupTests(HandoffSandbox):
    """A second copy of auto-handoff would run a second timer, so what is already there is left alone."""

    def test_a_plugin_from_another_marketplace_is_not_installed_twice(self):
        self.write(enabledPlugins={"auto-handoff@auto-handoff": True})
        self.install(*ONLY, *ACCEPT)
        self.assertEqual(self.calls[1:], ["install handoff-move@notostack"])

    def test_a_disabled_copy_does_not_count(self):
        self.write(enabledPlugins={"auto-handoff@auto-handoff": False})
        self.install(*ONLY, *ACCEPT)
        self.assertIn("install auto-handoff@notostack", self.calls)

    def test_a_complete_setup_made_by_hand_is_left_alone(self):
        self.write(enabledPlugins={"auto-handoff@auto-handoff": True}, **{KEY: 300000})
        (self.claude / "skills" / "handoff-move").mkdir(parents=True)
        before = self.snapshot()
        self.assertIn("already set up outside notostack", self.install(*ONLY, *ACCEPT))
        self.assertEqual((self.snapshot(), self.calls), (before, []))

    def test_with_both_plugins_there_only_the_setting_is_added_and_removed(self):
        self.write(enabledPlugins={"auto-handoff@auto-handoff": True, "handoff-move@mine": True})
        before = self.snapshot()
        self.install(*ONLY, *ACCEPT)
        self.assertEqual((self.data()[KEY], self.copy.exists()), (handoff.WINDOW_TOKENS, False))
        self.assertNotIn("remove auto-handoff", self.run_cli("uninstall", "--dry-run")[1])
        self.assertNotIn("warning", self.uninstall())
        self.assertEqual((self.snapshot(), self.calls), (before, []))

    def test_our_plugins_are_still_removed_when_the_user_added_their_own_since(self):
        self.install(*ONLY, *ACCEPT)
        self.write(enabledPlugins={"auto-handoff@auto-handoff": True, "handoff-move@mine": True})
        (self.copy / "handoff-move" / "README.md").unlink()
        self.install(*ONLY, *ACCEPT)
        self.uninstall()
        self.assertEqual(self.calls[-1], "marketplace remove notostack")

    def test_the_users_own_window_is_kept_through_install_and_uninstall(self):
        self.write(**{KEY: 200000})
        self.install(*ONLY, *ACCEPT)
        self.uninstall()
        self.assertEqual(self.data()[KEY], 200000)

    def test_a_window_changed_after_install_is_kept_on_uninstall(self):
        self.install(*ONLY, *ACCEPT)
        self.write(**{KEY: 250000})
        self.uninstall()
        self.assertEqual(self.data()[KEY], 250000)


class UninstallTests(HandoffSandbox):
    def test_a_failing_claude_is_a_warning_with_the_command_to_run(self):
        self.install(*ONLY, *ACCEPT)
        self.fail_on = "marketplace remove"
        self.assertIn("claude plugin marketplace remove notostack", self.uninstall())
        self.assertFalse(self.home.exists())
        self.assertNotIn(KEY, self.data())

    def test_the_dry_run_names_the_setting_and_does_not_say_settings_json_goes(self):
        self.install(*ONLY, *ACCEPT)
        calls = list(self.calls)
        _, out, _ = self.run_cli("uninstall", "--dry-run")
        self.assertIn(f"remove {KEY} from {self.settings}", out)
        self.assertIn(f"remove auto-handoff: {self.copy}\n", out)
        self.assertEqual(self.calls, calls)


class InteractiveTests(HandoffSandbox):
    @OFFERS_GATEWAY
    def test_a_yes_still_asks_for_the_license(self):
        code, out, _ = self.run_cli("install", *ONLY, tty=True, answers=("y", "n"))
        self.assertEqual((code, len(self.asked), self.calls), (1, 2, []))
        for text in ("License: MIT", KEY, "obie/auto-handoff"):
            self.assertIn(text, out)

    def test_yes_to_both_installs_it(self):
        self.run_cli("install", *ONLY, tty=True, answers=("y", "y"))
        self.assertEqual(len(self.calls), 3)


class DefaultInstallTests(HandoffSandbox):
    """Enter at the menu sets up the hook, the rules block and the handoff."""

    def install_with_enter(self, *answers):
        with mock.patch("notostack.setup_cli.GATEWAY_SUPPORTED", False), \
                mock.patch("notostack.handoff.has_claude_command", lambda: True):
            return self.run_cli("install", tty=True, answers=("", *answers))

    def test_enter_sets_up_the_handoff_with_the_hook_and_the_rules(self):
        code, out, _ = self.install_with_enter("y", "y")
        self.assertIn("[1 2 3]", self.asked[0])
        self.assertIn("License: MIT", out)
        manifest = read_manifest(self.home)
        self.assertEqual((code, len(manifest.hooks), len(manifest.blocks)), (0, 1, 1))
        self.assertEqual([t.tool for t in manifest.tools], ["auto-handoff"])
        self.assertEqual((len(self.calls), self.data()[KEY]), (3, handoff.WINDOW_TOKENS))

    def test_a_second_full_install_does_not_move_the_hook_behind_the_new_settings(self):
        self.settings.write_text(json.dumps({"model": "sonnet"}, indent=2) + "\n", encoding="utf-8")
        self.install_with_enter("y", "y")
        before = self.snapshot()
        code, out, _ = self.install_with_enter()  # the menu only
        self.assertEqual((code, len(self.asked), self.snapshot()), (0, 1, before))
        self.assertIn("nothing to change", out)

    def test_declining_the_license_keeps_the_hook_and_the_rules(self):
        code, _, _ = self.install_with_enter("y", "n")
        manifest = read_manifest(self.home)
        self.assertEqual((code, len(manifest.hooks), len(manifest.blocks), manifest.tools), (0, 1, 1, ()))
        self.assertEqual((self.calls, KEY in self.data()), ([], False))

    def test_without_the_claude_command_enter_leaves_it_out(self):
        with mock.patch("notostack.handoff.has_claude_command", lambda: False):
            code, _, _ = self.run_cli("install", tty=True, answers=("", "y"))
        self.assertEqual((code, self.calls, read_manifest(self.home).tools), (0, [], ()))
        self.assertIn("[1 2]", self.asked[0])


class ShippedFilesTests(unittest.TestCase):
    def test_the_catalog_pins_a_full_commit_and_ships_only_our_plugin(self):
        catalog = json.loads((handoff.SHIPPED / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        first, second = catalog["plugins"]
        self.assertEqual((catalog["name"], first["name"], second["name"]), (handoff.MARKETPLACE, *handoff.PLUGINS))
        self.assertRegex(first["source"]["sha"], r"^[0-9a-f]{40}$")
        self.assertTrue((handoff.SHIPPED / second["source"] / "hooks" / "register.ts").is_file())
        self.assertEqual(list(handoff.SHIPPED.rglob("*.d.ts")), [])  # Claude Code generates these; not ours to ship


if __name__ == "__main__":
    unittest.main()
