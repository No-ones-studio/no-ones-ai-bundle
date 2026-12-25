"""The hook that holds Claude's edits back until Hermes has done a large job."""

import argparse
import io
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from notostack import delegate, handover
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
        for command in ("ls -la src && git status --short", "cd src; grep -rn 'def x' . | head -5", "cat a.py 2>/dev/null", "git diff 2>&1 | tail"):
            self.assertIsNone(self.bash(command), command)
        for command in ("cat > a.py <<'E'\nx\nE", "python3 make.py", "sed -i s/a/b/ a.py", "git apply x.patch", "ls && rm a.py", "echo $(rm a.py)",
                        "find . -name x -delete", "git"):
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

    def test_old_ones_are_cleared_away(self):
        self.respond()
        os.utime(self.home / handover.DIRNAME / "s", (1, 1))
        self.respond(session_id="t")
        self.assertEqual([path.name for path in Path(self.home / handover.DIRNAME).iterdir()], ["t"])


if __name__ == "__main__":
    unittest.main()
