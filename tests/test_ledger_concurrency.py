import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import notostack
from notostack.catalog import Model
from notostack.ledger import load_ledger, record

PROCESSES = 4
RECORDS_PER_PROCESS = 40
SOURCE_ROOT = str(Path(notostack.__file__).resolve().parent.parent)
WORKER = (
    "import sys\n"
    "from pathlib import Path\n"
    "from notostack.catalog import Model\n"
    "from notostack.ledger import record\n"
    "catalog = (Model('m', 'free', 'p', None, None),)\n"
    "path = Path(sys.argv[1])\n"
    "for i in range(int(sys.argv[2])):\n"
    "    record(path, catalog, 'm', 1, 3, 1.0)\n"
)


class ConcurrentRecordTests(unittest.TestCase):
    def test_clock_is_read_under_the_lock(self):
        """A writer that waited for the lock must not bring an older time than the writer before it."""
        catalog = (Model("m", "free", "p", None, None),)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "ledger.json")
            events = []

            @contextmanager
            def lock(_):
                events.append("locked")
                yield
                events.append("released")

            def clock():
                events.append("clock")
                return 1000.0

            with mock.patch("notostack.ledger.file_lock", lock):
                record(path, catalog, "m", 1, 3, clock)
            self.assertEqual(events, ["locked", "clock", "released"])
            self.assertEqual(load_ledger(path).models["m"].updated_at, 1000.0)

    def test_parallel_processes_lose_no_updates(self):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([SOURCE_ROOT, os.environ.get("PYTHONPATH", "")])}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "ledger.json")
            workers = [
                subprocess.Popen(
                    [sys.executable, "-c", WORKER, str(path), str(RECORDS_PER_PROCESS)],
                    env=env,
                    stderr=subprocess.PIPE,
                )
                for _ in range(PROCESSES)
            ]
            errors = [worker.communicate()[1].decode() for worker in workers]
            self.assertEqual([w.returncode for w in workers], [0] * PROCESSES, errors)
            usage = load_ledger(path).models["m"]
            self.assertEqual(usage.requests, PROCESSES * RECORDS_PER_PROCESS)
            self.assertEqual(usage.tokens, PROCESSES * RECORDS_PER_PROCESS * 3)
            leftovers = [p.name for p in Path(directory).iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
