import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from notostack.textfile import apply_to_file

POSIX_ONLY = unittest.skipIf(os.name == "nt", "POSIX file modes and symlinks")


class ApplyToFileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.path = self.dir / "settings.json"
        self.path.write_bytes("caf\u00e9\r\n".encode())

    def test_failed_write_keeps_the_original_and_leaves_no_temp_file(self):
        with mock.patch("notostack.fileio.os.fsync", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                apply_to_file(self.path, lambda text: text + "new")
        self.assertEqual(self.path.read_bytes(), "caf\u00e9\r\n".encode())
        self.assertEqual(os.listdir(self.dir), ["settings.json"])

    def test_bytes_and_line_endings_are_kept(self):
        self.assertTrue(apply_to_file(self.path, lambda text: text + "a\nb\r\n"))
        self.assertEqual(self.path.read_bytes(), "caf\u00e9\r\na\nb\r\n".encode())
        self.assertFalse(apply_to_file(self.path, lambda text: text))

    def test_creates_a_missing_file(self):
        target = self.dir / "CLAUDE.md"
        self.assertTrue(apply_to_file(target, lambda text: text + "x", "{}"))
        self.assertEqual(target.read_bytes(), b"{}x")

    @POSIX_ONLY
    def test_mode_is_kept(self):
        for mode in (0o600, 0o644, 0o664):
            os.chmod(self.path, mode)
            apply_to_file(self.path, lambda text: text + "x")
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), mode)

    @POSIX_ONLY
    def test_temp_file_is_next_to_the_target_not_the_link(self):
        elsewhere = self.dir / "elsewhere"
        elsewhere.mkdir()
        link = elsewhere / "link.json"
        link.symlink_to(self.path)
        with mock.patch("notostack.fileio.tempfile.mkstemp", wraps=tempfile.mkstemp) as mkstemp:
            apply_to_file(link, lambda text: "new")
        self.assertEqual(Path(mkstemp.call_args.kwargs["dir"]), self.path.resolve().parent)
        self.assertEqual(os.listdir(elsewhere), ["link.json"])

    @POSIX_ONLY
    def test_group_is_kept(self):
        others = [group for group in os.getgroups() if group != self.path.stat().st_gid]
        if not others:
            self.skipTest("needs a second group")
        os.chown(self.path, -1, others[0])
        apply_to_file(self.path, lambda text: "new")
        self.assertEqual(self.path.stat().st_gid, others[0])

    @POSIX_ONLY
    def test_refuses_when_ownership_cannot_be_kept(self):
        before = self.path.read_bytes()
        with mock.patch("notostack.fileio.os.chown", side_effect=PermissionError("not permitted")):
            with self.assertRaises(PermissionError):
                apply_to_file(self.path, lambda text: "new")
        self.assertEqual((self.path.read_bytes(), os.listdir(self.dir)), (before, ["settings.json"]))

    @POSIX_ONLY
    def test_symlink_is_kept_and_its_target_is_written(self):
        link = self.dir / "link.json"
        link.symlink_to("settings.json")
        apply_to_file(link, lambda text: "new")
        self.assertTrue(link.is_symlink())
        self.assertEqual(self.path.read_bytes(), b"new")

    @POSIX_ONLY
    @unittest.skipIf(os.name != "nt" and os.geteuid() == 0, "root can write a read-only file")
    def test_read_only_file_is_refused(self):
        os.chmod(self.path, 0o400)
        with self.assertRaises(PermissionError):
            apply_to_file(self.path, lambda text: "new")
        self.assertEqual(self.path.read_bytes(), "caf\u00e9\r\n".encode())


if __name__ == "__main__":
    unittest.main()
