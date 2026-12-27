"""Claude's review of Hermes's work, with a stand-in for claude, in a throwaway repository."""

import io
import json
import os
import subprocess
import sys
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from notostack import reviews
from notostack.adapters import AdapterError, Completion
from notostack.fileio import file_lock
from notostack.ledger import load_ledger
from notostack.manifest import OwnedBlock, update_manifest
from notostack.settings import save
from notostack.work import _lock_path
from test_setup import Sandbox

LIMIT = AdapterError("claude: You've hit your limit")


class ReviewTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.home.mkdir()
        self.git("init", "-q")
        (self.repo / "a.py").write_text("one\n")
        self.git("add", ".")
        self.git("commit", "-qm", "first")
        (self.repo / "a.py").write_text("two\n")
        (self.repo / "new.py").write_text("three\n")
        block = OwnedBlock(path=str(self.claude / "CLAUDE.md"), block_id="cooperation", created_file=True)
        update_manifest(self.home, lambda manifest: replace(manifest, blocks=(block,)))
        os.environ.pop("NOTOSTACK_DELEGATED", None)
        for name, value in {"notostack.reviews.shutil.which": lambda name: name, "notostack.reviews.current_project": lambda: self.repo}.items():
            patch = mock.patch(name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.calls, self.answers, self.checks, self.limits = [], [], [], []
        self.now, self.takes = 1_800_000_000.0, 0
        self.tools = reviews.Tools(self.claude_says, self.check_says, lambda: self.now)

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "-C", str(self.repo), *args], check=True)

    def claude_says(self, prompt, cwd, write, model, timeout, log, thinking):
        self.calls.append((prompt, cwd, write, model))
        self.thinking = thinking
        self.limits.append(timeout)
        self.now += self.takes
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return model, Completion(answer, "claude-sonnet", 7, cost_usd=0.1)

    def check_says(self, check, project, timeout):
        return self.checks.pop(0)

    def with_check(self, *results):
        (self.home / "projects.json").write_text(json.dumps({"projects": {str(self.repo): {"check": "make test"}}}), encoding="utf-8")
        self.checks = list(results)

    def ask(self, step=0, files=("a.py", "new.py"), **more):
        return reviews.respond({"project": str(self.repo), "task": "Change one to two", "files": list(files), "step": step, **more},
                               self.home, self.tools)

    def test_good_work_ends_after_the_check_and_one_review_that_only_reads(self):
        self.with_check((True, ""))
        self.answers = ["OK."]
        self.assertEqual(self.ask(files=[str(self.repo / "a.py"), "new.py", str(self.root / "elsewhere")]), reviews.Verdict())
        (prompt, cwd, write, model), = self.calls
        self.assertEqual((cwd, write, model), (self.repo, False, "sonnet"))
        for text in ("Change one to two", "-one\n+two", "New files, read them: new.py"):
            self.assertIn(text, prompt)
        self.assertNotIn("elsewhere", prompt)
        self.assertEqual(sum(usage.requests for usage in load_ledger(self.home / "ledger.json").models.values()), 1)
        self.assertEqual(len(list((self.home / "runs").iterdir())), 1)

    def test_a_failing_check_goes_back_to_hermes_without_claude(self):
        self.with_check((False, "1 failed"))
        found = self.ask()
        self.assertIn("1 failed", found.message)
        self.assertEqual((found.is_last, self.calls), (False, []))

    def test_hermes_gets_one_try_then_claude_repairs(self):
        self.answers = ["a.py:1 is wrong"]
        first = self.ask()
        self.assertIn("a.py:1 is wrong", first.message)
        self.assertFalse(first.is_last)
        self.answers = ["a.py:1 is still wrong", "I changed line 1"]
        second = self.ask(step=1)
        self.assertIn("I changed line 1", second.message)
        self.assertTrue(second.is_last)
        self.assertEqual(self.thinking, "high", "the repair after a failed try")
        self.assertEqual([write for _, _, write, _ in self.calls], [False, False, True])
        self.assertIn("still wrong", self.calls[-1][0])

    def test_claude_repairs_a_check_that_still_fails_and_the_user_hears_if_it_goes_on_failing(self):
        self.with_check((False, "1 failed"), (False, "1 failed"))
        self.answers = ["tried"]
        self.assertIn("`make test` still fails", self.ask(step=1).message)
        self.assertEqual([write for _, _, write, _ in self.calls], [True])

    def test_without_quota_the_review_waits_until_the_user_runs_it(self):
        self.answers = [LIMIT]
        found = self.ask()
        self.assertTrue(found.is_last)
        self.assertIn("hit your limit", found.message)
        self.git("add", ".")
        self.git("commit", "-qm", "second")
        self.assertIn("Change one to two", self.run_cli("reviews")[1])
        with mock.patch("notostack.reviews.Tools", lambda: self.tools):
            self.answers = [LIMIT]
            self.assertEqual(self.run_cli("reviews", "--run")[0], 1)
            self.assertEqual(len(reviews.read_waiting(self.home)), 1)
            self.answers = ["a.py:1 is wrong"]
            code, out, _ = self.run_cli("reviews", "--run")
        self.assertEqual(code, 0)
        self.assertIn("a.py:1 is wrong", out)
        self.assertIn("-one\n+two", self.calls[-1][0])
        self.assertIn("no review is waiting", self.run_cli("reviews")[1])

    def test_faults_that_claude_cannot_repair_are_told_and_the_review_waits(self):
        self.answers = ["a.py:1 is wrong", LIMIT]
        found = self.ask(step=1)
        self.assertIn("a.py:1 is wrong", found.message)
        self.assertTrue(found.is_last)
        self.assertEqual(len(reviews.read_waiting(self.home)), 1)
        self.assertEqual(self.run_cli("reviews", "--clear")[0], 0)
        self.assertEqual(reviews.read_waiting(self.home), [])

    def test_claude_stops_before_hermes_does_and_begins_nothing_that_cannot_end_in_time(self):
        self.answers = ["OK"]
        self.ask(seconds=200)
        self.assertEqual(self.limits, [200])
        self.takes, self.answers = 175, ["a.py:1 is wrong"]
        found = self.ask(step=1, seconds=200)
        self.assertIn("no time was left", found.message)
        self.assertEqual([write for _, _, write, _ in self.calls], [False, False])
        self.assertIn("no time was left", self.ask(seconds=20).message)
        self.assertEqual(len(reviews.read_waiting(self.home)), 2)

    def test_when_hermes_stops_first_the_review_and_what_it_started_stop(self):
        started, late = self.root / "started", self.root / "late"
        (self.repo / "slow.py").write_text(f"import pathlib, time\npathlib.Path({str(started)!r}).touch()\ntime.sleep(4)\n"
                                           f"pathlib.Path({str(late)!r}).touch()\n")
        (self.home / "projects.json").write_text(json.dumps({"projects": {str(self.repo): {
            "check": f'"{sys.executable}" slow.py'}}}), encoding="utf-8")
        command = [sys.executable, "-m", "notostack.reviews", "--home", str(self.home)]
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env={**os.environ, "PYTHONPATH": str(Path(reviews.__file__).parents[1])}) as process:
            process.stdin.write(json.dumps({"project": str(self.repo), "files": ["a.py"], "step": 0}).encode() + b"\n")
            process.stdin.flush()
            end = time.monotonic() + 20
            while not started.exists() and time.monotonic() < end:
                time.sleep(0.05)
            self.assertTrue(started.exists())
            process.stdin.close()
            self.assertEqual(process.stdout.read(), b"")
        time.sleep(4.5)
        self.assertFalse(late.exists())

    def test_nothing_is_reviewed_where_it_should_not_be(self):
        nothing = reviews.Verdict()
        self.assertEqual(self.ask(files=[str(self.root / "elsewhere")]), nothing)
        self.assertEqual(self.ask(project=str(self.root)), nothing)
        self.assertEqual(self.ask(project=""), nothing)
        with mock.patch.dict(os.environ, {"NOTOSTACK_DELEGATED": "1"}):
            self.assertEqual(self.ask(), nothing)
        with file_lock(_lock_path(self.home, self.repo)):
            self.assertEqual(self.ask(), nothing)
        save(self.home, {"claude-review": False})
        self.assertEqual(self.ask(), nothing)
        save(self.home, {"claude-review": True})
        (self.home / "manifest.json").unlink()
        self.assertEqual(self.ask(), nothing)
        self.assertEqual(self.calls, [])

    def test_the_plugins_command_answers_in_json_or_fails(self):
        for text, code in (('{"project": ""}', 0), ("{", 1)):
            with mock.patch("sys.stdin", mock.Mock(buffer=io.BytesIO(text.encode()))), \
                    mock.patch("notostack.reviews._end_with_input"), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as out, mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(reviews.main(["--home", str(self.home)]), code)
            if not code:
                self.assertEqual(json.loads(out.getvalue()), {"message": None, "is_last": True})


if __name__ == "__main__":
    unittest.main()
