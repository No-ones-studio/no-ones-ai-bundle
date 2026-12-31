import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from notostack import limits
from notostack.cli import build_parser

NOW = 1_800_000_000.0
STATUS = {"rate_limits": {"five_hour": {"used_percentage": 23.5, "resets_at": NOW + 60},
                          "seven_day": {"used_percentage": 48, "resets_at": NOW + 9000}}}


def event(share, **more):
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
        "five_hour": {"utilization": share, "resetsAt": NOW + 60}, **more}}})


class LimitTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)

    def statusline(self, text, *command):
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(text)), redirect_stdout(out):
            code = limits.run(build_parser().parse_args(["statusline", *command]), self.home, NOW)
        return code, out.getvalue()

    def test_the_status_line_is_remembered_until_the_window_resets(self):
        self.assertEqual(self.statusline(json.dumps(STATUS)), (0, "5h 24%, 7d 48%\n"))
        self.assertEqual(limits.load(self.home, NOW)["five_hour"], limits.Window(23.5, NOW + 60, NOW))
        self.assertEqual(set(limits.load(self.home, NOW + 61)), {"seven_day"})

    def test_the_present_command_gets_the_same_input_and_its_exit_code_counts(self):
        target = self.home / "seen"
        code = "import sys; open(sys.argv[1], 'w').write(sys.stdin.read()); sys.exit(3)"
        self.assertEqual(self.statusline(json.dumps(STATUS), sys.executable, "-c", code, str(target))[0], 3)
        self.assertEqual(json.loads(target.read_text()), STATUS)

    def test_other_input_changes_nothing(self):
        for text in ("", "no json", "[]", '{"rate_limits": 3}', '{"rate_limits": {"five_hour": {"used_percentage": "9"}}}'):
            with self.subTest(text):
                self.assertEqual(self.statusline(text), (0, "\n"))
        self.assertEqual(limits.load(self.home, NOW), {})

    def test_the_last_event_of_a_run_counts(self):
        output = "\n".join([event(0.21), event(0.22, seven_day={"utilization": 0.48, "resetsAt": NOW + 9000}), event("x"),
                            '{"type": "result"}'])
        found = limits.from_output(output, NOW)
        self.assertEqual({name: window.used_percent for name, window in found.items()}, {"five_hour": 22.0, "seven_day": 48.0})

    def test_a_damaged_file_is_unknown_and_not_an_error(self):
        for text in ("", "[]", '{"five_hour": 3}', '{"five_hour": {"resets_at": 9e99}}'):
            (self.home / limits.FILENAME).write_text(text)
            self.assertEqual(limits.load(self.home, NOW), {})
