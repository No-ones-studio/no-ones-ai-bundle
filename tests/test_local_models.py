"""Local models in `run`: the per-model timeout and the context window guard."""

import json
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from notostack.adapters import AdapterError, Completion, _parse_completion, build_adapters
from notostack.catalog import CatalogError, parse_models
from notostack.ledger import LEDGER_FILENAME, load_ledger
from notostack.router import NoRoute
from notostack.runner import TaskFailed, estimate_prompt_tokens, run_task

NOW = 1_700_000_000.0
WINDOW = 4096
LOCAL = {"id": "loc:7b", "tier": "local", "provider": "ollama", "context_tokens": WINDOW}
HAIKU = {"id": "haiku", "tier": "haiku", "provider": "anthropic"}
# 420 lines were 7,392 tokens for qwen2.5-coder, but about 3,800 at 4 characters per token (DECISIONS gd).
FACTS = "\n".join(f"Fact {i}: box {i} holds {i * 7 % 113} marbles." for i in range(420))


class HomeCase(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.home = Path(self._dir.name)
        self.warnings = []

    def models(self, *entries):
        (self.home / "models.json").write_text(json.dumps(entries), encoding="utf-8")


class TimeoutTests(HomeCase):
    def timeout(self, **fields):
        return parse_models(json.dumps([{**LOCAL, **fields}]))[0].timeout

    def test_local_waits_120_seconds_and_the_rest_300(self):
        self.assertEqual(self.timeout(), 120)
        for tier in ("free", "haiku", "sonnet", "opus"):
            self.assertEqual(self.timeout(tier=tier), 300)

    def test_a_model_can_set_its_own(self):
        self.assertEqual(self.timeout(timeout_seconds=7), 7)
        self.assertEqual(self.timeout(tier="opus", timeout_seconds=900), 900)

    def test_bad_values_are_refused(self):
        for value in (0, -1, 1.5, "60", True, None):
            with self.subTest(value=value), self.assertRaises(CatalogError):
                self.timeout(timeout_seconds=value)

    def test_every_kind_of_adapter_gets_the_timeouts(self):
        self.models({**LOCAL, "timeout_seconds": 5}, {**HAIKU, "timeout_seconds": 6})
        with mock.patch("notostack.adapters.openai_compatible") as local, \
                mock.patch("notostack.claude_adapter.claude_cli") as claude:
            build_adapters(self.home)  # the shipped providers: Ollama, and the gateway with its key
        calls = [*local.call_args_list, *claude.call_args_list]
        self.assertEqual([call.kwargs["timeouts"] for call in calls], [{"loc:7b": 5, "haiku": 6}] * 3)

    def test_a_stalled_local_model_is_left_after_its_own_timeout(self):
        with socket.socket() as stalled:  # accepts the connection and never answers
            stalled.bind(("127.0.0.1", 0))
            stalled.listen()
            url = f"http://127.0.0.1:{stalled.getsockname()[1]}/v1"
            # Not named ollama: that adapter would already fail on its question about the context window.
            (self.home / "providers.json").write_text(json.dumps({"swap": url}), encoding="utf-8")
            self.models({**LOCAL, "provider": "swap", "timeout_seconds": 1}, HAIKU)
            adapters = {**build_adapters(self.home), "anthropic": lambda m, p: Completion("paid", m, 1)}
            start = time.monotonic()
            result = run_task("hi", "trivial", home=self.home, adapters=adapters, clock=lambda: NOW,
                              warn=self.warnings.append)
        self.assertLess(time.monotonic() - start, 20)
        self.assertEqual(result.tier, "haiku")
        self.assertIn("timed out", self.warnings[0])
        self.assertIn("haiku", self.warnings[1])  # names the tier it moves to, which may cost money


class ContextGuardTests(HomeCase):
    def setUp(self):
        super().setUp()
        self.models(LOCAL, HAIKU)
        self.local_calls = []

    def run_with(self, prompt, tokens=10, **kwargs):
        def local(model_id, text):
            self.local_calls.append(model_id)
            return Completion("local answer", model_id, tokens)

        adapters = {"ollama": local, "anthropic": lambda m, p: Completion("paid", m, 1)}
        return run_task(prompt, "trivial", home=self.home, adapters=adapters, clock=lambda: NOW,
                        warn=self.warnings.append, **kwargs)

    def test_a_prompt_that_fits_is_answered_locally(self):
        self.assertEqual(self.run_with("say hi").tier, "local")
        self.assertEqual(self.warnings, [])

    def test_a_prompt_over_the_window_never_reaches_the_local_model(self):
        self.assertEqual(self.run_with(FACTS).tier, "haiku")
        self.assertEqual(self.local_calls, [])
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("context window", self.warnings[0])

    def test_a_small_size_argument_does_not_switch_the_guard_off(self):
        self.assertEqual(self.run_with(FACTS, size_tokens=1).tier, "haiku")
        self.assertEqual(self.local_calls, [])

    def test_with_no_higher_tier_it_fails_and_says_why(self):
        self.models(LOCAL)
        with self.assertRaises(NoRoute):
            self.run_with(FACTS)
        self.assertEqual(self.local_calls, [])
        self.assertIn("context window", self.warnings[0])

    def test_a_larger_local_model_takes_it(self):
        self.models(LOCAL, {**LOCAL, "id": "big", "context_tokens": 4 * WINDOW}, HAIKU)
        self.assertEqual(self.run_with(FACTS).model_id, "big")
        self.assertEqual(self.warnings, [])

    def test_no_declared_window_means_no_guard(self):
        self.models({key: value for key, value in LOCAL.items() if key != "context_tokens"}, HAIKU)
        self.assertEqual(self.run_with(FACTS).tier, "local")

    def test_other_tiers_are_not_guarded_by_the_estimate(self):
        self.models({**HAIKU, "context_tokens": WINDOW})
        self.assertEqual(self.run_with(FACTS, size_tokens=3800).tier, "haiku")

    def test_usage_over_the_window_is_a_failure_and_is_counted(self):
        # Ollama cuts the prompt to the window, answers and says "stop": 4096 prompt + 2 answer tokens.
        result = self.run_with("say hi", tokens=WINDOW + 2)
        self.assertEqual((result.tier, result.text), ("haiku", "paid"))
        self.assertIn("context window", result.attempts[0].error)
        self.assertEqual(load_ledger(self.home / LEDGER_FILENAME).models["loc:7b"].tokens, WINDOW + 2)

    def test_usage_over_the_window_with_no_higher_tier_returns_no_answer(self):
        self.models(LOCAL)
        with self.assertRaises(TaskFailed):
            self.run_with("say hi", tokens=WINDOW + 1)

    def test_usage_equal_to_the_window_is_a_success(self):
        self.assertEqual(self.run_with("say hi", tokens=WINDOW).tier, "local")


class EstimateTests(unittest.TestCase):
    def test_digits_symbols_and_lines_count_one_each(self):
        self.assertEqual(estimate_prompt_tokens("abcd efghi 123 {}\n"), 1 + 2 + 3 + 2 + 1)
        self.assertEqual(estimate_prompt_tokens(""), 0)

    def test_other_scripts_count_by_bytes(self):
        self.assertEqual(estimate_prompt_tokens("سلام"), 4)  # 8 bytes / 2

    def test_base64_and_hex_count_every_character(self):
        key = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo5ODc2"
        self.assertEqual(estimate_prompt_tokens(key), len(key))
        self.assertEqual(estimate_prompt_tokens(f"a {key} b"), len(key) + 2)

    def test_a_huge_run_is_fast(self):
        start = time.monotonic()
        estimate_prompt_tokens("a" * 2_000_000 + " " + "=" * 2_000_000)
        self.assertLess(time.monotonic() - start, 10)

    def test_a_long_plain_word_is_still_a_word(self):
        self.assertEqual(estimate_prompt_tokens("internationalizationsupport"), 7)

    def test_the_prompt_that_was_cut_is_seen_as_too_long(self):
        self.assertGreater(estimate_prompt_tokens(FACTS), WINDOW)


class CutAnswerTests(unittest.TestCase):
    def test_finish_reason_length_is_a_failure_that_keeps_its_usage(self):
        body = {"choices": [{"message": {"content": "half an ans"}, "finish_reason": "length"}],
                "usage": {"total_tokens": 50}}
        with self.assertRaises(AdapterError) as caught:
            _parse_completion(json.dumps(body).encode(), "m", {})
        self.assertIn("cut off", str(caught.exception))
        self.assertEqual(caught.exception.completion.tokens, 50)


if __name__ == "__main__":
    unittest.main()
