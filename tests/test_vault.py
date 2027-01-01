import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

from notostack import vault
from notostack.claude_hooks import install, uninstall
from notostack.manifest import read_manifest
from notostack.hook_handler import VAULT_MODULE
from notostack.project import Project, _keep
from test_setup import Sandbox

SESSION = "0123456789abcdef"
ANSWER = "Done: `depot/stock.py` has is_low, and one test covers it.\n\nOpen: nobody calls it yet.\n```\ncode\n```\nThe tests pass."


class VaultTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = (self.root / "my depot").resolve()
        (self.repo / ".git").mkdir(parents=True)
        _keep(self.home, self.repo, Project())
        self.transcript = self.root / "t.jsonl"
        self.transcript.write_text("\n".join(json.dumps(record) for record in (
            {"type": "mode"}, {"type": "user", "isMeta": True, "message": {"content": "meta"}},
            {"type": "user", "message": {"content": [{"type": "text", "text": "Add is_low\nto the stock"}]}})))

    def ask(self, event, **more):
        given = {"hook_event_name": event, "cwd": str(self.repo), "session_id": SESSION, "transcript_path": str(self.transcript),
                 "source": "startup", "last_assistant_message": ANSWER, **more}
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(json.dumps(given).encode()))), redirect_stdout(out):
            self.assertEqual(vault.main(["--home", str(self.home)]), 0)
        return out.getvalue()

    def notes(self):
        return sorted(path for path in vault.folder(self.home, self.repo).glob("*.md") if path.name != "index.md")

    def test_a_turn_leaves_a_note_and_the_next_session_gets_one_line(self):
        self.assertEqual(self.ask("SessionStart"), "")
        self.assertEqual(self.ask("Stop"), "")
        [note] = self.notes()
        text = note.read_text()
        self.assertIn("# Add is_low to the stock\n", text)
        self.assertIn("Open: nobody calls it yet.\nThe tests pass.", text)
        self.assertNotIn("code", text.split("# Add")[1])
        said = json.loads(self.ask("SessionStart", session_id="f" * 16))["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"[[{note.stem}]] Add is_low to the stock", said)
        self.assertNotIn("nobody calls it", said)
        self.assertEqual((note.parent / "index.md").read_text().count("\n"), 1)

    def test_a_session_keeps_one_note_and_a_short_answer_does_not_replace_it(self):
        self.ask("Stop")
        self.ask("Stop", last_assistant_message="You're welcome.")
        self.assertIn("nobody calls it", self.notes()[0].read_text())
        self.ask("Stop", last_assistant_message="Now the page calls it. " * 5)
        [note] = self.notes()
        self.assertIn("Now the page calls it", note.read_text())

    def test_a_turn_that_waits_for_a_handover_leaves_no_note(self):
        self.ask("Stop", background_tasks=[{"id": "b1"}])
        self.assertFalse(self.notes())

    def test_a_resumed_session_gets_no_list(self):
        self.ask("Stop")
        for source in ("resume", "compact", "fork"):
            self.assertEqual(self.ask("SessionStart", source=source), "")

    def test_switched_off_it_leaves_and_shows_nothing(self):
        self.ask("Stop")
        (self.home / "settings.json").write_text(json.dumps({"session-notes": False}), encoding="utf-8")
        self.assertEqual(self.ask("SessionStart"), "")
        self.ask("Stop", session_id="f" * 16)
        self.assertEqual(len(self.notes()), 1)

    def test_both_of_its_hooks_go_in_once_and_out_again(self):
        settings = self.claude / "settings.json"
        before = '{\n  "model": "opus"\n}\n'
        settings.write_text(before, encoding="utf-8")
        for _ in range(2):
            for event in vault.EVENTS:
                install(self.home, self.claude, module=VAULT_MODULE, event=event)
        hooks = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
        self.assertEqual({event: len(groups) for event, groups in hooks.items()}, {"SessionStart": 1, "Stop": 1})
        self.assertEqual(hooks["Stop"][0]["hooks"][0]["args"][:3], ["-I", "-m", "notostack.vault"])
        self.assertEqual(len(read_manifest(self.home).hooks), 2)
        self.assertEqual(uninstall(self.home), [])
        self.assertEqual(settings.read_text(encoding="utf-8"), before)

    def test_a_project_that_was_not_added_and_a_helpers_session_leave_nothing(self):
        with mock.patch.dict(os.environ, {"NOTOSTACK_DELEGATED": "1"}):
            self.ask("Stop")
        other = self.root / "other"
        (other / ".git").mkdir(parents=True)
        self.ask("Stop", cwd=str(other))
        self.assertFalse((self.home / "vault").exists())

    def test_a_note_is_short_and_holds_no_key(self):
        key = "ghp_" + "aB3dE5gH7j" * 4
        self.ask("Stop", last_assistant_message=f"The key is {key}\n" + "a line of text that goes on\n" * 50)
        text = self.notes()[0].read_text()
        self.assertNotIn(key, text)
        self.assertLess(len(text.splitlines()), 20)

    def test_the_list_holds_the_last_ten(self):
        for number in range(12):
            path = vault.write(self.home, self.repo, f"{number:08d}", f"job {number}", ANSWER, 1_000_000)
            os.utime(path, (1_000_000 + number, 1_000_000 + number))
        lines = vault.index(vault.folder(self.home, self.repo)).splitlines()
        self.assertEqual(len(lines), 10)
        self.assertIn("job 11", lines[0])

    def test_broken_input_lets_claude_go_on(self):
        self.assertEqual(self.ask("Stop", cwd=5), "")
        self.assertEqual(self.ask("Stop", transcript_path="/nowhere"), "")
        self.assertIn("# Untitled", self.notes()[0].read_text())


if __name__ == "__main__":
    unittest.main()
