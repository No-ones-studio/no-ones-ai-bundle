"""`notostack add` and `remove` on real git repositories in a throwaway tree."""

import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from notostack import project, work
from notostack.agents import AGENTS, HERMES
from notostack.free_tier import answer, is_allowed, is_unanswered
from notostack.project import RULES, find_check, read_projects, saved_check
from test_setup import Sandbox

IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "commit.gpgsign=false")


class ProjectSandbox(Sandbox):
    def setUp(self):
        super().setUp()
        self.hermes = AGENTS[HERMES].root()  # in AppData on Windows
        self.hermes.mkdir(parents=True)
        self.project = self.make("project")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.project)

    def make(self, name):
        root = self.root / name
        (root / "tests").mkdir(parents=True)
        (root / "tests" / "test_a.py").write_text("", encoding="utf-8")
        (root / "CLAUDE.md").write_text("# Theirs\r\n", encoding="utf-8", newline="")
        (root / "AGENTS.md").write_text("# Theirs too", encoding="utf-8")
        self.git(root, "init", "-q")
        self.git(root, "add", "-A")
        self.git(root, *IDENTITY, "commit", "-q", "-m", "one")
        return root

    def git(self, root, *args):
        quiet = ("-c", "maintenance.auto=false", "-c", "gc.auto=0")  # else git works on in the background after a commit
        return subprocess.run(["git", *quiet, "-C", str(root), *args], check=True, capture_output=True, text=True).stdout

    def do(self, *argv, code=0, **more):
        found, out, err = self.run_cli(*argv, **more)
        self.assertEqual(found, code, out + err)
        return out + err

    def files(self, root=None):
        root = root or self.project
        return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*")
                if path.is_file() and (".git" not in path.relative_to(root).parts or path.name == "exclude")}

    @property
    def note(self):
        return self.project / RULES


class AddTests(ProjectSandbox):
    def test_add_keeps_every_file_is_repeatable_and_is_undone(self):
        before = self.files()
        self.do("add", "--yes")
        after = self.files()
        self.assertEqual({name for name in after if after[name] != before.get(name)},
                         {str(RULES), str(Path(".git", "info", "exclude"))})
        self.assertIn("-m unittest discover -s tests", self.note.read_text(encoding="utf-8"))
        self.assertEqual(self.git(self.project, "status", "--porcelain"), "")
        self.assertIn("nothing to change", self.do("add", "--yes"))
        self.assertEqual(self.files(), after)
        self.do("remove", "--yes")
        self.assertEqual(self.files(), before)
        self.assertFalse((self.project / ".claude").exists())
        self.assertEqual(read_projects(self.home), {})
        self.assertIn("nothing to remove", self.do("remove", "--yes"))

    def test_without_hermes_there_is_no_note_about_handing_over(self):
        self.hermes.rmdir()
        self.assertNotIn("Try it", self.do("add", "--yes"))
        self.assertFalse(self.note.exists())
        self.assertTrue(saved_check(self.home, self.project))
        self.hermes.mkdir()
        self.do("add", "--yes")
        self.assertTrue(self.note.exists())

    def test_a_dry_run_and_a_script_without_yes_write_nothing(self):
        before = self.snapshot()
        self.do("add", "--dry-run")
        self.do("add", code=1)
        self.do("remove", code=1)
        self.assertEqual(self.snapshot(), before)

    def test_shared_shows_the_note_to_git_and_can_come_later(self):
        self.do("add", "--yes")
        self.do("add", "--yes", "--share")
        self.assertIn(".claude/", self.git(self.project, "status", "--porcelain"))
        self.assertIn("nothing to change", self.do("add", "--yes"))
        self.do("remove", "--yes")
        self.assertEqual(self.git(self.project, "status", "--porcelain"), "")

    def test_a_note_that_came_with_the_repository_is_not_ours(self):
        self.do("add", "--yes", "--share")
        self.git(self.project, "add", "-A")
        self.git(self.project, *IDENTITY, "commit", "-q", "-m", "note")
        (self.home / project.FILENAME).unlink()
        self.do("add", "--yes")
        self.do("remove", "--yes")
        self.assertEqual(self.git(self.project, "status", "--porcelain"), "")

    def test_text_that_the_user_added_to_the_note_stays(self):
        self.do("add", "--yes")
        with self.note.open("a", encoding="utf-8") as file:
            file.write("mine\n")
        self.do("remove", "--yes")
        self.assertEqual(self.note.read_text(encoding="utf-8"), "mine\n")

    @unittest.skipIf(os.name == "nt", "needs a symlink")
    def test_a_link_out_of_the_project_is_not_followed(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.project / ".claude").symlink_to(outside)
        self.assertIn("leads out", self.do("add", "--yes", code=1))
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_subfolder_sets_up_the_whole_project_and_the_home_folder_is_refused(self):
        os.chdir(self.project / "tests")
        self.do("add", "--yes")
        self.assertEqual(list(read_projects(self.home)), [str(self.project)])
        os.chdir(self.root)
        self.assertIn("not one project", self.do("add", "--yes", code=1))

    def test_a_folder_without_git_works(self):
        plain = self.root / "plain"
        plain.mkdir()
        os.chdir(plain)
        self.assertIn("needs a git repository", self.do("add", "--yes"))
        self.do("remove", "--yes")
        self.assertEqual(self.files(plain), {})

    def test_worktrees_share_the_exclude_file(self):
        other = self.root / "other"
        self.git(self.project, "worktree", "add", "-q", str(other))
        self.do("add", "--yes")
        os.chdir(other)
        self.do("add", "--yes")
        self.assertEqual(self.git(other, "status", "--porcelain"), "")
        self.do("remove", "--yes")
        self.assertEqual(self.git(self.project, "status", "--porcelain"), "")

    def test_the_questions(self):
        with mock.patch("notostack.project.ask_once") as free, mock.patch("notostack.project.addons_cli.offer_for_project"):
            out = self.do("add", tty=True, answers=["exit 3", "y", "y"])
            free.assert_called_once()
        self.assertIn("it fails", out)
        self.assertEqual(saved_check(self.home, self.project), "exit 3")
        self.do("remove", tty=True, answers=["n"], code=1)
        self.assertTrue(self.note.exists())

    def test_uninstall_undoes_every_project(self):
        second = self.make("second")
        before = self.files(), self.files(second)
        self.do("add", "--yes")
        os.chdir(second)
        self.do("add", "--yes")
        self.assertIn(f"take notostack out of {second}", self.do("uninstall", "--dry-run"))
        self.do("uninstall", "--yes")
        self.assertEqual((self.files(), self.files(second)), before)
        self.assertFalse(self.home.exists())

    def test_uninstall_goes_on_when_a_project_is_gone(self):
        self.do("add", "--yes")
        os.chdir(self.root)
        self.project.rename(self.root / "moved")
        self.do("uninstall", "--yes")
        self.assertFalse(self.home.exists())


class FreeTests(ProjectSandbox):
    def test_yes_never_allows_free_models_and_remove_takes_the_permission_back(self):
        self.do("add", "--yes")
        self.assertTrue(is_unanswered(self.home, self.project))
        answer(self.home, self.project, True)
        self.do("remove", "--yes")
        self.assertTrue(is_unanswered(self.home, self.project))

    def test_a_permission_from_a_folder_above_ends_here_only(self):
        answer(self.home, self.root / "project" / "..", True)
        self.do("add", "--yes")
        self.do("remove", "--yes")
        self.assertFalse(is_allowed(self.home, self.project, self.fail))
        self.assertTrue(is_allowed(self.home, self.root / "second", self.fail))


class CheckTests(ProjectSandbox):
    def guess(self, **files):
        root = self.root / "guess"
        root.mkdir(exist_ok=True)
        for path in root.iterdir():
            path.unlink()
        for name, text in files.items():
            (root / name.replace("__", ".")).write_text(text, encoding="utf-8")
        return find_check(root)

    def test_the_test_command_is_found(self):
        self.assertIsNone(self.guess())
        self.assertEqual(self.guess(Makefile="all:\n\ntest: all\n\tx\n", go__mod=""), "make test")
        self.assertEqual(self.guess(Makefile="test := 1\n", go__mod=""), "go test ./...")
        script = json.dumps({"scripts": {"test": "vitest"}})
        self.assertEqual(self.guess(package__json=script), "npm test")
        self.assertEqual(self.guess(**{"package__json": script, "yarn__lock": ""}), "yarn test")
        self.assertIsNone(self.guess(package__json=json.dumps({"scripts": {"test": 'echo "Error: no test specified" && exit 1'}})))
        self.assertIsNone(self.guess(package__json="[broken"))
        self.assertEqual(self.guess(**{"pyproject__toml": "[tool.pytest.ini_options]", "uv__lock": ""}), "uv run python -m pytest")
        self.assertEqual(self.guess(Cargo__toml=""), "cargo test")

    def test_work_uses_the_saved_check_and_a_given_one_wins(self):
        self.do("add", "--yes", "--check", "true")
        for given, wanted in (((), "true"), (("--check", "false"), "false"), (("--check", ""), None)):
            with mock.patch.object(work.shutil, "which", return_value="x"), mock.patch.object(
                    work, "work", side_effect=lambda *_, **more: self.seen.append(more["check"]) or (True, [
                        work.Turn("hermes", None, "m", 1, 1, 0.0, None, None, (), "")])):
                self.seen = []
                self.do("work", *given, "a job")
            self.assertEqual(self.seen, [wanted])

    def test_the_saved_check_is_for_the_top_folder_only(self):
        self.do("add", "--yes", "--check", "true")
        with mock.patch("notostack.project.warn_stderr") as warn:
            self.assertIsNone(saved_check(self.home, self.project / "tests"))
        warn.assert_called_once()

    def test_a_broken_list_is_an_error_and_is_kept(self):
        self.home.mkdir(exist_ok=True)
        path = self.home / project.FILENAME
        path.write_text('{"projects": {"/x": {"check": 5}}}', encoding="utf-8")
        self.assertIn("cannot be used", self.do("add", "--yes", code=1))
        self.assertIn('"check": 5', path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
