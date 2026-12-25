import copy
import json
import unittest
from pathlib import Path

from notostack.registry import RegistryError, ToolSpec, find_tool, load_bundled_registry, load_registry

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "tool_fixture.json"
FIXTURE_ENTRY = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))[0]


def _entry(**changes):
    entry = copy.deepcopy(FIXTURE_ENTRY)
    entry.update(changes)
    return [entry]


class RegistryParseTests(unittest.TestCase):
    def test_fixture_parses_to_tool_spec(self):
        specs = load_registry(FIXTURE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(
            specs,
            (ToolSpec("fixture-tool", "9.9.9", "MIT", "https://example.invalid/LICENSE", True),),
        )

    def test_shipped_registry_has_only_verified_tools(self):
        self.assertEqual([(s.tool, s.pinned_version) for s in load_bundled_registry()], [("litellm", "1.110.1"), ("auto-handoff", "0.1.0"), ("ccusage", "20.1.3"),
                          ("ponytail", "5.4.0"), ("caveman", "5.1.0"), ("fastapi", "0.162.5")])

    def test_find_tool_returns_spec_or_none(self):
        specs = load_registry(json.dumps(_entry()))
        self.assertEqual(find_tool(specs, "fixture-tool"), specs[0])
        self.assertIsNone(find_tool(specs, "missing"))

    def test_rejects_invalid_json(self):
        with self.assertRaises(RegistryError):
            load_registry("[")

    def test_rejects_non_list(self):
        with self.assertRaises(RegistryError):
            load_registry("{}")

    def test_rejects_non_object_entry(self):
        with self.assertRaises(RegistryError):
            load_registry("[1]")

    def test_rejects_missing_and_unknown_fields(self):
        missing = copy.deepcopy(FIXTURE_ENTRY)
        del missing["license"]
        with self.assertRaisesRegex(RegistryError, "missing fields"):
            load_registry(json.dumps([missing]))
        with self.assertRaisesRegex(RegistryError, "unknown fields"):
            load_registry(json.dumps(_entry(extra=True)))

    def test_rejects_range_version(self):
        with self.assertRaisesRegex(RegistryError, "exact version"):
            load_registry(json.dumps(_entry(pinned_version=">=9")))

    def test_rejects_non_https_license_url(self):
        for bad in ("http://example.invalid/LICENSE", "LICENSE", ""):
            with self.subTest(url=bad), self.assertRaisesRegex(RegistryError, "license_url"):
                load_registry(json.dumps(_entry(license_url=bad)))

    def test_rejects_non_boolean_needs_node(self):
        with self.assertRaisesRegex(RegistryError, "needs_node"):
            load_registry(json.dumps(_entry(needs_node="yes")))

    def test_rejects_blank_text_fields(self):
        with self.assertRaisesRegex(RegistryError, "non-empty"):
            load_registry(json.dumps(_entry(tool="  ")))

    def test_rejects_duplicate_tool_names(self):
        with self.assertRaisesRegex(RegistryError, "duplicate"):
            load_registry(json.dumps(_entry() + _entry()))


if __name__ == "__main__":
    unittest.main()
