import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from notostack import __version__
from notostack.hook_handler import respond, run_hook
from notostack.hook_log import LOG_FILENAME, read_records
from notostack.runner import estimate_tokens

NOW = 1_800_000_000.0  # 2027-01-15T08:00:00+00:00
SECRET_PROMPT = "PROMPT-TEXT-THAT-MUST-NOT-BE-LOGGED " * 3


def event(tool_input, tool_name="Agent"):
    return {"hook_event_name": "PreToolUse", "tool_name": tool_name, "tool_input": tool_input,
            "session_id": "sess-1", "cwd": "/tmp", "tool_use_id": "toolu_1"}


class DecisionLogTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.home = Path(self._dir.name)

    def tearDown(self):
        self._dir.cleanup()

    def logged(self):
        records, _ = read_records(self.home)
        return list(records)

    def test_changed_decision_is_logged_with_its_fields(self):
        respond(event({"prompt": SECRET_PROMPT, "subagent_type": "Explore", "model": "opus"}), self.home, NOW)
        self.assertEqual(self.logged(), [{
            "ts": "2027-01-15T08:00:00+00:00",
            "session_id": "sess-1",
            "tool_use_id": "toolu_1",
            "tool_name": "Agent",
            "subagent_type": "Explore",
            "task_type": "explain",
            "size_tokens": estimate_tokens(SECRET_PROMPT),
            "requested_model": "opus",
            "routed_tier": "haiku",
            "changed": True,
            "notostack_version": __version__,
        }])

    def test_prompt_text_never_reaches_the_log(self):
        respond(event({"prompt": SECRET_PROMPT, "subagent_type": "Explore"}), self.home, NOW)
        raw = (self.home / LOG_FILENAME).read_text(encoding="utf-8")
        self.assertNotIn("PROMPT-TEXT", raw)

    def test_unchanged_decision_is_logged_with_null_request(self):
        respond(event({"prompt": "p", "subagent_type": "Plan", "model": "haiku"}), self.home, NOW)
        (record,) = self.logged()
        self.assertEqual(record["requested_model"], "haiku")
        self.assertEqual(record["routed_tier"], "sonnet")
        self.assertIs(record["changed"], False)

    def test_missing_model_and_type_are_logged_as_null_and_default(self):
        respond(event({"prompt": "p"}, tool_name="Task"), self.home, NOW)
        (record,) = self.logged()
        self.assertIsNone(record["requested_model"])
        self.assertEqual(record["subagent_type"], "general-purpose")
        self.assertIs(record["changed"], False)
        self.assertEqual(record["tool_name"], "Task")

    def test_a_call_that_is_not_routed_is_logged_without_a_task_or_tier(self):
        for subagent in ("security-reviewer", "fork"):
            respond(event({"prompt": "p", "subagent_type": subagent}), self.home, NOW)
        for record in self.logged():
            with self.subTest(subagent=record["subagent_type"]):
                self.assertEqual((record["task_type"], record["routed_tier"], record["changed"]), (None, None, False))

    def test_missing_session_and_tool_ids_are_null(self):
        bare = {"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {"prompt": "p"}}
        respond(bare, self.home, NOW)
        (record,) = self.logged()
        self.assertIsNone(record["session_id"])
        self.assertIsNone(record["tool_use_id"])

    def test_non_subagent_events_are_not_logged(self):
        respond(event({"command": "ls"}, tool_name="Bash"), self.home, NOW)
        self.assertEqual(self.logged(), [])

    def test_alias_outside_the_ladder_is_logged_unchanged(self):
        self.assertIsNone(respond(event({"prompt": "p", "subagent_type": "Plan", "model": "fable"}), self.home, NOW))
        (record,) = self.logged()
        self.assertEqual(record["requested_model"], "fable")
        self.assertIs(record["changed"], False)

    def test_non_string_model_is_logged_as_null(self):
        respond(event({"prompt": "p", "subagent_type": "Plan", "model": ["opus"]}), self.home, NOW)
        (record,) = self.logged()
        self.assertIsNone(record["requested_model"])


class FailOpenLoggingTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.home = Path(self._dir.name)

    def tearDown(self):
        self._dir.cleanup()

    def run_with(self, text):
        out = io.StringIO()
        code = run_hook(lambda: text, out.write, self.home, NOW)
        return code, out.getvalue()

    def test_logging_error_does_not_change_output_or_exit_code(self):
        text = json.dumps(event({"prompt": "p", "subagent_type": "Explore"}))
        expected = self.run_with(text)
        with mock.patch("notostack.hook_handler.append_record", side_effect=OSError("disk full")):
            self.assertEqual(self.run_with(text), expected)
        self.assertEqual(expected[0], 0)
        self.assertIn("hookSpecificOutput", json.loads(expected[1]))

    def test_logging_error_on_unchanged_decision_still_exits_zero_with_no_output(self):
        text = json.dumps(event({"prompt": "p", "subagent_type": "Explore", "model": "haiku"}))
        with mock.patch("notostack.hook_handler.append_record", side_effect=OSError("read-only")):
            self.assertEqual(self.run_with(text), (0, ""))

    def test_unwritable_home_still_emits_the_routing_output(self):
        missing = self.home / "no-such-dir"
        out = io.StringIO()
        code = run_hook(lambda: json.dumps(event({"prompt": "p", "subagent_type": "Explore"})),
                        out.write, missing, NOW)
        self.assertEqual(code, 0)
        self.assertIn("hookSpecificOutput", json.loads(out.getvalue()))
