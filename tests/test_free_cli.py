import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from notostack import free_cli
from notostack.cli import main
from notostack.free_tier import FREE_TIER_FILENAME, answer, is_allowed, is_unanswered

GROQ = {"id": "groq", "tier": "free", "provider": "litellm", "secret": "groq"}


class Case(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.user = Path(directory.name).resolve()
        self.home, self.project = self.user / "nh", self.user / "work" / "project"
        self.home.mkdir()
        (self.project / "src").mkdir(parents=True)
        (self.project / ".git").mkdir()
        (self.home / "models.json").write_text(json.dumps([GROQ]), encoding="utf-8")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.project / "src")
        self.asked, self.said, self.answers = [], [], []
        secret = mock.Mock()
        secret.name = "groq"
        self.manifest = mock.Mock(secrets=(secret,))
        for patch in (mock.patch("notostack.free_tier.Path.home", return_value=self.user),
                      mock.patch.object(free_cli.gateway, "is_installed", side_effect=lambda _: self.has_gateway),
                      mock.patch.object(free_cli, "read_manifest", side_effect=lambda _: self.manifest)):
            patch.start()
            self.addCleanup(patch.stop)
        self.has_gateway = True

    def ask(self, prompt):
        self.asked.append(prompt)
        if not self.answers:
            raise EOFError
        return self.answers.pop(0)

    def once(self, *answers):
        self.asked, self.answers = [], list(answers)
        free_cli.ask_once(self.home, self.ask, self.said.append)
        return len(self.asked)

    def allowed(self, path=None):
        return is_allowed(self.home, path or self.project, self.fail)


class AskOnceTests(Case):
    def test_yes_and_no_are_both_remembered_for_the_whole_repository(self):
        for given, is_yes in (("y", True), ("no", False)):
            (self.home / FREE_TIER_FILENAME).unlink(missing_ok=True)
            self.assertEqual((self.once(given), self.once()), (1, 0))
            self.assertEqual((self.allowed(), self.allowed(self.project / "src")), (is_yes, is_yes))
        self.assertTrue(any(str(self.project) in line for line in self.said))
        self.assertTrue(any("Groq" in line for line in self.said), "who gets the data is named")

    def test_no_clear_answer_means_no_and_asks_again(self):
        for answers in (("",), ("maybe",), ()):
            self.assertEqual(self.once(*answers), 1)
            self.assertFalse(self.allowed())
        self.assertFalse((self.home / FREE_TIER_FILENAME).exists())

    def test_nothing_is_asked_when_no_free_model_could_be_used(self):
        self.has_gateway = False
        self.assertEqual(self.once("y"), 0)
        self.has_gateway, self.manifest.secrets = True, ()
        self.assertEqual(self.once("y"), 0)

    def test_the_home_directory_is_never_asked_about(self):
        (self.user / ".git").mkdir()
        for path in (self.user, self.user.parent):
            os.chdir(path)
            self.assertEqual(self.once("y"), 0)
        os.chdir(self.user / "work")
        self.once("y")
        self.assertTrue(self.allowed(self.user / "work"), "a repository in the home directory does not widen the answer")
        self.assertFalse(self.allowed(self.user))

    def test_a_broken_list_is_left_alone(self):
        (self.home / FREE_TIER_FILENAME).write_text("{", encoding="utf-8")
        self.assertEqual(self.once("y"), 0)
        self.assertEqual((self.home / FREE_TIER_FILENAME).read_text(encoding="utf-8"), "{")


class AnswerTests(Case):
    def test_the_nearest_answer_counts(self):
        inner = self.project / "src"
        answer(self.home, self.project, True)
        answer(self.home, inner, False)
        self.assertEqual((self.allowed(), self.allowed(inner), self.allowed(inner / "deep")), (True, False, False))
        answer(self.home, inner, True)
        self.assertTrue(self.allowed(inner))
        self.assertNotIn("denied_projects", json.loads((self.home / FREE_TIER_FILENAME).read_text(encoding="utf-8")))

    def test_a_no_for_a_plain_folder_does_not_answer_for_a_project_in_it(self):
        answer(self.home, self.user / "work", False)
        self.assertFalse(is_unanswered(self.home, self.user / "work"))
        self.assertTrue(is_unanswered(self.home, self.project))


class CommandTests(Case):
    def run_free(self, *args, tty=True):
        out, err = io.StringIO(), io.StringIO()
        context = mock.Mock(is_tty=lambda: tty, home=lambda: self.home)
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["free", *args], context)
        return code, out.getvalue() + err.getvalue()

    def test_the_answer_can_be_given_changed_and_shown(self):
        self.assertIn("not answered yet", self.run_free()[1])
        for given in ("yes", "no"):
            self.assertEqual(self.run_free(given)[0], 0)
            self.assertIn(f"{self.project}: {given}", self.run_free()[1])
            self.assertEqual(self.allowed(), given == "yes")

    def test_only_a_terminal_can_answer(self):
        code, text = self.run_free("yes", tty=False)
        self.assertEqual((code, self.allowed()), (1, False))
        self.assertIn("only the user", text)

    def test_the_question_of_hermes_needs_a_terminal(self):
        with mock.patch.object(free_cli.sys, "stdin", io.StringIO("y\n")):
            self.assertEqual(free_cli.main(["--home", str(self.home)]), 0)
        self.assertFalse(self.allowed())
        with redirect_stderr(io.StringIO()):
            self.assertEqual(free_cli.main([]), 2)


if __name__ == "__main__":
    unittest.main()
