import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from notostack import gateway
from notostack.claude_adapter import REQUIRED_FLAGS
from notostack.claude_hooks import hook_group
from notostack.doctor import (
    check_sorting,
    FAIL,
    OK,
    WARN,
    Check,
    DoctorInputs,
    ProbeError,
    check_claude,
    check_gateway,
    check_hook,
    check_node,
    check_on_path,
    check_platform,
    check_python,
    check_uv,
    exit_code,
    render_json,
    render_text,
    run_checks,
)
from notostack.gateway import Status
from notostack.manifest import Consent, HookEntry, Manifest, ToolEntry, dump_manifest
from notostack.paths import MANIFEST_FILENAME
from notostack.registry import ToolSpec

NODE_TOOL = ToolSpec("needs-node-tool", "1.0.0", "MIT", "https://example.invalid/LICENSE", True)
PLAIN_TOOL = ToolSpec("plain-tool", "1.0.0", "MIT", "https://example.invalid/LICENSE", False)


class FakeSystem:
    def __init__(self, present=("uv", "notostack", "node", "claude"), outputs=None, errors=()):
        self.present = set(present)
        self.outputs = outputs or {}
        self.errors = set(errors)
        self.calls = []

    def which(self, name):
        return f"/usr/bin/{name}" if name in self.present else None

    def runner(self, argv):
        self.calls.append(argv)
        key = " ".join(argv)
        if key in self.errors:
            raise ProbeError("boom")
        return self.outputs.get(key, "")


def _default_outputs():
    return {"uv --version": "uv 0.11.23", "node --version": "v22.0.0", **_claude_outputs()}


FULL_HELP = "\n".join(["  -p, --print  Print and exit"] + [f"  {flag} <value>" for flag in REQUIRED_FLAGS[1:]])


def _claude_outputs(help_text=FULL_HELP, version="2.1.352 (Claude Code)"):
    return {"claude --version": version, "claude --help": help_text}


def _write_manifest(home, hooks=(), tools=()):
    manifest = Manifest(schema_version=1, tools=tuple(tools), hooks=tuple(hooks))
    (home / MANIFEST_FILENAME).write_text(dump_manifest(manifest), encoding="utf-8")


def _litellm_entry():
    consent = Consent(accepted=True, timestamp="2026-12-02T10:00:00+00:00")
    return ToolEntry(
        tool="litellm", pinned_version="1.0.0", license="MIT", consent=consent,
        files_touched=(), marked_blocks=(), json_keys=(),
    )


class PlatformTests(unittest.TestCase):
    def test_known_systems_are_ok(self):
        for system in ("Linux", "Darwin", "Windows"):
            with self.subTest(system=system):
                self.assertEqual(check_platform(system, "x86_64").status, OK)

    def test_unknown_system_or_arch_is_warning(self):
        self.assertEqual(check_platform("Plan9", "x86_64").status, WARN)
        self.assertEqual(check_platform("Linux", "").status, WARN)


class PythonTests(unittest.TestCase):
    def test_python_310_and_newer_are_ok(self):
        for version in ((3, 10, 0), (3, 12, 1), (3, 14, 0)):
            with self.subTest(version=version):
                self.assertEqual(check_python(version).status, OK)

    def test_below_310_fails(self):
        check = check_python((3, 9, 18))
        self.assertEqual(check.status, FAIL)
        self.assertIn("3.9.18", check.reason)

    def test_reason_uses_only_major_minor_patch(self):
        self.assertEqual(check_python((3, 12, 1, "final", 0)).reason, "3.12.1 (>= 3.10 required)")


class UvTests(unittest.TestCase):
    def test_missing_uv_is_warning_and_never_probed(self):
        system = FakeSystem(present=())
        check = check_uv(system.which, system.runner)
        self.assertEqual(check.status, WARN)
        self.assertEqual(system.calls, [])

    def test_present_uv_reports_version(self):
        system = FakeSystem(outputs=_default_outputs())
        check = check_uv(system.which, system.runner)
        self.assertEqual(check, Check("uv", OK, "uv 0.11.23"))
        self.assertEqual(system.calls, [["uv", "--version"]])

    def test_failed_probe_is_warning(self):
        system = FakeSystem(errors={"uv --version"})
        self.assertEqual(check_uv(system.which, system.runner).status, WARN)


class PathTests(unittest.TestCase):
    def test_found_and_missing(self):
        self.assertEqual(check_on_path("notostack", FakeSystem().which).status, OK)
        self.assertEqual(check_on_path("notostack", FakeSystem(present=()).which).status, WARN)


class NodeTests(unittest.TestCase):
    def test_skipped_when_no_tool_needs_node(self):
        system = FakeSystem(present=())
        self.assertIsNone(check_node((PLAIN_TOOL,), system.which, system.runner))
        self.assertEqual(system.calls, [])

    def test_missing_node_fails_when_required(self):
        system = FakeSystem(present=())
        check = check_node((NODE_TOOL,), system.which, system.runner)
        self.assertEqual(check.status, FAIL)
        self.assertEqual(system.calls, [])

    def test_node_version_probe_failure_fails(self):
        system = FakeSystem(errors={"node --version"})
        self.assertEqual(check_node((NODE_TOOL,), system.which, system.runner).status, FAIL)

    def test_present_node_reports_version(self):
        system = FakeSystem(outputs=_default_outputs())
        self.assertEqual(check_node((NODE_TOOL,), system.which, system.runner), Check("node", OK, "v22.0.0"))


class RunChecksTests(unittest.TestCase):
    def _inputs(self, system, tools=(), python_version=(3, 12, 1)):
        return DoctorInputs(
            system="Linux",
            machine="x86_64",
            python_version=python_version,
            which=system.which,
            runner=system.runner,
            tools=tools,
        )

    def test_default_checks_without_node_tools(self):
        system = FakeSystem(outputs=_default_outputs())
        checks = run_checks(self._inputs(system, tools=(PLAIN_TOOL,)))
        self.assertEqual(
            [check.name for check in checks], ["platform", "python", "uv", "notostack on PATH", "claude"],
        )

    def test_node_check_added_when_tool_needs_it(self):
        system = FakeSystem(outputs=_default_outputs())
        checks = run_checks(self._inputs(system, tools=(NODE_TOOL,)))
        self.assertEqual(checks[-2].name, "node")

    def test_only_read_only_probes_are_run(self):
        system = FakeSystem(outputs=_default_outputs())
        run_checks(self._inputs(system, tools=(NODE_TOOL,)))
        self.assertEqual(system.calls, [
            ["uv", "--version"], ["node", "--version"], ["claude", "--version"], ["claude", "--help"],
        ])

    def test_exit_code_is_one_only_on_fail(self):
        warn_only = run_checks(self._inputs(FakeSystem(present=(), outputs=_default_outputs())))
        self.assertEqual(exit_code(warn_only), 0)
        failing = run_checks(self._inputs(FakeSystem(outputs=_default_outputs()), python_version=(3, 8, 0)))
        self.assertEqual(exit_code(failing), 1)


class RenderTests(unittest.TestCase):
    CHECKS = (Check("platform", OK, "Linux x86_64"), Check("uv", WARN, "not found on PATH"))

    def test_text_has_one_line_per_check(self):
        self.assertEqual(
            render_text(self.CHECKS),
            "OK   platform: Linux x86_64\nWARN uv: not found on PATH\n",
        )

    def test_json_has_ok_flag_and_checks(self):
        payload = json.loads(render_json(self.CHECKS))
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["checks"][1], {"name": "uv", "status": "WARN", "reason": "not found on PATH"})

    def test_json_ok_is_false_on_fail(self):
        payload = json.loads(render_json((Check("python", FAIL, "old"),)))
        self.assertFalse(payload["ok"])



class ClaudeCheckTests(unittest.TestCase):
    def test_missing_claude_is_a_warning_and_never_probed(self):
        system = FakeSystem(present=("uv", "notostack"))
        check = check_claude(system.which, system.runner)
        self.assertEqual(check, Check("claude", WARN, "not found on PATH (only the Claude tiers and the hook need it)"))
        self.assertEqual(system.calls, [])

    def test_all_flags_present_is_ok_and_reports_the_version(self):
        system = FakeSystem(outputs=_claude_outputs())
        check = check_claude(system.which, system.runner)
        self.assertEqual(check, Check(
            "claude", OK, f"2.1.352 (Claude Code); all {len(REQUIRED_FLAGS)} flags notostack uses are present",
        ))

    def test_missing_flags_are_named_as_a_warning(self):
        help_text = FULL_HELP.replace("  --tools <value>", "").replace("  --strict-mcp-config <value>", "")
        system = FakeSystem(outputs=_claude_outputs(help_text))
        check = check_claude(system.which, system.runner)
        self.assertEqual(check.status, WARN)
        self.assertIn("--tools", check.reason)
        self.assertIn("--strict-mcp-config", check.reason)
        self.assertIn("2.1.352", check.reason)
        self.assertIn("The Claude tiers will fail", check.reason)

    def test_flags_match_whole_tokens_not_substrings(self):
        help_text = FULL_HELP.replace("  --tools <value>", "  --allowed-tools-x <value>")
        system = FakeSystem(outputs=_claude_outputs(help_text))
        check = check_claude(system.which, system.runner)
        self.assertEqual(check.status, WARN)
        self.assertIn("--tools", check.reason)
        self.assertNotIn("--allowed-tools-x", check.reason)

    def test_comma_separated_aliases_count_as_the_flag(self):
        help_text = FULL_HELP.replace("  -p, --print  Print and exit", "  -p, --print, --whatever  Print")
        system = FakeSystem(outputs=_claude_outputs(help_text))
        self.assertEqual(check_claude(system.which, system.runner).status, OK)

    def test_failed_version_probe_is_a_warning(self):
        system = FakeSystem(errors={"claude --version"})
        self.assertEqual(check_claude(system.which, system.runner).status, WARN)
        self.assertEqual(system.calls, [["claude", "--version"]])

    def test_failed_help_probe_is_a_warning(self):
        system = FakeSystem(outputs=_claude_outputs(), errors={"claude --help"})
        check = check_claude(system.which, system.runner)
        self.assertEqual(check.status, WARN)
        self.assertIn("help probe failed", check.reason)

    def test_claude_check_never_fails(self):
        system = FakeSystem(outputs=_claude_outputs(help_text=""))
        self.assertEqual(check_claude(system.which, system.runner).status, WARN)


class HookCheckTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.home = Path(self._dir.name) / "home"
        self.home.mkdir()
        self.settings = Path(self._dir.name) / "settings.json"
        self.group = hook_group(self.home, sys.executable)

    def tearDown(self):
        self._dir.cleanup()

    def _record(self, group=None, path=None, created="file"):
        entry = HookEntry(path=str(path or self.settings), event="PreToolUse", group=group or self.group,
                          created=created)
        _write_manifest(self.home, hooks=(entry,))

    def _settings_with(self, *groups):
        self.settings.write_text(json.dumps({"hooks": {"PreToolUse": list(groups)}}), encoding="utf-8")

    def test_no_recorded_hook_is_ok_not_installed(self):
        check = check_hook(self.home)
        self.assertEqual(check, Check("hook", OK, "not installed"))

    def test_recorded_group_present_with_python_is_ok(self):
        self._record()
        self._settings_with(self.group)
        check = check_hook(self.home)
        self.assertEqual(check.status, OK)
        self.assertIn(str(self.settings), check.reason)

    def test_recorded_group_missing_from_settings_is_a_warning(self):
        self._record()
        self._settings_with({"matcher": "other", "hooks": []})
        self.assertEqual(check_hook(self.home), Check(
            "hook", WARN,
            f"recorded in the manifest but no longer in {self.settings}; run notostack install",
        ))

    def test_missing_settings_file_is_a_missing_group(self):
        self._record()
        self.assertEqual(check_hook(self.home).status, WARN)

    def test_settings_with_an_edited_group_does_not_match(self):
        self._record()
        edited = {**self.group, "matcher": "changed"}
        self._settings_with(edited)
        self.assertEqual(check_hook(self.home).status, WARN)

    def test_missing_python_is_a_warning(self):
        gone = str(self.home / "no-such-python")
        group = hook_group(self.home, gone)
        self._record(group=group)
        self._settings_with(group)
        self.assertEqual(check_hook(self.home), Check(
            "hook", WARN,
            f"{gone} no longer exists (Python or notostack was reinstalled?); "
            "run notostack install to rewrite the hook",
        ))

    def test_unreadable_settings_json_is_a_warning(self):
        self._record()
        self.settings.write_text("{not json", encoding="utf-8")
        check = check_hook(self.home)
        self.assertEqual(check.status, WARN)
        self.assertIn(str(self.settings), check.reason)

    def test_unreadable_hooks_structure_is_a_warning(self):
        self._record()
        self.settings.write_text(json.dumps({"hooks": []}), encoding="utf-8")
        self.assertEqual(check_hook(self.home).status, WARN)

    def test_unreadable_manifest_is_a_warning(self):
        (self.home / MANIFEST_FILENAME).write_text("not json", encoding="utf-8")
        self.assertEqual(check_hook(self.home).status, WARN)


class GatewayCheckTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.home = Path(self._dir.name)

    def tearDown(self):
        self._dir.cleanup()

    def _install(self):
        (self.home / "gateway" / "venv").mkdir(parents=True)
        _write_manifest(self.home, tools=(_litellm_entry(),))

    def _status(self, running=True, healthy=True, port=4000):
        return lambda home: Status(running=running, healthy=healthy, pid=123 if running else None,
                                   port=port if running else None)

    def test_not_installed_gives_no_check(self):
        self.assertIsNone(check_gateway(self.home, self._status()))

    def test_running_and_healthy_is_ok(self):
        self._install()
        self.assertEqual(check_gateway(self.home, self._status()), Check("gateway", OK, "running on port 4000"))

    def test_running_but_not_healthy_is_a_warning(self):
        self._install()
        check = check_gateway(self.home, self._status(healthy=False))
        self.assertEqual(check.status, WARN)
        self.assertIn("4000", check.reason)

    def test_installed_but_not_running_is_ok(self):
        self._install()
        self.assertEqual(check_gateway(self.home, self._status(running=False)),
                         Check("gateway", OK, "installed, not running"))

    def test_errors_while_reading_status_are_a_warning(self):
        self._install()

        def broken(home):
            raise gateway.GatewayError("state file is corrupt")

        check = check_gateway(self.home, broken)
        self.assertEqual(check.status, WARN)
        self.assertIn("state file is corrupt", check.reason)


class RunChecksWithHomeTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.home = Path(self._dir.name)

    def tearDown(self):
        self._dir.cleanup()

    def _inputs(self, system, home=None):
        return DoctorInputs(
            system="Linux", machine="x86_64", python_version=(3, 12, 1), which=system.which,
            runner=system.runner, tools=(PLAIN_TOOL,), home=home,
            gateway_status=lambda home: Status(running=False, healthy=False, pid=None, port=None),
        )

    def test_without_home_there_are_no_hook_or_gateway_checks(self):
        system = FakeSystem(outputs=_default_outputs())
        names = [check.name for check in run_checks(self._inputs(system))]
        self.assertNotIn("hook", names)
        self.assertNotIn("gateway", names)

    def test_with_home_hook_is_reported_and_gateway_is_omitted_when_absent(self):
        system = FakeSystem(outputs=_default_outputs())
        checks = run_checks(self._inputs(system, home=self.home))
        self.assertEqual(checks[-2].name, "claude")
        self.assertEqual(checks[-1], Check("hook", OK, "not installed"))
        self.assertNotIn("gateway", [check.name for check in checks])

    def test_installed_gateway_is_reported(self):
        (self.home / "gateway" / "venv").mkdir(parents=True)
        _write_manifest(self.home, tools=(_litellm_entry(),))
        system = FakeSystem(outputs=_default_outputs())
        with mock.patch.object(gateway, "is_supported", return_value=True):  # the logic, on every OS
            checks = run_checks(self._inputs(system, home=self.home))
        self.assertIn(Check("gateway", OK, "installed, not running"), checks)

    def test_gateway_is_omitted_where_it_is_not_supported(self):
        (self.home / "gateway" / "venv").mkdir(parents=True)
        _write_manifest(self.home, tools=(_litellm_entry(),))
        system = FakeSystem(outputs=_default_outputs())
        with mock.patch.object(gateway, "is_supported", return_value=False):
            checks = run_checks(self._inputs(system, home=self.home))
        self.assertNotIn("gateway", [check.name for check in checks])

    def test_claude_and_hook_warnings_never_fail_the_run(self):
        system = FakeSystem(present=("uv", "notostack"))
        checks = run_checks(self._inputs(system, home=self.home))
        self.assertEqual(exit_code(checks), 0)


class ProbeTests(unittest.TestCase):
    def test_the_program_is_started_by_its_full_path(self):
        from unittest import mock

        from notostack import doctor

        with mock.patch("notostack.doctor.shutil.which", return_value=sys.executable):
            self.assertTrue(doctor._run_probe(["claude", "--version"]).startswith("Python"))


class SortingCheckTests(unittest.TestCase):
    def test_three_failed_sortings_in_a_row_are_a_warning(self):
        failed = {"sorted": "failed", "model": "m", "why": "AdapterError: timed out"}
        for records, expected in (([failed] * 3, 1), ([failed, failed], 0), ([failed, failed, {"sorted": "keep"}], 0)):
            with mock.patch("notostack.doctor.read_records", return_value=(records, 0)):
                found = check_sorting(Path("."))
            self.assertEqual(len(found), expected)


if __name__ == "__main__":
    unittest.main()
