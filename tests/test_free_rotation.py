"""A free model that fails stays in the catalog: `run` tries the next one, rests the failed one and tries it later."""

import json
import socket
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from notostack.adapters import AdapterError, Completion, openai_compatible
from notostack.ledger import LEDGER_FILENAME, load_ledger
from notostack.runner import FREE_REST_SECONDS, TaskFailed, run_task

NOW = 1_700_000_000.0
MODELS = [
    {"id": "loc", "tier": "local", "provider": "ollama"},
    *({"id": name, "tier": "free", "provider": "gateway"} for name in ("f1", "f2", "f3")),
    {"id": "haiku", "tier": "haiku", "provider": "anthropic"},
]
DOWN = AdapterError("HTTP 503", {}, is_model_down=True)
HUNG = AdapterError("timed out", is_model_down=True)
REFUSED = AdapterError("HTTP 400", {})
UNREACHABLE = AdapterError("cannot reach the gateway")


class RotationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.now = NOW
        self.write_models(MODELS)
        allowed = {"allowed_projects": [str(Path.cwd())]}
        (self.home / "free_tier.json").write_text(json.dumps(allowed), encoding="utf-8")

    def write_models(self, models):
        (self.home / "models.json").write_text(json.dumps(models), encoding="utf-8")

    def run_task(self, failures, **kwargs):
        def adapter(model_id, prompt):
            if model_id in failures:
                raise failures[model_id]
            return Completion("done", model_id, 5)

        adapters = dict.fromkeys(("ollama", "gateway", "anthropic"), adapter)
        return run_task("hi", "debug", home=self.home, adapters=adapters, clock=lambda: self.now,
                        warn=lambda _: None, **kwargs)

    def tried(self, result):
        return [attempt.model_id for attempt in result.attempts]

    def blocked_until(self, model_id):
        return load_ledger(self.home / LEDGER_FILENAME).models[model_id].blocked_until

    def test_the_next_free_model_is_tried_before_a_paid_one(self):
        self.assertEqual(self.tried(self.run_task({"f1": DOWN, "f2": HUNG})), ["f1", "f2", "f3"])

    def test_working_free_models_take_turns(self):
        used = []
        for _ in range(4):
            used.append(self.run_task({}).model_id)
            self.now += 1
        self.assertEqual(used, ["f1", "f2", "f3", "f1"])

    def test_a_failed_model_rests_and_is_then_tried_again(self):
        self.run_task({"f1": HUNG})
        self.assertEqual(self.blocked_until("f1"), NOW + FREE_REST_SECONDS)
        used = set()
        for _ in range(4):
            self.now += 1
            used.add(self.run_task({}).model_id)
        self.assertEqual(used, {"f2", "f3"})
        self.now = NOW + FREE_REST_SECONDS
        self.assertEqual(self.run_task({}).model_id, "f1")

    def test_retry_after_from_the_provider_wins(self):
        self.run_task({"f1": AdapterError("HTTP 429", {"retry-after": "60"}, is_model_down=True)})
        self.assertEqual(self.blocked_until("f1"), NOW + 60)

    def test_a_refused_prompt_does_not_rest_the_model(self):
        self.assertEqual(self.tried(self.run_task({"f1": REFUSED})), ["f1", "f2"])
        self.assertIsNone(self.blocked_until("f1"))

    def test_a_gateway_that_is_down_is_not_every_models_fault(self):
        self.assertEqual(self.tried(self.run_task(dict.fromkeys(("f1", "f2", "f3"), UNREACHABLE))), ["f1", "haiku"])
        self.assertEqual(set(load_ledger(self.home / LEDGER_FILENAME).models), {"haiku"})

    def test_all_free_models_failing_ends_at_the_next_tier(self):
        result = self.run_task(dict.fromkeys(("f1", "f2", "f3"), DOWN))
        self.assertEqual(self.tried(result), ["f1", "f2", "f3", "haiku"])

    def test_max_attempts_counts_tiers(self):
        with self.assertRaises(TaskFailed) as caught:
            self.run_task(dict.fromkeys(("f1", "f2", "f3"), DOWN), max_attempts=1)
        self.assertEqual([a.model_id for a in caught.exception.attempts], ["f1", "f2", "f3"])

    def test_a_local_model_is_not_rested(self):
        def adapter(model_id, prompt):
            if model_id == "loc":
                raise DOWN
            return Completion("done", model_id, 5)

        run_task("hi", "trivial", home=self.home, adapters=dict.fromkeys(("ollama", "gateway"), adapter),
                 clock=lambda: NOW, warn=lambda _: None)
        self.assertIsNone(self.blocked_until("loc"))


class ModelDownTests(unittest.TestCase):
    def failure(self, error):
        opener = mock.Mock()
        opener.open.side_effect = error
        with mock.patch("notostack.adapters.local_opener", return_value=opener):
            with self.assertRaises(AdapterError) as caught:
                openai_compatible("http://127.0.0.1:1/v1")("m", "hi")
        return caught.exception.is_model_down

    def test_which_failures_are_the_models(self):
        import email.message
        import io

        def http(code):
            return urllib.error.HTTPError("u", code, "x", email.message.Message(), io.BytesIO())

        for error, expected in (
            (http(401), True), (http(404), True), (http(429), True), (http(503), True),
            (http(400), False), (http(413), False), (http(422), False),
            (TimeoutError("timed out"), True), (urllib.error.URLError(socket.timeout("timed out")), True),
            (urllib.error.URLError(ConnectionRefusedError()), False),
        ):
            with self.subTest(error=repr(error)):
                self.assertEqual(self.failure(error), expected)


if __name__ == "__main__":
    unittest.main()
