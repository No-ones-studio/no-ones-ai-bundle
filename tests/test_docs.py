"""The public docs must match the code, the locks and the version."""

import argparse
import ast
import importlib.util
import re
import shlex
import unittest
from pathlib import Path

from notostack import __version__
from notostack.cli import build_parser
from notostack.registry import find_tool, load_bundled_registry

ROOT = Path(__file__).resolve().parent.parent


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def notices_script():
    spec = importlib.util.spec_from_file_location("third_party_notices", ROOT / "scripts" / "third_party_notices.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def code_lines(text):
    for block in re.findall(r"^```[a-z]*\n(.*?)^```", text, re.S | re.M):
        yield from block.splitlines()


def subparsers(parser):
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return {}


def imports_at_the_top(path, names):
    """The modules of notostack that a module needs to load."""
    found, open_nodes = set(), [ast.parse(path.read_text(encoding="utf-8"))]
    while open_nodes:
        for node in ast.iter_child_nodes(open_nodes.pop()):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or isinstance(node, ast.If) and "TYPE_CHECKING" in ast.dump(node.test):
                continue
            if isinstance(node, ast.ImportFrom) and (node.module or "").partition(".")[0] == "notostack":
                found |= {node.module.partition(".")[2]} if "." in node.module else {alias.name for alias in node.names}
            open_nodes.append(node)
    return found & names


class ArchitectureTests(unittest.TestCase):
    def setUp(self):
        paths = {path.stem: path for path in (ROOT / "src" / "notostack").glob("*.py") if path.stem != "__init__"}
        self.needs = {name: imports_at_the_top(path, set(paths)) for name, path in paths.items()}

    def test_every_module_is_in_the_list(self):
        text = read("docs/ARCHITECTURE.md")
        self.assertEqual([name for name in self.needs if f"`{name}.py`" not in text and f"`{name}`" not in text], [])

    def test_no_module_needs_itself(self):
        left = dict(self.needs)
        while ready := [name for name, needs in left.items() if not needs & set(left)]:
            for name in ready:
                del left[name]
        self.assertEqual(left, {})


GUIDES = ["README.md", *(f"docs/{name}.md" for name in ("INSTALL", "AGENTS", "MODELS", "SETTINGS", "ADDONS", "MEASURING", "STATUS"))]


def anchors(text):
    """The addresses that GitHub gives to the headings of a page."""
    prose = re.sub(r"^```.*?^```", "", text, flags=re.S | re.M)
    return {re.sub(r"[^\w\- ]", "", title.strip().lower()).replace(" ", "-") for title in re.findall(r"^#+ (.*)", prose, re.M)}


class ReadmeTests(unittest.TestCase):
    def setUp(self):
        self.readme = read("README.md")
        self.guides = "\n".join(map(read, GUIDES))

    def test_readme_stays_short(self):
        self.assertLess(len(self.readme.split()), 1200, "details belong in docs/")

    def test_every_link_in_the_guides_leads_somewhere(self):
        for name in GUIDES:
            folder = (ROOT / name).parent
            for link in re.findall(r"\]\(([^)\s]+)\)", read(name)):
                if link.startswith(("http://", "https://")):
                    continue
                path, _, anchor = link.partition("#")
                target = folder / path if path else ROOT / name
                self.assertTrue(target.exists(), f"{name}: {link}")
                if anchor:
                    self.assertIn(anchor, anchors(target.read_text(encoding="utf-8")), f"{name}: {link}")

    def test_every_notostack_command_and_flag_exists(self):
        checked = 0
        for line in code_lines(self.guides):
            command = line.split("#")[0].split("|")[-1].strip()
            if not command.startswith("notostack "):
                continue
            words = shlex.split(command.replace("[", " ").replace("]", " ").replace("...", " "))[1:]
            parser = build_parser()
            while words and words[0] in subparsers(parser):
                parser = subparsers(parser)[words.pop(0)]
            self.assertNotEqual(parser.prog, "notostack", command)
            known = {option for action in parser._actions for option in action.option_strings}
            for word in words:
                if word.startswith("--"):
                    self.assertIn(word, known, command)
            checked += 1
        self.assertGreater(checked, 10)

    def test_install_script_flags_exist(self):
        script = read("install.sh")
        for line in code_lines(self.guides):
            command = line.split("#")[0].strip()
            if command.startswith("sh install.sh"):
                for flag in command.split()[2:]:
                    self.assertIn(flag, script, command)

    def test_clone_commands_match_the_project_url(self):
        url = re.search(r'^Repository = "([^"]+)"', read("pyproject.toml"), re.M).group(1)
        lines = [line.strip() for line in code_lines(self.readme)]
        self.assertIn(f"git clone {url}.git", lines)
        self.assertIn(f"cd {url.rsplit('/', 1)[1]}", lines)

    def test_status_and_limits_are_stated(self):
        status = read("docs/STATUS.md")
        for text in (self.readme, status):
            self.assertIn(f"**Status: public beta ({__version__}).**", text)
            self.assertIn("No saving on a whole bill has been measured, and none is claimed", text)
        for words in ("Proven", "CI only", "Not verified"):
            self.assertIn(words, status)

    def test_no_claim_that_install_is_a_stub(self):
        self.assertNotRegex(self.guides, r"`(un)?install`[^.]{0,40}\b(is|are) (a )?stubs?\b")


class RepositoryMoveTests(unittest.TestCase):
    def test_user_facing_files_point_at_the_current_owner(self):
        for name in ("README.md", "pyproject.toml", "SECURITY.md", "CONTRIBUTING.md"):
            self.assertNotIn("Amir0234-afk", read(name), name)
        self.assertIn("github.com/No-ones-studio/no-ones-ai-bundle", read("pyproject.toml"))


class SecurityPolicyTests(unittest.TestCase):
    def test_current_line_is_supported_and_old_one_is_not(self):
        text = read("SECURITY.md")
        line = ".".join(__version__.split(".")[:2])
        self.assertIn(f"| {line}.x | yes |", text)
        self.assertIn("| 0.1.x | no |", text)
        self.assertIn("Report a vulnerability", text)


class ChangelogTests(unittest.TestCase):
    def test_current_version_is_first_and_older_ones_are_marked(self):
        sections = re.split(r"^## ", read("CHANGELOG.md"), flags=re.M)[1:]
        if sections[0].startswith("Unreleased\n"):  # work after the release, until the owner picks its version
            sections = sections[1:]
        self.assertTrue(sections[0].startswith(f"v{__version__} "), sections[0][:20])
        tagged = ("v0.1.", "v0.9.2 ", "v0.9.3 ", "v0.9.4 ", "v0.9.5 ", "v0.9.6 ", "v0.9.7 ", "v0.10.0 ", "v0.10.1 ", "v0.11.0 ", "v0.11.1 ", "v0.12.0 ", "v0.13.0 ", "v0.13.1 ")  # releases that have a git tag; every other older entry is an untagged milestone
        older = [s for s in sections[1:] if not s.startswith(tagged)]
        self.assertGreaterEqual(len(older), 9)
        for section in older:
            self.assertIn("Internal milestone, not tagged.", section, section[:20])


class LicenceTests(unittest.TestCase):
    def test_notices_are_in_sync_with_the_locks(self):
        script = notices_script()
        licences = __import__("json").loads(read("scripts/licenses.json"))
        found = script.pins()
        self.assertEqual(sorted(licences), sorted(f"{n}=={v}" for n, v in found))
        self.assertEqual(read("THIRD_PARTY_NOTICES.md"), script.render(found, licences))

    def test_every_locked_package_is_listed(self):
        text = read("THIRD_PARTY_NOTICES.md")
        for lock in (ROOT / "src/notostack/data/gateway").glob("lock-*.txt"):
            pins = re.findall(r"^([A-Za-z0-9][\w.-]*)==(\S+)", lock.read_text(encoding="utf-8"), re.M)
            self.assertEqual(len(pins), 118)
            for name, version in pins:
                self.assertIn(f"| {re.sub(r'[-_.]+', '-', name).lower()} | {version} |", text)

    def test_consent_text_names_the_non_mit_licences(self):
        text = find_tool(load_bundled_registry(), "litellm").license
        for words in ("LiteLLM is MIT", "LGPL", "MPL", "ZPL", "litellm-enterprise", "not installed"):
            self.assertIn(words, text)


if __name__ == "__main__":
    unittest.main()
