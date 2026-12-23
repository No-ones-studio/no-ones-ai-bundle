import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

from unittest import mock

from notostack.adapters import AdapterError, Completion
from notostack.cli import Context, main
from notostack.fileio import LockTimeout

NOW = 1_700_000_000.0
MODELS = [
    {"id": "loc", "tier": "local", "provider": "ollama", "context_tokens": 8000,
     "limits": {"requests_per_window": 2, "window_seconds": 60}},
    {"id": "haiku", "tier": "haiku", "provider": "anthropic"},
]


def run(home, argv):
    context = Context(
        is_tty=lambda: False,
        ask=input,
        registry=lambda: (),
        environment=lambda tools: None,
        clock=lambda: datetime.now(timezone.utc),
        home=lambda: Path(home),
        epoch=lambda: NOW,
    )
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = main(argv, context)
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def write(home, name, data):
    Path(home, name).write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def snapshot(home):
    return {p.name: p.read_bytes() for p in Path(home).iterdir()}


class RouteCommandTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.home = self._dir.name
        write(self.home, "models.json", MODELS)

    def tearDown(self):
        self._dir.cleanup()

    def test_success_text_and_json(self):
        code, out, _ = run(self.home, ["route", "--task-type", "trivial", "--size", "10"])
        self.assertEqual(code, 0)
        self.assertIn("tier: local", out)
        self.assertIn("model: loc", out)
        code, out, _ = run(self.home, ["route", "--task-type", "debug", "--size", "100", "--json"])
        payload = json.loads(out)
        self.assertEqual((code, payload["tier"], payload["model"]), (0, "haiku", "haiku"))
        self.assertEqual(payload["skipped"], [["free", "no models"]])

    def test_exit_3_when_no_route(self):
        code, out, err = run(self.home, ["route", "--task-type", "design", "--size", "1", "--json"])
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out)["error"], "no_route")
        self.assertIn("no route", err)

    def test_exit_2_for_usage_errors(self):
        for argv in (
            ["route", "--task-type", "poetry", "--size", "1"],
            ["route", "--task-type", "edit", "--size", "-1"],
            ["route", "--task-type", "edit", "--size", "abc"],
            ["route", "--task-type", "edit"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(run(self.home, argv)[0], 2)

    def test_exit_1_for_runtime_errors(self):
        write(self.home, "models.json", "{broken")
        code, _, err = run(self.home, ["route", "--task-type", "edit", "--size", "1"])
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        write(self.home, "models.json", MODELS)
        write(self.home, "rules.json", [{"id": "x", "task_type": "edit", "max_size_tokens": 5, "min_tier": "local"}])
        code, _, err = run(self.home, ["route", "--task-type", "edit", "--size", "6"])
        self.assertEqual(code, 1)
        self.assertIn("no rule matches", err)

    def test_directory_in_place_of_data_file_exits_1(self):
        for filename in ("models.json", "rules.json"):
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as home:
                Path(home, filename).mkdir()
                code, _, err = run(home, ["route", "--task-type", "trivial", "--size", "1"])
                self.assertEqual(code, 1)
                self.assertIn("error:", err)

    def test_missing_data_files_use_shipped_defaults(self):
        with tempfile.TemporaryDirectory() as home:
            code, out, _ = run(home, ["route", "--task-type", "trivial", "--size", "1"])
            self.assertEqual(code, 0)
            self.assertIn("model: haiku", out)

    def test_route_is_read_only_even_with_corrupt_ledger(self):
        write(self.home, "ledger.json", "{corrupt")
        before = snapshot(self.home)
        code, out, err = run(self.home, ["route", "--task-type", "trivial", "--size", "1"])
        self.assertEqual(code, 0)
        self.assertIn("corrupt", err)
        self.assertEqual(snapshot(self.home), before)

    def test_route_reads_the_ledger(self):
        for _ in range(2):
            run(self.home, ["ledger", "record", "--model", "loc", "--requests", "1"])
        code, out, _ = run(self.home, ["route", "--task-type", "trivial", "--size", "1"])
        self.assertEqual((code, "tier: haiku" in out), (0, True))
        self.assertIn("skipped local (no budget)", out)

    def test_unwritable_home_file_is_exit_1(self):
        write(self.home, "ledger.json.lock", "")
        os.chmod(Path(self.home, "ledger.json.lock"), 0o000)
        try:
            if os.access(Path(self.home, "ledger.json.lock"), os.R_OK):
                self.skipTest("permissions not enforced")
            code, _, _ = run(self.home, ["ledger", "record", "--model", "loc", "--requests", "1"])
            self.assertEqual(code, 1)
        finally:
            os.chmod(Path(self.home, "ledger.json.lock"), 0o600)


class LedgerCommandTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.home = self._dir.name
        write(self.home, "models.json", MODELS)

    def tearDown(self):
        self._dir.cleanup()

    def test_record_then_show(self):
        code, _, _ = run(self.home, ["ledger", "record", "--model", "loc", "--requests", "2", "--tokens", "30"])
        self.assertEqual(code, 0)
        code, out, _ = run(self.home, ["ledger", "show", "--json"])
        usage = json.loads(out)["models"]["loc"]
        self.assertEqual((code, usage["requests"], usage["tokens"], usage["window_start"]), (0, 2, 30, NOW))
        code, out, _ = run(self.home, ["ledger", "show"])
        self.assertIn("loc: requests=2 tokens=30", out)

    def test_show_empty_and_read_only(self):
        before = snapshot(self.home)
        code, out, _ = run(self.home, ["ledger", "show"])
        self.assertEqual((code, out.strip()), (0, "ledger is empty"))
        self.assertEqual(snapshot(self.home), before)

    def test_show_on_corrupt_ledger_does_not_touch_disk(self):
        write(self.home, "ledger.json", "{corrupt")
        before = snapshot(self.home)
        code, _, err = run(self.home, ["ledger", "show"])
        self.assertEqual(code, 0)
        self.assertIn("corrupt", err)
        self.assertEqual(snapshot(self.home), before)

    def test_record_on_corrupt_ledger_quarantines(self):
        write(self.home, "ledger.json", "{corrupt")
        code, _, err = run(self.home, ["ledger", "record", "--model", "loc", "--requests", "1"])
        self.assertEqual(code, 0)
        self.assertIn("corrupt", err)
        self.assertEqual(len([n for n in os.listdir(self.home) if ".bad-" in n]), 1)

    def test_headers_recorded_and_malformed_ignored(self):
        code, _, err = run(
            self.home,
            ["ledger", "record", "--model", "loc", "--header", "x-ratelimit-remaining-requests: 4",
             "--header", "nonsense", "--header", ": empty"],
        )
        self.assertEqual(code, 0)
        self.assertEqual(err.count("malformed header"), 2)
        usage = json.loads(run(self.home, ["ledger", "show", "--json"])[1])["models"]["loc"]
        self.assertEqual(usage["remaining_requests"], 4)

    def test_window_comes_from_catalog(self):
        run(self.home, ["ledger", "record", "--model", "loc", "--requests", "5"])
        later = Context(
            is_tty=lambda: False, ask=input, registry=lambda: (), environment=lambda t: None,
            clock=lambda: datetime.now(timezone.utc), home=lambda: Path(self.home), epoch=lambda: NOW + 61,
        )
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            main(["ledger", "record", "--model", "loc", "--requests", "1"], later)
        usage = json.loads(run(self.home, ["ledger", "show", "--json"])[1])["models"]["loc"]
        self.assertEqual(usage["requests"], 1)

    def test_unknown_model_exits_2_and_writes_nothing(self):
        before = snapshot(self.home)
        code, out, err = run(self.home, ["ledger", "record", "--model", "ghost", "--tokens", "1"])
        self.assertEqual((code, out, err.strip()), (2, "", "error: unknown model 'ghost'"))
        self.assertEqual(snapshot(self.home), before)
        run(self.home, ["ledger", "record", "--model", "loc", "--tokens", "1"])
        before = snapshot(self.home)
        code, _, _ = run(self.home, ["ledger", "record", "--model", "ghost", "--tokens", "1"])
        self.assertEqual(code, 2)
        self.assertEqual(snapshot(self.home), before)

    def test_known_model_records(self):
        code, out, err = run(self.home, ["ledger", "record", "--model", "haiku", "--tokens", "4"])
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(run(self.home, ["ledger", "show", "--json"])[1])["models"]["haiku"]["tokens"], 4)

    def test_usage_errors_exit_2(self):
        for argv in (["ledger"], ["ledger", "record"], ["ledger", "record", "--model", "a", "--requests", "-1"]):
            with self.subTest(argv=argv):
                self.assertEqual(run(self.home, argv)[0], 2)


class FreeTierRouteTests(unittest.TestCase):
    def test_route_gives_the_same_answer_as_run_for_this_directory(self):
        with tempfile.TemporaryDirectory() as home:
            write(home, "models.json", [{"id": "f", "tier": "free", "provider": "p"},
                                        {"id": "haiku", "tier": "haiku", "provider": "anthropic"}])
            argv = ["route", "--task-type", "review", "--size", "1", "--json"]
            blocked = json.loads(run(home, argv)[1])
            self.assertEqual((blocked["tier"], blocked["skipped"]), ("haiku", [["free", "not allowed for this project"]]))
            write(home, "free_tier.json", {"allowed_projects": [str(Path.cwd())]})
            self.assertEqual(json.loads(run(home, argv)[1])["tier"], "free")


class RunCommandTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.home = self._dir.name
        write(self.home, "models.json", MODELS)

    def tearDown(self):
        self._dir.cleanup()

    def run_with(self, adapters, argv, stdin=""):
        context = Context(
            is_tty=lambda: False, ask=input, registry=lambda: (), environment=lambda t: None,
            clock=lambda: datetime.now(timezone.utc), home=lambda: Path(self.home), epoch=lambda: NOW,
            adapters=lambda home: adapters,
        )
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch("sys.stdin", io.StringIO(stdin)):
            try:
                code = main(argv, context)
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_unrecorded_usage_warns_on_stderr_only_and_keeps_exit_code(self):
        adapters = {"ollama": lambda model_id, prompt: Completion(text="done", model=model_id, tokens=5)}
        for flags in ([], ["--json"]):
            argv = ["run", "--task-type", "trivial", *flags, "say hi"]
            with self.subTest(flags=flags):
                normal = self.run_with(adapters, argv)
                Path(self.home, "ledger.json").unlink()  # the fixture's budget is small
                with mock.patch("notostack.ledger.file_lock", side_effect=LockTimeout("timed out")):
                    code, out, err = self.run_with(adapters, argv)
                self.assertEqual((code, out), (0, normal[1]))
                self.assertNotIn("not recorded", normal[2])
                self.assertIn("warning: ", err)
                self.assertIn("usage was not recorded: 1 request, 5 tokens", err)

    def test_run_prints_text_and_records(self):
        adapters = {"ollama": lambda m, p: Completion(text="hello", model="loc:7b", tokens=9)}
        code, out, err = self.run_with(adapters, ["run", "--task-type", "trivial", "say hi"])
        self.assertEqual((code, out), (0, "hello\n"))
        self.assertIn("ran as loc:7b, 9 tokens", err)
        usage = json.loads(run(self.home, ["ledger", "show", "--json"])[1])["models"]["loc"]
        self.assertEqual((usage["requests"], usage["tokens"]), (1, 9))

    def test_run_json_and_stdin(self):
        adapters = {"ollama": lambda m, p: Completion(text=p.upper(), model=m, tokens=1)}
        code, out, _ = self.run_with(adapters, ["run", "--task-type", "trivial", "--json", "-"], stdin="abc")
        payload = json.loads(out)
        self.assertEqual((code, payload["text"], payload["tier"]), (0, "ABC", "local"))
        self.assertEqual(payload["attempts"], [{"tier": "local", "model": "loc", "error": None}])

    def test_run_failure_exits_1_with_attempts(self):
        def down(model_id, prompt):
            raise AdapterError("down")

        adapters = {"ollama": down, "anthropic": down}
        code, out, err = self.run_with(adapters, ["run", "--task-type", "trivial", "--json", "x"])
        self.assertEqual(code, 1)
        self.assertEqual([a["tier"] for a in json.loads(out)["attempts"]], ["local", "haiku"])
        self.assertIn("failed", err)

    def test_run_exit_codes(self):
        self.assertEqual(self.run_with({}, ["run", "--task-type", "trivial", "  "])[0], 2)
        self.assertEqual(self.run_with({}, ["run", "--task-type", "poetry", "x"])[0], 2)
        code, out, _ = self.run_with({}, ["run", "--task-type", "design", "--json", "x"])
        self.assertEqual((code, json.loads(out)["error"]), (3, "no_route"))
        write(self.home, "models.json", "broken")
        self.assertEqual(self.run_with({}, ["run", "--task-type", "trivial", "x"])[0], 1)


if __name__ == "__main__":
    unittest.main()
