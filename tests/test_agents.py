"""Choosing agents for install: Claude Code, Codex CLI and Hermes, each in a throwaway home."""

import json
import os
import unittest
from pathlib import Path
from unittest import mock

from notostack.agents import AGENTS, found_agents
from notostack.manifest import read_manifest
from notostack.shared_rules import render
from test_setup import OFFERS_GATEWAY, REAL_SHAPE, Sandbox

SOUL = "You are Hermes.\r\nBe direct."  # CRLF and no final newline: the layout most likely to be damaged
LOCAL = {"id": "q", "tier": "local", "provider": "ollama"}
FREE = {"id": "f", "tier": "free", "provider": "litellm"}
HAIKU = {"id": "haiku", "tier": "haiku", "provider": "anthropic"}


class AgentSandbox(Sandbox):
    def setUp(self):
        super().setUp()
        self.codex, self.hermes = AGENTS["codex"].root(), AGENTS["hermes"].root()
        for path in (self.codex, self.hermes):
            self.assertTrue(path.is_relative_to(self.root), "an agent's home is outside the sandbox")

    def without_claude(self):
        self.claude.rmdir()

    def with_codex(self, text=None):
        self.codex.mkdir(parents=True)
        if text is not None:
            (self.codex / "AGENTS.md").write_bytes(text.encode("utf-8"))

    def with_hermes(self, text=SOUL):
        self.hermes.mkdir(parents=True)
        if text is not None:
            (self.hermes / "SOUL.md").write_bytes(text.encode("utf-8"))

    def block_files(self):
        return [Path(block.path).name for block in read_manifest(self.home).blocks]


class RootTests(unittest.TestCase):
    def test_the_documented_variables_move_the_homes(self):
        with mock.patch.dict(os.environ, {"CODEX_HOME": "/x/codex", "HERMES_HOME": "/x/hermes"}):
            self.assertEqual(AGENTS["codex"].root(), Path("/x/codex"))
            self.assertEqual(AGENTS["hermes"].root(), Path("/x/hermes"))

    def test_hermes_expands_a_literal_tilde_and_a_blank_value_means_unset(self):
        with mock.patch.dict(os.environ, {"HERMES_HOME": "~/h", "CODEX_HOME": ""}):
            self.assertEqual(AGENTS["hermes"].root(), Path.home() / "h")
            self.assertEqual(AGENTS["codex"].root(), Path.home() / ".codex")


class SelectionTests(AgentSandbox):
    def test_found_agents_are_those_whose_home_exists(self):
        self.with_codex()
        self.assertEqual([agent.name for agent in found_agents(self.claude)], ["claude-code", "codex"])

    def test_yes_keeps_to_claude_code_when_it_is_there_and_names_the_others(self):
        self.with_codex("mine\n")
        out = self.install()
        self.assertEqual(self.block_files(), ["CLAUDE.md"])
        self.assertIn("--agent codex", out)
        self.assertEqual((self.codex / "AGENTS.md").read_text(encoding="utf-8"), "mine\n")

    def test_without_claude_code_yes_sets_up_what_is_found(self):
        self.without_claude()
        self.with_codex()
        self.with_hermes()
        self.install()
        self.assertEqual(self.block_files(), ["AGENTS.md", "SOUL.md"])
        self.assertFalse(self.claude.exists())

    def test_the_flag_is_repeatable_and_limits_the_agents(self):
        self.with_codex()
        self.with_hermes()
        self.install("--agent", "codex", "--agent", "hermes")
        self.assertEqual(self.block_files(), ["AGENTS.md", "SOUL.md"])
        self.assertFalse(self.settings.exists())
        self.assertFalse(self.rules.exists())

    def test_a_named_agent_that_is_missing_is_an_error_that_writes_nothing(self):
        before = self.snapshot()
        code, _, err = self.run_cli("install", "--yes", "--agent", "claude-code", "--agent", "codex")
        self.assertEqual((code, self.snapshot()), (1, before))
        self.assertIn("is Codex CLI installed", err)
        self.assertIn("start `codex` once", err)

    def test_an_unknown_agent_is_a_usage_error(self):
        self.assertEqual(self.run_cli("install", "--yes", "--agent", "nope")[0], 2)

    def test_claude_only_items_are_refused_without_claude_code(self):
        self.with_codex()
        before = self.snapshot()
        for extra in (("--only", "hook"), ("--only", "handoff"), ("--accept-license", "auto-handoff")):
            with self.subTest(extra=extra):
                code, _, err = self.run_cli("install", "--yes", "--agent", "codex", *extra)
                self.assertEqual((code, self.snapshot()), (2, before))
                self.assertIn("Claude Code", err)

    @OFFERS_GATEWAY
    def test_codex_alone_never_mentions_the_claude_items(self):
        self.without_claude()
        self.with_codex()
        out = self.run_cli("install", "--dry-run")[1]
        for text in ("hook:", "handoff:", "CLAUDE.md"):
            self.assertNotIn(text, out)
        self.assertIn("gateway:", out)


    def test_the_menu_picks_agents_by_number(self):
        self.with_codex()
        self.with_hermes()
        with mock.patch("notostack.setup_cli.GATEWAY_SUPPORTED", False):
            code, out, err = self.run_cli("install", tty=True, answers=["9", "2,3", "", "y"])
        self.assertEqual(code, 0, err)
        self.assertIn("1. Claude Code", out)
        self.assertEqual(self.block_files(), ["AGENTS.md", "SOUL.md"])

    def test_no_answer_to_the_menu_changes_nothing(self):
        self.with_codex()
        before = self.snapshot()
        with mock.patch("notostack.setup_cli.choose", side_effect=EOFError):
            self.assertEqual(self.run_cli("install", tty=True)[0], 1)
        self.assertEqual(self.snapshot(), before)

    def test_yes_refreshes_an_agent_that_was_set_up_before(self):
        self.with_codex()
        self.install("--agent", "codex")
        self.home.joinpath("agent_rules.md").write_text("v2\n", encoding="utf-8")
        self.assertNotIn("found too", self.install())
        self.assertIn("v2", (self.codex / "AGENTS.md").read_text(encoding="utf-8"))
        self.assertEqual(self.block_files(), ["CLAUDE.md", "AGENTS.md"])

    @unittest.skipIf(os.name == "nt", "symlinks need a privilege on Windows")
    def test_two_agents_that_share_one_file_are_refused(self):
        self.with_codex()
        self.rules.write_text("mine\n", encoding="utf-8")
        (self.codex / "AGENTS.md").symlink_to(self.rules)
        both = ("install", "--yes", "--agent", "claude-code", "--agent", "codex")
        before = self.snapshot()
        code, _, err = self.run_cli(*both)
        self.assertEqual((code, self.snapshot()), (1, before))
        self.assertIn("the same file", err)
        self.install()
        self.assertEqual(self.run_cli("install", "--yes", "--agent", "codex")[0], 1)
        self.uninstall()
        self.assertEqual(self.snapshot(), before)


class RoundTripTests(AgentSandbox):
    def round_trip(self, *flags):
        before = self.snapshot()
        self.install(*flags)
        once = self.snapshot()
        self.assertNotEqual(once, before)
        self.install(*flags)
        self.assertEqual({k: v for k, v in self.snapshot().items() if "manifest" not in k},
                         {k: v for k, v in once.items() if "manifest" not in k})
        self.uninstall()
        self.assertEqual(self.snapshot(), before)

    def test_codex_only(self):
        self.without_claude()
        self.with_codex("# Mine\r\n\r\ntext")
        self.round_trip()

    def test_codex_without_an_instructions_file(self):
        self.without_claude()
        self.with_codex()
        self.round_trip()

    def test_hermes_only(self):
        self.without_claude()
        self.with_hermes()
        self.round_trip()

    def test_all_three(self):
        self.settings.write_bytes(REAL_SHAPE.encode("utf-8"))
        self.rules.write_bytes(b"# Mine\n")
        self.with_codex("a\n\nb\n")
        self.with_hermes()
        self.round_trip("--agent", "claude-code", "--agent", "codex", "--agent", "hermes")

    def test_uninstall_works_after_the_variable_that_moved_the_home_is_gone(self):
        self.without_claude()
        moved = self.root / "elsewhere"
        moved.mkdir()
        before = self.snapshot()
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(moved)}):
            self.install("--agent", "codex")
            self.assertTrue((moved / "AGENTS.md").exists())
        self.uninstall()
        self.assertEqual(self.snapshot(), before)


class HermesIdentityTests(AgentSandbox):
    """SOUL.md is Hermes's identity: with only our block in it, the block would replace that identity."""

    def test_a_missing_or_blank_soul_is_refused_before_anything_is_written(self):
        for text in (None, "", " \n"):
            with self.subTest(text=text):
                if not self.hermes.exists():
                    self.with_hermes(text)
                elif text is not None:
                    (self.hermes / "SOUL.md").write_text(text, encoding="utf-8")
                before = self.snapshot()
                code, _, err = self.run_cli("install", "--yes", "--agent", "claude-code", "--agent", "hermes")
                self.assertEqual((code, self.snapshot()), (1, before))
                self.assertIn("start `hermes` once", err)

    def test_a_soul_that_holds_only_our_block_is_refused_on_refresh(self):
        self.with_hermes()
        self.install("--agent", "hermes")
        soul = self.hermes / "SOUL.md"
        soul.write_bytes(soul.read_bytes().replace(SOUL.encode(), b"").lstrip())
        self.assertEqual(self.run_cli("install", "--yes", "--agent", "hermes")[0], 1)


class CodexOverrideTests(AgentSandbox):
    def test_an_override_file_that_hides_the_block_is_named(self):
        self.with_codex()
        (self.codex / "AGENTS.override.md").write_text("x", encoding="utf-8")
        self.assertIn("AGENTS.override.md", self.install("--agent", "codex"))

    def test_an_empty_override_is_ignored_as_codex_does(self):
        self.with_codex()
        (self.codex / "AGENTS.override.md").write_text("", encoding="utf-8")
        self.assertNotIn("AGENTS.override.md", self.install("--agent", "codex"))


class AdviceTests(AgentSandbox):
    def text(self, agent, *models):
        self.home.mkdir(exist_ok=True)
        (self.home / "models.json").write_text(json.dumps(models), encoding="utf-8")
        return render(self.home, agent)

    def test_other_agents_get_no_claude_tiers_hook_or_subagent_advice(self):
        for agent in ("codex", "hermes"):
            text = render(self.home, agent)
            self.assertNotRegex(text, r"(?i)haiku|sonnet|opus|hook|subagent|tiers")
            self.assertNotIn("notostack run", text)  # the shipped catalog has no local or free model
            self.assertIn(f"--platform {agent}", text)

    def test_run_is_offered_with_the_sizes_a_cheap_model_takes(self):
        text = self.text("codex", LOCAL, FREE, HAIKU)
        self.assertIn("notostack run --task-type", text)
        self.assertIn("- explain: any size", text)
        self.assertIn("- edit: up to 32000 tokens", text)
        self.assertNotIn("- design", text)
        self.assertIn("only in projects the user has listed", " ".join(text.split()))

    def test_the_claude_fallback_is_named_only_when_the_catalog_has_claude(self):
        self.assertIn("Claude Code login", " ".join(self.text("codex", LOCAL, HAIKU).split()))
        self.assertNotIn("Claude", self.text("codex", LOCAL))


class DoctorTests(AgentSandbox):
    def test_a_recorded_block_is_checked(self):
        from notostack.doctor import OK, WARN, check_rules
        self.with_codex()
        self.assertEqual(check_rules(self.home), [])
        self.install("--agent", "codex")
        self.assertEqual([check.status for check in check_rules(self.home)], [OK])
        (self.codex / "AGENTS.md").write_text("gone\n", encoding="utf-8")
        self.assertEqual([check.status for check in check_rules(self.home)], [WARN])


if __name__ == "__main__":
    unittest.main()
