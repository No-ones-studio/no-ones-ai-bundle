import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from notostack.cli import Context, main
from notostack.session_report import (
    SUBAGENTS, WOKEN, SessionError, build_session_report, render_session_text,
)

OPUS = "claude-opus-5-6"  # 4 USD new, 8 written for an hour, 0.20 read, 20 output, for a million tokens


def answer(number, write=0, read=0, output=0, model=OPUS):
    return {"type": "assistant", "requestId": f"r{number}", "message": {"id": f"m{number}", "model": model, "usage": {
        "input_tokens": 0, "output_tokens": output, "cache_read_input_tokens": read,
        "cache_creation": {"ephemeral_1h_input_tokens": write, "ephemeral_5m_input_tokens": 0}}}}


def said(content, **more):
    return {"type": "user", "message": {"content": content}, **more}


class SessionReportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.claude = Path(folder.name)

    def write(self, records, name="abc-1", folder="-proj"):
        path = self.claude / "projects" / folder / f"{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
        return path

    def test_each_message_has_its_requests_tokens_and_cost(self):
        self.write([
            said("Build\nit"), answer(1, write=100_000, output=1000),
            said([{"type": "tool_result", "content": "x"}]), said("a note", isMeta=True),
            answer(2, write=10_000, read=100_000), answer(2, write=10_000, read=100_000),
            said("<task-notification> done"), answer(3, read=110_000),
        ])
        report = build_session_report(self.claude, "abc")
        self.assertEqual([(row.label, row.requests) for row in report.rows], [("Build it", 2), (WOKEN, 1)])
        self.assertAlmostEqual(report.rows[0].cost_usd, 0.8 + 0.02 + 0.08 + 0.02)
        self.assertAlmostEqual(report.total.cost_usd, 0.92 + 0.022)

    def test_the_start_is_what_the_first_request_sent_and_later_ones_read_again(self):
        self.write([said("a"), answer(1, write=100_000, output=1000), answer(2, read=150_000), answer(3, read=40_000)])
        report = build_session_report(self.claude, "abc")
        self.assertEqual(report.start_tokens, 100_000)
        self.assertAlmostEqual(report.start_cost_usd, 0.8 + 0.02 + 0.008)
        self.assertIn("100,000 tokens", render_session_text(report))

    def test_the_start_of_a_long_prompt_has_the_price_of_that_prompt(self):
        haiku = "claude-haiku-5-5"  # above 100,000 tokens reading costs 0.05 for a million, below 0.01
        self.write([said("a"), answer(1, write=20_000, model=haiku), answer(2, read=110_000, model=haiku)])
        self.assertAlmostEqual(build_session_report(self.claude, "abc").start_cost_usd, 0.004 + 0.001)

    def test_subagents_have_a_row_and_count_in_the_total(self):
        path = self.write([said("a"), answer(1, write=1000)])
        self.write([answer(9, write=2000)], name="agent-1", folder=f"-proj/{path.stem}/subagents")
        report = build_session_report(self.claude, "abc")
        self.assertEqual(report.rows[-1].label, SUBAGENTS)
        self.assertEqual(report.total.requests, 2)

    def test_an_unknown_model_has_an_unknown_cost(self):
        self.write([said("a"), answer(1, write=1000, model="mystery-9")])
        report = build_session_report(self.claude, "abc")
        self.assertIsNone(report.total.cost_usd)
        self.assertIn("unknown", render_session_text(report))

    def test_latest_is_the_one_written_last_and_an_unclear_id_is_an_error(self):
        os.utime(self.write([said("a"), answer(1, write=1)], "abc-1"), (1, 1))
        self.write([said("b"), answer(2, write=1)], "abc-2")
        self.assertEqual(build_session_report(self.claude, "latest").session, "abc-2")
        for wanted in ("abc", "zzz"):
            with self.subTest(wanted), self.assertRaises(SessionError):
                build_session_report(self.claude, wanted)

    def test_the_command_prints_json_and_reports_a_missing_session(self):
        self.write([said("a"), answer(1, write=1000)])
        context = Context(is_tty=lambda: False, ask=input, registry=lambda: (), environment=None, clock=None,
                          home=lambda: self.claude, epoch=lambda: 0.0, claude_dir=lambda: self.claude)
        for wanted, code in (("abc", 0), ("zzz", 1)):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(main(["report", "--session", wanted, "--json"], context), code)
            if code == 0:
                self.assertEqual(json.loads(out.getvalue())["start_tokens"], 1000)
            else:
                self.assertIn("no sessions begin with", err.getvalue())


if __name__ == "__main__":
    unittest.main()
