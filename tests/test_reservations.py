import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import notostack
from notostack.adapters import AdapterError
from notostack.catalog import Limits, Model
from notostack.ledger import Remaining, load_ledger, record, remaining
from notostack.reservations import hold, load, reserved
from notostack.runner import run_task

SOURCE_ROOT = str(Path(notostack.__file__).resolve().parent.parent)
LIMIT, STARTS = 4, 10
MODELS = [
    {"id": "small", "tier": "local", "provider": "test", "limits": {"requests_per_window": LIMIT, "window_seconds": 86400}},
    {"id": "haiku", "tier": "haiku", "provider": "test"},
]
# Each start waits inside its call until all ten have chosen their model.
START = """
import sys, time
from pathlib import Path
from notostack.adapters import Completion
from notostack.runner import run_task
home = Path(sys.argv[1])
def answer(model, prompt):
    (home / f"chosen-{sys.argv[2]}-{model}").touch()
    end = time.monotonic() + 30
    while len(list(home.glob("chosen-*"))) < int(sys.argv[3]) and time.monotonic() < end:
        time.sleep(0.01)
    return Completion("ok", model, 5)
run_task("hello", "trivial", home=home, adapters={"test": answer}, clock=time.time)
"""
HOLD = """
import sys, time
from pathlib import Path
from notostack.catalog import Limits, Model
from notostack.reservations import hold
model = Model("m", "free", "p", None, Limits(1, None, 86400))
hold(Path(sys.argv[1]), lambda ledger: (None, model), 10, time.time)
print("held", flush=True)
time.sleep(60)
"""


def environment():
    return {**os.environ, "PYTHONPATH": os.pathsep.join([SOURCE_ROOT, os.environ.get("PYTHONPATH", "")])}


class ReservationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.model = Model("m", "free", "p", None, Limits(3, 1000, 86400))

    def hold(self, **options):
        return hold(self.home, lambda ledger: (remaining(ledger, self.model, 100.0), self.model), 400, lambda: 100.0, **options)

    def left(self):
        return remaining(load(self.home), self.model, 100.0)

    def files(self):
        return list((self.home / "reserved").glob("*"))

    def test_what_is_reserved_is_not_left_for_others_and_comes_back(self):
        _, release = self.hold()
        self.assertEqual(self.left(), Remaining(2, 600))
        seen, release_all = self.hold(takes_all=True)
        self.assertEqual(seen, Remaining(2, 600))
        self.assertFalse(self.left().usable)
        record(self.home / "ledger.json", [self.model], "m", 1, 50, 100.0)
        release()
        release()
        release_all()
        self.assertEqual(self.left(), Remaining(2, 950))
        self.assertEqual(self.files(), [])

    def test_a_model_without_a_limit_needs_no_reservation(self):
        self.model = Model("m", "free", "p", None, None)
        self.hold()
        self.assertEqual(self.files(), [])

    def test_reservations_are_not_in_the_ledger_file(self):
        self.addCleanup(self.hold()[1])  # Windows removes no file that is open
        record(self.home / "ledger.json", [self.model], "m", 1, 5, 100.0)
        self.assertNotIn("reserved", json.loads((self.home / "ledger.json").read_text(encoding="utf-8")))

    def test_a_run_goes_on_when_nothing_can_be_reserved(self):
        said = []
        with mock.patch("notostack.reservations.atomic_write_text", side_effect=OSError("full")):
            choice, release = self.hold(warn=said.append)
        release()
        self.assertEqual(choice, Remaining(3, 1000))
        self.assertIn("full", said[0])

    def test_ten_starts_at_once_never_pass_one_small_limit(self):
        (self.home / "models.json").write_text(json.dumps(MODELS), encoding="utf-8")
        starts = [subprocess.Popen([sys.executable, "-c", START, str(self.home), str(number), str(STARTS)],
                                   env=environment(), stderr=subprocess.PIPE) for number in range(STARTS)]
        for start in starts:
            self.assertEqual(start.wait(60), 0, start.stderr.read())
            start.stderr.close()
        used = load_ledger(self.home / "ledger.json").models
        self.assertEqual((used["small"].requests, used["haiku"].requests), (LIMIT, STARTS - LIMIT))
        self.assertEqual(self.files(), [])

    def test_a_killed_run_leaves_nothing_reserved(self):
        process = subprocess.Popen([sys.executable, "-c", HOLD, str(self.home)], env=environment(), stdout=subprocess.PIPE)
        self.addCleanup(process.stdout.close)
        self.assertEqual(process.stdout.readline().strip(), b"held")
        self.assertEqual(reserved(self.home)["m"].requests, 1)
        process.kill()
        process.wait()
        self.assertEqual(reserved(self.home), {})
        _, release = self.hold()
        self.assertEqual(len(self.files()), 2)  # its own two; those of the killed run are gone
        release()

    def test_a_failed_or_stopped_call_gives_back_what_it_reserved(self):
        (self.home / "models.json").write_text(json.dumps(MODELS), encoding="utf-8")

        def fail(model, prompt):
            if model == "small":
                self.assertEqual(reserved(self.home)["small"].requests, 1)
                raise AdapterError("no")
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            run_task("hello", "trivial", home=self.home, adapters={"test": fail}, clock=time.time, warn=lambda text: None)
        self.assertEqual(self.files(), [])
