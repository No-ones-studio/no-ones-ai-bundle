"""What `doctor` says about local Ollama models: on the GPU, and with the context window models.json declares."""

import json
import tempfile
import unittest
from pathlib import Path

from notostack.doctor import OK, WARN, DoctorInputs, check_local_models, run_checks
from notostack.ollama import OllamaError

WINDOW = 4096
LOCAL = {"id": "loc:7b", "tier": "local", "provider": "ollama", "context_tokens": WINDOW}
HAIKU = {"id": "haiku", "tier": "haiku", "provider": "anthropic"}


class DoctorLocalModelTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.home = Path(self._dir.name)

    def models(self, *entries):
        (self.home / "models.json").write_text(json.dumps(entries), encoding="utf-8")

    def check(self, loaded=(), shown=None, down=False, **fields):
        self.models({**LOCAL, **fields}, HAIKU)
        self.paths = []

        def fetch(url, payload):
            self.paths.append(url)
            if down:
                raise OllamaError("refused")
            if url.endswith("/api/ps"):
                return {"models": list(loaded)}
            if shown is None:
                raise OllamaError("HTTP 404")
            return shown

        return check_local_models(self.home, fetch)

    @staticmethod
    def running(vram=100, context=WINDOW, name="loc:7b"):
        return {"name": name, "size": 100, "size_vram": vram, "context_length": context}

    def test_no_local_model_gives_no_check_and_no_request(self):
        self.models(HAIKU)
        self.assertEqual(check_local_models(self.home, self.fail), [])

    def test_another_provider_is_not_asked(self):
        self.assertEqual(self.check(provider="litellm"), [])
        self.assertEqual(self.paths, [])

    def test_on_the_gpu_with_the_declared_window_is_ok(self):
        [check] = self.check([self.running()])
        self.assertEqual((check.status, check.name), (OK, "local model loc:7b"))
        self.assertEqual(self.paths, ["http://127.0.0.1:11434/api/ps"])

    def test_on_the_cpu_is_a_warning_with_the_share(self):
        for vram, share in ((0, "0%"), (60, "60%")):
            [check] = self.check([self.running(vram=vram)])
            self.assertEqual(check.status, WARN)
            self.assertIn(f"{share} of it is on the GPU", check.reason)

    def test_a_different_window_is_a_warning_with_both_numbers(self):
        for context in (2048, 8192):
            [check] = self.check([self.running(context=context)])
            self.assertEqual(check.status, WARN)
            self.assertIn(str(context), check.reason)
            self.assertIn(str(WINDOW), check.reason)

    def test_both_problems_are_named(self):
        [check] = self.check([self.running(vram=0, context=2048)])
        self.assertIn("GPU", check.reason)
        self.assertIn("2048", check.reason)

    def test_no_declared_window_is_a_warning(self):
        self.models({key: value for key, value in LOCAL.items() if key != "context_tokens"})
        [check] = check_local_models(self.home, lambda url, payload: {"models": [self.running()]})
        self.assertEqual(check.status, WARN)
        self.assertIn("context_tokens", check.reason)

    def test_not_loaded_uses_the_models_own_num_ctx_and_loads_nothing(self):
        [check] = self.check(shown={"parameters": 'stop "x"\nnum_ctx                        4096'})
        self.assertEqual(check.status, OK)
        self.assertIn("not loaded", check.reason)
        self.assertEqual([path.rsplit("/", 1)[1] for path in self.paths], ["ps", "show"])
        [check] = self.check(shown={"parameters": "num_ctx 2048"})
        self.assertEqual(check.status, WARN)
        self.assertIn("2048", check.reason)

    def test_not_loaded_and_no_num_ctx_is_a_warning(self):
        [check] = self.check(shown={"modelfile": "x"})
        self.assertEqual(check.status, WARN)
        self.assertIn("num_ctx", check.reason)

    def test_a_name_without_a_tag_means_latest(self):
        self.assertEqual(self.check([self.running(name="loc:latest")], id="loc")[0].status, OK)

    def test_missing_model_and_stopped_ollama_are_warnings(self):
        self.assertIn("ollama pull loc:7b", self.check()[0].reason)
        [check] = self.check(down=True)
        self.assertEqual(check.status, WARN)
        self.assertIn("cannot ask Ollama", check.reason)

    def test_odd_replies_never_raise(self):
        for reply in ({}, {"models": None}, {"models": ["x"]}, {"models": [{"name": "loc:7b"}]}, []):
            with self.subTest(reply=reply):
                self.models(LOCAL)
                for check in check_local_models(self.home, lambda url, payload, reply=reply: reply):
                    self.assertEqual(check.status, WARN)

    def test_a_broken_catalog_is_a_warning(self):
        (self.home / "models.json").write_text("{", encoding="utf-8")
        [check] = check_local_models(self.home, self.fail)
        self.assertEqual(check.status, WARN)

    def test_doctor_runs_the_check(self):
        self.models(LOCAL)
        inputs = DoctorInputs(system="Linux", machine="x86_64", python_version=(3, 12, 1), which=lambda name: None,
                              runner=self.fail, tools=(), home=self.home,
                              fetch=lambda url, payload: {"models": [self.running()]})
        self.assertIn("local model loc:7b", [check.name for check in run_checks(inputs)])


if __name__ == "__main__":
    unittest.main()
