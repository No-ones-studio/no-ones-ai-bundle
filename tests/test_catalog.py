import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from notostack.catalog import (
    TASK_TYPES,
    TIERS,
    CatalogError,
    load_models,
    load_rules,
    load_subagents,
    parse_models,
    parse_rules,
    parse_subagents,
)
from notostack.settings import save


class ShippedDataTests(unittest.TestCase):
    def test_shipped_models_are_the_three_claude_aliases(self):
        with tempfile.TemporaryDirectory() as home:
            models = load_models(Path(home))
        self.assertEqual([(m.id, m.tier, m.provider, m.limits) for m in models], [
            ("haiku", "haiku", "anthropic", None),
            ("sonnet", "sonnet", "anthropic", None),
            ("opus", "opus", "anthropic", None),
        ])

    def test_shipped_rules_load_without_warnings(self):
        warnings = []
        with tempfile.TemporaryDirectory() as home:
            rules = load_rules(Path(home), warnings.append)
        self.assertEqual(warnings, [])
        self.assertEqual({rule.task_type for rule in rules}, set(TASK_TYPES))

    def test_override_replaces_whole_file(self):
        with tempfile.TemporaryDirectory() as home:
            Path(home, "models.json").write_text(
                json.dumps([{"id": "tiny", "tier": "local", "provider": "ollama"}]), encoding="utf-8"
            )
            self.assertEqual([m.id for m in load_models(Path(home))], ["tiny"])

    def test_override_with_bom_loads(self):
        with tempfile.TemporaryDirectory() as home:
            Path(home, "models.json").write_bytes(
                b"\xef\xbb\xbf" + json.dumps([{"id": "a", "tier": "free", "provider": "p"}]).encode()
            )
            self.assertEqual([m.id for m in load_models(Path(home))], ["a"])

    def test_override_that_is_a_directory_is_an_error(self):
        for filename, loader in (("models.json", load_models), ("rules.json", lambda h: load_rules(h, lambda _: None))):
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as home:
                Path(home, filename).mkdir()
                with self.assertRaises(CatalogError):
                    loader(Path(home))

    def test_the_setting_thinking_counts_for_models_that_know_the_field(self):
        free = {"tier": "free", "provider": "litellm"}
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / "models.json").write_text(json.dumps([{**free, "id": "mine", "effort": "medium"}]), encoding="utf-8")
            (home / "found_models.json").write_text(json.dumps({"checked_at": 1, "providers": [], "models": [
                {"is_usable": True, "model": {**free, "id": "thinks", "effort": "low"}}, {"is_usable": True, "model": {**free, "id": "not"}}]}))
            for value, expected in ((None, "low"), ("by-task", "low"), ("high", "high"), ("auto", None)):
                save(home, {"thinking": value} if value else {})
                self.assertEqual({m.id: m.effort for m in load_models(home)}, {"mine": "medium", "thinks": expected, "not": None})

    def test_an_unknown_effort_is_refused(self):
        with self.assertRaisesRegex(CatalogError, "effort"):
            parse_models(json.dumps([{"id": "a", "tier": "free", "provider": "p", "effort": "huge"}]))

    def test_missing_override_uses_shipped_defaults(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual([m.id for m in load_models(Path(home))], ["haiku", "sonnet", "opus"])
            self.assertEqual(load_rules(Path(home), lambda _: None)[0].id, "trivial")

    def test_os_error_while_reading_is_catalog_error(self):
        with tempfile.TemporaryDirectory() as home:
            Path(home, "models.json").write_text("[]", encoding="utf-8")
            with mock.patch.object(Path, "read_text", side_effect=OSError("disk gone")):
                with self.assertRaises(CatalogError) as caught:
                    load_models(Path(home))
            self.assertIn("disk gone", str(caught.exception))

    def test_tiers_are_fixed_and_ordered(self):
        self.assertEqual(TIERS, ("local", "free", "haiku", "sonnet", "opus"))


class ModelValidationTests(unittest.TestCase):
    def _bad(self, entries):
        with self.assertRaises(CatalogError):
            parse_models(json.dumps(entries))

    def test_rejects_bad_catalogs(self):
        good = {"id": "a", "tier": "free", "provider": "p"}
        self._bad([])
        self._bad({})
        self._bad([{**good, "tier": "gold"}])
        self._bad([good, good])
        self._bad([{**good, "extra": 1}])
        self._bad([{"id": "a", "tier": "free"}])
        self._bad([{**good, "context_tokens": 0}])
        self._bad([{**good, "context_tokens": True}])
        self._bad([{**good, "limits": {"requests_per_window": 5}}])
        self._bad([{**good, "limits": {"requests_per_window": 0, "window_seconds": 5}}])
        self._bad([{**good, "limits": {"bogus": 1}}])

    def test_invalid_json_is_catalog_error(self):
        with self.assertRaises(CatalogError):
            parse_models("{nope")

    def test_limits_parse(self):
        text = json.dumps(
            [{"id": "a", "tier": "free", "provider": "p", "context_tokens": 100,
              "limits": {"requests_per_window": 5, "tokens_per_window": 50, "window_seconds": 60}}]
        )
        model = parse_models(text)[0]
        self.assertEqual((model.context_tokens, model.limits.requests_per_window, model.limits.window_seconds), (100, 5, 60))


class RuleValidationTests(unittest.TestCase):
    def test_rejects_unknown_task_type_and_tier(self):
        for rule in (
            {"id": "x", "task_type": "poetry", "min_tier": "local"},
            {"id": "x", "task_type": "edit", "min_tier": "platinum"},
            {"id": "x", "task_type": "edit", "min_tier": "local", "max_size_tokens": -1},
        ):
            with self.assertRaises(CatalogError):
                parse_rules(json.dumps([rule]), lambda _: None)

    def test_warns_for_task_type_without_unbounded_rule(self):
        warnings = []
        text = json.dumps([{"id": "e", "task_type": "edit", "max_size_tokens": 10, "min_tier": "local"}])
        parse_rules(text, warnings.append)
        self.assertEqual(len(warnings), len(TASK_TYPES))
        self.assertTrue(any("'edit'" in w for w in warnings))

    def test_duplicate_rule_ids_rejected(self):
        rule = {"id": "x", "task_type": "edit", "min_tier": "local"}
        with self.assertRaises(CatalogError):
            parse_rules(json.dumps([rule, rule]), lambda _: None)



class SubagentTableTests(unittest.TestCase):
    RULE = {"id": "x", "task_type": "edit", "min_tier": "local"}

    def test_object_form_and_old_list_form(self):
        text = json.dumps({"rules": [self.RULE], "subagents": {"Explore": "explain", "*": "edit"}})
        self.assertEqual([r.id for r in parse_rules(text, lambda _: None)], ["x"])
        self.assertEqual(parse_subagents(text), {"Explore": "explain"})  # "*" is accepted and has no effect
        self.assertIsNone(parse_subagents(json.dumps([self.RULE])))
        self.assertIsNone(parse_subagents(json.dumps({"rules": [self.RULE]})))  # no table: the shipped one applies

    def test_old_list_override_uses_the_shipped_table(self):
        with tempfile.TemporaryDirectory() as home:
            shipped = load_subagents(Path(home))
            self.assertEqual(set(shipped), {"Explore", "Plan", "claude-code-guide", "statusline-setup"})
            Path(home, "rules.json").write_text(json.dumps([self.RULE]), encoding="utf-8")
            self.assertEqual(load_subagents(Path(home)), shipped)
            Path(home, "rules.json").write_text(
                json.dumps({"rules": [self.RULE], "subagents": {"Plan": "edit"}}), encoding="utf-8"
            )
            self.assertEqual(load_subagents(Path(home)), {"Plan": "edit"})

    def test_rejects_bad_tables(self):
        for data, message in (
            ({"subagents": {}}, "top level"),
            ({"rules": {}, "subagents": {"*": "edit"}}, "rules must be a list"),
            ({"rules": [], "subagents": []}, "must be an object"),
            ({"rules": [], "subagents": {"*": "write"}}, "subagents.\\* must be one of"),
            ("x", "top level"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(CatalogError, message):
                parse_subagents(json.dumps(data))


if __name__ == "__main__":
    unittest.main()
