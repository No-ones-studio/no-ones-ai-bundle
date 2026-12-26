"""Add-ons: every kind of part goes on, off and away in a throwaway home, with stand-ins for all commands and downloads."""

import hashlib
import io
import json
import os
import sys
import tarfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from notostack import addons
from notostack.addons import AddonsError
from notostack.manifest import read_manifest
from notostack.registry import load_bundled_registry
from notostack.settings import read
from test_agents import AgentSandbox

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples" / "addons"
COMMIT, NEWER = "a" * 40, "b" * 40
LICENSE = {"version": "1.0", "license": "MIT", "license_url": "https://example.org/LICENSE"}
TOOL_ON = {"kind": "command", "agent": "claude-code", "on": [["tool", "on", "{root}"]], "off": [["tool", "off", "{root}"]],
           "check": {"file": "{root}/tool.txt", "contains": "tool is on"}}


def definition(*parts, **more):
    return {"format": 1, "name": "mine", "title": "Mine", "about": "For a test", "parts": list(parts), **more}


def archive(content):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as package:
        entry = tarfile.TarInfo("tool")
        entry.size = len(content)
        package.addfile(entry, io.BytesIO(content))
    return data.getvalue()


class AddonSandbox(AgentSandbox):
    uses_addons = True

    def setUp(self):
        super().setUp()
        self.project = self.root / "project"
        (self.project / ".git").mkdir(parents=True)
        self.calls, self.fail_on, self.downloads = [], None, {}
        self.bin = self.root / "bin"
        self.here = self.project
        for patch in (mock.patch("notostack.addons.find_command", self.find),
                      mock.patch("notostack.addons.bin_dir", lambda: self.bin),
                      mock.patch("notostack.addons_cli.current_project", lambda: self.here)):
            patch.start()
            self.addCleanup(patch.stop)
        # A dataclass keeps its defaults in __init__, so the stand-in for git goes there.
        defaults = addons.Env.__init__.__defaults__
        patch = mock.patch.object(addons.Env.__init__, "__defaults__", (*defaults[:-1], self.fetch_repo))
        patch.start()
        self.addCleanup(patch.stop)
        self.commands = {"claude", "uv"}

    def find(self, name):
        path = self.bin / (name + (".exe" if os.name == "nt" else ""))
        return str(path) if path.exists() else f"/usr/bin/{name}" if name in self.commands else None

    def fetch_repo(self, repo, commit, target):
        self.calls.append(f"fetch {repo}@{commit[:4]}")
        (target / "skill").mkdir()
        (target / "skill" / "SKILL.md").write_text(f"skill at {commit}", encoding="utf-8")
        (target / "nested").mkdir()
        (target / "nested" / "addon.json").write_text(json.dumps(definition(TOOL_ON)), encoding="utf-8")

    def run_command(self, args, cwd):
        words = [Path(args[0]).name.removesuffix(".exe"), *args[1:]]
        self.calls.append(" ".join(words))
        if self.fail_on and self.fail_on in self.calls[-1]:
            raise AddonsError("exit 1")
        if words[:3] == ["uv", "tool", "install"]:
            self.commands.add("tool")
        if words[:3] == ["uv", "tool", "uninstall"]:
            self.commands.discard("tool")
        if words[0] == "tool" and words[1] in ("on", "off"):
            (Path(words[2]) / "tool.txt").write_text(f"tool is {words[1]}", encoding="utf-8")
        if words[:2] == ["claude", "plugin"] and words[2] in ("install", "enable", "disable", "uninstall"):
            data = json.loads(self.settings.read_text(encoding="utf-8")) if self.settings.exists() else {}
            plugins = data.setdefault("enabledPlugins", {})
            plugins[words[3]] = words[2] != "disable"
            if words[2] == "uninstall":
                del plugins[words[3]]
            self.settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def context(self, tty=False, answers=()):
        return replace(super().context(tty, answers), addon_run=self.run_command, fetch=lambda url: self.downloads[url])

    def write(self, data, folder="source"):
        path = self.root / folder / "addon.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path.parent

    def do(self, *argv, code=0, **more):
        found, out, err = self.run_cli("addons", *argv, **more)
        self.assertEqual(found, code, out + err)
        return out + err

    def add(self, *parts, **more):
        self.do("add", str(self.write(definition(*parts, **more))))

    def on(self, name="mine"):
        return self.do("on", name, "--yes", "--accept-license", name)

    def off(self, name="mine"):
        return self.do("off", name, "--yes")

    def remove(self, name="mine"):
        return self.do("remove", name, "--yes")

    def state(self, name="mine"):
        return next(one["state"] for one in json.loads(self.run_cli("addons", "--json")[1]) if one["name"] == name)

    def files(self):
        return {name: content for name, content in self.snapshot().items()
                if content is not None and not name.startswith(("source", ".notostack"))}


class PartTests(AddonSandbox):
    def round_trip(self):
        before = self.files()
        self.on()
        self.assertEqual(self.state(), "on")
        self.assertNotEqual(self.files(), before)
        self.assertIn("nothing to do", self.on())
        self.off()
        self.assertNotEqual(self.state(), "on")
        self.on()
        self.assertEqual(self.state(), "on")
        self.uninstall()
        return before

    def test_a_download_is_checked_and_deleted(self):
        content = archive(b"program")
        url = "https://example.org/tool.tar.gz"
        entry = {"url": url, "sha256": hashlib.sha256(content).hexdigest(), "member": "tool"}
        self.add({"kind": "program", "command": "tool", "downloads": {addons._platform(): entry}}, TOOL_ON, **LICENSE)
        self.downloads[url] = b"something else"
        self.assertIn("pinned SHA-256", self.do("on", "mine", "--yes", "--accept-license", "mine", code=1))
        self.assertFalse(self.bin.exists())
        self.downloads[url] = content
        self.on()
        target = Path(self.find("tool"))
        self.assertEqual(target.read_bytes(), b"program")
        self.off()
        self.assertTrue(target.exists())
        self.on()
        self.remove()
        self.assertFalse(target.exists())
        self.assertEqual(self.do("--list").count("mine"), 0)
        self.assertFalse((self.home / "addons").exists())
        self.assertEqual([tool.tool for tool in read_manifest(self.home).tools], [])

    def test_a_newer_download_replaces_ours(self):
        entries = []
        for version in (b"one", b"two"):
            url = f"https://example.org/{version.decode()}"
            self.downloads[url] = version
            entries.append({"url": url, "sha256": hashlib.sha256(version).hexdigest(), "member": "tool"})
        part = {"kind": "program", "command": "tool"}
        self.add({**part, "downloads": {addons._platform(): entries[0]}}, **LICENSE)
        self.on()
        self.add({**part, "downloads": {addons._platform(): entries[1]}}, **{**LICENSE, "version": "2.0"})
        self.assertEqual(self.state(), "update available")
        self.on()
        self.assertEqual((self.state(), Path(self.find("tool")).read_bytes()), ("on", b"two"))
        self.assertEqual([tool.pinned_version for tool in read_manifest(self.home).tools], ["2.0"])

    def test_a_tool_with_an_installer_goes_through_all_states(self):
        self.add({"kind": "program", "command": "tool", "install": [["uv", "tool", "install", "tool==1"]],
                  "remove": [["uv", "tool", "uninstall", "tool"]]}, TOOL_ON, **LICENSE)
        self.assertEqual(self.state(), "not installed")
        self.on()
        self.assertEqual(self.calls, ["uv tool install tool==1", f"tool on {self.claude}"])
        self.off()
        self.assertEqual((self.state(), "tool" in self.commands), ("off", True))
        self.on()
        self.assertEqual(self.calls.count("uv tool install tool==1"), 1)
        self.remove()
        self.assertEqual(self.calls[-2:], [f"tool off {self.claude}", "uv tool uninstall tool"])

    def test_uninstall_leaves_what_the_user_installed_and_switched_on(self):
        self.commands.add("tool")
        (self.claude / "tool.txt").write_text("tool is on", encoding="utf-8")
        self.add({"kind": "program", "command": "tool", "install": [["uv", "tool", "install", "tool==1"]],
                  "remove": [["uv", "tool", "uninstall", "tool"]]}, TOOL_ON, **LICENSE)
        self.assertEqual(self.state(), "on")
        self.on()
        self.run_cli("uninstall", "--yes")
        self.assertEqual(self.calls, [])

    def test_a_command_that_fails_can_be_repeated_and_undone(self):
        self.commands.add("tool")
        self.add({**TOOL_ON, "on": [["tool", "on", "{root}"], ["tool", "build"]]})
        self.fail_on = "tool build"
        self.do("on", "mine", "--yes", code=1)
        self.uninstall()
        self.assertEqual(self.calls[-1], f"tool off {self.claude}")

    def test_files_of_a_repository(self):
        part = {"kind": "files", "agent": "claude-code", "repo": "a/b", "commit": COMMIT, "copy": {"skill": "skills/one"}}
        self.add(part, **LICENSE)
        before = self.files()
        self.on()
        found = self.claude / "skills" / "one" / "SKILL.md"
        self.assertIn(COMMIT, found.read_text(encoding="utf-8"))
        self.add({**part, "commit": NEWER}, **LICENSE)
        self.assertEqual(self.state(), "update available")
        self.on()
        self.assertIn(NEWER, found.read_text(encoding="utf-8"))
        self.uninstall()
        self.assertEqual(self.files(), before)

    def test_files_that_were_there_are_never_changed(self):
        mine = self.claude / "skills" / "one"
        mine.mkdir(parents=True)
        (mine / "SKILL.md").write_text("mine", encoding="utf-8")
        self.add({"kind": "files", "agent": "claude-code", "repo": "a/b", "commit": COMMIT,
                  "copy": {"skill": "skills/one", "nested": "skills/two"}}, **LICENSE)
        self.assertIn("not notostack's", self.on())
        self.remove()
        self.assertEqual((mine / "SKILL.md").read_text(encoding="utf-8"), "mine")
        self.assertFalse((self.claude / "skills" / "two").exists())

    def test_a_plugin_is_installed_from_one_commit(self):
        part = {"kind": "claude-plugin", "plugin": "helper", "repo": "a/b", "commit": COMMIT}
        self.add(part, **LICENSE)
        self.on()
        catalog = self.home / "addons" / "_catalog" / ".claude-plugin" / "marketplace.json"
        self.assertEqual(json.loads(catalog.read_text(encoding="utf-8"))["plugins"][0]["source"]["sha"], COMMIT)
        self.off()
        self.assertEqual((self.state(), self.calls[-1]), ("off", "claude plugin disable helper@notostack-addons"))
        self.on()
        self.assertEqual(self.calls[-1], "claude plugin enable helper@notostack-addons")
        self.add({**part, "commit": NEWER}, **LICENSE)
        self.assertEqual(self.state(), "update available")
        self.on()
        self.assertEqual(self.calls[-2:], ["claude plugin uninstall helper@notostack-addons",
                                           "claude plugin install helper@notostack-addons"])
        self.remove()
        self.assertEqual(self.calls[-1], "claude plugin marketplace remove notostack-addons")
        self.assertFalse((self.home / "addons").exists())

    def test_a_plugin_of_the_users_is_only_switched(self):
        self.settings.write_text('{\n  "enabledPlugins": {\n    "helper@theirs": false\n  }\n}\n', encoding="utf-8")
        self.add({"kind": "claude-plugin", "plugin": "helper", "repo": "a/b", "commit": COMMIT}, **LICENSE)
        before = self.round_trip()
        self.assertEqual(self.files(), before)
        self.assertEqual(set(self.calls), {"claude plugin enable helper@theirs", "claude plugin disable helper@theirs"})

    def test_text_for_an_agent(self):
        self.rules.write_bytes("mine\r\nno newline at the end".encode())
        self.add({"kind": "rules", "agent": "claude-code", "text": "Be kind.\nAlways."})
        before = self.round_trip()
        self.assertEqual(self.files(), before)

    def test_a_preset_puts_the_earlier_settings_back(self):
        self.run_cli("settings", "lead", "free-only")
        self.add({"kind": "settings", "values": {"lead": "local-first", "check-days": 14}})
        self.on()
        self.assertEqual((read(self.home)["lead"], read(self.home)["check-days"]), ("local-first", 14))
        self.run_cli("settings", "check-days", "3")
        self.assertEqual(self.state(), "off")
        self.off()
        self.assertEqual((read(self.home)["lead"], read(self.home)["check-days"]), ("free-only", 3))

    def test_claude_skills_go_on_and_off_together(self):
        text = '{\n  "skillOverrides": {\n    "a": "name-only",\n    "pdf": "off"\n  },\n  "syncClaudeAiSkills": false\n}\n'
        self.settings.write_text(text, encoding="utf-8")
        self.assertEqual(self.state("claude-skills"), "off")
        self.on("claude-skills")
        self.assertEqual(json.loads(self.settings.read_text(encoding="utf-8")), {"skillOverrides": {"a": "name-only"}})
        self.off("claude-skills")
        self.assertEqual(self.settings.read_text(encoding="utf-8"), text)
        self.on("claude-skills")
        self.uninstall()
        self.assertEqual(self.settings.read_text(encoding="utf-8"), text)

    def test_claude_skills_are_not_offered_when_none_is_off(self):
        self.assertEqual(self.state("claude-skills"), "not for this computer")

    def test_an_update_undoes_what_the_new_version_no_longer_has(self):
        self.commands.add("tool")
        self.add(TOOL_ON, {"kind": "rules", "agent": "claude-code", "text": "old"})
        self.on()
        self.add(TOOL_ON, {"kind": "settings", "values": {"check-days": 14}})
        self.on()
        self.assertFalse(self.rules.exists())


class ProjectTests(AddonSandbox):
    def setUp(self):
        super().setUp()
        self.other = self.root / "other"
        (self.other / ".git").mkdir(parents=True)
        self.add({"kind": "program", "command": "tool", "install": [["uv", "tool", "install", "tool==1"]],
                  "remove": [["uv", "tool", "uninstall", "tool"]]},
                 {**TOOL_ON, "on": [["tool", "on", "{project}"]], "off": [["tool", "off", "{project}"]],
                  "check": {"file": "{project}/tool.txt", "contains": "tool is on"}}, scope="project", **LICENSE)

    def test_the_program_stays_until_the_last_repository_is_done(self):
        self.on()
        self.here = self.other
        self.assertEqual(self.state(), "off")
        self.on()
        self.here = self.project
        self.remove()
        self.assertIn("tool", self.commands)
        self.here = self.other
        self.assertEqual(self.state(), "on")
        self.remove()
        self.assertNotIn("tool", self.commands)
        self.assertFalse((self.home / "addons").exists())

    def test_uninstall_cleans_every_repository(self):
        self.on()
        self.here = self.other
        self.on()
        self.uninstall()
        for project in (self.project, self.other):
            self.assertEqual((project / "tool.txt").read_text(encoding="utf-8"), "tool is off")
        self.assertEqual(self.calls[-1], "uv tool uninstall tool")

    def test_outside_a_repository_it_is_not_offered(self):
        self.here = self.root
        self.assertIn("inside one", self.do("on", "mine", "--yes", code=1))
        self.assertIn("Inside one, run: notostack addons on mine", self.do(tty=True, answers=("",)))
        self.assertEqual(self.calls, [])


class CommandTests(AddonSandbox):
    def test_the_screen_asks_what_to_do_and_then_once_for_all(self):
        self.commands.add("tool")
        self.add(TOOL_ON, **LICENSE)
        names = [one["name"] for one in json.loads(self.run_cli("addons", "--json")[1]) if one["actions"]]
        number = str(names.index("mine") + 1)
        self.do(tty=True, answers=("",))
        self.do(tty=True, answers=(number, "", "n"))
        self.do(tty=True, answers=(number, "", "y", "n"))
        self.assertEqual(self.calls, [])
        self.assertIn("switch it on", self.do(tty=True, answers=(number, "", "y", "y")))
        self.assertEqual(self.state(), "on")
        self.do(tty=True, answers=(number, "1", "y"))
        self.assertEqual(self.state(), "off")

    def test_install_ends_with_the_screen_and_only_when_it_asks(self):
        with mock.patch("notostack.setup_cli.addons_cli.offer") as offer:
            self.install()
            self.run_cli("install", "--only", "rules", tty=True, answers=("y",))
            offer.assert_not_called()
            self.run_cli("install", tty=True, answers=("", "y", "n", "n", "n", "n"))
            offer.assert_called_once()

    def test_a_failure_in_the_screen_does_not_fail_the_install(self):
        with mock.patch("notostack.addons_cli.screen", side_effect=AddonsError("broken")):
            code, _, err = self.run_cli("install", tty=True, answers=("", "y", "n", "n", "n", "n"))
        self.assertEqual(code, 0, err)
        self.assertIn("optional tools: broken", err)

    def test_nothing_happens_without_a_yes_or_the_license(self):
        self.commands.add("tool")
        self.add(TOOL_ON, **LICENSE)
        self.do("on", "mine", code=1)
        self.assertIn("--accept-license mine", self.do("on", "mine", "--yes", code=1))
        self.assertIn("License: MIT", self.do("on", "mine", "--dry-run"))
        self.assertEqual(self.calls, [])
        self.assertIn("unknown add-on: nope", self.do("on", "nope", "--yes", code=2))

    def test_adding_runs_nothing_and_copies_only_what_is_named(self):
        source = self.write(definition(TOOL_ON, {"kind": "rules", "agent": "claude-code", "file": "notes.md"}))
        (source / "notes.md").write_text("notes", encoding="utf-8")
        (source / "secret.txt").write_text("secret", encoding="utf-8")
        self.do("add", str(source))
        self.assertEqual(sorted(p.name for p in (self.home / "addons" / "mine").iterdir()), ["addon.json", "notes.md"])
        self.assertEqual(self.calls, [])

    def test_adding_from_github_needs_a_whole_commit(self):
        self.do("add", f"a/b@{COMMIT}:nested")
        self.assertEqual((self.state(), self.calls), ("off", [f"fetch a/b@{COMMIT[:4]}"]))
        self.do("add", "a/b@main", code=1)
        self.assertIn("has no addon.json in its top folder", self.do("add", f"a/b@{COMMIT}", code=1))
        self.assertIn("outside", self.do("add", f"a/b@{COMMIT}:../../x", code=1))

    @unittest.skipIf(os.name == "nt", "links need a permission on Windows")
    def test_a_link_is_refused(self):
        source = self.write(definition({"kind": "files", "agent": "claude-code", "copy": {"skill": "skills/one"}}))
        (source / "skill").mkdir()
        (source / "skill" / "key").symlink_to(self.root / "private")
        self.assertIn("link", self.do("add", str(source), code=1))

    def test_a_project_cannot_bring_an_add_on(self):
        for place in (self.project, self.project / "addons" / "mine", self.project / ".notostack" / "addons" / "mine"):
            place.mkdir(parents=True, exist_ok=True)
            (place / "addon.json").write_text(json.dumps(definition(TOOL_ON)), encoding="utf-8")
        self.assertNotIn("mine", self.do("--list"))

    def test_a_broken_one_does_not_hide_the_others(self):
        self.add(TOOL_ON)
        (self.home / "addons" / "mine" / "addon.json").write_text("{", encoding="utf-8")
        out = self.do("--list")
        self.assertIn("not valid JSON", out)
        self.assertIn("rtk", out)

    def test_names_of_notostack_are_taken(self):
        for name in ("rtk", load_bundled_registry()[0].tool):
            self.assertIn("belongs to notostack",
                          self.do("add", str(self.write(definition(TOOL_ON, name=name))), code=1))

    def test_uninstall_goes_on_after_a_failure_and_names_added_ones(self):
        self.commands.add("tool")
        self.add(TOOL_ON)
        self.on()
        self.install()
        self.fail_on = "tool off"
        out = self.uninstall()
        self.assertIn("mine was not undone completely", out)
        self.assertIn(f"kept {self.home / 'addons' / 'mine' / 'addon.json'}", out)
        self.assertFalse(self.rules.exists())


class DefinitionTests(unittest.TestCase):
    def refuse(self, words, *parts, **more):
        with self.assertRaises(AddonsError) as caught:
            addons.parse(json.dumps(definition(*parts, **more)), ROOT)
        self.assertIn(words, str(caught.exception))

    def test_mistakes_are_named_with_their_place(self):
        files = {"kind": "files", "agent": "claude-code", "copy": {"a": "b"}}
        self.refuse("parts[0].kind must be one of", {"kind": "script"})
        self.refuse("unknown shell", {**TOOL_ON, "shell": True})
        self.refuse("parts[0].on: each command is a list of words", {**TOOL_ON, "on": ["tool on"]})
        self.refuse("{project} is not known here", {**TOOL_ON, "on": [["tool", "{project}"]]})
        self.refuse("agent must be one of", {**TOOL_ON, "agent": "nobody"})
        self.refuse("inside its folder", {**files, "copy": {"../a": "b"}})
        self.refuse("inside its folder", {**files, "copy": {"a": "C:\\b"}})
        self.refuse("both repo and commit", {**files, "repo": "a/b"})
        self.refuse("must be text of the form", {**files, "repo": "a/b", "commit": "main"}, **LICENSE)
        self.refuse("accept a license", {**files, "repo": "a/b", "commit": COMMIT})
        self.refuse("no setting is called", {"kind": "settings", "values": {"nope": 1}})
        self.refuse("control characters", TOOL_ON, title="a\u001b[2Kb")
        self.refuse("make them one", files, files)
        self.refuse("knows hermes already", TOOL_ON, agents=[
            {"name": "hermes", "label": "x", "command": "x", "root": "~/x", "rules_file": "x.md"}])
        self.refuse("newer notostack", TOOL_ON, format=2)

    def test_the_shipped_ones_are_valid_and_pinned(self):
        taken = {spec.tool for spec in load_bundled_registry()}
        paths = sorted(addons.SHIPPED.glob("*.json"))
        self.assertGreater(len(paths), 3)
        for path in paths:
            addon = addons.load_file(path, is_shipped=True)
            self.assertEqual(addon.name, path.stem)
            self.assertNotIn(addon.name, taken)
            for part in addon.parts:
                for command in part.get("install", []):
                    self.assertTrue(any("==" in word for word in command), f"{path.name} pins no version")

    def test_rtk_is_the_open_edition_from_its_own_repository(self):
        part = addons.load_file(addons.SHIPPED / "rtk.json").parts[0]
        for entry in part["downloads"].values():
            self.assertRegex(entry["url"], r"^https://github\.com/rtk-ai/rtk/releases/download/v[0-9.]+/rtk-oss-")


class ExampleTests(AddonSandbox):
    def test_every_example_works(self):
        self.with_hermes()
        (self.root / ".gemini").mkdir()
        before = self.files()
        for path in sorted(EXAMPLES.iterdir()):
            name = path.stem
            with self.subTest(name):
                self.assertIn("valid", self.do("check", str(path)))
                self.do("add", str(path))
                self.on(name)
                self.assertEqual(self.state(name), "on")
                self.assertNotEqual(self.snapshot(), before)
                self.remove(name)
                self.assertEqual(self.files(), before)

    def test_an_unknown_agent_gets_the_advice(self):
        gemini = self.root / ".gemini"
        gemini.mkdir()
        self.do("add", str(EXAMPLES / "gemini-cli.json"))
        self.on("gemini-cli")
        self.assertIn("Notes from notostack", (gemini / "GEMINI.md").read_text(encoding="utf-8"))


class RealCommandTests(unittest.TestCase):
    def test_a_command_gets_no_input_and_its_error_is_shown(self):
        addons.run_command([sys.executable, "-c", "import sys; sys.exit(bool(sys.stdin.read()))"], None)
        with self.assertRaisesRegex(AddonsError, "went wrong"):
            addons.run_command([sys.executable, "-c", "import sys; sys.exit('went wrong')"], None)
        with self.assertRaisesRegex(AddonsError, "FileNotFoundError"):
            addons.run_command(["notostack-no-such-command"], None)


if __name__ == "__main__":
    unittest.main()
