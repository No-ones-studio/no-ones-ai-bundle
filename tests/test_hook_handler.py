import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from notostack import hook_handler
from notostack.hook_handler import main, matcher, respond, run_hook
from notostack.settings import save

NOW = 1_800_000_000.0


def event(tool_input, tool_name="Agent", hook_event_name="PreToolUse"):
    return {"hook_event_name": hook_event_name, "tool_name": tool_name, "tool_input": tool_input,
            "session_id": "s", "cwd": "/tmp", "tool_use_id": "t"}


class RespondTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.home = Path(self._dir.name)

    def tearDown(self):
        self._dir.cleanup()

    def write_table(self, subagents):
        rules = json.loads((Path(hook_handler.__file__).parent / "data" / "rules.json").read_text())
        (self.home / "rules.json").write_text(json.dumps({**rules, "subagents": subagents}))

    def model_after(self, **tool_input):
        output = respond(event({"prompt": "find the config loader", "description": "d", **tool_input}), self.home, NOW)
        return None if output is None else output["hookSpecificOutput"]["updatedInput"]["model"]

    def test_missing_model_is_set_to_the_routed_tier(self):
        self.assertEqual(self.model_after(subagent_type="Explore"), "haiku")
        self.assertEqual(self.model_after(subagent_type="Plan"), "sonnet")

    def test_prompt_length_does_not_change_the_route(self):
        for subagent in ("Explore", "Plan"):
            with self.subTest(subagent=subagent):
                self.assertEqual(self.model_after(subagent_type=subagent, prompt="x" * 4 * 64_001),
                                 self.model_after(subagent_type=subagent, prompt="x"))

    def test_types_the_table_does_not_name_keep_their_model(self):
        # A custom agent's own model is in its definition, which the call does not show, so nothing is set.
        for asked in ({}, {"model": "opus"}, {"model": "haiku"}):
            for kind in ({"subagent_type": "security-reviewer"}, {"subagent_type": "general-purpose"}, {}):
                with self.subTest(asked=asked, kind=kind):
                    self.assertIsNone(self.model_after(**kind, **asked))

    def test_a_fork_is_never_changed_even_when_the_table_names_it(self):
        self.write_table({"fork": "explain"})
        self.assertIsNone(self.model_after(subagent_type="fork"))
        self.assertIsNone(self.model_after(subagent_type="fork", model="opus"))

    def test_naming_a_type_in_rules_json_opts_it_in(self):
        self.write_table({"general-purpose": "edit", "my-reviewer": "design"})
        self.assertEqual(self.model_after(), "haiku")  # a missing type is general-purpose
        self.assertEqual(self.model_after(subagent_type="my-reviewer", model="opus"), "sonnet")

    def test_the_old_catch_all_entry_no_longer_routes(self):
        self.write_table({"Explore": "explain", "*": "edit"})
        self.assertIsNone(self.model_after(subagent_type="security-reviewer"))
        self.assertEqual(self.model_after(subagent_type="Explore"), "haiku")

    def test_never_raises_only_lowers(self):
        self.assertEqual(self.model_after(subagent_type="Explore", model="opus"), "haiku")
        self.assertEqual(self.model_after(subagent_type="Explore", model="sonnet"), "haiku")
        self.assertIsNone(self.model_after(subagent_type="Plan", model="haiku"))  # asked lower than routed
        self.assertIsNone(self.model_after(subagent_type="Plan", model="sonnet"))  # equal
        self.assertEqual(self.model_after(subagent_type="Explore", model="fable"), "fable")  # outside the ladder

    def test_searching_and_reading_think_briefly_unless_the_call_or_the_user_says_otherwise(self):
        def effort(**tool_input):
            output = respond(event({"prompt": "p", **tool_input}), self.home, NOW)
            return output and output["hookSpecificOutput"]["updatedInput"].get("effort")

        self.assertEqual(effort(subagent_type="Explore"), "low")
        self.assertEqual(effort(subagent_type="Explore", model="haiku"), "low")
        self.assertEqual(effort(subagent_type="Explore", effort="high"), "high")
        self.assertIsNone(effort(subagent_type="Plan"))
        self.assertIsNone(effort(subagent_type="general-purpose"))
        save(self.home, {"thinking": "low"})
        self.assertIsNone(effort(subagent_type="Explore", model="haiku"))

    def test_output_keeps_other_fields_and_explains_the_change(self):
        tool_input = {"prompt": "p", "description": "d", "subagent_type": "Explore", "model": "opus"}
        output = respond(event(tool_input, tool_name="Task"), self.home, NOW)["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PreToolUse")
        self.assertEqual(output["updatedInput"], {**tool_input, "model": "haiku", "effort": "low"})
        self.assertNotIn("permissionDecision", output)
        self.assertIn("model to haiku (requested: opus)", output["additionalContext"])
        self.assertIn("Task type explain from subagent type Explore", output["additionalContext"])
        self.assertNotIn("tokens", output["additionalContext"])

    def test_other_tools_and_events_are_untouched(self):
        for payload in (event({"command": "ls"}, tool_name="Bash"), event({}, hook_event_name="PostToolUse"),
                        event("not a dict"), [], {"tool_name": "Agent"}):
            with self.subTest(payload=payload):
                self.assertIsNone(respond(payload, self.home, NOW))

    def test_subagent_table_comes_from_rules_json(self):
        self.write_table({"Explore": "design"})
        self.assertEqual(self.model_after(subagent_type="Explore"), "sonnet")


class RunHookTests(unittest.TestCase):
    def run_hook(self, text, home):
        out = io.StringIO()
        code = run_hook(lambda: text, out.write, home, NOW)
        return code, out.getvalue()

    def test_fails_open_with_no_output(self):
        with tempfile.TemporaryDirectory() as home:
            Path(home, "models.json").write_text(json.dumps([{"id": "q", "tier": "local", "provider": "ollama"}]))
            no_claude_models = json.dumps(event({"prompt": "p", "subagent_type": "Explore"}))
            for text in ("not json", no_claude_models, json.dumps(event({"prompt": 5}))):
                with self.subTest(text=text):
                    self.assertEqual(self.run_hook(text, Path(home)), (0, ""))
            Path(home, "rules.json").write_text("{broken")
            self.assertEqual(self.run_hook(json.dumps(event({})), Path(home)), (0, ""))

    def test_a_newer_ledger_fails_open_and_is_not_touched(self):
        with tempfile.TemporaryDirectory() as home:
            ledger = Path(home, "ledger.json")
            ledger.write_text(json.dumps({"schema_version": 3, "models": {}}), encoding="utf-8")
            before = ledger.read_bytes()
            self.assertEqual(self.run_hook(json.dumps(event({"prompt": "p", "subagent_type": "Explore"})), Path(home)), (0, ""))
            self.assertEqual((ledger.read_bytes(), sorted(p.name for p in Path(home).iterdir())), (before, ["ledger.json"]))

    def test_writes_one_json_object(self):
        with tempfile.TemporaryDirectory() as home:
            code, out = self.run_hook(json.dumps(event({"prompt": "p", "subagent_type": "Explore"})), Path(home))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["updatedInput"]["model"], "haiku")

    def test_matcher_is_built_from_the_handler_table(self):
        self.assertEqual(matcher(), "Agent|Task")
        with mock.patch.dict(hook_handler.HANDLERS, {"Bash": lambda *a: None}):
            self.assertEqual(matcher(), "Agent|Task|Bash")


class EntryPointTests(unittest.TestCase):
    def test_module_entry_point(self):
        with tempfile.TemporaryDirectory() as home:
            args = [sys.executable, "-m", "notostack.hook_handler", "--home", home]
            done = subprocess.run(args, input=json.dumps(event({"prompt": "p", "subagent_type": "Explore"})).encode(), capture_output=True)
            self.assertEqual((done.returncode, done.stderr), (0, b""))
            self.assertEqual(json.loads(done.stdout)["hookSpecificOutput"]["updatedInput"]["model"], "haiku")
            broken = subprocess.run(args, input=b"\xff\xfe garbage", capture_output=True)
            self.assertEqual((broken.returncode, broken.stdout, broken.stderr), (0, b"", b""))

    def test_main_home_argument(self):
        with mock.patch.object(hook_handler, "run_hook", return_value=0) as run:
            self.assertEqual(main(["--home", "/h"]), 0)
            self.assertEqual(run.call_args.args[2], Path("/h"))
            main(["--home"])  # no value: the default home
            self.assertEqual(run.call_args.args[2], hook_handler.notostack_home())
        with mock.patch.object(hook_handler, "_home", side_effect=RuntimeError):
            self.assertEqual(main([]), 0)


if __name__ == "__main__":
    unittest.main()
