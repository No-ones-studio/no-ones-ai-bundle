import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers_claude import Stub, result_json, user_environ

from notostack.adapters import AdapterError, build_adapters
from notostack.claude_adapter import REQUIRED_FLAGS, claude_cli

PROMPT = "rename x to y, naïve café ✓"
USER_ENVIRON = user_environ(
    TMPDIR="/tmp/x", LANG="de_DE.UTF-8", ANTHROPIC_API_KEY="placeholder-key", CLAUDE_CODE_OAUTH_TOKEN="tok",
    CLAUDECODE="1", CLAUDE_CODE_CHILD_SESSION="1", HTTPS_PROXY="http://proxy:1", OPENAI_API_KEY="k",
)
WINDOWS_ONLY = {"SYSTEMROOT", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "SystemRoot"}
# Python itself may add these to a child (macOS and the C-locale coercion); they are not ours.
ADDED_BY_PYTHON = {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}


class ClaudeAdapterTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.dir = Path(self._dir.name)
        self.home = self.dir / "home"
        self.home.mkdir()
        self.warnings = []

    def tearDown(self):
        self._dir.cleanup()

    def adapter(self, stdout, timeout=30.0, **stub_options):
        stub = Stub(self.dir, stdout, **stub_options)
        adapter = claude_cli(self.home, command=stub.command, warn=self.warnings.append,
                             environ=USER_ENVIRON, timeout=timeout)
        return stub, adapter

    def test_required_flags_are_the_flags_the_call_uses(self):
        self.assertEqual(REQUIRED_FLAGS, (
            "-p", "--model", "--output-format", "--no-session-persistence", "--restricted", "--tools",
            "--strict-mcp-config", "--disable-slash-commands",
        ))

    def test_success_is_parsed(self):
        stub, adapter = self.adapter(result_json("renamed", cost=0.0123))
        completion = adapter("haiku", PROMPT)
        self.assertEqual((completion.text, completion.model, completion.tokens), ("renamed", "claude-haiku-5-5", 731))
        self.assertEqual(completion.cost_usd, 0.0123)
        self.assertEqual(completion.headers, {})
        self.assertEqual(self.warnings, [])

    def test_command_line_and_working_directory(self):
        stub, adapter = self.adapter(result_json())
        adapter("sonnet", PROMPT)
        seen = stub.seen()
        self.assertEqual(seen["argv"], ["-p", "--model", "sonnet", "--output-format", "json", "--no-session-persistence",
                                        "--restricted", "--tools", "", "--strict-mcp-config", "--disable-slash-commands"])
        self.assertNotIn(PROMPT, " ".join(seen["argv"]))
        self.assertEqual(os.path.realpath(seen["cwd"]), os.path.realpath(self.home / "claude"))
        self.assertTrue((self.home / "claude").is_dir())

    def test_environment_is_scrubbed(self):
        stub, adapter = self.adapter(result_json())
        adapter("haiku", PROMPT)
        env = stub.seen()["env"]
        for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION",
                     "HTTPS_PROXY", "OPENAI_API_KEY"):
            self.assertNotIn(name, env)
        self.assertEqual((env["HOME"], env["TMPDIR"], env["LANG"]), ("/fake/home", "/tmp/x", "C.UTF-8"))
        self.assertEqual(env["PATH"], USER_ENVIRON["PATH"])
        extra = set(env) - {"PATH", "HOME", "LANG", "TMPDIR", "NOTOSTACK_STARTED"} - ADDED_BY_PYTHON
        self.assertLessEqual({name.upper() for name in extra}, {name.upper() for name in WINDOWS_ONLY})

    def test_prompt_goes_on_stdin_and_stdin_is_never_inherited(self):
        stub, adapter = self.adapter(result_json())
        with mock.patch.object(subprocess, "run", wraps=subprocess.run) as run:
            adapter("haiku", PROMPT)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.kwargs.get("input"), PROMPT)
        self.assertNotIn("stdin", run.call_args.kwargs)
        self.assertEqual(stub.seen()["stdin"], PROMPT)

    def test_each_completion_is_exactly_one_claude_call_and_never_a_version_call(self):
        stub, adapter = self.adapter(result_json())
        adapter("haiku", PROMPT)
        adapter("haiku", PROMPT)
        self.assertEqual(stub.invocations(), 2)
        self.assertNotIn("--version", stub.seen()["argv"])
        self.assertEqual(self.warnings, [])

    def test_unknown_option_names_the_flag_and_is_a_failed_attempt(self):
        _, adapter = self.adapter(
            "", exit_code=1, stderr="error: unknown option '--strict-mcp-config'\n")
        with self.assertRaises(AdapterError) as caught:
            adapter("haiku", PROMPT)
        message = str(caught.exception)
        self.assertIn("does not accept --strict-mcp-config", message)
        self.assertIn("notostack needs", message)
        self.assertIsNone(caught.exception.completion)
        self.assertIsNone(caught.exception.headers)

    def test_unknown_option_with_usage_still_counts_the_usage(self):
        _, adapter = self.adapter(
            result_json(cost=0.02), exit_code=1, stderr="error: unknown option '--tools'\n")
        with self.assertRaisesRegex(AdapterError, "does not accept --tools") as caught:
            adapter("haiku", PROMPT)
        self.assertEqual((caught.exception.completion.tokens, caught.exception.completion.cost_usd), (731, 0.02))

    def test_unknown_option_without_a_parsable_flag_keeps_the_generic_message(self):
        _, adapter = self.adapter("", exit_code=1, stderr="error: something else\n")
        with self.assertRaisesRegex(AdapterError, "^claude exit 1: error: something else$"):
            adapter("haiku", PROMPT)

    def test_unknown_option_on_a_zero_exit_is_not_treated_as_a_failure_message(self):
        _, adapter = self.adapter(result_json(), stderr="warning: unknown option '--x'\n")
        self.assertEqual(adapter("haiku", PROMPT).text, "ok")

    def test_output_without_usable_usage_is_a_failed_attempt_that_records_nothing(self):
        bad = {
            "empty": "", "not json": "not json", "array": "[]", "string": '"text"', "null": "null",
            "no modelUsage": result_json(modelUsage=...), "empty modelUsage": result_json(modelUsage={}),
            "modelUsage list": result_json(modelUsage=["claude-haiku-5-5"]),
            "modelUsage entry not object": result_json(modelUsage={"claude-haiku-5-5": 3}),
            "is_error but no usage": result_json(is_error=True, modelUsage={}),
        }
        for name, stdout in bad.items():
            with self.subTest(name):
                _, adapter = self.adapter(stdout)
                with self.assertRaises(AdapterError) as caught:
                    adapter("haiku", PROMPT)
                self.assertIsNone(caught.exception.headers)
                self.assertIsNone(caught.exception.completion)

    def test_a_failure_that_answered_carries_the_usage_so_it_is_counted(self):
        answered = {
            "is_error": result_json("credit low", is_error=True, cost=0.01),
            "is_error text": result_json(is_error="yes", cost=0.01),
            "no result": result_json(result=..., cost=0.01), "result not text": result_json(result=5, cost=0.01),
        }
        for name, stdout in answered.items():
            with self.subTest(name):
                _, adapter = self.adapter(stdout)
                with self.assertRaises(AdapterError) as caught:
                    adapter("haiku", PROMPT)
                completion = caught.exception.completion
                self.assertEqual((completion.model, completion.tokens, completion.cost_usd),
                                 ("claude-haiku-5-5", 731, 0.01))
                self.assertIsNotNone(caught.exception.headers)

    def test_nonzero_exit_with_usage_is_counted_and_without_it_is_not(self):
        _, adapter = self.adapter(result_json(cost=0.02), exit_code=1)
        with self.assertRaisesRegex(AdapterError, "exit 1") as caught:
            adapter("haiku", PROMPT)
        self.assertEqual((caught.exception.completion.tokens, caught.exception.completion.cost_usd), (731, 0.02))
        _, adapter = self.adapter("", exit_code=1)
        with self.assertRaisesRegex(AdapterError, "exit 1") as caught:
            adapter("haiku", PROMPT)
        self.assertIsNone(caught.exception.completion)
        self.assertIsNone(caught.exception.headers)

    def test_timeout_is_a_failed_attempt(self):
        _, adapter = self.adapter(result_json(), timeout=0.5, sleep=5)
        with self.assertRaisesRegex(AdapterError, "timed out"):
            adapter("haiku", PROMPT)

    def test_missing_binary_is_a_failed_attempt(self):
        adapter = claude_cli(self.home, command=("no-such-claude-binary-xyz",), warn=self.warnings.append,
                             environ=USER_ENVIRON)
        with self.assertRaisesRegex(AdapterError, "not found"):
            adapter("haiku", PROMPT)

    def test_missing_or_bad_cost_is_zero_with_a_warning(self):
        for cost in (..., None, "free", -1.0, float("nan"), True):
            self.warnings.clear()
            with self.subTest(cost=cost):
                _, adapter = self.adapter(result_json(total_cost_usd=cost))
                self.assertEqual(adapter("haiku", PROMPT).cost_usd, 0.0)
                self.assertTrue(any("total_cost_usd" in warning for warning in self.warnings), self.warnings)

    def test_model_mismatch_warns_and_reports_what_ran(self):
        _, adapter = self.adapter(result_json(models=("claude-sonnet-5-5",)))
        completion = adapter("haiku", PROMPT)
        self.assertEqual(completion.model, "claude-sonnet-5-5")
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("haiku", self.warnings[0])
        self.assertIn("claude-sonnet-5-5", self.warnings[0])

    def test_several_models_are_joined_and_mismatch_is_any_of_them(self):
        _, adapter = self.adapter(result_json(models=("claude-sonnet-5-5", "claude-haiku-5-5")))
        completion = adapter("haiku", PROMPT)
        self.assertEqual(completion.model, "claude-haiku-5-5,claude-sonnet-5-5")
        self.assertEqual(completion.tokens, 2 * 731)
        self.assertEqual(len(self.warnings), 1)

    def test_matching_model_does_not_warn(self):
        _, adapter = self.adapter(result_json(models=("claude-opus-5-5",)))
        adapter("opus", PROMPT)
        self.assertEqual(self.warnings, [])

    def test_a_launch_failure_is_a_failed_attempt(self):
        _, adapter = self.adapter(result_json())
        with mock.patch.object(subprocess, "run", side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(AdapterError, "cannot run claude: PermissionError"):
                adapter("haiku", PROMPT)
        self.assertEqual(self.warnings, [])

    def test_working_directory_failure_is_a_failed_attempt(self):
        (self.home / "claude").write_text("a file, not a directory")
        _, adapter = self.adapter(result_json())
        with self.assertRaisesRegex(AdapterError, "working directory"):
            adapter("haiku", PROMPT)

    def test_build_adapters_registers_the_anthropic_provider(self):
        with tempfile.TemporaryDirectory() as home:
            built = build_adapters(Path(home))
        self.assertTrue(callable(built["anthropic"]))
        self.assertIn("ollama", built)


if __name__ == "__main__":
    unittest.main()
