import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from notostack import hook_log
from notostack.fileio import LockTimeout
from notostack.hook_log import LOG_FILENAME, MAX_LOG_BYTES, append_record, read_records


class AppendRecordTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.home = Path(self._dir.name)
        self.log = self.home / LOG_FILENAME

    def tearDown(self):
        self._dir.cleanup()

    def test_each_record_is_one_json_line_appended_in_order(self):
        append_record(self.home, {"n": 1})
        append_record(self.home, {"n": 2})
        lines = self.log.read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line) for line in lines], [{"n": 1}, {"n": 2}])

    def test_rotates_before_appending_when_over_the_ceiling(self):
        self.log.write_bytes(b"x" * (MAX_LOG_BYTES + 1))
        (self.home / (LOG_FILENAME + ".1")).write_text("older rotation\n", encoding="utf-8")
        append_record(self.home, {"n": 3})
        self.assertEqual(json.loads(self.log.read_text(encoding="utf-8")), {"n": 3})
        self.assertEqual(len((self.home / (LOG_FILENAME + ".1")).read_bytes()), MAX_LOG_BYTES + 1)

    def test_does_not_rotate_at_exactly_the_ceiling(self):
        self.log.write_bytes(b"x" * MAX_LOG_BYTES)
        append_record(self.home, {"n": 4})
        self.assertFalse((self.home / (LOG_FILENAME + ".1")).exists())
        self.assertEqual(self.log.stat().st_size > MAX_LOG_BYTES, True)

    def test_a_rotation_that_comes_second_does_not_rotate_again(self):
        """Two hooks see a full log at once. The slower one must not move the new log over the rotated one."""
        self.log.write_bytes(b"x" * (MAX_LOG_BYTES + 1))
        real_lock = hook_log.file_lock

        @contextmanager
        def lock(*args, **kwargs):
            if self.log.stat().st_size > MAX_LOG_BYTES:  # the faster hook goes first
                self.log.replace(self.home / (LOG_FILENAME + ".1"))
                self.log.write_text('{"n": 1}\n', encoding="utf-8")
            with real_lock(*args, **kwargs):
                yield

        with mock.patch.object(hook_log, "file_lock", lock):
            append_record(self.home, {"n": 2})
        self.assertEqual((self.home / (LOG_FILENAME + ".1")).stat().st_size, MAX_LOG_BYTES + 1)
        self.assertEqual([r["n"] for r in read_records(self.home)[0]], [1, 2])

    def test_a_record_is_kept_when_the_log_cannot_be_rotated(self):
        self.log.write_bytes(b"x" * MAX_LOG_BYTES + b"\n")
        for name, error in (("file_lock", LockTimeout("busy")), ("replace_with_retry", PermissionError("in use"))):
            with self.subTest(name), mock.patch.object(hook_log, name, side_effect=error):
                append_record(self.home, {"n": name})
        self.assertEqual([r["n"] for r in read_records(self.home)[0]], ["file_lock", "replace_with_retry"])

    def test_ceiling_is_five_megabytes(self):
        self.assertEqual(hook_log.MAX_LOG_BYTES, 5 * 1024 * 1024)


class ReadRecordsTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.home = Path(self._dir.name)

    def tearDown(self):
        self._dir.cleanup()

    def test_missing_log_gives_no_records(self):
        self.assertEqual(read_records(self.home), ((), 0))

    def test_reads_rotated_file_first_and_counts_bad_lines(self):
        (self.home / (LOG_FILENAME + ".1")).write_text('{"n": 1}\nnot json\n', encoding="utf-8")
        (self.home / LOG_FILENAME).write_text('{"n": 2}\n[1, 2]\n\n', encoding="utf-8")
        records, skipped = read_records(self.home)
        self.assertEqual(records, ({"n": 1}, {"n": 2}))
        self.assertEqual(skipped, 2)  # the non-JSON line and the non-object line; blank lines are ignored
