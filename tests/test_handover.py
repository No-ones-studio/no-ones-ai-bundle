"""The hook that holds Claude's edits back until Hermes has done a large job."""

import argparse
import io
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from notostack import handover
from notostack import delegate, handover
from notostack.claude_adapter import STARTED_ENV
from notostack.settings import save
from test_sorting import SortingSandbox

NOW = 1_000_000.0
HAND_OVER = 'notostack delegate --to hermes --apply "build it"'


class HandoverTests(SortingSandbox):
    def tool(self, name, now=NOW + 1, session="s", **given):
        """The reason why the call has to wait, or None."""
        found = handover.respond({"hook_event_name": "PreToolUse", "session_id": session, "cwd": str(self.repo), "tool_name": name,
                                  "tool_input": given}, self.home, now)
        if found is None:
            return None
        self.assertEqual(found["hookSpecificOutput"]["permissionDecision"], "deny")
        return found["hookSpecificOutput"]["permissionDecisionReason"]

    def edit(self, **more):
        return self.tool("Write", file_path=str(self.repo / "a.py"), content="x", **more)

    def bash(self, command, **more):
        return self.tool("Bash", command=command, **more)

    def test_edits_wait_after_a_large_job_and_only_in_that_session_and_project(self):
        self.assertIsNone(self.edit())
        self.assertIn("cannot edit files", self.respond())
        self.assertIn("this edit waits for Hermes", self.edit())
        self.assertIsNotNone(self.tool("Edit", file_path="src/a.py"))
        self.assertIsNotNone(self.tool("NotebookEdit", notebook_path=str(self.repo / "a.ipynb")))
        self.assertIsNone(self.edit(session="other"))
        self.assertIsNone(self.edit(session="../s"))
        self.assertIsNone(self.tool("Write", file_path=str(self.root / "task.txt")))
        self.assertIsNone(self.tool("Read", file_path=str(self.repo / "a.py")))

    def test_commands_that_only_read_go_through(self):
        self.respond()
        for command in ("ls -la src && git status --short", "cd src; grep -rn 'def x' . | head -5", "cat a.py 2>/dev/null", "git diff 2>&1 | tail",
                        "notostack report --json | head", "notostack models", "notostack gateway status", "notostack work --help"):
            self.assertIsNone(self.bash(command), command)
        for command in ("cat > a.py <<'E'\nx\nE", "python3 make.py", "sed -i s/a/b/ a.py", "git apply x.patch", "ls && rm a.py", "echo $(rm a.py)",
                        "find . -name x -delete", "git", "notostack models --check", "notostack settings hand-over off", "notostack work x",
                        "notostack"):
            self.assertIn("this command waits", self.bash(command) or "", command)

    def test_the_next_message_of_the_user_lifts_it_but_not_a_notice_of_claude_code(self):
        self.respond()
        self.respond("<task-notification>a task has ended</task-notification>")
        self.assertIsNotNone(self.edit())
        self.respond("do it yourself")
        self.assertIsNone(self.edit())

    def test_advice_blocks_nothing_and_off_asks_nobody(self):
        save(self.home, {"hand-over": "advice"})
        self.assertIn("ignore this", self.respond())
        self.assertIsNone(self.edit())
        save(self.home, {"hand-over": "off"})
        self.assertIsNone(self.respond())
        self.assertEqual(len(self.asked), 1)

    def test_small_work_is_not_held_back(self):
        self.respond(answer="KEEP")
        self.assertIsNone(self.edit())

    def test_a_handover_that_never_begins_or_never_ends_does_not_hold_claude_forever(self):
        self.respond(now=NOW)
        self.assertIsNone(self.bash(HAND_OVER, now=NOW + 5))
        self.assertIsNotNone(self.edit(now=NOW + 20))
        self.assertIsNone(self.edit(now=NOW + 40), "it was refused")
        self.respond(now=NOW)
        handover.started(self.home, "s", "1", 540, NOW)
        self.assertIsNotNone(self.edit(now=NOW + 600))
        self.assertIsNone(self.edit(now=NOW + 700), "it was killed")

    def test_the_end_of_the_command_lets_claude_edit_whatever_came_of_it(self):
        args = argparse.Namespace(to="hermes", timeout=None)
        for outcome in (0, 1, RuntimeError("x")):
            for session, is_free in (("s", True), ("other", False)):
                with self.subTest(outcome=outcome, session=session):
                    self.respond()

                    def task(args, home, clock):
                        self.assertIsNotNone(self.edit(now=NOW + 500))
                        if isinstance(outcome, Exception):
                            raise outcome
                        return outcome

                    with mock.patch("notostack.delegate._run_task", task), mock.patch.dict(os.environ, {handover.SESSION_ENV: session}):
                        try:
                            self.assertEqual(delegate.run(args, self.home, lambda: NOW), outcome)
                        except RuntimeError:
                            pass
                    self.assertEqual(self.edit() is None, is_free)

    def test_with_several_parts_the_last_one_ends_it(self):
        self.respond()
        for part in ("1", "2"):
            handover.started(self.home, "s", part, 540, NOW)
        self.assertFalse(handover.is_alone(self.home, "s", "1"))
        handover.ended(self.home, "s", "1", NOW + 50)
        self.assertIsNotNone(self.edit(now=NOW + 60))
        self.assertTrue(handover.is_alone(self.home, "s", "2"))
        handover.ended(self.home, "s", "2", NOW + 70)
        self.assertIsNone(self.edit(now=NOW + 80))

    def test_any_fault_lets_the_edit_through(self):
        self.respond()
        (self.home / handover.DIRNAME / "s").write_text("{}")
        good = {"hook_event_name": "PreToolUse", "session_id": "s", "tool_name": "Write", "tool_input": {"file_path": str(self.repo / "a")}}
        for text in ("", "[]", json.dumps(good)):
            with mock.patch("sys.stdin", mock.Mock(buffer=io.BytesIO(text.encode()))), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(handover.main(["--home", str(self.home)]), 0)
            self.assertEqual(out.getvalue(), "")

    def agent(self, prompt="read all of src", now=NOW, healthy=True, **more):
        with mock.patch("notostack.gateway.status", lambda home: mock.Mock(healthy=healthy)):
            return self.tool("Agent", now=now, prompt=prompt, **more)

    def test_a_general_subagent_is_offered_to_hermes_once(self):
        self.assertIn("notostack delegate --to hermes", self.agent())
        self.assertIsNone(self.agent("read  all of\nsrc"), "the same task again")
        self.assertIsNotNone(self.agent("another task", subagent_type="Explore"))
        self.assertIsNotNone(self.agent(session="other"))
        self.assertIsNone(self.edit(), "edits are not held")
        for kind in ("fork", "Plan", "my-reviewer"):
            self.assertIsNone(self.agent("new", subagent_type=kind))

    def test_after_a_report_the_first_edit_is_asked_to_go_to_hermes(self):
        edit = {"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "Edit", "cwd": str(self.repo),
                "tool_input": {"file_path": str(self.repo / "a.py")}}
        handover.reported(self.home, "s1", self.repo, 100.0)
        with mock.patch("notostack.handover._can_hand_over", return_value=True):
            read = {**edit, "tool_name": "Bash", "tool_input": {"command": "git diff"}}
            self.assertIsNone(handover.respond(read, self.home, 101.0))
            first = handover.respond(edit, self.home, 102.0)
            self.assertIn("--apply", first["hookSpecificOutput"]["permissionDecisionReason"])
            self.assertIsNone(handover.respond(edit, self.home, 103.0), "the same edit again goes through")
            handover.reported(self.home, "s1", self.repo, 100.0)
            self.assertIsNone(handover.respond(edit, self.home, 100.0 + handover.FIX_SECONDS + 1), "long after the report")

    def test_after_a_handover_that_failed_subagents_start_at_once(self):
        args = argparse.Namespace(to="hermes", timeout=None)
        for code, is_free in ((0, False), (delegate.FAILURE_EXIT_CODE, True)):
            with mock.patch("notostack.delegate._run_task", lambda *_: code), mock.patch.dict(os.environ, {handover.SESSION_ENV: "s"}):
                delegate.run(args, self.home, lambda: NOW)
            self.assertEqual(self.agent(f"after {code}", now=NOW + 5) is None, is_free)
        self.assertIsNotNone(self.agent("later", now=NOW + handover.AFTER_FAILURE_SECONDS + 1))

    def test_subagents_start_where_hermes_cannot_work_or_the_user_said_so(self):
        self.assertIsNone(self.agent(healthy=False))
        for name in (delegate.RUNNING_ENV, STARTED_ENV):
            with mock.patch.dict(os.environ, {name: "1"}):
                self.assertIsNone(self.agent())
        for off in ({"agents-to-hermes": "off"}, {"agents-to-hermes": "on", "hand-over": "off"}):
            save(self.home, off)
            self.assertIsNone(self.agent())

    def test_old_ones_are_cleared_away(self):
        self.respond()
        os.utime(self.home / handover.DIRNAME / "s", (1, 1))
        self.respond(session_id="t")
        self.assertEqual([path.name for path in Path(self.home / handover.DIRNAME).iterdir()], ["t"])


if __name__ == "__main__":
    unittest.main()
