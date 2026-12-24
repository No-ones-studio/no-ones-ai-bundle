"""`notostack delegate` with stand-ins for claude and hermes, in a throwaway repository."""

import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from notostack import delegate
from notostack.adapters import AdapterError
from notostack.agent_models import BLOCK_ID, HERMES_PLUGIN
from notostack.free_tier import allow_project
from notostack.gateway import Status
from notostack.ledger import load_ledger
from notostack.manifest import OwnedBlock, update_manifest
from test_setup import Sandbox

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
        for name, value in {
            "notostack.delegate._run": self.agent, "notostack.delegate.current_project": lambda: self.repo,
        }.items():
            patch = mock.patch(name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "-C", str(self.repo), *args],
            check=True, capture_output=True, text=True).stdout

    def agent(self, command, cwd, env, timeout, stdin=""):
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
        for name, value in {"is_supported": lambda: True, "status": lambda home: Status(True, True, 1, 4000)}.items():
            patch = mock.patch(f"notostack.delegate.gateway.{name}", value)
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
        self.assertIn("You have no shell", self.command()[-1])
        self.assertEqual(self.calls[-1][2]["HERMES_VERIFY_ON_STOP"], "0")
        self.delegate("--shell", "--model", "theirs", "look")
        self.assertNotIn("You have no shell", self.command()[-1])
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
        models = load_ledger(self.home / "ledger.json").models
        self.assertEqual({name: (use.requests, use.tokens) for name, use in models.items()},
                         {"fre": (1, 0), "other": (3, 9)})

    def test_a_named_gateway_model_goes_through_the_gateway(self):
        self.use_gateway(FREE, LOCAL)
        self.delegate("--model", "fre", "look")
        self.assertEqual(self.command()[1:5], ["--provider", "notostack", "-m", "fre"])

    def test_hermes_that_reports_a_failure_with_exit_0_is_a_failure(self):
        self.failed = True
        code, out, err = self.delegate("--json", "x")
        self.assertEqual(code, 1)
        self.assertIn("error", json.loads(out))
        self.assertIn("why", err)
        self.assertEqual(self.left_over(), [])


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


class RunTests(unittest.TestCase):
    def test_a_missing_program_is_named(self):
        with self.assertRaisesRegex(AdapterError, "not found on PATH"):
            delegate._run(["notostack-no-such-program"], Path.cwd(), os.environ, 5)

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
