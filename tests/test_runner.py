import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from notostack.adapters import AdapterError, Completion
from notostack.fileio import LockTimeout
from notostack.ledger import LEDGER_FILENAME, load_ledger
from notostack.router import NoRoute
from notostack.runner import TaskFailed, estimate_tokens, run_task

NOW = 1_700_000_000.0
MODELS = [
    {"id": "loc", "tier": "local", "provider": "ollama"},
    {"id": "fre", "tier": "free", "provider": "gateway"},
    {"id": "haiku", "tier": "haiku", "provider": "anthropic"},
]


def ok(text="done", tokens=7, headers=None):
    def adapter(model_id, prompt):
        return Completion(text=text, model=model_id + "-actual", tokens=tokens, headers=headers or {})

    return adapter


def failing(headers=None):
    def adapter(model_id, prompt):
        raise AdapterError("boom", headers)

    return adapter


class RunTaskTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.home = Path(self._dir.name)
        (self.home / "models.json").write_text(json.dumps(MODELS), encoding="utf-8")
        allowed = {"allowed_projects": [str(Path.cwd())]}  # these tests are about routing, not about the list
        (self.home / "free_tier.json").write_text(json.dumps(allowed), encoding="utf-8")

    def tearDown(self):
        self._dir.cleanup()

    def run_task(self, adapters, **kwargs):
        return run_task("say hi", "trivial", home=self.home, adapters=adapters, clock=lambda: NOW,
                        warn=lambda _: None, **kwargs)

    def ledger(self):
        return load_ledger(self.home / LEDGER_FILENAME).models

    def test_success_records_usage_and_headers(self):
        result = self.run_task({"ollama": ok(headers={"x-ratelimit-remaining-tokens": "500"})})
        self.assertEqual((result.text, result.tier, result.model_id), ("done", "local", "loc"))
        self.assertEqual((result.actual_model, result.tokens), ("loc-actual", 7))
        usage = self.ledger()["loc"]
        self.assertEqual((usage.requests, usage.tokens, usage.remaining_tokens), (1, 7, 500))

    def test_failure_escalates_one_tier(self):
        result = self.run_task({"ollama": failing(), "gateway": ok()})
        self.assertEqual(result.model_id, "fre")
        self.assertEqual([(a.tier, a.error) for a in result.attempts], [("local", "boom"), ("free", None)])
        self.assertNotIn("loc", self.ledger())  # nothing answered, so nothing counted

    def test_answered_failure_counts_and_applies_headers(self):
        result = self.run_task({"ollama": failing({"retry-after": "60"}), "gateway": ok()})
        self.assertEqual(result.model_id, "fre")
        usage = self.ledger()["loc"]
        self.assertEqual((usage.requests, usage.tokens, usage.blocked_until), (1, 0, NOW + 60))

    def test_answer_survives_a_ledger_that_cannot_be_written(self):
        warnings = []
        with mock.patch("notostack.ledger.file_lock", side_effect=LockTimeout("timed out waiting for lock")):
            result = run_task("say hi", "trivial", home=self.home, adapters={"ollama": ok()}, clock=lambda: NOW,
                              warn=warnings.append)
        self.assertEqual((result.text, result.model_id, len(result.attempts)), ("done", "loc", 1))
        self.assertEqual(self.ledger(), {})
        self.assertEqual(len(warnings), 1)
        self.assertIn("usage was not recorded: 1 request, 7 tokens", warnings[0])

    def test_answered_failure_still_escalates_when_the_ledger_cannot_be_written(self):
        with mock.patch("notostack.ledger.file_lock", side_effect=LockTimeout("timed out")):
            result = self.run_task({"ollama": failing({"retry-after": "60"}), "gateway": ok()})
        self.assertEqual(result.model_id, "fre")

    def test_missing_adapter_escalates(self):
        result = self.run_task({"gateway": ok()})
        self.assertEqual(result.attempts[0].error, "no adapter for provider 'ollama'")

    def test_attempts_are_bounded(self):
        with self.assertRaises(TaskFailed) as caught:
            self.run_task({"ollama": failing(), "gateway": failing(), "anthropic": ok()}, max_attempts=2)
        self.assertEqual([a.tier for a in caught.exception.attempts], ["local", "free"])

    def free_models(self, *names, health=None):
        entries = [{"id": name, "tier": "free", "provider": "litellm"} for name in names]
        (self.home / "models.json").write_text(json.dumps([*entries, MODELS[2]]), encoding="utf-8")
        if health:
            (self.home / "gateway").mkdir()
            (self.home / "gateway" / "rotation.json").write_text(json.dumps({"current": None, "models": health}))

    def answer_only(self, *names):
        return lambda model_id, prompt: ok()(model_id, prompt) if model_id in names else failing()(model_id, prompt)

    def test_every_free_model_is_tried_before_a_paid_tier(self):
        self.free_models("a", "b", "c", "d")
        result = self.run_task({"litellm": self.answer_only("d"), "anthropic": self.fail})
        self.assertEqual([a.model_id for a in result.attempts], ["a", "b", "c", "d"])
        result = self.run_task({"litellm": failing(), "anthropic": ok()})
        self.assertEqual((len(result.attempts), result.model_id), (5, "haiku"))

    def test_a_free_model_that_failed_at_the_gateway_rests_until_its_time(self):
        health = {"a": {"served": 0, "retry_at": NOW + 90, "error": "HTTP 404"},
                  "b": {"served": 0, "retry_at": NOW - 1, "error": "HTTP 404"}}
        self.free_models("a", "b", health=health)
        self.assertEqual([a.model_id for a in self.run_task({"litellm": ok()}).attempts], ["b"])

    def test_top_tier_failure_stops(self):
        (self.home / "models.json").write_text(json.dumps([{"id": "o", "tier": "opus", "provider": "a"}]))
        with self.assertRaises(TaskFailed) as caught:
            self.run_task({"a": failing()})
        self.assertEqual(len(caught.exception.attempts), 1)

    def test_no_higher_tier_is_task_failed(self):
        (self.home / "models.json").write_text(json.dumps(MODELS[:1]))
        with self.assertRaises(TaskFailed) as caught:
            self.run_task({"ollama": failing()})
        self.assertIn("no higher tier", caught.exception.reason)

    def test_no_route_at_start_propagates(self):
        (self.home / "models.json").write_text(json.dumps(MODELS[2:]))
        with self.assertRaises(NoRoute):
            run_task("x", "design", home=self.home, adapters={}, clock=lambda: NOW, warn=lambda _: None)

    def test_rejects_zero_attempts(self):
        with self.assertRaises(ValueError):
            self.run_task({}, max_attempts=0)

    def test_estimate_tokens(self):
        self.assertEqual((estimate_tokens(""), estimate_tokens("abcde")), (0, 2))


if __name__ == "__main__":
    unittest.main()
