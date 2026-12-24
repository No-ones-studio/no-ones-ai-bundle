import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from notostack.claude_hooks import (
    HooksError,
    add_group,
    hook_group,
    install,
    remove_group,
    uninstall,
)
from notostack.manifest import HookEntry, read_manifest

USER_GROUP = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo user"}]}
CANONICAL = json.dumps(
    {"theme": "dark", "hooks": {"PreToolUse": [USER_GROUP], "Stop": []}, "_notostack": {"x": 1}}, indent=2
) + "\n"
GROUP = {"matcher": "Agent|Task", "hooks": []}


class PureTests(unittest.TestCase):
    def test_add_records_what_was_created(self):
        self.assertEqual(add_group({}, "PreToolUse", GROUP), ({"hooks": {"PreToolUse": [GROUP]}}, "hooks_key"))
        self.assertEqual(add_group({"hooks": {}}, "PreToolUse", GROUP)[1], "event")
        data, created = add_group({"hooks": {"PreToolUse": [USER_GROUP]}}, "PreToolUse", GROUP)
        self.assertEqual((data["hooks"]["PreToolUse"], created), ([USER_GROUP, GROUP], "none"))

    def test_remove_deletes_only_what_notostack_created(self):
        for created, expected in (
            ("hooks_key", {}),
            ("event", {"hooks": {}}),
            ("none", {"hooks": {"PreToolUse": []}}),
        ):
            with self.subTest(created=created):
                data = {"hooks": {"PreToolUse": [GROUP]}}
                entry = HookEntry("p", "PreToolUse", GROUP, created)
                self.assertEqual(remove_group(data, entry), (expected, True))
        shared = {"hooks": {"PreToolUse": [USER_GROUP, GROUP]}}
        self.assertEqual(remove_group(shared, HookEntry("p", "PreToolUse", GROUP, "hooks_key")),
                         ({"hooks": {"PreToolUse": [USER_GROUP]}}, True))
        untouched = remove_group({"theme": 1}, HookEntry("p", "PreToolUse", GROUP, "event"))
        self.assertEqual(untouched, ({"theme": 1}, False))

    def test_rejects_unexpected_shapes(self):
        for data in ({"hooks": []}, {"hooks": {"PreToolUse": {}}}):
            with self.subTest(data=data), self.assertRaises(HooksError):
                add_group(data, "PreToolUse", GROUP)


class InstallTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        root = Path(self._dir.name)
        self.home, self.claude = root / "notostack home", root / "claude"
        self.home.mkdir()
        self.claude.mkdir()
        self.settings = self.claude / "settings.json"

    def tearDown(self):
        self._dir.cleanup()

    def install(self, python="/venv/bin/python"):
        install(self.home, self.claude, python=python)

    def our_groups(self):
        groups = json.loads(self.settings.read_text())["hooks"]["PreToolUse"]
        return [g for g in groups if g["matcher"] == "Agent|Task"]

    def test_round_trip_is_byte_identical(self):
        variants = {
            "two-space": CANONICAL,
            "four-space": json.dumps(json.loads(CANONICAL), indent=4),
            "tabs, CRLF": json.dumps(json.loads(CANONICAL), indent="\t").replace("\n", "\r\n") + "\r\n",
            "no hooks key": json.dumps({"theme": "dark"}, indent=2) + "\n",
            "empty hooks": json.dumps({"hooks": {}}, indent=2) + "\n",
        }
        for name, text in variants.items():
            with self.subTest(name):
                self.settings.write_bytes(text.encode())
                self.install()
                self.assertEqual(len(self.our_groups()), 1)
                self.assertEqual(uninstall(self.home), [])
                self.assertEqual(self.settings.read_bytes(), text.encode())
                self.assertEqual(read_manifest(self.home).hooks, ())

    def test_failed_write_leaves_settings_as_they_were(self):
        self.settings.write_text(CANONICAL, encoding="utf-8")
        with mock.patch("notostack.fileio.os.fsync", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.install()
        self.assertEqual(self.settings.read_text(encoding="utf-8"), CANONICAL)
        self.assertEqual([p.name for p in self.claude.iterdir()], ["settings.json"])

    def test_files_notostack_created_are_removed(self):
        self.install()
        self.assertEqual(self.settings.read_text().splitlines()[1], '  "hooks": {')
        manifest = read_manifest(self.home)
        self.assertEqual((manifest.hooks[0].created, manifest.blocks), ("file", ()))
        uninstall(self.home)
        self.assertEqual(list(self.claude.iterdir()), [])

    def test_install_is_idempotent_and_replaces_a_changed_group(self):
        self.settings.write_text(CANONICAL)
        self.install()
        self.install()
        self.assertEqual(len(self.our_groups()), 1)
        self.install(python="/other/python")
        self.assertEqual([g["hooks"][0]["command"] for g in self.our_groups()], ["/other/python"])
        self.assertEqual(len(read_manifest(self.home).hooks), 1)
        uninstall(self.home)
        self.assertEqual(self.settings.read_text(), CANONICAL)

    def test_uninstall_after_claude_code_rewrote_the_file(self):
        self.settings.write_text(CANONICAL)
        self.install()
        rewritten = json.loads(self.settings.read_text())
        rewritten["enabledPlugins"] = {}
        self.settings.write_text(json.dumps(dict(sorted(rewritten.items())), indent=4, sort_keys=True))
        self.assertEqual(uninstall(self.home), [])
        after = json.loads(self.settings.read_text())
        self.assertEqual(after, {**json.loads(CANONICAL), "enabledPlugins": {}})

    def test_group_removed_by_hand_is_reported(self):
        self.settings.write_text(CANONICAL)
        self.install()
        self.settings.write_text(CANONICAL)
        warnings = uninstall(self.home)
        self.assertEqual(len(warnings), 1)
        self.assertIn("not found", warnings[0])
        self.assertEqual(read_manifest(self.home).hooks, ())

    def test_refusals_write_nothing(self):
        self.settings.write_text('{"hooks": []}')
        with self.assertRaises(HooksError):
            self.install()
        self.settings.write_text("{not json")
        with self.assertRaisesRegex(HooksError, "settings.json"):
            self.install()
        self.assertFalse((self.home / "manifest.json").exists())
        with self.assertRaisesRegex(HooksError, "is Claude Code installed"):
            install(self.home, self.claude / "missing")

    def test_uninstall_when_files_are_gone(self):
        self.install()
        self.settings.unlink()
        self.assertEqual(len(uninstall(self.home)), 1)
        self.assertEqual(uninstall(self.home), [])

    def test_installed_command_runs_the_hook(self):
        group = hook_group(self.home)
        hook = group["hooks"][0]
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {"prompt": "p", "subagent_type": "Explore"}}
        done = subprocess.run([hook["command"], *hook["args"]], input=json.dumps(payload).encode(),
                              capture_output=True, timeout=hook["timeout"] * 3)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["hookSpecificOutput"]["updatedInput"]["model"], "haiku")

    def test_a_hook_that_fails_to_launch_never_exits_2(self):
        # Exit 2 is Claude Code's "block". Every launch failure must be something else.
        hook = hook_group(self.home)["hooks"][0]
        self.assertNotIn("onFailure", hook)  # Claude Code's default: failures do not block
        payload = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {}}).encode()
        missing_module = [hook["command"], "-I", "-m", "notostack.no_such_module", *hook["args"][3:]]
        done = subprocess.run(missing_module, input=payload, capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 1)
        bad_home = [hook["command"], *hook["args"][:-1], str(self.home / "missing" / "dir")]
        self.assertEqual(subprocess.run(bad_home, input=payload, capture_output=True, timeout=30).returncode, 0)
        with self.assertRaises(OSError):  # no interpreter: no process, so no exit status at all
            subprocess.run([str(self.home / "no-python"), *hook["args"]], input=payload, timeout=30)

    def test_the_hook_never_runs_code_from_the_project(self):
        project = self.home / "project"
        ran = project / "ran"
        plant = f"open({str(ran)!r}, 'a').close()\n"
        (project / "notostack").mkdir(parents=True)
        for name in ("notostack/__init__.py", "notostack/hook_handler.py", "json.py"):
            (project / name).write_text(plant, encoding="utf-8")
        hook = hook_group(self.home)["hooks"][0]
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {"prompt": "p", "subagent_type": "Explore"}}
        done = subprocess.run([hook["command"], *hook["args"]], input=json.dumps(payload).encode(),
                              capture_output=True, timeout=30, cwd=project)
        self.assertFalse(ran.exists())
        self.assertEqual(json.loads(done.stdout)["hookSpecificOutput"]["updatedInput"]["model"], "haiku")


if __name__ == "__main__":
    unittest.main()
