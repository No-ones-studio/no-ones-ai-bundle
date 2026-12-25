"""`notostack work`: agents take over from each other. No real agent runs here."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from notostack import cli, work
from notostack.adapters import AdapterError, Completion
from notostack.agents import CLAUDE_CODE, HERMES
from notostack.settings import save

BOTH = [HERMES, CLAUDE_CODE]


def turn(agent, asked=None, problem=None, is_checked=None):
    return work.Turn(agent, asked, asked or "m", 1, 2, 0.0, problem, is_checked, (), "")


def failed(agent, asked=None, problem=None):
    return turn(agent, asked, problem, False)


class ChooseTests(unittest.TestCase):
    def choose(self, turns, answer=(HERMES, None), agents=BOTH, first=None, wanted="auto"):
        def ask():
            if isinstance(answer, Exception):
                raise answer
            return answer

        return work.choose(agents, turns, first, wanted, ask)

    def test_the_judge_decides_who_begins(self):
        self.assertEqual(self.choose([]), (HERMES, None))
        self.assertEqual(self.choose([], (CLAUDE_CODE, "opus")), (CLAUDE_CODE, "opus"))

    def test_the_users_choice_comes_first(self):
        self.assertEqual(self.choose([], (CLAUDE_CODE, "opus"), first=HERMES), (HERMES, None))
        self.assertEqual(self.choose([], first=CLAUDE_CODE), (CLAUDE_CODE, None), "its own model")
        self.assertEqual(self.choose([], first=CLAUDE_CODE, wanted="opus"), (CLAUDE_CODE, "opus"))

    def test_after_a_failure_somebody_else_goes_on(self):
        self.assertEqual(self.choose([failed(HERMES)]), (CLAUDE_CODE, "sonnet"))
        self.assertEqual(self.choose([failed(HERMES)], (CLAUDE_CODE, "haiku")), (CLAUDE_CODE, "haiku"))

    def test_a_claude_model_that_failed_gives_way_to_a_stronger_one(self):
        turns = [failed(HERMES), failed(CLAUDE_CODE, "haiku")]
        self.assertEqual(self.choose(turns, (CLAUDE_CODE, "haiku")), (CLAUDE_CODE, "sonnet"))
        turns.append(failed(CLAUDE_CODE, "sonnet"))
        self.assertEqual(self.choose(turns, (CLAUDE_CODE, "haiku")), (CLAUDE_CODE, "opus"))
        turns.append(failed(CLAUDE_CODE, "opus"))
        self.assertEqual(self.choose(turns, (CLAUDE_CODE, "haiku")), (CLAUDE_CODE, "opus"))

    def test_without_an_answer_the_free_one_begins_and_claude_repairs(self):
        for problem in (AdapterError("x"), ValueError("x")):
            self.assertEqual(self.choose([], problem), (HERMES, None))
            self.assertEqual(self.choose([failed(HERMES)], problem), (CLAUDE_CODE, "sonnet"))
            self.assertEqual(self.choose([], problem, [CLAUDE_CODE]), (CLAUDE_CODE, "sonnet"))

    def test_hermes_goes_on_when_claudes_plan_is_used_up_or_claude_is_missing(self):
        turns = [failed(HERMES), failed(CLAUDE_CODE, "sonnet", "You've hit your usage limit"), failed(HERMES)]
        self.assertEqual(self.choose(turns, (CLAUDE_CODE, "opus")), (HERMES, None))
        self.assertEqual(self.choose([failed(HERMES)], (CLAUDE_CODE, "opus"), [HERMES]), (HERMES, None))

    def test_a_named_model_is_the_only_claude_model(self):
        self.assertEqual(self.choose([failed(HERMES)], (CLAUDE_CODE, "opus"), wanted="haiku"), (CLAUDE_CODE, "haiku"))
        turns = [failed(CLAUDE_CODE, "haiku")]
        self.assertEqual(self.choose(turns, (CLAUDE_CODE, "opus"), wanted="haiku"), (HERMES, None))
        self.assertEqual(self.choose(turns, (CLAUDE_CODE, "opus"), [CLAUDE_CODE], wanted="haiku"), (CLAUDE_CODE, "haiku"))


class JudgeTests(unittest.TestCase):
    def judge(self, said, agents=BOTH):
        self.prompts = []
        adapter = lambda model, prompt: (self.prompts.append(prompt), Completion(said, model, 1))[1]  # noqa: E731
        with mock.patch("notostack.work.claude_cli", lambda *args, **options: adapter):
            return work.judge(Path("/h"), "the job", agents, [failed(HERMES, problem="too slow")], "1 test failed")

    def test_it_sees_the_job_and_the_history_and_answers_in_json(self):
        said = 'Sure:\n```json\n{"agent": "claude-code", "model": "opus", "why": "traps"}\n```'
        self.assertEqual(self.judge(said), (CLAUDE_CODE, "opus"))
        for words in ("the job", "too slow", "1 test failed", '"hermes"'):
            self.assertIn(words, self.prompts[0])
        self.judge(said, [CLAUDE_CODE])
        self.assertNotIn('agent "hermes"', self.prompts[0])

    def test_an_answer_that_is_no_choice_is_an_error(self):
        for said in ("", "opus", '{"agent": "claude-code", "model": "gpt"}', '{"agent": "codex"}', "{broken}"):
            with self.subTest(said=said), self.assertRaises(ValueError):
                self.judge(said)


class WorkTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home, self.project = Path(directory.name, "home"), Path(directory.name, "project")
        self.project.mkdir()
        self.calls, self.plan = [], []
        for patch in (
            mock.patch("notostack.work._run", self.agent), mock.patch("notostack.work.judge", self.judge),
            mock.patch("notostack.work.current_project", lambda: self.project), mock.patch.dict(os.environ),
            mock.patch("notostack.work.shutil.which", lambda name: name if name in self.commands else None),
            mock.patch("notostack.cli.default_context", self.context),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop(work.RUNNING_ENV, None)
        self.commands, self.choice = ("hermes", "claude"), (CLAUDE_CODE, "haiku")
        self.check = shlex.join([sys.executable, "-c", "import os,sys; print('no file'); sys.exit(not os.path.exists('ok'))"])
        if os.name == "nt":
            self.check = f'"{sys.executable}" -c "import os,sys; print(\'no file\'); sys.exit(not os.path.exists(\'ok\'))"'

    def context(self):
        return mock.Mock(home=lambda: self.home, is_tty=lambda: False)

    def judge(self, home, task, agents, turns, output):
        return (HERMES, None) if not turns else self.choice

    def agent(self, command, cwd, env, timeout, stdin=""):
        """Each turn does the next thing of the plan: "ok" makes the check pass, "done" only says so, else it fails."""
        act = self.plan.pop(0)
        prompt = command[2] if command[0] == "hermes" else stdin
        self.calls.append((command, prompt, env))
        if act.startswith("ok"):
            (cwd / "ok").touch()
            for name in act.split()[1:]:
                (cwd / name).parent.mkdir(exist_ok=True)
                (cwd / name).write_text(f"{len(self.calls)}", encoding="utf-8")
        elif act != "done":
            raise AdapterError(act)
        if command[0] == "claude":
            return 0, json.dumps({"result": "said", "total_cost_usd": 0.1, "modelUsage": {command[3]: {"inputTokens": 1}}}), ""
        Path(command[command.index("--usage-file") + 1]).write_text(json.dumps({"model": "m", "total_tokens": 9}), encoding="utf-8")
        return 0, "said\n", ""

    def start(self, *args):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["work", "build it", *args])
        return code, out.getvalue(), err.getvalue()

    def who(self):
        return [command[0] if command[0] == "hermes" else command[command.index("--model") + 1] for command, *_ in self.calls]

    def test_a_job_that_passes_the_check_costs_one_turn(self):
        self.plan = ["ok"]
        code, out, _ = self.start("--check", self.check)
        self.assertEqual((code, self.who()), (0, ["hermes"]))
        self.assertIn(self.check, self.calls[0][1])
        self.assertIn("done", out)

    def test_the_next_one_goes_on_until_the_check_passes(self):
        self.plan = ["hermes was stopped after 1800 s", "done", "ok"]
        code, _, err = self.start("--check", self.check)
        self.assertEqual((code, self.who()), (0, ["hermes", "haiku", "sonnet"]), err)
        prompt = self.calls[1][1]
        for words in ("stopped after 1800 s", "no file", "build it", "Do not start over"):
            self.assertIn(words, prompt)
        self.assertIn("the check still fails", self.calls[2][1])
        self.assertEqual(len(err.strip().splitlines()), 3)
        self.assertIn("tokens not known", err.splitlines()[0])

    def note(self):
        (path,) = (self.project / "docs" / "handoffs").glob("*.md")
        return path, path.read_text(encoding="utf-8")

    def test_the_agents_hand_over_with_a_note(self):
        self.plan = ["hermes was stopped after 1800 s", "ok"]
        self.start("--check", self.check)
        path, text = self.note()
        for _, prompt, _ in self.calls:
            self.assertIn(f"docs/handoffs/{path.name}", prompt)
        self.assertIn("Read the handoff note", self.calls[1][1])
        self.assertNotIn("Read the handoff note", self.calls[0][1])
        for words in ("## The job\n\nbuild it", work.PROGRESS, "## Turn 1: Hermes", "stopped after 1800 s", "no file",
                      "## Turn 2: Claude Code (haiku)", work.DONE):
            self.assertIn(words, text)
        self.assertNotIn(work.OPEN, text)

    def test_the_note_keeps_what_an_agent_wrote_and_comes_back_when_it_is_gone(self):
        note = work.Note(self.project, "build it", None)
        path = self.project / note.name
        path.write_text(path.read_text(encoding="utf-8") + "- the parser works\n", encoding="utf-8")
        note.add(1, turn(HERMES), "", False)
        self.assertIn("- the parser works\n\n## Turn 1", self.note()[1])
        path.unlink()
        note.add(2, turn(CLAUDE_CODE, "haiku"), "", False)
        self.assertIn("build it", self.note()[1])
        self.assertIn(work.OPEN, self.note()[1])

    def test_the_changed_files_include_those_an_agent_staged(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", *args], cwd=self.project, check=True,
                           capture_output=True)

        for name in ("same", "edited", "removed"):
            (self.project / name).write_text(name, encoding="utf-8")
        git("init", "-q")
        git("add", ".")
        git("commit", "-qm", "first")
        (self.project / "edited").write_text("more", encoding="utf-8")
        (self.project / "removed").unlink()
        for name in ("staged", "new"):
            (self.project / name).write_text(name, encoding="utf-8")
        git("add", "staged", "edited")
        self.assertEqual(work._changed_files(self.project), ["edited", "new", "removed", "staged"])

    def test_a_note_that_cannot_be_written_does_not_stop_the_job(self):
        (self.project / "docs").write_text("a file", encoding="utf-8")
        self.plan = ["ok"]
        code, _, err = self.start("--check", self.check)
        self.assertEqual(code, 0)
        self.assertIn("handoff note was not written", err)
        self.assertNotIn("docs/handoffs", self.calls[0][1])

    def test_a_check_that_passes_after_a_failure_is_enough(self):
        (self.project / "ok").touch()
        self.plan = ["it stopped"]
        self.assertEqual((self.start("--check", self.check)[0], len(self.calls)), (0, 1))

    def test_a_check_with_the_agents_own_tests_is_looked_over_by_another_one(self):
        for turns, expected in ((["ok tests/test_a.py", "done"], ["hermes", "haiku"]),
                                (["ok src/a.py"], ["hermes"]),
                                (["ok tests/test_a.py", "it stopped", "ok tests/test_b.py"], ["hermes", "haiku", "sonnet"])):
            with self.subTest(turns=turns):
                for name in ("ok", "tests/test_a.py", "tests/test_b.py"):
                    (self.project / name).unlink(missing_ok=True)
                self.calls, self.plan = [], list(turns)
                code, out, err = self.start("--check", self.check)
                self.assertEqual((code, self.who()), (0, expected), err)
                self.assertNotIn(work.NOT_LOOKED_OVER, out)
        self.assertIn("`tests/test_a.py`", self.calls[1][1])
        self.assertIn("may accept what the job forbids", self.calls[1][1])

    def test_without_a_turn_left_it_says_that_nobody_looked(self):
        save(self.home, {"takeovers": 0})
        self.plan = ["ok tests/test_a.py"]
        code, out, _ = self.start("--check", self.check)
        self.assertEqual((code, len(self.calls)), (0, 1))
        self.assertIn(work.NOT_LOOKED_OVER, out)

    def test_what_counts_as_a_test(self):
        for name in ("tests/a.txt", "src/test_a.py", "a_test.go", "ui/app.spec.ts", "conftest.py", "check.sh"):
            (self.project / name).parent.mkdir(exist_ok=True)
            (self.project / name).touch()
        (self.project / "src" / "latest.py").touch()
        (self.project / "contest.py").touch()
        self.assertEqual(len(work._tests(self.project, "bash ./check.sh && npm test")), 6)

    def test_without_a_check_somebody_else_looks_over_the_result(self):
        self.plan = ["done", "done"]
        code, out, _ = self.start("--json")
        self.assertEqual((code, self.who(), json.loads(out)["is_done"]), (0, ["hermes", "haiku"], True))
        self.assertIn("says that it is done", self.calls[1][1])
        self.commands, self.calls, self.plan = ("hermes",), [], ["done", "done"]
        self.assertEqual((self.start()[0], self.who()), (0, ["hermes", "hermes"]), "a new session")

    def test_a_check_that_takes_too_long_is_stopped_with_all_it_started(self):
        script = self.project / "slow.py"
        script.write_text("import pathlib, time\ntime.sleep(2)\npathlib.Path('late').touch()\n", encoding="utf-8")
        with mock.patch("notostack.work.CHECK_TIMEOUT_SECONDS", 0.5):
            is_good, said = work.run_check(f'"{sys.executable}" slow.py && echo done', self.project)
        self.assertEqual((is_good, said), (False, "stopped after 0.5 s"))
        time.sleep(2.5)
        self.assertFalse((self.project / "late").exists())

    def test_a_turn_of_claude_is_counted_in_the_ledger(self):
        self.plan = ["done", "ok"]
        self.start("--check", self.check)
        used = json.loads((self.home / "ledger.json").read_text(encoding="utf-8"))["models"]["haiku"]
        self.assertEqual((used["requests"], used["tokens"], used["cost_usd"]), (1, 1, 0.1))

    def test_the_number_of_turns_is_limited(self):
        save(self.home, {"takeovers": 1})
        self.plan = ["done"] * 5
        code, out, _ = self.start("--check", self.check)
        self.assertEqual((code, len(self.calls)), (1, 2))
        self.assertIn("NOT done", out)

    def test_without_takeovers_and_a_check_the_agents_word_counts(self):
        save(self.home, {"takeovers": 0})
        self.plan = ["done"]
        code, out, _ = self.start()
        self.assertEqual((code, len(self.calls)), (0, 1), out)

    def test_claude_may_run_the_check_and_little_else(self):
        self.plan = ["done", "ok"]
        self.start("--check", self.check)
        command = self.calls[1][0]
        self.assertIn(f"Bash({self.check})", command)
        self.assertNotIn("Bash", command)
        self.assertEqual(command[command.index("--permission-mode") + 1], "acceptEdits")
        self.assertEqual(work._allowed("npm test && npm run lint"),
                         ("Bash(npm test)", "Bash(npm test:*)", "Bash(npm run lint)", "Bash(npm run lint:*)"))
        self.assertEqual(work._allowed("""python3 -c 'import a; a.b()' 2>&1 || ls "x && y" | wc""")[::2],
                         ("Bash(python3 -c 'import a; a.b()' 2>&1)", 'Bash(ls "x && y" | wc)'))

    def test_what_cannot_start_says_why(self):
        self.commands = ("claude",)
        self.assertIn("hermes command is not on PATH", self.start("--first", "hermes")[2])
        self.commands = ()
        self.assertEqual(self.start()[0], 2)
        self.commands = ("hermes",)
        with mock.patch.dict(os.environ, {work.RUNNING_ENV: "1"}):
            self.assertIn("cannot start others", self.start()[2])
        with work.file_lock(work._lock_path(self.home, self.project)):
            self.assertIn("another `notostack work`", self.start()[2])
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
