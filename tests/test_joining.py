"""How a change gets from the copy into the project: checked and repaired in the copy, one after the other, whole or not at all."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from notostack import delegate, joining
from notostack.settings import save
from test_delegate import DelegateSandbox

POSIX_ONLY = unittest.skipIf(os.name == "nt", "a process is not asked about on Windows")


class JoiningSandbox(DelegateSandbox):
    def save_check(self, code):
        """The project's check: Python code that fails by raising."""
        script = self.root / "check.py"
        script.write_text("from pathlib import Path\n" + code, encoding="utf-8")
        self.home.mkdir(exist_ok=True)
        (self.home / "projects.json").write_text(
            json.dumps({"projects": {str(self.repo): {"check": f'"{sys.executable}" "{script}"'}}}), encoding="utf-8")

    def write_each(self, name, *texts):
        """The agent writes the next text each time it is asked; what the project holds at that moment is kept."""
        left, self.project_had = list(texts), []

        def act(cwd):
            path = self.repo / name
            self.project_had.append(path.read_text() if path.exists() else None)
            (cwd / name).write_text(left.pop(0))

        self.act = act

    def patches(self):
        return sorted((self.home / "delegate").glob("*.patch"))


class RepairTests(JoiningSandbox):
    RIGHT = "found = Path('new.txt').read_text() if Path('new.txt').exists() else 'right'\nassert found == 'right', found"

    def test_a_fault_is_repaired_before_the_change_reaches_the_project(self):
        self.save_check(self.RIGHT)
        self.write_each("new.txt", "wrong", "worse", "right")
        code, out, err = self.delegate("--apply", "make it")
        self.assertEqual((code, (self.repo / "new.txt").read_text(), self.project_had, self.left_over()), (0, "right", [None] * 3, []), out + err)
        self.assertIn("repair 2", out)

    def test_it_stops_after_two_repairs_or_when_the_same_error_comes_back(self):
        self.save_check(self.RIGHT)
        for texts, asked in ((("a", "b", "c", "right"), 3), (("a", "a", "right"), 2)):
            with self.subTest(texts):
                self.calls.clear()
                self.write_each("new.txt", *texts)
                code, out, _ = self.delegate("--apply", "make it")
                self.assertEqual((code, len(self.calls), (self.repo / "new.txt").exists()), (1, asked, False))
                self.assertIn("NOT applied", out)
                self.assertIn(str(self.patches()[-1]), out)
                self.assertEqual(self.left_over(), [path.name for path in self.patches()])
                self.patches()[-1].unlink()

    def test_only_the_named_files_are_changed(self):
        (self.repo / "b.txt").write_text("b\n")
        self.git("add", ".")
        self.git("commit", "-qm", "two")

        def act(cwd):
            for name in ("a.txt", "b.txt", "extra.txt", "src/new.txt"):
                (cwd / name).parent.mkdir(exist_ok=True)
                (cwd / name).write_text("changed\n")

        self.act = act
        code, out, err = self.delegate("--apply", "--json", "--only", "a.txt", "--only", "src", "x")
        said = json.loads(out)
        self.assertEqual((code, sorted(said["files"]), said["applied"], self.git("status", "--short", "-uall").split()),
                         (0, ["a.txt", "src/new.txt"], True, ["M", "a.txt", "??", "src/new.txt"]), err)
        self.assertIn("also changed 2 files: b.txt, extra.txt", said["result"])
        self.assertNotIn("+changed", said["result"])
        self.assertIn("+changed", said["whole_result"])
        self.assertIn("outside the repository", self.delegate("--apply", "--only", "../x", "x")[2])

    def test_a_file_outside_that_became_a_folder_costs_nothing(self):
        (self.repo / "b").write_text("b\n")
        (self.repo / "d").mkdir()
        (self.repo / "d" / "x").write_text("x\n")
        self.git("add", ".")
        self.git("commit", "-qm", "two")

        def act(cwd):
            (cwd / "a.txt").write_text("changed\n")
            (cwd / "b").unlink()
            (cwd / "b").mkdir()
            (cwd / "b" / "new").write_text("n\n")
            (cwd / "d" / "x").unlink()
            (cwd / "d").rmdir()
            (cwd / "d").write_text("d\n")

        self.act = act
        code, out, err = self.delegate("--apply", "--only", "a.txt", "x")
        self.assertEqual((code, self.git("status", "--short", "-uall").split()), (0, ["M", "a.txt"]), out + err)
        self.assertIn("also changed 4 files: b, b/new, d, d/x", out)

    def test_a_repair_outside_the_named_files_does_not_count(self):
        self.save_check("assert Path('a.txt').read_text() != 'y\\n' or Path('b.txt').exists(), 'no b'")
        self.act = lambda cwd: [(cwd / name).write_text("y\n") for name in ("a.txt", "b.txt")]
        code, out, _ = self.delegate("--apply", "--only", "a.txt", "x")
        self.assertEqual((code, (self.repo / "a.txt").read_text()), (1, "one\n"))
        self.assertIn("NOT applied", out)

    def test_a_fault_that_was_there_before_is_marked(self):
        self.save_check("raise SystemExit('old fault')")
        self.act = lambda cwd: (cwd / "a.txt").write_text("x\n")
        said = json.loads(self.delegate("--apply", "--json", "x")[1])
        self.assertEqual((said["applied"], said["failed_before"]), (True, True))
        self.save_check("assert Path('a.txt').read_text() == 'x\\n', 'broken'")
        self.act = lambda cwd: (cwd / "a.txt").write_text("z\n")
        said = json.loads(self.delegate("--apply", "--json", "x")[1])
        self.assertEqual((said["applied"], said["failed_before"]), (False, False))

    def test_what_was_thrown_away_is_named_without_a_change_too(self):
        self.act = lambda cwd: (cwd / "other.txt").write_text("x\n")
        for how in ("--apply", "--write"):
            self.assertIn("also changed 1 files: other.txt", self.delegate(how, "--only", "a.txt", "x")[1])
        self.assertIn("other.txt", json.loads(self.delegate("--apply", "--json", "--only", "a.txt", "x")[1])["result"])

    def test_a_change_near_a_replaced_key_goes_in_and_the_key_stays(self):
        key = "gh" + "p_q7Zt9KfL2mXw8RbV4nYc6HdJ3sGp5TaE1uQo"
        lines = ["one", f"key = {key}", "three", "four", "five"]
        (self.repo / "a.txt").write_text("\n".join(lines) + "\n")
        self.git("commit", "-qam", "two")

        def change(old, new):
            def act(cwd):
                text = (cwd / "a.txt").read_text()
                self.assertNotIn(key, text)
                (cwd / "a.txt").write_text(text.replace(old, new))
            return act

        self.act = change("four", "4")
        code, out, err = self.delegate("--apply", "x")
        self.assertEqual((code, (self.repo / "a.txt").read_text()), (0, "\n".join(lines).replace("four", "4") + "\n"), out + err)
        self.assertNotIn(key, out + err)
        self.act = change("one", "1")  # touches the line of the key
        code, out, err = self.delegate("--apply", "x")
        self.assertEqual((code, (self.repo / "a.txt").read_text().startswith("one")), (1, True))
        self.assertIn("beside a key", out + err)
        self.assertFalse([patch for patch in self.patches() if key in patch.read_text()])

    def test_what_the_check_leaves_behind_is_not_part_of_the_change(self):
        self.save_check("Path('report.xml').write_text('x'); Path('a.txt').write_text('by the check')")
        self.act = lambda cwd: (cwd / "new.txt").write_text("x")
        with mock.patch("notostack.joining.run_check", wraps=joining.run_check) as ran:
            code, out, err = self.delegate("--apply", "x")
        self.assertEqual(code, 0, out + err)
        self.assertIn("applied to 1 files: new.txt\n", out)
        self.assertEqual([call.args[1] == self.repo for call in ran.call_args_list], [False, True])

    def test_a_check_that_failed_before_does_not_keep_the_change_out(self):
        self.save_check("import sys\nprint('Ran', len(list(Path('.').glob('*.txt'))), 'tests'); sys.exit('no such tool')")
        self.write_each("new.txt", "one", "two")
        code, out, _ = self.delegate("--apply", "x")
        self.assertEqual((code, (self.repo / "new.txt").read_text(), self.project_had), (1, "two", [None, "one"]))
        self.assertIn("without the change", out)

    def test_packages_that_git_ignores_are_there_for_the_check_only(self):
        (self.repo / ".gitignore").write_text("node_modules/\n.env\n")
        (self.repo / "node_modules").mkdir()
        (self.repo / "node_modules" / "x.js").write_text("x")
        (self.repo / ".env").write_text("secret")
        self.git("add", "."), self.git("commit", "-qm", "ignore")
        self.save_check("import os\nassert Path('node_modules/x.js').exists(); assert 'delegate' not in os.getcwd() or not Path('.env').exists()")
        seen = []
        self.act = lambda cwd: (seen.append((cwd / "node_modules").exists()), (cwd / "a.txt").write_text("two\n"))
        code, out, err = self.delegate("--apply", "x")
        self.assertEqual((code, seen, (self.repo / "node_modules" / "x.js").read_text()), (0, [False], "x"), out + err)
        self.assertIn("applied to 1 files: a.txt\n", out)

    def test_each_check_gets_a_temporary_folder_and_a_port_of_its_own(self):
        with mock.patch("notostack.joining.run_check", return_value=(True, "")) as ran:
            self.save_check("")
            self.act = lambda cwd: (cwd / "a.txt").write_text("two\n")
            self.delegate("--apply", "x")
        env = ran.call_args_list[0].args[3]
        self.assertFalse(os.path.exists(env["TMPDIR"]))
        self.assertGreater(int(env[joining.PORT_ENV]), 0)


class ReviewTests(JoiningSandbox):
    """Faults that a review found in the first version of this."""

    def test_what_one_check_built_does_not_pass_to_the_check_without_the_change(self):
        (self.repo / ".gitignore").write_text("dist/\n")
        self.git("add", "."), self.git("commit", "-qm", "ignore")
        self.save_check("import shutil\nfor p in Path('.').glob('*.txt'):\n    Path('dist').mkdir(exist_ok=True); shutil.copy(p, 'dist')\n"
                        "assert not Path('dist/new.txt').exists(), 'broken'")
        self.write_each("new.txt", "a", "b", "c", "d")
        code, out, _ = self.delegate("--apply", "x")
        self.assertEqual((code, (self.repo / "new.txt").exists()), (1, False), out)

    def test_a_further_failure_is_not_taken_for_the_old_one(self):
        same = joining._adds_no_failure
        old = "FAIL: test_a\n" + "at line 3\n" * 400 + "Ran 5 tests in 0.1s\nFAILED (failures=1)"
        self.assertTrue(same(old, old.replace("Ran 5", "test_new ... ok\nRan 6")))
        self.assertFalse(same(old, "FAIL: test_b\n" + old))
        self.assertFalse(same(old, old.replace("failures=1", "failures=2")))
        self.assertFalse(same("stopped after 60 s", "stopped after 60 s"))

    def test_a_check_without_time_applies_nothing(self):
        self.save_check("")
        self.act = lambda cwd: (cwd / "a.txt").write_text("two\n")
        with mock.patch("notostack.joining.run_check", return_value=(False, "stopped after 60 s")):
            code, out, _ = self.delegate("--apply", "--timeout", "50", "x")
        self.assertEqual((code, (self.repo / "a.txt").read_text()), (1, "one\n"))
        self.assertIn("NOT applied", out)

    def test_a_repair_that_breaks_off_leaves_the_first_version_in_the_patch(self):
        self.save_check("assert not Path('new.txt').exists(), 'no'")
        texts = ["whole", "", "", ""]

        def act(cwd):
            (cwd / "new.txt").write_text(texts[0])
            if texts.pop(0) == "":
                raise joining.AdapterError("broke off")

        self.act = act
        code, out, _ = self.delegate("--apply", "x")
        self.assertEqual((code, "+whole" in self.patches()[0].read_text()), (1, True), out)

    def test_a_change_that_is_in_is_never_called_not_applied(self):
        self.save_check("import sys\nsys.exit('no tool' if not Path('b.txt').exists() else 'other')")
        self.act = lambda cwd: (cwd / ("a.txt" if len(self.calls) == 1 else "b.txt")).write_text("two\n")
        code, out, _ = self.delegate("--apply", "x")
        self.assertEqual((code, (self.repo / "a.txt").read_text(), (self.repo / "b.txt").exists()), (1, "two\n", False))
        self.assertNotIn("NOT applied", out)
        self.assertIn("IS in the files", out)

    def test_an_agent_that_takes_its_change_back_has_not_succeeded(self):
        self.save_check("assert Path('a.txt').read_text() == 'one\\n', 'no'")
        self.act = lambda cwd: (cwd / "a.txt").write_text("two\n" if len(self.calls) == 1 else "one\n", newline="")
        code, out, _ = self.delegate("--apply", "x")
        self.assertEqual(code, 1, out)
        self.assertIn("took its own change back", out)

    def test_only_a_check_that_installs_gets_no_link(self):
        for command, installs in {"yarn": 1, "yarn && yarn test": 1, "pnpm i": 1, "npm ci; npm test": 1, "bun add x": 1, "uv run pytest": 1,
                                  "yarn --frozen-lockfile": 1, "npm test": 0, "yarn test": 0, "pnpm run build": 0, "npx vitest": 0}.items():
            self.assertEqual(bool(joining.INSTALLS.search(command)), bool(installs), command)

    def test_a_repository_that_a_check_makes_does_not_keep_the_change_out(self):
        (self.repo / ".gitignore").write_text("build/\n")
        self.git("add", "."), self.git("commit", "-qm", "ignore")
        self.save_check("import subprocess\nsubprocess.run(['git', 'init', '-q', 'build/fixture'], check=True)")
        self.act = lambda cwd: (cwd / "a.txt").write_text("two\n")
        code, out, err = self.delegate("--apply", "x")
        self.assertEqual((code, (self.repo / "a.txt").read_text()), (0, "two\n"), out + err)


class JoinTests(JoiningSandbox):
    def setUp(self):
        super().setUp()
        self.lines = [f"{number}\n" for number in range(40)]
        (self.repo / "a.txt").write_text("".join(self.lines), newline="")
        self.git("commit", "-qam", "lines")

    def change_line(self, folder, number, text):
        lines = (folder / "a.txt").read_text().splitlines(True)
        (folder / "a.txt").write_text("".join([*lines[:number], f"{text}\n", *lines[number + 1:]]), newline="")

    def test_a_change_beside_another_one_is_brought_up_to_date_and_checked_again(self):
        self.save_check("text = Path('a.txt').read_text()\nassert not ('ours' in text and 'theirs' in text), 'together'")

        def act(cwd):
            if len(self.calls) == 1:
                self.change_line(cwd, 30, "ours")
                self.change_line(self.repo, 3, "theirs")
            else:
                self.change_line(cwd, 30, "fitting")

        self.act = act
        code, out, err = self.delegate("--apply", "x")
        found = (self.repo / "a.txt").read_text()
        self.assertEqual((code, len(self.calls), "theirs" in found, "fitting" in found, "ours" in found), (0, 2, True, True, False), out + err)

    def test_the_same_lines_are_reported_and_never_mixed(self):
        self.act = lambda cwd: (self.change_line(cwd, 3, "ours"), self.change_line(self.repo, 3, "theirs"))
        code, out, _ = self.delegate("--apply", "x")
        found = (self.repo / "a.txt").read_text()
        self.assertEqual((code, "theirs" in found, "ours" in found, "<<<" in found), (1, True, False, False))
        self.assertIn("NOT applied: others changed the same lines of a.txt", out)
        self.assertIn("ours", self.patches()[0].read_text())

    def test_five_at_once_all_arrive(self):
        self.save_check("import time\ntime.sleep(.05)\nassert '<<<' not in Path('a.txt').read_text()")
        together, results, place = threading.Barrier(5), {}, threading.local()

        def act(cwd):
            together.wait(30)
            self.change_line(cwd, place.number * 8, f"by {place.number}")
            (cwd / f"new{place.number}.txt").write_text("x")

        def one(number):
            place.number = number
            results[number] = delegate.delegate(self.home, self.repo, "hermes", f"part {number}", write=True, shell=False, model=None,
                                                timeout=600, clock=time.time, apply=True)

        self.act = act
        threads = [threading.Thread(target=one, args=(number,)) for number in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual({number: report.outcome.is_good for number, report in results.items()}, dict.fromkeys(range(5), True),
                         [report.outcome.text for report in results.values()])
        text = (self.repo / "a.txt").read_text()
        self.assertTrue(all(f"by {number}\n" in text and (self.repo / f"new{number}.txt").exists() for number in range(5)))
        self.assertEqual(self.left_over(), [])

    @POSIX_ONLY
    def test_a_part_waits_for_the_other_one_instead_of_repairing(self):
        self.save_check("assert Path('b.txt').exists() or not Path('c.txt').exists(), 'b.txt is missing'")
        os.environ["CLAUDE_CODE_SESSION_ID"] = "s"
        other = joining.Journal(self.home, "0-other", self.repo, state=joining.RUNNING, applies=True, caller="claude-code:s")
        self.act = lambda cwd: (cwd / "c.txt").write_text("needs b")

        def finish(_):
            (self.repo / "b.txt").write_text("here")
            other.path.unlink(missing_ok=True)

        with mock.patch("notostack.joining.time.sleep", finish):
            (self.home / "delegate").mkdir()
            save(self.home, {"handover-review": "off"})
            other.write()
            self.git("add", "a.txt")
            code, out, err = self.delegate("--apply", "write c.txt, which needs `b.txt`")
        self.assertEqual((code, len(self.calls), (self.repo / "c.txt").exists()), (0, 1, True), out + err)

    def test_a_new_file_of_another_part_comes_into_the_copy(self):
        self.save_check("assert not Path('c.txt').exists() or Path('helper.txt').exists(), 'no helper'")

        def act(cwd):
            (cwd / "c.txt").write_text("needs the helper")
            (self.repo / "helper.txt").write_text("brought by another part")
            joining._remember_joined(self.home, self.repo, ["helper.txt"])

        self.act = act
        code, out, err = self.delegate("--apply", "x")
        self.assertEqual((code, len(self.calls), (self.repo / "c.txt").exists()), (0, 1, True), out + err)

    @POSIX_ONLY
    def test_of_parts_that_wait_for_each_other_the_oldest_goes_on(self):
        (self.home / "delegate").mkdir(parents=True)
        one, two = (joining.Journal(self.home, name, self.repo, state=joining.WAITING, applies=True, caller="s") for name in ("1-a", "2-b"))
        one.write(), two.write()
        self.assertEqual((one.is_first(), two.is_first()), (True, False))
        one.write(state=joining.CHECKING)
        two.write(state=joining.CHECKING)
        self.assertEqual((one.is_first(), two.is_first()), (False, False))


@POSIX_ONLY
class KilledTests(JoiningSandbox):
    def killed_run(self, number, *more):
        """A real process that hands work over with --apply, and gets a signal while the agent works."""
        ready = self.root / "ready"

        def act(cwd):
            (cwd / "a.txt").write_text("half done\n")
            (cwd / "other.txt").write_text("not mine\n")
            ready.touch()
            time.sleep(60)

        self.act = act
        child = os.fork()
        if child == 0:
            try:
                sys.stdout = sys.stderr = open(os.devnull, "w")
                self.delegate("--apply", *more, "x")
            finally:
                os._exit(0)
        while not ready.exists():
            time.sleep(0.02)
        os.kill(child, number)
        os.waitpid(child, 0)
        self.act = lambda cwd: None

    def test_a_stopped_or_killed_run_leaves_its_changes_as_a_patch_and_nothing_else(self):
        for number in (signal.SIGTERM, signal.SIGKILL):
            with self.subTest(number):
                self.killed_run(number, "--only", "a.txt")
                code, _, err = self.delegate("look")
                self.assertEqual((code, len(self.left_over()), (self.repo / "a.txt").read_text()), (0, 1, "one\n"), err)
                self.assertIn("half done", self.patches()[0].read_text())
                self.assertNotIn("not mine", self.patches()[0].read_text())
                self.patches()[0].unlink()
                (self.root / "ready").unlink()

    def test_half_a_change_is_taken_out_again(self):
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        new = "odd [name]*.txt"
        for case, expected in {"half": ("one\n", False, 1), "all": ("two\n", True, 0), "none": ("one\n", False, 1)}.items():
            with self.subTest(case):
                self.act = lambda cwd: ((cwd / "a.txt").write_text("two\n"), (cwd / new).write_text("x\n"))
                self.delegate("--write", "x")
                patch = self.patches()[0]
                (self.home / "delegate" / f"{patch.stem}.pid").write_text(f"{gone.pid}\n{self.repo}\n" + json.dumps(
                    {"state": joining.APPLYING, "files": ["a.txt", new]}))
                if case != "none":
                    (self.repo / "a.txt").write_text("two\n")
                if case == "all":
                    (self.repo / new).write_text("x\n")
                self.act = lambda cwd: None
                _, _, err = self.delegate("look")
                self.assertEqual(((self.repo / "a.txt").read_text(), (self.repo / new).exists(), len(self.patches())), expected, err)
                self.assertIn("a run was killed", err)
                self.git("checkout", "--", "."), self.git("clean", "-fdq")
                [path.unlink() for path in self.patches()]


if __name__ == "__main__":
    unittest.main()
