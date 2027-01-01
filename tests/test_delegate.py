"""`notostack delegate` with stand-ins for claude and hermes, in a throwaway repository."""

import io
import json
import os
import subprocess
import sys
import time
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from notostack import delegate as delegate_module
from notostack import delegate, handover
from notostack.adapters import AdapterError
from notostack.agent_models import BLOCK_ID, HERMES_PLUGIN
from notostack.catalog import Model
from notostack.free_tier import allow_project
from notostack.gateway import Status
from notostack.ledger import load_ledger
from notostack.manifest import OwnedBlock, update_manifest
from notostack.secretstore import SecretsError
from notostack.settings import save
from test_setup import Sandbox

SEPARATE_HERMES = delegate._separate_hermes
POSIX_ONLY = unittest.skipIf(os.name == "nt", "uses a shell script")
LOCAL = {"id": "loc", "tier": "local", "provider": "litellm", "upstream": "l", "context_tokens": 65536,
         "limits": {"requests_per_window": 5, "window_seconds": 3600}}
FREE = {"id": "fre", "tier": "free", "provider": "litellm", "upstream": "zai/x", "secret": "zai"}
SONNET = {"id": "sonnet", "tier": "sonnet", "provider": "anthropic"}


class DelegateSandbox(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")
        (self.repo / "a.txt").write_bytes(b"one\n")
        self.git("add", ".")
        self.git("commit", "-qm", "first")
        self.calls, self.act, self.code, self.failed = [], lambda cwd: None, 0, False
        os.environ.pop(delegate.RUNNING_ENV, None)
        os.environ.pop(handover.SESSION_ENV, None)  # the tests may run inside Claude Code
        for name, value in {
            "notostack.delegate._run": self.agent, "notostack.delegate._separate_hermes": lambda: None,
            "notostack.delegate.current_project": lambda: self.repo,
        }.items():
            patch = mock.patch(name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "-C", str(self.repo), *args],
            check=True, capture_output=True, text=True).stdout

    def agent(self, command, cwd, env, timeout, stdin="", on_line=None):
        self.calls.append((command, cwd, env, stdin))
        self.act(cwd)
        if command[0] == "claude":
            return self.code, json.dumps({
                "type": "result", "subtype": "success", "is_error": bool(self.code), "result": "said",
                "total_cost_usd": 0.5, "usage": {"input_tokens": 3, "output_tokens": 4},
                "modelUsage": {"claude-sonnet": {}},
            }), ""
        Path(command[command.index("--usage-file") + 1]).write_text(json.dumps(
            {"model": "m", "total_tokens": 9, "api_calls": 2, "failed": self.failed}), encoding="utf-8")
        return self.code, "said\n", "why"

    def delegate(self, *args, to="hermes"):
        return self.run_cli("delegate", "--to", to, *args)

    def left_over(self):
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)
        self.assertEqual(self.git("stash", "list"), "")
        return sorted(path.name for path in (self.home / "delegate").iterdir())


class CopyTests(DelegateSandbox):
    def test_the_agent_sees_uncommitted_changes_and_the_project_stays_as_it_is(self):
        (self.repo / "a.txt").write_bytes(b"two\n")
        (self.repo / "new.txt").write_bytes(b"x")
        seen = []
        self.act = lambda cwd: (seen.append((cwd / "a.txt").read_bytes()), (cwd / "a.txt").write_bytes(b"spoilt"))
        code, out, err = self.delegate("look")
        self.assertEqual((code, seen), (0, [b"two\n"]), err)
        self.assertIn("said", out)
        self.assertIn("1 untracked", err)
        self.assertEqual((self.repo / "a.txt").read_bytes(), b"two\n")
        self.assertEqual(self.left_over(), [])

    def seen(self, task, directory=None):
        """The files of the copy that the project does not track."""
        found = []
        self.act = lambda cwd: found.extend(path.relative_to(cwd).as_posix() for path in cwd.rglob("*")
                                            if path.is_file() and path.name not in (".git", "a.txt"))
        with mock.patch("notostack.delegate.current_project", lambda: directory or self.repo):
            code, _, err = self.delegate(task)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.left_over(), [])
        return sorted(found), err

    def test_new_files_come_along_when_the_task_names_them_or_their_folder(self):
        for name in ("calc/engine.py", "calc/errors.py", "calc/.tool", "calc/deep/x.py", "other/y.py", "top.py", ".tool", "it's [odd].py"):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name, encoding="utf-8")
        status = self.git("status", "--porcelain", "-uall")
        calc = ["calc/deep/x.py", "calc/engine.py", "calc/errors.py"]
        cases = {
            "review calc/engine.py.": calc, "review calc/": calc, "review the `calc` folder": calc,
            f"look at {self.repo.as_posix()}/calc/engine.py": calc, "look at calc/deep/x.py": ["calc/deep/x.py"],
            "check top.py, please": ["top.py"], "what does ./top.py do?": ["top.py"], "read it's [odd].py": ["it's [odd].py"],
            "the calc app": [], "stop.py or top.pyc": [], "read calc/.tool": ["calc/.tool", *calc], "see .tool": [".tool"],
        }
        for task, expected in cases.items():
            with self.subTest(task=task):
                self.assertEqual(self.seen(task)[0], expected)
        self.assertEqual(self.seen("review engine.py", self.repo / "calc")[0], ["engine.py"])
        self.assertEqual(self.git("status", "--porcelain", "-uall"), status)

    def test_include_brings_new_files_that_the_task_does_not_name(self):
        for name in ("new.txt", "calc/x.py", "calc/.tool", ".secret/k", "sub/y.py"):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
        cases = {(".",): ["calc/x.py", "new.txt", "sub/y.py"], ("calc", "new.txt"): ["calc/x.py", "new.txt"], ("calc/.tool",): ["calc/.tool"],
                 (".secret",): [".secret/k"], ("a.txt",): []}
        for include, expected in cases.items():
            found = []
            self.act = lambda cwd: found.extend(path.relative_to(cwd).as_posix() for path in cwd.rglob("*")
                                                if path.is_file() and path.name not in (".git", "a.txt"))
            code, _, err = self.delegate(*(word for name in include for word in ("--include", name)), "look")
            self.assertEqual((code, sorted(found)), (0, expected), err)
        self.calls.clear()
        for name, why in (("gone.txt", "no such file"), ("..", "outside")):
            code, _, err = self.delegate("--include", name, "look")
            self.assertEqual((code, self.calls), (1, []))
            self.assertIn(why, err)

    def test_a_lock_of_another_git_command_is_waited_for(self):
        lock = self.repo / ".git" / "index.lock"
        lock.touch()
        with mock.patch("notostack.delegate.time.sleep", lambda _: lock.unlink(missing_ok=True)):
            delegate._git(self.repo, "add", "--all")
        lock.touch()
        with mock.patch("notostack.delegate.GIT_LOCK_SECONDS", 0), self.assertRaisesRegex(delegate.DelegateError, "Another git process"):
            delegate._git(self.repo, "add", "--all")

    def test_two_that_store_the_same_content_at_once_do_not_fail_on_windows(self):
        said = b"error: unable to write file C:/My Files/repo/.git/objects/c1/b0730e: Permission denied\nfatal: adding files failed"
        answers = [subprocess.CompletedProcess([], 128, b"", said), subprocess.CompletedProcess([], 0, b"done", b"")]
        with mock.patch("notostack.delegate.time.sleep"), mock.patch("notostack.delegate.subprocess.run", side_effect=answers):
            self.assertEqual(delegate._git(self.repo, "add", "--all"), b"done")

    def test_a_report_without_a_shell_says_that_nothing_was_run(self):
        self.assertIn("run no test", self.delegate("look")[1])
        self.assertNotIn("run no test", self.delegate("--shell", "look")[1])
        self.assertNotIn("run no test", self.delegate("look", to="claude-code")[1])
        self.assertFalse(json.loads(self.delegate("--json", "look")[1])["could_run_commands"])

    def test_the_open_points_are_found_in_a_report(self):
        for report, points in (
                ("done: yes\nopen: none\nchanged: a.py:1-3", ""), ("done: yes\nopen: None.\n", ""), ("open:\nchanged: a.py", ""),
                ("Done. All is well.", ""), ("the door is open: no fault", ""),
                ("done: yes\nopen: a.py:3 rounds down\nb.py:7 is never used\nchanged: c.py", "a.py:3 rounds down b.py:7 is never used"),
                ("- **done:** yes\n- **open:** a.py:3 rounds down\n- **changed:** c.py", "a.py:3 rounds down"),
                ("open: " + "x" * 900, "x" * 400 + " ...")):
            with self.subTest(report[:60]):
                self.assertEqual(delegate_module.still_open(report), points)

    def test_a_task_asks_for_the_report_that_fits_it(self):
        self.assertIn("changed: one line for each file", delegate_module.REPORT_REQUEST.format(rule="", form=delegate_module.WRITE_FORM))
        self.assertNotIn("changed:", delegate_module.READ_FORM)

    def test_a_repository_inside_the_project_is_named_as_missing(self):
        (self.repo / "other").mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo / "other")], check=True)
        (self.repo / "other" / "b.txt").write_bytes(b"x")
        code, _, err = self.delegate("read `other/`")
        self.assertEqual(code, 0, err)
        self.assertIn("other/", err)

    def test_many_new_files_do_not_hold_up_the_task(self):
        names, started = [f"web/modules/p{i}/lib/f.js" for i in range(20_000)], time.monotonic()
        self.assertFalse(any(delegate._is_named(name, ["", "./"], "fix the bug " * 500) for name in names))
        self.assertLess(time.monotonic() - started, 5)

    def test_both_agents_are_told_which_new_files_are_missing(self):
        (self.repo / "new.txt").write_bytes(b"x")
        self.assertIn("new.txt", self.seen("look")[1])
        self.assertIn("not in your copy", self.calls[-1][0][-1])
        self.assertNotIn("not in your copy", (self.seen("look at new.txt"), self.calls[-1][0][-1])[1])

    def test_a_patch_to_a_new_file_applies(self):
        (self.repo / "new.txt").write_bytes(b"one\n")
        self.act = lambda cwd: (cwd / "new.txt").write_bytes(b"one\ntwo\n")
        data = json.loads(self.delegate("--write", "--json", "add a line to new.txt")[1])
        self.git("apply", data["patch"])
        self.assertEqual(((self.repo / "new.txt").read_bytes(), data["files"]), (b"one\ntwo\n", ["new.txt"]))

    def test_write_saves_a_patch_that_applies_to_the_project_as_it_was(self):
        (self.repo / "a.txt").write_bytes(b"two\n")

        def act(cwd):
            (cwd / "a.txt").write_bytes(b"two\nthree\n")
            (cwd / "b.bin").write_bytes(bytes(range(256)))

        self.act = act
        code, out, err = self.delegate("--write", "--json", "change it")
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(sorted(data["files"]), ["a.txt", "b.bin"])
        self.assertEqual((self.repo / "a.txt").read_bytes(), b"two\n")
        self.git("apply", data["patch"])
        self.assertEqual((self.repo / "a.txt").read_bytes(), b"two\nthree\n")
        self.assertEqual((self.repo / "b.bin").read_bytes(), bytes(range(256)))
        self.assertEqual(self.left_over(), [Path(data["patch"]).name])

    def test_apply_puts_the_changes_into_the_files_and_runs_the_check(self):
        self.act = lambda cwd: (cwd / "a.txt").write_bytes(b"two\n")
        code, out, _ = self.delegate("--apply", "x")
        self.assertEqual((code, (self.repo / "a.txt").read_bytes(), self.left_over()), (0, b"two\n", []))
        self.assertIn("no check is saved", out)
        projects = self.home / "projects.json"
        for check, expected, word in (("exit 0", 0, "succeeds"), ("exit 3", 1, "FAILS")):
            with self.subTest(check=check):
                (self.repo / "a.txt").write_bytes(b"one\n")
                projects.write_text(json.dumps({"projects": {str(self.repo): {"check": check}}}), encoding="utf-8")
                code, out, _ = self.delegate("--apply", "x")
                self.assertEqual((code, (self.repo / "a.txt").read_bytes()), (expected, b"two\n"))
                self.assertIn(word, out)
        self.assertEqual(self.delegate("--only", "a.txt", "x")[0], 2)

    def test_apply_prints_the_change_unless_it_is_too_long_or_not_text(self):
        for name, content, limit, is_printed in (("new.txt", b"fresh line\n", 12_000, True), ("long.txt", b"fresh line\n", 20, False),
                                                 ("b.bin", bytes(range(256)), 12_000, False)):
            with self.subTest(name), mock.patch("notostack.joining.MAX_CHANGE_CHARS", limit):
                self.act = lambda cwd: (cwd / name).write_bytes(content)
                code, out, err = self.delegate("--apply", "x")
                self.assertEqual(code, 0, err)
                self.assertEqual(("the whole change" in out, "read it with `git diff`" in out), (is_printed, not is_printed))
                self.assertEqual("+fresh line" in out, is_printed)

    def test_apply_gives_a_failing_check_back_to_the_agent_while_there_is_time(self):
        check = f'"{sys.executable}" -c "import pathlib, sys; sys.exit(pathlib.Path(\'new.txt\').read_text() != \'right\')"'
        self.home.mkdir(exist_ok=True)
        (self.home / "projects.json").write_text(json.dumps({"projects": {str(self.repo): {"check": check}}}), encoding="utf-8")
        texts = ["wrong", "right"]
        self.act = lambda cwd: (cwd / "new.txt").write_text(texts.pop(0))
        code, out, err = self.delegate("--apply", "make it")
        self.assertEqual((code, (self.repo / "new.txt").read_text(), len(self.calls)), (0, "right", 2), out + err)
        self.assertIn("repair 1", out)
        self.assertIn("FAILS", self.calls[1][0][-1])
        line = json.loads((self.home / "tasks.jsonl").read_text(encoding="utf-8"))
        self.assertEqual([line[name] for name in ("asks", "end", "check", "repairs", "tries", "added")],
                         ["apply", "applied", "passed", 1, 2, 1])
        self.assertGreater(line["steps"]["checking"], 0)
        self.assertLessEqual(sum(line["steps"].values()), line["seconds"] + 0.5, "making and removing the copy is no step")
        (self.repo / "new.txt").unlink()
        texts[:] = ["wrong", "right"]
        self.assertEqual((self.delegate("--apply", "--timeout", "50", "make it")[0], len(self.calls)), (1, 3), "no time is left")
        self.assertFalse((self.repo / "new.txt").exists())

    def test_apply_changes_nothing_when_the_file_was_edited_meanwhile(self):
        def act(cwd):
            (cwd / "a.txt").write_bytes(b"two\n")
            (cwd / "new.txt").write_bytes(b"new\n")
            (self.repo / "a.txt").write_bytes(b"mine\n")

        self.act = act
        code, out, _ = self.delegate("--apply", "x")
        self.assertEqual((code, (self.repo / "a.txt").read_bytes(), (self.repo / "new.txt").exists()), (1, b"mine\n", False))
        self.assertIn("NOT applied", out)
        self.assertEqual(len(self.left_over()), 1)

    def test_write_without_a_change_says_so(self):
        self.assertIn("no files were changed", self.delegate("--write", "x")[1])
        self.assertIn("no files were changed", json.loads(self.delegate("--write", "--json", "x")[1])["warning"])
        self.assertIsNone(json.loads(self.delegate("--json", "x")[1])["warning"])
        self.assertEqual(self.left_over(), [])

    def test_changes_made_before_a_failure_are_kept_but_not_reported_as_done(self):
        self.failed = True
        self.act = lambda cwd: (cwd / "a.txt").write_bytes(b"half\n")
        code, out, err = self.delegate("--write", "x")
        self.assertEqual((code, out), (1, ""))
        patches = self.left_over()
        self.assertEqual(len(patches), 1)
        self.assertIn(f"may not have finished, but its changes so far are in {self.home / 'delegate' / patches[0]}", err)
        self.act = lambda cwd: None
        self.assertNotIn("so far", self.delegate("--write", "x")[2])

    def test_a_planted_git_directory_runs_nothing(self):
        proof = self.root / "ran"

        def plant(directory):
            subprocess.run(["git", "init", "-q", str(directory)], check=True)
            with (directory / ".git" / "config").open("a") as handle:
                handle.write(f'[core]\n\tfsmonitor = "touch \'{proof.as_posix()}\'; false"\n')

        def replace_top(cwd):
            (cwd / ".git").unlink()
            plant(cwd)

        for name, act in {"top": replace_top, "nested": lambda cwd: plant(cwd / "sub")}.items():
            with self.subTest(name):
                self.act = act
                code, _, err = self.delegate("--write", "x")
                self.assertEqual((code, proof.exists()), (1, False))
                self.assertIn("thrown away", err)
                self.assertEqual(self.left_over(), [])

    def test_the_observer_can_see_the_task(self):
        os.environ.update(CLAUDE_CODE_SESSION_ID="c", HERMES_SESSION_ID="h")
        self.delegate("look", to="hermes")
        self.failed = True
        self.delegate("again", to="hermes")
        self.delegate("review", to="claude-code")
        last = {}
        for path in (self.home / "runs").iterdir():
            records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            agent = [record["agent"] for record in records if "agent" in record][-1]
            last[agent["title"]] = (agent["tool"], agent["parent"], agent["state"], records[-1]["event"]["type"])
        self.assertEqual(last, {
            "look": ("hermes", "claude-code:c", "done", "end"), "again": ("hermes", "claude-code:c", "failed", "end"),
            "review": ("claude-code", "hermes:h", "done", "end"),
        })

    def test_an_agent_in_a_subdirectory_starts_there(self):
        (self.repo / "sub").mkdir()
        (self.repo / "sub" / "c").write_bytes(b"c")
        self.git("add", ".")
        with mock.patch("notostack.delegate.current_project", lambda: self.repo / "sub"):
            self.assertEqual(self.delegate("x")[0], 0)
        self.assertEqual(self.calls[0][1].name, "sub")

    def test_a_directory_without_a_commit_is_an_error(self):
        with mock.patch("notostack.delegate.current_project", lambda: self.root):
            code, _, err = self.delegate("x")
        self.assertEqual((code, self.calls), (1, []))
        self.assertIn("git repository", err)


class AgentTests(DelegateSandbox):
    def use_gateway(self, *models):
        self.home.mkdir(exist_ok=True)
        (self.home / "models.json").write_text(json.dumps([*models, SONNET]), encoding="utf-8")
        plugin = self.root / "h" / HERMES_PLUGIN / "__init__.py"
        os.environ["HERMES_HOME"] = str(self.root / "h")
        update_manifest(self.home, lambda m: delegate_replace(m, OwnedBlock(str(plugin), BLOCK_ID, True)))
        for name, value in {"gateway.is_supported": lambda: True, "resume": lambda home: Status(True, True, 1, 4000)}.items():
            patch = mock.patch(f"notostack.delegate.{name}", value)
            patch.start()
            self.addCleanup(patch.stop)

    def command(self):
        return self.calls[-1][0]

    def test_claude_gets_read_tools_only_unless_it_may_write(self):
        self.assertEqual(self.delegate("look", to="claude-code")[0], 0)
        command, _, env, stdin = self.calls[-1]
        self.assertEqual(command[command.index("--tools") + 1], "Read,Grep,Glob")
        self.assertIn("--restricted", command)
        self.assertNotIn("--permission-mode", command)
        self.assertTrue(stdin.startswith("look") and "Do not change any file" in stdin)
        self.assertEqual(env[delegate.RUNNING_ENV], "1")
        self.delegate("--write", "--model", "opus", "do", to="claude-code")
        self.assertEqual(self.command()[self.command().index("--tools") + 1], "Read,Grep,Glob,Edit,Write")
        self.assertEqual(self.command()[self.command().index("--model") + 1], "opus")

    def test_a_claude_error_is_shown_and_counted(self):
        self.code = 1
        code, _, err = self.delegate("x", to="claude-code")
        self.assertEqual(code, 1)
        self.assertIn("said", err)

    def test_hermes_keeps_its_own_provider_without_the_gateway(self):
        self.delegate("look")
        self.assertNotIn("--provider", self.command())
        self.assertEqual(self.command()[self.command().index("-t") + 1], "file")
        self.assertEqual(self.calls[-1][2]["HERMES_WRITE_SAFE_ROOT"], str(self.calls[-1][1]))
        self.assertIn("there is no shell", self.command()[-1])
        self.assertEqual(self.calls[-1][2]["HERMES_VERIFY_ON_STOP"], "0")
        self.delegate("--shell", "--model", "theirs", "look")
        self.assertNotIn("there is no shell", self.command()[-1])
        self.assertNotIn("HERMES_VERIFY_ON_STOP", self.calls[-1][2])
        self.assertEqual(self.command()[self.command().index("-t") + 1], "file,terminal")
        self.assertEqual(self.command()[1:3], ["-m", "theirs"])

    def test_hermes_uses_a_gateway_model_and_the_ledger_counts_it(self):
        self.use_gateway(FREE, LOCAL)
        self.assertEqual(self.delegate("look")[0], 0)
        self.assertEqual(self.command()[1:5], ["--provider", "notostack", "-m", "loc"])
        self.assertEqual(self.calls[-1][2]["NOTOSTACK_PROJECT"], str(self.repo))
        self.assertIn("loc", json.dumps(load_ledger(self.home / "ledger.json"), default=vars))

    def test_a_free_model_needs_a_listed_project_and_follows_a_spent_local_one(self):
        self.use_gateway(FREE, LOCAL)
        for _ in range(3):
            self.delegate("look")  # two requests each, of the five allowed
        self.delegate("look")
        self.assertNotIn("--provider", self.command())
        allow_project(self.home, self.repo)
        self.delegate("look")
        self.assertEqual(self.command()[4], "notostack-free")

    def test_each_handover_leaves_a_line_without_its_text(self):
        self.use_gateway(LOCAL)
        self.act = lambda cwd: Path(cwd, "a.txt").write_bytes(b"two\nthree\n")
        self.delegate("--write", "a secret plan")
        self.act, self.code = lambda cwd: None, 1
        self.delegate("a secret plan", to="claude-code")
        text = (self.home / "tasks.jsonl").read_text(encoding="utf-8")
        first, second = map(json.loads, text.splitlines())
        self.assertNotIn("secret", text)
        self.assertEqual([first[name] for name in ("asks", "end", "models", "tries", "check", "files", "added", "removed", "tokens")],
                         ["patch", "patch", ["loc"], 1, "none", 1, 2, 1, 9])
        self.assertEqual((second["agent"], second["end"]), ("claude-code", "failed"))

    def test_two_runs_do_not_share_the_rest_of_one_limit(self):
        self.use_gateway(LOCAL, {**LOCAL, "id": "loc2"})
        used = []

        def act(cwd):
            used.append(self.command()[4])
            if len(used) == 1:
                self.delegate("the second, while the first is at work")

        self.act = act
        self.assertEqual(self.delegate("the first")[0], 0)
        self.assertEqual(used, ["loc", "loc2"])
        self.assertEqual(list((self.home / "reserved").iterdir()), [])

    def test_the_only_model_is_shared_rather_than_left_for_another_provider(self):
        self.use_gateway(LOCAL)
        used = []

        def act(cwd):
            used.append(self.command()[2:5])
            if len(used) == 1:
                self.delegate("the second")

        self.act = act
        self.delegate("the first")
        self.assertEqual(used, [["notostack", "-m", "loc"]] * 2)

    def test_a_claude_that_says_nothing_has_an_unknown_cost(self):
        with mock.patch("notostack.delegate.ask_claude", side_effect=AdapterError("stopped after 5 s")):
            self.delegate("look", to="claude-code")
        line = json.loads((self.home / "tasks.jsonl").read_text(encoding="utf-8"))
        self.assertEqual((line["tokens"], line["cost_usd"], line["end"]), (None, None, "failed"))

    def test_a_run_on_the_rotating_model_is_counted_for_the_models_that_answered(self):
        self.use_gateway(FREE, {**FREE, "id": "other"})
        allow_project(self.home, self.repo)
        state = self.home / "gateway" / "rotation.json"
        state.parent.mkdir()

        def serve(**counts):
            state.write_text(json.dumps({"models": {
                name: {"served": count, "retry_at": 0, "error": None} for name, count in counts.items()}}))

        serve(fre=4)
        self.act = lambda cwd: serve(fre=5, other=3)
        data = json.loads(self.delegate("--json", "look")[1])
        self.assertEqual((data["model"], data["tokens"]), ("other", 9))
        serve(fre=4)
        self.assertIn("most of it came from other", self.delegate("--model", "fre", "look")[2])
        serve(fre=4)
        self.assertNotIn("most of it", self.delegate("--model", "other", "look")[2])
        models = load_ledger(self.home / "ledger.json").models
        self.assertEqual({name: (use.requests, use.tokens) for name, use in models.items()},
                         {"fre": (3, 0), "other": (9, 27)})

    def test_a_key_that_cannot_be_read_is_an_error_message(self):
        with mock.patch("notostack.delegate.pick_gateway_model", side_effect=SecretsError("no passphrase")):
            code, _, err = self.delegate("task")
        self.assertEqual(code, 1)
        self.assertIn("no passphrase", err)

    def test_a_named_gateway_model_goes_through_the_gateway(self):
        self.use_gateway(FREE, LOCAL)
        for name, asked in (("loc", "notostack-auto:loc"), ("notostack-auto", "notostack-auto")):
            self.delegate("--model", name, "look")
            self.assertEqual(self.command()[1:5], ["--provider", "notostack", "-m", asked])
        code, _, err = self.delegate("--model", "fre", "look")
        self.assertEqual((code, len(self.calls)), (1, 2))
        self.assertIn("not listed for free models", err)
        allow_project(self.home, self.repo)
        self.delegate("--model", "fre", "look")
        self.assertEqual(self.command()[4], "notostack-auto:fre")

    def break_off(self, times):
        """The first runs write half of the work and fail."""
        def act(cwd):
            self.failed = len(self.calls) <= times
            (cwd / f"part{len(self.calls)}.txt").write_text("x")

        self.act = act

    def test_another_model_goes_on_from_the_files_of_one_that_failed(self):
        self.use_gateway(FREE, {**FREE, "id": "other", "upstream": "zai/y"}, LOCAL)
        allow_project(self.home, self.repo)
        self.break_off(1)
        code, out, err = self.delegate("--write", "--json", "--model", "fre", "build it")
        data = json.loads(out)
        self.assertEqual((code, data["files"], data["tokens"]), (0, ["part1.txt", "part2.txt"], 18), err)
        first, second = (call[0] for call in self.calls)
        self.assertEqual(first[4], "notostack-auto:fre")
        self.assertIn(second[4], ("notostack-auto:other", "notostack-auto:loc"))
        self.assertTrue(second[-1].startswith("build it") and "part1.txt" in second[-1])
        self.assertIn("goes on", err)
        self.assertEqual(len(self.left_over()), 1)

    def test_it_ends_after_three_models_or_without_time(self):
        self.use_gateway(FREE, LOCAL)
        self.break_off(9)
        self.assertEqual((self.delegate("look")[0], len(self.calls)), (1, delegate.ATTEMPTS))
        self.assertIn("left nothing behind", self.command()[-1])
        self.calls.clear()
        self.assertEqual((self.delegate("--timeout", "50", "look")[0], len(self.calls)), (1, 1))

    def test_a_single_model_gets_no_second_try_without_the_automatic_one(self):
        self.use_gateway(LOCAL)
        self.break_off(1)
        self.assertEqual((self.delegate("look")[0], len(self.calls)), (0, 2), "the same model tries again")

    def test_hermes_that_reports_a_failure_with_exit_0_is_a_failure(self):
        self.failed = True
        code, out, err = self.delegate("--json", "x")
        self.assertEqual(code, 1)
        self.assertIn("error", json.loads(out))
        self.assertIn("why", err)
        self.assertEqual(self.left_over(), [])


class StoppedRunTests(unittest.TestCase):
    def test_a_slow_start_of_hermes_is_tried_again(self):
        done = subprocess.CompletedProcess(["hermes"], 0, "fine", "")
        with mock.patch("notostack.delegate.subprocess.run", side_effect=[subprocess.TimeoutExpired("hermes", 60), done]), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(delegate_module._probe("hermes", "--version"), "fine")
        with mock.patch("notostack.delegate.subprocess.run", side_effect=subprocess.TimeoutExpired("hermes", 60)), \
                redirect_stderr(io.StringIO()), self.assertRaises(delegate_module.DelegateError):
            delegate_module._probe("hermes", "--version")

    @unittest.skipIf(os.name == "nt", "a process is not asked about on Windows")
    def test_the_next_command_closes_a_run_that_was_killed(self):
        with tempfile.TemporaryDirectory() as home:
            home, gone = Path(home), subprocess.Popen([sys.executable, "-c", ""])
            gone.wait()
            (home / "runs").mkdir()
            (home / "delegate" / "1-ab").mkdir(parents=True)
            (home / "delegate" / "1-ab.pid").write_text(f"{gone.pid}\n{home / 'none'}", encoding="utf-8")
            (home / "runs" / "1-ab.jsonl").write_text('{"agent": {"id": "run:1-ab", "state": "working"}}\n', encoding="utf-8")
            left = Path(tempfile.mkdtemp(prefix="notostack-1-ab-"))
            delegate_module.sweep(home)
            last = [json.loads(line) for line in (home / "runs" / "1-ab.jsonl").read_text(encoding="utf-8").splitlines()][1:]
            self.assertEqual((last[0]["agent"]["state"], last[1]["event"]["type"], left.exists(),
                              list((home / "delegate").iterdir())), ("failed", "end", False, []))


class RefusalTests(DelegateSandbox):
    def test_usage_errors_start_nothing(self):
        cases = [("  ",), ("--timeout", "0", "x"), ("--timeout", "nan", "x"), ("x" * 100_001,)]
        for args in cases:
            with self.subTest(args=args[:2]):
                self.assertEqual(self.delegate(*args)[0], 2)
        self.assertEqual(self.delegate("--shell", "x", to="claude-code")[0], 2)
        self.assertEqual(self.calls, [])

    def test_a_delegated_agent_cannot_delegate(self):
        with mock.patch.dict(os.environ, {delegate.RUNNING_ENV: "1"}):
            code, _, err = self.delegate("x")
        self.assertEqual((code, self.calls), (2, []))
        self.assertIn("cannot hand work on", err)

    def test_a_long_report_is_cut(self):
        with mock.patch("notostack.delegate.MAX_REPORT_CHARS", 2):
            self.assertIn("sa\n[report cut", self.delegate("x")[1])


class SeparateHermesTests(DelegateSandbox):
    START = ["/store/python", "-I", "-c", "boot"]

    def ask(self, version, start=None, python=sys.executable):
        answers = {"--version": f"Hermes Agent v{version} (x)\nInstall directory: /code\n",
                   "--print-runtime-command": json.dumps(start or self.START), "/code": f"{python}\n"}
        with mock.patch("notostack.delegate._probe", lambda *command: answers[command[-1]]):
            return SEPARATE_HERMES()

    def test_only_a_hermes_with_a_background_process_runs_separately(self):
        self.assertIsNone(self.ask("0.19.0"))
        for version in ("0.20.0", "1.1.1"):
            self.assertEqual(self.ask(version), [sys.executable, "-I", "-c", "boot"])

    def test_an_installation_that_is_not_understood_is_not_started(self):
        for wrong in ({"start": {"a": 1}}, {"python": "/no/such/python"}):
            with self.assertRaisesRegex(delegate.DelegateError, "not started"):
                self.ask("1.1.1", **wrong)
        with mock.patch("notostack.delegate._probe", lambda *command: ""), \
                self.assertRaisesRegex(delegate.DelegateError, "not started"):
            SEPARATE_HERMES()

    def separately(self):
        root = self.root / "hermes"
        (root / HERMES_PLUGIN).mkdir(parents=True)
        (root / HERMES_PLUGIN / "__init__.py").write_text("ours", encoding="utf-8")
        (root / "config.yaml").write_text("theirs", encoding="utf-8")
        self.seen = []
        for patch in (mock.patch.dict(os.environ, {"HERMES_HOME": str(root)}),
                      mock.patch("notostack.delegate._separate_hermes", lambda: ["/py", "boot"]),
                      mock.patch("notostack.delegate.STOP_WAIT_SECONDS", 0.5)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_it_gets_a_home_of_its_own_that_is_removed(self):
        self.separately()

        def act(cwd):
            home = Path(self.calls[-1][2]["HERMES_HOME"])
            self.seen.append((home, (home / HERMES_PLUGIN / "__init__.py").read_text(encoding="utf-8"),
                              json.loads((home / "config.yaml").read_text(encoding="utf-8"))))

        self.act = act
        with mock.patch("notostack.delegate.pick_gateway_model", lambda *args: Model(**{**LOCAL, "limits": None})):
            code, out, err = self.delegate("look")
        self.assertEqual(code, 0, err)
        [(home, plugin, settings)] = self.seen
        self.assertEqual((plugin, settings, home.exists()), ("ours", {"compression": {"prepare_ahead": False}}, False))
        command, cwd, env, _ = self.calls[-1]
        self.assertEqual(command[:2], ["/py", "boot"])
        self.assertEqual((env["HERMES_WRITE_SAFE_ROOT"], env["HERMES_INSTALL_STATE_DIR"]), (str(cwd), str(home / "state")))

    def test_it_thinks_as_long_as_the_task_needs_and_longer_after_a_failing_check(self):
        self.separately()
        self.act = lambda cwd: self.seen.append(json.loads((Path(self.calls[-1][2]["HERMES_HOME"]) / "config.yaml").read_text(encoding="utf-8")))
        with (mock.patch("notostack.delegate.pick_gateway_model", lambda *args: Model(**{**LOCAL, "limits": None})),
              mock.patch("notostack.effort.judge", return_value="medium") as judge):
            self.delegate("look")
            self.delegate("--thinking", "low", "look")
            judge.return_value = None
            self.delegate("look")
        self.assertEqual([config.get("agent") for config in self.seen], [{"reasoning_effort": "medium"}, {"reasoning_effort": "low"}, None])
        self.assertEqual(judge.call_count, 2)
        (self.home / "projects.json").write_text(json.dumps({"projects": {str(self.repo): {
            "check": f'"{sys.executable}" -c "import pathlib, sys; sys.exit(pathlib.Path(\'new.txt\').read_text() != \'right\')"'}}}), encoding="utf-8")
        for value, expected in (("by-task", ["medium", "high"]), ("low", ["low", "low"])):
            save(self.home, {"thinking": value})
            self.seen.clear()
            texts = ["wrong", "right"]

            def act(cwd):
                self.seen.append(json.loads((Path(self.calls[-1][2]["HERMES_HOME"]) / "config.yaml").read_text(encoding="utf-8")))
                (cwd / "new.txt").write_text(texts.pop(0))

            self.act = act
            with (self.subTest(value), mock.patch("notostack.delegate.pick_gateway_model", lambda *args: Model(**{**LOCAL, "limits": None})),
                  mock.patch("notostack.effort.judge", return_value="medium" if value == "by-task" else value)):
                code, out, err = self.delegate("--apply", "make it")
                self.assertEqual((code, [config["agent"]["reasoning_effort"] for config in self.seen]), (0, expected), out + err)
            (self.repo / "new.txt").unlink(missing_ok=True)

    def test_claude_gets_the_effort_too(self):
        for level in ("high", None):
            with mock.patch("notostack.effort.judge", return_value=level):
                self.delegate("look", to="claude-code")
            command = self.calls[-1][0]
            self.assertEqual(command[command.index("--effort") + 1] if level else "--effort" in command, level or False)

    def test_it_may_use_subagents_on_the_models_of_the_setting(self):
        self.separately()
        plugin = self.root / "hermes" / delegate.HERMES_CHOICE
        plugin.mkdir(parents=True)
        (plugin / "__init__.py").write_text("choice", encoding="utf-8")
        self.home.mkdir(exist_ok=True)
        (self.home / "models.json").write_text(json.dumps([LOCAL, {**LOCAL, "id": "two", "upstream": "t"}, SONNET]), encoding="utf-8")

        def act(cwd):
            home = Path(self.calls[-1][2]["HERMES_HOME"])
            self.seen.append((json.loads((home / "config.yaml").read_text()), (home / delegate.HERMES_CHOICE).exists()))

        self.act = act
        for settings, backend in (({}, "notostack"), ({"agent-picks-model": "off"}, None), ({"delegate-subagents": "off"}, None)):
            save(self.home, settings)
            with mock.patch("notostack.delegate.pick_gateway_model", lambda *args: Model(**{**LOCAL, "limits": None})):
                self.assertEqual(self.delegate("look")[0], 0)
            config, has_plugin = self.seen[-1]
            command, is_on = self.calls[-1][0], "delegate-subagents" not in settings
            self.assertEqual(command[command.index("-t") + 1], "file,delegation" if is_on else "file")
            self.assertEqual("cannot run anything either" in command[-1], is_on)
            self.assertEqual(("delegate_task" in command[-1], "delegation" in config, has_plugin), (is_on, is_on, bool(backend)))
            self.assertEqual((config.get("delegation", {}).get("backend"), "plugins" in config), (backend, bool(backend)))
            self.assertEqual(config.get("delegation", {}).get("model"), "notostack-helper" if is_on else None)

    def test_a_long_run_says_once_a_minute_what_it_does(self):
        log = delegate.RunLog(self.home, "1", delegate.Agent("h", "hermes", "handover", model="m", now="write_file: a.py"), time.time)
        self.addCleanup(log.end, True)  # Windows deletes no file that is still locked
        log._helpers = {state: delegate.Agent(state, "hermes", "subagent", state=state, model=f"model-{state}") for state in ("working", "done")}
        err, polled = io.StringIO(), []
        tell = delegate._progress(lambda: polled.append(1), log)
        with redirect_stderr(err):
            tell()
            self.assertEqual(err.getvalue(), "")
            with mock.patch("notostack.delegate.PROGRESS_SECONDS", 0):
                tell()
        self.assertEqual(len(polled), 2)
        self.assertRegex(err.getvalue(), r"m, 0 tokens; last: write_file: a\.py")
        self.assertRegex(err.getvalue(), r"subagent: model-working, 0 tokens; last: nothing yet")
        self.assertNotIn("model-done", err.getvalue())

    def test_without_the_gateway_it_is_refused(self):
        self.separately()
        code, _, err = self.delegate("look")
        self.assertEqual((code, self.calls), (1, []))
        self.assertIn("only on the notostack gateway", err)
        self.assertEqual(self.left_over(), [])

    @POSIX_ONLY
    def test_the_background_process_is_stopped_even_when_it_ignores_the_request(self):
        for ignore in ("", "trap '' TERM; "):
            process = subprocess.Popen(["sh", "-c", f"{ignore}echo up; while :; do sleep 0.1; done"], stdout=subprocess.PIPE,
                                       start_new_session=True)
            self.addCleanup(process.stdout.close)
            process.stdout.readline()
            (self.root / "gateway.pid").write_text(json.dumps({"pid": process.pid}), encoding="utf-8")
            with mock.patch("notostack.delegate.STOP_WAIT_SECONDS", 0.5):
                delegate._stop_background_hermes(self.root, False)
            self.assertNotEqual(process.wait(5), 0)

    def test_a_home_without_a_background_process_is_left_alone(self):
        delegate._stop_background_hermes(self.root, True)
        (self.root / "gateway.pid").write_text("{}", encoding="utf-8")
        delegate._stop_background_hermes(self.root, False)


class RunTests(unittest.TestCase):
    def test_a_task_too_long_for_an_argument_is_a_failed_attempt(self):
        with self.assertRaisesRegex(AdapterError, "git cannot be started"):
            delegate._run(["git", "\u0633" * 2_000_000], Path("."), os.environ, 10)

    def test_a_missing_program_is_named(self):
        with self.assertRaisesRegex(AdapterError, "not found on PATH"):
            delegate._run(["notostack-no-such-program"], Path.cwd(), os.environ, 5)

    def test_lines_are_told_as_they_come(self):
        told = []
        code = "import sys; print('é' * 3); print('b', flush=True); sys.exit(3)"
        done = delegate._run([sys.executable, "-X", "utf8", "-c", code], Path.cwd(), os.environ, 60, "x" * 200_000, told.append)
        self.assertEqual((done, told), ((3, "ééé\nb\n", ""), ["ééé\n", "b\n"]))

    def test_input_and_output_are_utf8(self):
        code = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
        self.assertEqual(delegate._run([sys.executable, "-c", code], Path.cwd(), os.environ, 60, "é"), (0, "é", ""))

    @POSIX_ONLY
    def test_a_timeout_stops_the_children_too(self):
        started = time.monotonic()
        with self.assertRaisesRegex(AdapterError, "stopped after"):
            delegate._run(["sh", "-c", "sleep 60 & sleep 60"], Path.cwd(), os.environ, 0.5)
        self.assertLess(time.monotonic() - started, 5)


def delegate_replace(manifest, block):
    from dataclasses import replace

    return replace(manifest, blocks=(*manifest.blocks, block))


if __name__ == "__main__":
    unittest.main()
