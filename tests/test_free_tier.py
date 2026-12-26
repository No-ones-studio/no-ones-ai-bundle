import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from notostack import free_tier
from notostack.adapters import AdapterError, Completion
from notostack.free_tier import FREE_TIER_FILENAME, is_allowed
from notostack.router import NoRoute
from notostack.runner import run_task

POSIX_ONLY = unittest.skipIf(os.name == "nt", "symlinks need a privilege on Windows")
LOCAL = {"id": "loc", "tier": "local", "provider": "ollama"}
FREE = {"id": "fre", "tier": "free", "provider": "litellm"}
HAIKU = {"id": "haiku", "tier": "haiku", "provider": "anthropic"}


class Case(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.home, self.public, self.private = root / "home", root / "public", root / "private"
        for path in (self.home, self.public / "src", self.private):
            path.mkdir(parents=True)
        self.warnings = []

    def allow(self, *paths):
        self.write({"allowed_projects": [str(path) for path in paths]})

    def write(self, data):
        text = data if isinstance(data, str) else json.dumps(data)
        (self.home / FREE_TIER_FILENAME).write_text(text, encoding="utf-8")


class IsAllowedTests(Case):
    def allowed(self, project):
        return is_allowed(self.home, project, self.warnings.append)

    def test_nothing_is_allowed_without_a_list(self):
        self.assertFalse(self.allowed(self.public))
        self.assertEqual(self.warnings, [])

    def test_a_listed_project_and_its_subdirectories_only(self):
        self.allow(self.public)
        self.assertTrue(self.allowed(self.public))
        self.assertTrue(self.allowed(self.public / "src"))
        self.assertFalse(self.allowed(self.private))
        self.assertFalse(self.allowed(self.public.parent))
        self.assertFalse(self.allowed(self.public.with_name("public-not")), "a name prefix is not a parent")
        self.assertFalse(self.allowed(self.public / ".." / "private"))

    @POSIX_ONLY
    def test_symlinks_are_followed_before_comparing(self):
        self.allow(self.public)
        (self.public / "link").symlink_to(self.private)
        self.assertFalse(self.allowed(self.public / "link"), "a link inside a listed project leads out of it")
        (self.private / "link").symlink_to(self.public)
        self.assertTrue(self.allowed(self.private / "link"))

    def test_a_home_relative_entry_is_expanded(self):
        self.write({"allowed_projects": ["~/public"]})
        env = {"HOME": str(self.public.parent), "USERPROFILE": str(self.public.parent)}
        with mock.patch.dict(os.environ, env):
            self.assertTrue(self.allowed(self.public))

    def test_a_broken_list_allows_nothing_and_says_so(self):
        for data in ("{", "[]", {}, {"allowed_projects": "x"}, {"allowed_projects": [1]},
                     {"allowed_projects": ["relative/path"]}, {"allowed_projects": [str(self.public)], "typo": 1},
                     {"allowed_projects": [str(self.public), "relative"]}):
            with self.subTest(data=data):
                self.warnings.clear()
                self.write(data)
                self.assertFalse(self.allowed(self.public))
                self.assertEqual(len(self.warnings), 1)
                self.assertIn("free tier is off", self.warnings[0])


class RunTests(Case):
    def run_in(self, project, task_type="trivial", models=(LOCAL, FREE, HAIKU), down=()):
        (self.home / "models.json").write_text(json.dumps(models), encoding="utf-8")
        self.called = []

        def adapter(model_id, prompt):
            self.called.append(model_id)
            if model_id in down:
                raise AdapterError("down")
            return Completion(text="ok", model=model_id, tokens=1)

        adapters = {name: adapter for name in ("ollama", "litellm", "anthropic")}
        return run_task("x", task_type, home=self.home, adapters=adapters, clock=lambda: 1000.0,
                        warn=self.warnings.append, project=project)

    def test_listed_project_uses_the_free_tier(self):
        self.allow(self.public)
        self.assertEqual(self.run_in(self.public, "review").tier, "free")

    def test_unlisted_project_goes_to_the_next_paid_tier_without_an_error(self):
        self.allow(self.public)
        self.assertEqual(self.run_in(self.private, "review").tier, "haiku")
        self.assertEqual(self.called, ["haiku"])
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("free tier not used", self.warnings[0])

    def test_unlisted_project_still_uses_a_local_model(self):
        self.assertEqual(self.run_in(self.private).tier, "local")
        self.assertEqual(self.warnings, [])

    def test_escalation_skips_the_free_tier_too(self):
        self.assertEqual(self.run_in(self.private, down=("loc",)).tier, "haiku")
        self.assertEqual(self.called, ["loc", "haiku"])

    def test_a_broken_list_never_reaches_a_free_model(self):
        self.write("{")
        self.assertEqual(self.run_in(self.public, "review").tier, "haiku")
        self.assertEqual(self.called, ["haiku"])

    def test_the_working_directory_is_the_project_by_default(self):
        self.allow(self.public)
        with mock.patch("notostack.runner.Path.cwd", return_value=self.private):
            self.assertEqual(self.run_in(None, "review").tier, "haiku")
        with mock.patch("notostack.runner.Path.cwd", side_effect=FileNotFoundError("gone")):
            self.assertEqual(self.run_in(None, "review").tier, "haiku")

    def test_only_free_models_and_not_listed_names_the_reason(self):
        with self.assertRaises(NoRoute) as caught:
            self.run_in(self.private, models=(FREE,))
        self.assertIn("free (not allowed for this project)", caught.exception.reason)
        self.assertEqual(self.called, [])


class MainRepositoryTests(unittest.TestCase):
    def test_a_worktree_counts_for_its_repository_and_a_submodule_for_itself(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            main, tree, module, plain = (root / name for name in ("main", "tree", "main/module", "plain"))
            for path in (main / ".git" / "worktrees" / "tree", tree / "src", module, plain):
                path.mkdir(parents=True)
            (tree / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'tree'}\n", encoding="utf-8")
            (module / ".git").write_text("gitdir: ../.git/modules/module\n", encoding="utf-8")
            found = [free_tier.main_repository(path) for path in (main, tree / "src", module, plain, root / "gone")]
            self.assertEqual(found, [main, main, module, plain, root / "gone"])


if __name__ == "__main__":
    unittest.main()
