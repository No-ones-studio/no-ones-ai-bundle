"""Bad plans are refused before anything starts, and the parts of a good one run in the right order."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from notostack import handover, plan
from test_setup import Sandbox

# In the place of `notostack delegate`: writes when it began and ended, and answers like it.
STAND_IN = """import json, sys, time
name, folder = sys.argv[1:3]
task = sys.stdin.read()
open(f"{folder}/{name}.begun", "w").write(str(time.time()))
time.sleep(0.3)
open(f"{folder}/{name}.ended", "w").write(str(time.time()))
if "BREAK" in task:
    print(json.dumps({"error": "no model answered"}))
    sys.exit(1)
print(json.dumps({"report": "r" * 5000 + ("\\nopen: old.py:3 rounds down\\nchanged: x" if "DOUBT" in task else ""), "files": ["x"], "result": "applied to 1 files: x", "whole_result": "THE CHANGE", "applied": True,
                  "failed_before": "OLD FAULT" in task, "is_clean": "CLEAN" in task,
                  **({"thrown_away": "it also changed z.py"} if "OUTSIDE" in task else {})}))
sys.exit("FAIL" in task or "OLD FAULT" in task)
"""


def part(name, files, needs=(), goal="build it", **more):
    return {"name": name, "goal": goal, "files": files, "needs": list(needs), "done": "the tests pass", **more}


class PlanSandbox(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = Path(tempfile.mkdtemp(dir=self.root)).resolve()
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "one"]):
            (self.repo / "old.py").write_text("x\n")
            (self.repo / ".env").write_text("x\n")
            subprocess.run(["git", "-C", str(self.repo), *args], check=True)
        before = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, before)

    def plan(self, action, *parts, text=None):
        path = self.root / "plan.json"
        path.write_text(json.dumps({"parts": parts}) if text is None else text)
        return self.run_cli("plan", action, str(path))


class CheckTests(PlanSandbox):
    def test_a_good_plan_can_start(self):
        code, out, err = self.plan("check", part("a", ["src/a.py", "tests"]), part("b", ["src/b.py"]), part("c", ["src/a.py"], ["a"], "use src/b.py"),
                                   part("d", [".github/x.yml"], ["b"], "like src/b.py, see https://example.com/a/b.html"))
        self.assertEqual((code, out), (1, out))
        self.assertIn("c names src/b.py, which b makes: if it uses that file, it must need b", out)
        code, out, err = self.plan("check", part("a", ["src/a.py", "tests"]), part("b", ["src/b.py"]), part("c", ["src/a.py"], ["a", "b"], "use src/b.py"))
        self.assertEqual((code, out), (0, "The plan can start: 3 parts.\n"), err)
        self.assertEqual(self.plan("check", part("text_csv", ["a.py"]))[0], 0)

    def test_bad_plans_are_refused_with_the_reason(self):
        a, b = part("a", ["a.py"]), part("b", ["b.py"])
        for parts, why in (
            ([part("a", ["a.py"], ["b"]), part("b", ["b.py"], ["c"]), part("c", ["c.py"], ["a"]), part("d", ["d.py"], ["a"])], "in a circle: a, b, c"),
            ([part("a", ["a.py"], ["a"])], "in a circle: a"),
            ([a, part("b", ["b.py"], ["x"])], "it needs 'x', and there is no such part"),
            ([a, part("b", ["a.py"])], "a and b both own a.py"),
            ([part("a", ["src/"]), part("b", ["./src/deep/b.py"])], "a and b both own src"),
            ([part("a", ["."]), b], "a and b both own b.py"),
            ([a, a], "two parts are called 'a'"),
            ([part("a", [])], "'files' is empty"),
            ([part("a", ["a.py"], goal=" ")], "'goal' is empty"),
            ([part("a", ["../a.py"])], "must be a path inside the project"),
            ([part("a", ["/etc/x"])], "must be a path inside the project"),
            ([part("a", ["*.py"])], "must be a path inside the project"),
            ([part("a", [".env"])], ".env is on the list of private files"),
            ([part("a", ["deploy/new/server.key"])], "server.key is on the list of private files"),
            ([part("a", ["a.py"], goal="use models.py"), part("m", ["models.py"])], "a names models.py, which m makes"),
            ([part("a", ["a.py"], goal="use ./src/zz.py."), part("m", ["src/zz.py"])], "a names src/zz.py, which m makes"),
            ([part("A b", ["a.py"])], "small letters"),
            ([part("a", ["a.py"], model="x")], "unknown field 'model'"),
            ([{"name": "a", "goal": "x", "files": ["a.py"]}], "'done' is missing"),
            ([part("a", "a.py")], "'files' must be a list"),
            ([part("a", ["a.py"], goal="x" * 100_001)], "longer than"),
            ([part(f"p{n}", [f"{n}.py"]) for n in range(13)], "at most 12"),
        ):
            with self.subTest(why):
                code, out, _ = self.plan("check", *parts)
                self.assertEqual((code, why in out, "nothing has started" in out), (1, True, True), out)
        for text in ("no json", "[]", '{"parts": []}', '{"parts": [1]}'):
            self.assertEqual(self.plan("check", text=text)[0], 1)

    def test_a_file_that_a_later_part_makes_may_be_named(self):
        code, out, _ = self.plan("check", part("api", ["src/api.py"], goal="src/cli.py will use it, run the tests"), part("cli", ["src/cli.py"], ["api"]),
                                 part("t", ["tests"], ["cli"]), part("other", ["models.py"], goal="write my_models.py-like code and the tests"))
        self.assertEqual(code, 0, out)

    def test_a_file_that_another_part_changes_at_the_same_time_is_a_note(self):
        (self.repo / "src").mkdir()
        (self.repo / "src" / "old.py").write_text("x")
        code, _, err = self.plan("check", part("a", ["src/old.py"]), part("b", ["b.py"], goal="read src/old.py"))
        self.assertEqual(code, 0)
        self.assertIn("b names src/old.py, which a changes at the same time", err)


class RunTests(PlanSandbox):
    def setUp(self):
        super().setUp()
        self.times = self.root / "times"
        self.times.mkdir()
        self.started = {}

        def command(one, earlier, project, timeout):
            self.started[one.name] = REAL_COMMAND(one, earlier, project, timeout)
            return [sys.executable, "-c", STAND_IN, one.name, str(self.times)]

        patch = mock.patch("notostack.plan._command", command)
        patch.start()
        self.addCleanup(patch.stop)

    def at(self, name):
        return float((self.times / name).read_text())

    def test_parts_run_side_by_side_and_after_the_ones_they_need(self):
        code, out, err = self.plan("run", part("a", ["old.py"]), part("b", ["b.py"]), part("c", ["c.py"], ["a", "b"]))
        self.assertEqual(code, 0, out + err)
        self.assertIn("3 of 3 parts are done", out)
        self.assertLess(max(self.at("a.begun"), self.at("b.begun")), min(self.at("a.ended"), self.at("b.ended")))
        self.assertGreater(self.at("c.begun"), max(self.at("a.ended"), self.at("b.ended")))
        self.assertIn("--include=old.py", self.started["c"])  # it may be new to git, and c builds on it
        self.assertEqual([one for one in self.started["c"] if one.startswith("--only")], ["--only=c.py"])
        self.assertLess(len(out), 6000)
        self.assertNotIn("THE CHANGE", out)
        [path] = (self.home / "delegate").glob("*-c.txt")
        self.assertIn("THE CHANGE", path.read_text())
        self.assertIn(str(path), out)

    def test_a_part_that_a_review_passed_takes_one_line(self):
        code, out, err = self.plan("run", part("a", ["a.py"], goal="CLEAN"), part("b", ["b.py"], goal="CLEAN"), part("c", ["c.py"]))
        self.assertEqual(code, 0, out + err)
        self.assertIn("found no fault", out)
        [path] = (self.home / "delegate").glob("*-a.txt")
        self.assertIn(f"- a: x ({path.name})", out)
        self.assertIn("rrr", path.read_text())
        self.assertNotIn("## a", out)
        self.assertIn("## c: done", out)
        self.assertEqual(out.count("rrr" * 100), 4)  # only c's report, and that is cut

    def test_an_open_point_stays_visible_when_a_part_takes_one_line(self):
        out = self.plan("run", part("a", ["a.py"], goal="CLEAN DOUBT"))[1]
        self.assertRegex(out, r"- a: x \(.*-a\.txt\)\n  Hermes says is open: old\.py:3 rounds down\n")
        self.assertNotIn("rrr", out)

    def test_a_reviewed_part_whose_check_fails_or_that_went_outside_is_shown_in_full(self):
        self.assertIn("## a: done", self.plan("run", part("a", ["a.py"], goal="CLEAN OUTSIDE"))[1])
        out = self.plan("run", part("a", ["a.py"], goal="CLEAN FAIL"))[1]
        self.assertIn("## a: NOT done", out)
        self.assertNotIn("found no fault", out)

    def test_a_reviewed_part_whose_report_could_not_be_saved_is_shown(self):
        with mock.patch("notostack.delegate.atomic_write_text", side_effect=OSError("disk full")):
            out = self.plan("run", part("a", ["a.py"], goal="CLEAN"))[1]
        self.assertIn("could not be saved: disk full", out)
        self.assertIn("rrr", out)

    def test_what_needs_a_failed_part_does_not_start_and_the_rest_goes_on(self):
        for word, why in (("BREAK", "no model answered"), ("FAIL", "applied to 1 files")):
            with self.subTest(word):
                code, out, _ = self.plan("run", part("a", ["a.py"], goal=word), part("b", ["b.py"], ["a"]), part("c", ["c.py"], ["b"]), part("d", ["d.py"]))
                self.assertEqual(code, 1)
                self.assertIn("1 of 4 parts are done", out)
                self.assertIn(why, out)
                self.assertIn("not started, because it needs a", out)
                self.assertIn("not started, because it needs b", out)
                self.assertFalse((self.times / "b.begun").exists())

    def test_a_check_that_failed_before_does_not_hold_the_next_part_up(self):
        code, out, _ = self.plan("run", part("a", ["a.py"], goal="OLD FAULT"), part("b", ["b.py"], ["a"]))
        self.assertEqual((code, (self.times / "b.begun").exists()), (1, True))
        self.assertIn("## a: applied, and the project's check fails as it did before", out)
        self.assertIn("1 of 2 parts are done", out)

    def test_an_error_in_one_part_leaves_the_others_alone(self):
        code, out, _ = self.plan("run", part("a", ["a.py"], goal="half \ud83d"), part("b", ["b.py"]))
        self.assertEqual((code, (self.times / "b.ended").exists()), (1, True))
        self.assertIn("## a: NOT done\n\nit failed: ", out)
        with mock.patch("notostack.delegate.atomic_write_text", side_effect=OSError("disk full")):
            code, out, _ = self.plan("run", part("a", ["a.py"]))
        self.assertEqual(code, 0)
        self.assertIn("could not be saved: disk full", out)

    def test_a_later_part_gets_what_an_earlier_one_really_made(self):
        (self.repo / "x").write_text("new")
        self.plan("run", part("a", ["."]), part("b", ["."], ["a"]))
        self.assertEqual([one for one in self.started["b"] if one.startswith("--include")], [f"--include={self.repo / 'x'}"])

    @unittest.skipIf(os.name == "nt", "sessions")
    def test_ctrl_c_in_the_terminal_does_not_reach_the_parts_directly(self):
        with mock.patch("test_plan.STAND_IN", STAND_IN.replace("time.sleep(0.3)", "import os; open(f'{folder}/sid', 'w').write(str(os.getsid(0)))")):
            self.plan("run", part("a", ["a.py"]))
        self.assertNotEqual(int((self.times / "sid").read_text()), os.getsid(0))

    def test_a_part_that_starts_during_a_stop_does_not_run(self):
        runner = plan.Runner(self.home, self.repo, [plan.Part("a", "g", ("a.py",), "d")], None, time.time)
        runner.stop()
        self.assertEqual(runner._start(runner.parts[0])[2], "stopped")
        self.assertFalse((self.times / "a.begun").exists())

    def test_claudes_edits_wait_until_the_last_part_has_ended(self):
        self.home.mkdir(exist_ok=True)
        handover.begin(self.home, "s1", self.repo, time.time())
        with mock.patch.dict(os.environ, {handover.SESSION_ENV: "s1"}), mock.patch("notostack.handover.ended", wraps=handover.ended) as ended:
            self.assertEqual(self.plan("run", part("a", ["a.py"]), part("b", ["b.py"], ["a"]))[0], 0)
        self.assertEqual(ended.call_count, 1)
        self.assertFalse((self.home / "handovers" / "s1").exists())
        self.assertTrue(handover.HANDOVER.search("notostack plan run - <<'EOF'"))
        self.assertFalse(handover.HANDOVER.search("notostack plan check x"))

    @unittest.skipIf(os.name == "nt", "signals")
    def test_a_stop_ends_the_parts_at_work_and_starts_no_other(self):
        threading.Timer(0.6, os.kill, (os.getpid(), signal.SIGTERM)).start()
        with mock.patch("test_plan.STAND_IN", STAND_IN.replace("0.3", "30")):
            begun = time.monotonic()
            code, _, err = self.plan("run", *(part(f"p{n}", [f"{n}.py"]) for n in range(7)))
        self.assertEqual((code, time.monotonic() - begun < 10, list(self.times.glob("*.ended"))), (1, True, []))
        self.assertIn("stopped", err)


REAL_COMMAND = plan._command
