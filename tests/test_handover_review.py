"""A change that Claude Code handed over is compared with its task by a fresh, cheap Claude before it goes in."""

import json
import os
import unittest
from unittest import mock

from notostack import handover
from notostack.delegate import DelegateError
from notostack.settings import save
from test_joining import JoiningSandbox

CLAUDE = {"type": "result", "subtype": "success", "total_cost_usd": 0.01, "usage": {}, "modelUsage": {"claude-haiku-5-5": {}}}


class HandoverReviewTests(JoiningSandbox):
    def setUp(self):
        super().setUp()
        self.verdicts, self.reviews = [], []
        for patch in (mock.patch.dict(os.environ, {handover.SESSION_ENV: "s1"}),
                      mock.patch("notostack.reviews.shutil.which", lambda name: f"/bin/{name}")):
            patch.start()
            self.addCleanup(patch.stop)

    def agent(self, command, cwd, env, timeout, stdin="", on_line=None):
        if command[0] != "claude":
            return super().agent(command, cwd, env, timeout, stdin, on_line)
        self.reviews.append((command, stdin))
        said = self.verdicts.pop(0)
        return int(said is None), json.dumps({**CLAUDE, "is_error": said is None, "result": said or "limit reached"}), ""

    def hand_over(self, *texts, verdicts=(), args=()):
        self.write_each("new.txt", *texts)
        self.verdicts, self.reviews = list(verdicts), []
        self.calls.clear()
        code, out, err = self.delegate("--apply", *args, "make it right")
        path = self.repo / "new.txt"
        return code, path.read_text() if path.exists() else None, out, err

    def test_a_change_without_a_fault_goes_in_and_is_not_printed_again(self):
        code, text, out, err = self.hand_over("right words", verdicts=["OK"])
        self.assertEqual((code, text, len(self.reviews), len(self.calls)), (0, "right words", 1, 1), out + err)
        command, asked = self.reviews[0]
        self.assertEqual(command[command.index("--model") + 1], "haiku")
        self.assertNotIn("Edit", command[command.index("--tools") + 1])
        self.assertIn("make it right", asked)
        self.assertIn("+right words", asked)
        self.assertIn("found no fault", out)
        self.assertNotIn("+right words", out)

    def test_hermes_repairs_what_the_review_finds_before_the_change_goes_in(self):
        code, text, out, err = self.hand_over("wrong", "right", verdicts=["new.txt:1 is wrong", "OK"])
        self.assertEqual((code, text, self.project_had, len(self.reviews)), (0, "right", [None, None], 2), out + err)
        self.assertIn("new.txt:1 is wrong", self.calls[1][0][-1])
        self.assertIn("found no fault", out)
        self.assertNotIn("repair 1", out)
        self.assertNotIn("check its claims yourself", out)
        [path] = (self.home / "delegate").glob("*-report.txt")
        self.assertIn(str(path), out)
        self.assertIn("repair 1", path.read_text())
        self.assertIn("+right", path.read_text())

    def test_faults_that_are_left_are_named(self):
        code, text, out, err = self.hand_over("wrong", "worse", verdicts=["first", "second fault"])
        self.assertEqual((code, text, len(self.calls)), (0, "worse", 2), out + err)
        self.assertIn("second fault", out)
        self.assertNotIn("found no fault", out)

    def test_a_repair_that_breaks_the_check_is_taken_back(self):
        self.save_check("found = Path('new.txt').read_text() if Path('new.txt').exists() else 'good'\nassert found == 'good', found")
        code, text, out, err = self.hand_over("good", "bad", verdicts=["a fault"])
        self.assertEqual((code, text, len(self.reviews)), (0, "good", 1), out + err)
        self.assertIn("a fault", out)
        self.assertIn("taken back", out)
        self.assertNotIn("repair 1", out)

    def test_a_repair_that_ends_in_an_error_does_not_cost_the_change(self):
        def act(cwd):
            if self.verdicts:
                (cwd / "new.txt").write_text("good")
            else:
                raise DelegateError("Hermes is gone")

        self.act, self.verdicts = act, ["a fault"]
        code, out, err = self.delegate("--apply", "make it")
        text = (self.repo / "new.txt").read_text()
        self.assertEqual((code, text), (0, "good"), out + err)
        self.assertIn("a fault", out)

    def test_known_faults_are_named_when_the_second_look_fails(self):
        code, text, out, err = self.hand_over("wrong", "worse", verdicts=["loses data", None])
        self.assertEqual((code, text), (0, "worse"), out + err)
        self.assertIn("loses data", out)
        self.assertIn("+worse", out)

    def test_a_repair_after_the_review_is_reviewed_too(self):
        self.save_check("import sys\nfound = Path('new.txt').read_text() if Path('new.txt').exists() else ''\nassert found == 'two', 'fails'")
        code, text, out, err = self.hand_over("one", "two", verdicts=["OK", "OK"])
        self.assertEqual((code, text, len(self.reviews)), (0, "two", 2), out + err)

    def test_the_change_is_in_the_whole_result_for_a_plan(self):
        said = json.loads(self.hand_over("right words", verdicts=["OK"], args=("--json",))[2])
        self.assertIn("+right words", said["whole_result"])
        self.assertNotIn("+right words", said["result"])
        self.assertIn("found no fault", said["result"])
        self.assertTrue(said["is_clean"])
        (self.repo / "new.txt").unlink()
        self.assertFalse(json.loads(self.hand_over("a", "b", verdicts=["x", "y"], args=("--json",))[2])["is_clean"])

    def test_faults_are_named_when_the_change_does_not_go_in(self):
        with mock.patch("notostack.joining.Joiner._apply_if_unmoved", lambda *_: (None, "it does not fit")):
            code, text, out, err = self.hand_over("wrong", "worse", verdicts=["first", "second fault"])
        self.assertEqual((code, text), (1, None), out + err)
        self.assertIn("second fault", out)

    def test_ok_with_more_words_is_ok_and_ok_with_faults_is_no_answer(self):
        self.assertIn("found no fault", self.hand_over("a", verdicts=["OK - it meets the task."])[2])
        (self.repo / "new.txt").unlink()
        self.assertIn("not reviewed", self.hand_over("a", verdicts=["OK\n\n1. a.py:3 loses data"])[2])

    def test_without_an_answer_the_change_goes_in_and_is_printed(self):
        code, text, out, err = self.hand_over("right words", verdicts=[None])
        self.assertEqual((code, text), (0, "right words"), out + err)
        self.assertIn("+right words", out)
        self.assertIn("not reviewed", out)

    def test_a_change_that_hermes_takes_back_is_not_reviewed(self):
        self.save_check("assert not Path('new.txt').exists()")
        left = [lambda path: path.write_text("x"), lambda path: path.unlink()]
        self.act = lambda cwd: left.pop(0)(cwd / "new.txt")
        code, out, err = self.delegate("--apply", "make it")
        self.assertEqual((code, self.reviews), (1, []), out + err)
        self.assertIn("took its own change back", out)

    def test_no_review_when_it_is_off(self):
        save(self.home, {"handover-review": "off"})
        self.assertIn("+one", self.hand_over("one")[2])
        self.assertEqual(self.reviews, [])

    def test_no_review_when_claude_code_did_not_start_it(self):
        del os.environ[handover.SESSION_ENV]
        self.assertIn("+one", self.hand_over("one")[2])
        self.assertEqual(self.reviews, [])


if __name__ == "__main__":
    unittest.main()
