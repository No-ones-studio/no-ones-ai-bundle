import json
import tempfile
import unittest
from pathlib import Path

from notostack.agents import AGENTS
from notostack.manifest import read_manifest
from notostack.markers import BlockError
from notostack.shared_rules import BLOCK_ID, SharedRulesError, install, render, uninstall

USER_TEXT = b"# My rules\r\n\r\nBe brief.\r\n"


class RenderTests(unittest.TestCase):
    def test_generated_from_rules_json(self):
        with tempfile.TemporaryDirectory() as home:
            text = render(Path(home))
            self.assertTrue(text.startswith("## Model routing (notostack)\n"))
            self.assertIn("Tiers, cheapest first: haiku, sonnet, opus.", text)
            self.assertIn("- edit: any size haiku", text)
            self.assertIn("- debug: up to 64000 tokens haiku, larger sonnet", text)
            self.assertIn("- design: up to 64000 tokens sonnet, larger opus", text)
            self.assertIn("Explore: explain; Plan: design;", text)
            self.assertIn("any other: keeps the model it has.", text)
            self.assertFalse(text.endswith("\n"))
            Path(home, "rules.json").write_text(json.dumps({
                "rules": [{"id": "t", "task_type": "trivial", "min_tier": "haiku"}], "subagents": {"*": "trivial"}
            }))
            text = render(Path(home))
            self.assertIn("- trivial: any size haiku", text)
            self.assertIn("- design: \n", text)  # a task type without rules lists nothing

    def test_the_shipped_catalog_names_no_local_or_free_tier(self):
        with tempfile.TemporaryDirectory() as home:
            text = render(Path(home))
            self.assertNotRegex(text, r"\b(local|free)\b")
            self.assertNotIn("notostack run", text)

    def test_only_tiers_with_a_model_are_named_and_the_rule_moves_up(self):
        claude = {"id": "haiku", "tier": "haiku", "provider": "anthropic"}
        local = {"id": "q", "tier": "local", "provider": "ollama"}
        free = {"id": "f", "tier": "free", "provider": "litellm"}
        cases = {
            "local, free and claude": (
                [local, free, claude], "local, free, haiku",
                ["- trivial: any size local", "- edit: up to 4000 tokens local, up to 32000 tokens free, larger haiku"],
            ),
            "local and claude": (
                [local, claude], "local, haiku",
                ["- trivial: any size local", "- edit: up to 4000 tokens local, larger haiku"],
            ),
            "free and claude": (
                [free, claude], "free, haiku",
                ["- trivial: any size free", "- edit: up to 32000 tokens free, larger haiku"],
            ),
        }
        for name, (models, tiers, lines) in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as home:
                Path(home, "models.json").write_text(json.dumps(models))
                text = render(Path(home))
                self.assertIn(f"Tiers, cheapest first: {tiers}.", text)
                for line in lines:
                    self.assertIn(line, text)
                served = {m["tier"] for m in models}
                for absent in {"local", "free"} - served:
                    self.assertNotRegex(text, rf"\b{absent}\b")

    def test_a_catalog_that_cannot_serve_a_rule_says_no_model(self):
        local = {"id": "q", "tier": "local", "provider": "ollama"}
        with tempfile.TemporaryDirectory() as home:
            Path(home, "models.json").write_text(json.dumps([local]))
            text = render(Path(home))
            self.assertIn("Tiers, cheapest first: local.", text)
            self.assertIn("- edit: up to 4000 tokens local, larger no model", text)
            self.assertIn("- debug: any size no model", text)
            self.assertNotIn("haiku", text)

    def test_run_is_suggested_only_for_tiers_the_catalog_can_serve(self):
        claude = {"id": "haiku", "tier": "haiku", "provider": "anthropic"}
        local = {"id": "q", "tier": "local", "provider": "ollama"}
        free = {"id": "f", "tier": "free", "provider": "litellm"}
        with tempfile.TemporaryDirectory() as home:
            self.assertNotIn("notostack run", render(Path(home)), "the shipped catalog has only Claude models")
            expected = {
                "local": ((local, claude), "minimum tier is local or lower,", "to a local model"),
                "free": ((free, claude), "minimum tier is free or lower,", "to a free model"),
                "both": ((local, free), "minimum tier is free or lower,", "to a local or free model"),
            }
            for name, (models, tasks, target) in expected.items():
                with self.subTest(name):
                    Path(home, "models.json").write_text(json.dumps(models))
                    text = " ".join(render(Path(home)).split())
                    self.assertIn("notostack run --task-type", text)
                    self.assertIn(tasks, text)
                    self.assertIn(target, text)
            Path(home, "models.json").write_text(json.dumps([claude]))
            Path(home, "shared_rules.md").write_text("[$run_advice]\n")
            self.assertEqual(render(Path(home)), "[]")

    def test_template_override_and_bad_placeholders(self):
        with tempfile.TemporaryDirectory() as home:
            Path(home, "shared_rules.md").write_text("Tiers: $tiers\n")
            self.assertEqual(render(Path(home)), "Tiers: haiku, sonnet, opus")
            for template in ("$unknown", "cost: $", "${tiers"):
                with self.subTest(template=template):
                    Path(home, "shared_rules.md").write_text(template)
                    with self.assertRaisesRegex(SharedRulesError, "placeholder"):
                        render(Path(home))

    def test_the_agents_from_sot(self):
        files = {name: agent.rules_file for name, agent in AGENTS.items()}
        self.assertEqual(files, {"claude-code": "CLAUDE.md", "codex": "AGENTS.md", "hermes": "SOUL.md"})
        self.assertEqual(BLOCK_ID, "routing")  # recorded in manifests, so it cannot change


class InstallTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        root = Path(self._dir.name)
        self.home, self.claude = root / "home", root / "claude"
        self.home.mkdir()
        self.claude.mkdir()
        self.claude_md = self.claude / "CLAUDE.md"
        self.roots = {"claude-code": self.claude}

    def tearDown(self):
        self._dir.cleanup()

    def test_round_trip_is_byte_identical_and_idempotent(self):
        for original in (USER_TEXT, b"# No final newline", b"# Unix\n\ntext\n"):
            with self.subTest(original=original):
                self.claude_md.write_bytes(original)
                install(self.home, self.roots)
                once = self.claude_md.read_bytes()
                install(self.home, self.roots)
                self.assertEqual(self.claude_md.read_bytes(), once)
                self.assertEqual(once.count(b"<!-- notostack:begin routing -->"), 1)
                self.assertIn(render(self.home).splitlines()[0].encode(), once)
                self.assertEqual(len(read_manifest(self.home).blocks), 1)
                uninstall(self.home)
                self.assertEqual(self.claude_md.read_bytes(), original)
                self.assertEqual(read_manifest(self.home).blocks, ())

    def test_rules_change_refreshes_the_copy(self):
        install(self.home, self.roots)
        (self.home / "shared_rules.md").write_text("v2 $tiers\n")
        install(self.home, self.roots)
        self.assertIn("v2 haiku, sonnet, opus", self.claude_md.read_text())
        self.assertNotIn("Model routing", self.claude_md.read_text())

    def test_created_file_is_removed(self):
        install(self.home, self.roots)
        self.assertTrue(read_manifest(self.home).blocks[0].created_file)
        install(self.home, self.roots)
        self.assertTrue(read_manifest(self.home).blocks[0].created_file)
        uninstall(self.home)
        self.assertEqual(list(self.claude.iterdir()), [])

    def test_user_text_added_later_is_kept(self):
        install(self.home, self.roots)
        self.claude_md.write_text(self.claude_md.read_text() + "\nmine\n")
        uninstall(self.home)
        self.assertEqual(self.claude_md.read_text(), "\nmine\n")

    def test_refusals_write_nothing(self):
        self.claude_md.write_text("<!-- notostack:begin routing -->\n")
        with self.assertRaises(BlockError):
            install(self.home, self.roots)
        self.assertFalse((self.home / "manifest.json").exists())
        with self.assertRaisesRegex(SharedRulesError, "is Claude Code installed"):
            install(self.home, {"claude-code": self.claude / "missing"})

    def test_uninstall_when_the_file_is_gone(self):
        install(self.home, self.roots)
        self.claude_md.unlink()
        uninstall(self.home)
        self.assertEqual(read_manifest(self.home).blocks, ())


if __name__ == "__main__":
    unittest.main()
