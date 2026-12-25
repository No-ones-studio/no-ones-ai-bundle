"""install and uninstall: every test runs in a throwaway tree, never in the real home."""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from notostack.agent_models import AgentModelsError
from notostack.cli import Context, main
from notostack.claude_hooks import hook_group
from notostack.doctor import DoctorInputs
from notostack.manifest import read_manifest
from notostack.markers import MARKER_TAG
from notostack.paths import notostack_home
from notostack.registry import load_bundled_registry
from notostack.setup_cli import GATEWAY_SUPPORTED
from notostack.secretstore import SecretStore, set_secret
from test_gateway import POSIX_ONLY, fake_uv

NOW = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
USER_GROUP = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo user"}]}
# The shape of a settings.json Claude Code wrote: 2 spaces, non-ASCII kept, final newline, no hooks key.
REAL_SHAPE = json.dumps(
    {"autoMode": {"a": 1}, "model": "x", "theme": "café ✓", "tui": True}, indent=2, ensure_ascii=False
) + "\n"
# 4 spaces, non-ASCII, an unrelated hook group beside an empty one, key order not alphabetical, no final newline.
AWKWARD = json.dumps(
    {"zeta": "café ✓", "hooks": {"PreToolUse": [USER_GROUP], "Stop": []}, "alpha": 1}, indent=4, ensure_ascii=False
)
# Hand-compacted arrays: not what a JSON writer produces, so a rewrite re-lays the file out (DECISIONS dt).
COMPACT = '{\n  "model": "x",\n  "list": [1, 2, 3]\n}\n'


def claude_dump(data):
    """What the real claude 2.1.337 wrote in the throwaway-HOME experiment (DECISIONS ds)."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


class FakeBackend:
    priority = 5

    def __init__(self):
        self.data = {}

    def get_password(self, service, username):
        return self.data.get((service, username))

    def set_password(self, service, username, password):
        self.data[(service, username)] = password

    def delete_password(self, service, username):
        del self.data[(service, username)]


# These tests are about the gateway being offered or skipped; on Windows it is never offered (DECISIONS O12).
OFFERS_GATEWAY = mock.patch("notostack.setup_cli.GATEWAY_SUPPORTED", True)


def stub_environment(tools):
    """Doctor inputs that run no program: the final summary of `install` uses them."""
    return DoctorInputs(
        system="Linux", machine="x86_64", python_version=(3, 12, 0), which=lambda name: None, runner=lambda argv: "",
        tools=tools,
    )


class Sandbox(unittest.TestCase):
    uses_settings = False
    uses_addons = False
    uses_page = False
    uses_docker = False

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.claude = self.root / ".claude"
        self.home = self.root / ".notostack"
        self.claude.mkdir()
        patch = mock.patch.dict(os.environ, {
            "HOME": str(self.root), "USERPROFILE": str(self.root), "NOTOSTACK_HOME": str(self.home),
            "LOCALAPPDATA": str(self.root / "AppData" / "Local"), "APPDATA": str(self.root / "AppData" / "Roaming"),
        })
        patch.start()
        for name in ("CODEX_HOME", "HERMES_HOME", "XDG_DATA_HOME"):
            os.environ.pop(name, None)
        self.addCleanup(patch.stop)
        # The guard: a test that could reach the real home fails before it does anything.
        self.assertTrue(Path.home().resolve().is_relative_to(self.root), "Path.home() is outside the sandbox")
        self.assertTrue(notostack_home().resolve().is_relative_to(self.root), "notostack home is outside the sandbox")
        self.backend = FakeBackend()
        self.uv = fake_uv()
        # Whether the machine running the tests has `claude` must not change what the menu preselects.
        no_claude = mock.patch("notostack.handoff.has_claude_command", lambda: False)
        no_claude.start()
        self.addCleanup(no_claude.stop)
        no_server = mock.patch("notostack.settings_cli.local_models", lambda port: [])
        no_server.start()
        self.addCleanup(no_server.stop)
        if not self.uses_addons:  # the last screen of `install`, which only test_addons.py is about
            no_addons = mock.patch("notostack.setup_cli.addons_cli.offer")
            no_addons.start()
            self.addCleanup(no_addons.stop)
        no_hermes = mock.patch("notostack.agent_models._hermes", side_effect=AgentModelsError("not on PATH"))
        for patch in (no_hermes, mock.patch("notostack.agent_models._run_hermes", side_effect=AgentModelsError("not on PATH")),
                      mock.patch("notostack.agent_models.has_hermes_command", lambda: False)):
            patch.start()
            self.addCleanup(patch.stop)

    @property
    def settings(self):
        return self.claude / "settings.json"

    @property
    def rules(self):
        return self.claude / "CLAUDE.md"

    def snapshot(self):
        return {
            str(p.relative_to(self.root)): (p.read_bytes() if p.is_file() else None)
            for p in sorted(self.root.rglob("*"))
        }

    def context(self, tty=False, answers=()):
        replies = iter(answers)
        self.asked = []

        def ask(prompt):
            if prompt.startswith("Number to change") and not self.uses_settings:
                return ""  # the settings screen, which only test_settings.py is about
            if prompt.startswith("Do you want a page") and not self.uses_page:
                return "n"  # only test_observer.py is about it
            if "gateway" in prompt and "Docker" in prompt and not self.uses_docker:
                return "n"  # only test_gateway_docker.py is about it
            self.asked.append(prompt)
            return next(replies)

        return Context(
            is_tty=lambda: tty, ask=ask, registry=load_bundled_registry, environment=stub_environment, clock=lambda: NOW,
            home=lambda: self.home, claude_dir=lambda: self.claude, gateway_run=self.uv,
            secret_store=lambda home: SecretStore(home=home, backend=self.backend),
        )

    def run_cli(self, *argv, tty=False, answers=()):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = main(list(argv), self.context(tty, answers))
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def install(self, *extra):
        code, out, err = self.run_cli("install", "--yes", *extra)
        self.assertEqual(code, 0, err)
        return out

    def uninstall(self, *extra):
        code, out, err = self.run_cli("uninstall", "--yes", *extra)
        self.assertEqual(code, 0, err)
        return out + err


class RoundTripTests(Sandbox):
    def round_trip(self, settings_text, rules_text=None):
        if settings_text is not None:
            self.settings.write_bytes(settings_text.encode("utf-8"))
        if rules_text is not None:
            self.rules.write_bytes(rules_text.encode("utf-8"))
        before = self.snapshot()
        self.install()
        self.assertNotEqual(self.snapshot(), before)
        self.uninstall()
        self.assertEqual(self.snapshot(), before)

    def test_awkward_formatting_is_restored_byte_for_byte(self):
        self.round_trip(AWKWARD)

    def test_the_shape_of_the_real_file_is_restored_byte_for_byte(self):
        self.round_trip(REAL_SHAPE)

    def test_no_settings_file_at_all(self):
        self.round_trip(None)

    def test_an_empty_settings_object(self):
        self.round_trip("{}")

    def test_existing_claude_md_text_is_kept(self):
        self.round_trip(REAL_SHAPE, "# my rules\n\nbe brief\n")

    def test_install_writes_what_the_design_says(self):
        self.settings.write_bytes(REAL_SHAPE.encode("utf-8"))
        self.install()
        data = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(data["hooks"]["PreToolUse"], [hook_group(self.home)])
        self.assertIn(":begin routing", self.rules.read_text(encoding="utf-8"))
        manifest = read_manifest(self.home)
        hook, block = manifest.hooks[0], manifest.blocks[0]
        self.assertEqual((hook.path, hook.event, hook.created), (str(self.settings), "PreToolUse", "hooks_key"))
        self.assertEqual((block.path, block.block_id, block.created_file), (str(self.rules), "routing", True))
        self.assertEqual((manifest.tools, manifest.secrets), ((), ()))
        self.assertTrue(self.settings.read_text(encoding="utf-8").startswith(REAL_SHAPE.split('"tui"')[0]))

    def test_install_twice_is_a_no_op(self):
        self.settings.write_bytes(AWKWARD.encode("utf-8"))
        self.install()
        once = self.snapshot()
        self.install()
        self.assertEqual(self.snapshot(), once)

    def test_uninstall_twice_and_on_a_fresh_machine_write_nothing(self):
        fresh = self.snapshot()
        code, out, _ = self.run_cli("uninstall", "--yes")
        self.assertEqual((code, self.snapshot()), (0, fresh))
        self.assertIn("nothing to uninstall", out)
        self.install()
        self.uninstall()
        done = self.snapshot()
        self.uninstall()
        self.assertEqual(self.snapshot(), done)


class AdoptionTests(Sandbox):
    """Install is idempotent on the files themselves, not only on the manifest (DECISIONS dv)."""

    def groups(self):
        data = json.loads(self.settings.read_text(encoding="utf-8"))
        return data.get("hooks", {}).get("PreToolUse", [])

    def lose_the_manifest(self):
        for name in ("manifest.json", "manifest.json.lock"):
            (self.home / name).unlink(missing_ok=True)

    def test_a_second_install_without_a_manifest_adds_nothing_and_says_so(self):
        self.settings.write_bytes(AWKWARD.encode("utf-8"))
        self.install()
        installed = (self.settings.read_bytes(), self.rules.read_bytes())
        self.lose_the_manifest()
        out = self.install()
        self.assertEqual((self.settings.read_bytes(), self.rules.read_bytes()), installed)
        self.assertEqual(self.groups(), [USER_GROUP, hook_group(self.home)])
        self.assertEqual(self.rules.read_text(encoding="utf-8").count(":begin routing"), 1)
        self.assertEqual(out.count("already present"), 2)
        manifest = read_manifest(self.home)
        self.assertEqual((len(manifest.hooks), len(manifest.blocks)), (1, 1))

    def test_uninstall_after_adoption_removes_the_group_and_the_block(self):
        self.settings.write_bytes(REAL_SHAPE.encode("utf-8"))
        self.install()
        self.lose_the_manifest()
        self.install()
        self.uninstall()
        data = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(data["hooks"], {"PreToolUse": []})  # whether it created the containers is unknown
        self.assertEqual({k: v for k, v in data.items() if k != "hooks"}, json.loads(REAL_SHAPE))
        self.assertNotIn("routing", self.rules.read_text(encoding="utf-8"))
        self.assertFalse(self.home.exists())

    def test_a_third_install_is_quiet(self):
        self.install()
        self.lose_the_manifest()
        self.install()
        before = self.snapshot()
        self.assertNotIn("adopted", self.install())
        self.assertEqual(self.snapshot(), before)

    def test_a_rerun_says_what_is_already_there(self):
        self.install()
        out = self.install()
        self.assertIn(f"hook: already present in {self.settings}", out)
        self.assertIn(f"rules: already present in {self.rules}", out)
        self.assertNotIn("manifest:", out)


class LayoutLimitTests(Sandbox):
    def test_a_hand_compacted_file_is_warned_about_and_its_data_survives(self):
        self.settings.write_bytes(COMPACT.encode("utf-8"))
        code, out, _ = self.run_cli("install", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("re-laid", out)
        self.install()
        self.uninstall()
        self.assertEqual(json.loads(self.settings.read_text(encoding="utf-8")), json.loads(COMPACT))
        self.assertNotEqual(self.settings.read_bytes(), COMPACT.encode("utf-8"))

    def test_a_missing_settings_file_gets_no_warning_and_is_shown_as_new(self):
        self.assertFalse(self.settings.exists())
        code, out, _ = self.run_cli("install", "--dry-run")
        self.assertEqual(code, 0)
        self.assertNotIn("re-laid", out)
        self.assertIn(f"--- {self.settings} (new)", out)

    def test_an_existing_empty_object_is_not_shown_as_new(self):
        self.settings.write_bytes(b"{}\n")
        out = self.run_cli("install", "--dry-run")[1]
        self.assertNotIn("re-laid", out)
        self.assertNotIn(f"--- {self.settings} (new)", out)

    def test_a_normally_laid_out_file_gets_no_warning(self):
        self.settings.write_bytes(REAL_SHAPE.encode("utf-8"))
        self.assertNotIn("re-laid", self.run_cli("install", "--dry-run")[1])


class ClaudeRewroteItTests(Sandbox):
    """Claude Code rewrote settings.json between install and uninstall (DECISIONS ds)."""

    def rewritten(self, change):
        data = json.loads(self.settings.read_text(encoding="utf-8"))
        data = change(data)
        self.settings.write_bytes(claude_dump(data).encode("utf-8"))
        return data

    def test_a_rewrite_that_changes_nothing_but_format_round_trips_to_the_original(self):
        self.settings.write_bytes(REAL_SHAPE.encode("utf-8"))
        self.install()
        self.rewritten(lambda d: d)
        self.uninstall()
        self.assertEqual(self.settings.read_bytes(), REAL_SHAPE.encode("utf-8"))

    def test_reordered_keys_and_new_values_are_kept_and_only_our_group_goes(self):
        self.settings.write_bytes(AWKWARD.encode("utf-8"))
        self.install()
        data = self.rewritten(lambda d: {"model": "new", **dict(reversed(list(d.items()))), "extra": [1, 2]})
        self.uninstall()
        data["hooks"]["PreToolUse"] = [USER_GROUP]
        self.assertEqual(self.settings.read_bytes(), claude_dump(data).encode("utf-8"))

    def test_a_moved_group_is_still_found(self):
        self.settings.write_bytes(AWKWARD.encode("utf-8"))
        self.install()
        data = self.rewritten(lambda d: {**d, "hooks": {**d["hooks"], "PreToolUse": d["hooks"]["PreToolUse"][::-1]}})
        self.uninstall()
        data["hooks"]["PreToolUse"] = [USER_GROUP]
        self.assertEqual(self.settings.read_bytes(), claude_dump(data).encode("utf-8"))

    def test_a_group_the_user_deleted_is_a_warning(self):
        self.settings.write_bytes(REAL_SHAPE.encode("utf-8"))
        self.install()
        data = self.rewritten(lambda d: {k: v for k, v in d.items() if k != "hooks"})
        before = self.settings.read_bytes()
        out = self.uninstall()
        self.assertIn("was not found", out)
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertEqual(json.loads(before), data)
        self.assertFalse(self.home.exists())

    def test_a_deleted_settings_file_is_a_warning(self):
        self.settings.write_bytes(REAL_SHAPE.encode("utf-8"))
        self.install()
        self.settings.unlink()
        out = self.uninstall()
        self.assertIn("was not found", out)
        self.assertFalse(self.settings.exists())

    def test_text_the_user_added_around_the_claude_md_block_stays(self):
        self.install()
        block = self.rules.read_text(encoding="utf-8")
        self.rules.write_bytes(("above\n\n" + block + "\nbelow\n").encode("utf-8"))
        self.uninstall()
        self.assertEqual(self.rules.read_text(encoding="utf-8").split(), ["above", "below"])


class RefusalTests(Sandbox):
    def refused(self, *argv, code=1, tty=False, answers=()):
        before = self.snapshot()
        got, _, err = self.run_cli(*argv, tty=tty, answers=answers)
        self.assertEqual((got, self.snapshot()), (code, before), err)
        return err

    def test_a_settings_file_that_is_not_json(self):
        self.settings.write_text("{not json", encoding="utf-8")
        self.assertIn("settings.json", self.refused("install", "--yes"))

    def test_hooks_that_are_not_an_object(self):
        self.settings.write_text('{"hooks": []}', encoding="utf-8")
        self.assertIn("hooks", self.refused("install", "--yes"))

    def test_claude_code_not_installed(self):
        self.claude.rmdir()
        self.assertIn("is Claude Code installed", self.refused("install", "--yes"))

    def test_no_terminal_and_no_yes(self):
        self.assertIn("--yes", self.refused("install"))
        self.install()
        self.assertIn("--yes", self.refused("uninstall"))

    def test_unknown_license_name_is_a_usage_error(self):
        self.refused("install", "--yes", "--accept-license", "nope", code=2)

    def test_everything_declined(self):
        self.refused("install", tty=True, answers=("", "n"))

    def test_a_malformed_claude_md_marker_writes_nothing(self):
        self.rules.write_text("<!-- " + MARKER_TAG + ":begin routing -->\nno end\n", encoding="utf-8")
        self.refused("install", "--yes")


class EdgeTests(Sandbox):
    def test_end_of_input_at_a_prompt_is_a_no(self):
        before = self.snapshot()

        def at_eof(prompt):
            raise EOFError

        context = self.context(tty=True)
        context = Context(**{**context.__dict__, "ask": at_eof})
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(["install"], context), 1)
        self.assertEqual(self.snapshot(), before)

    def test_a_ledger_keeps_the_home_directory(self):
        self.install()
        (self.home / "ledger.json").write_text("{}", encoding="utf-8")
        self.uninstall()
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), ["ledger.json"])

    def test_a_corrupt_manifest_is_an_error_and_is_not_touched(self):
        self.home.mkdir()
        (self.home / "manifest.json").write_text("{nope", encoding="utf-8")
        before = self.snapshot()
        code, _, err = self.run_cli("uninstall", "--yes")
        self.assertEqual((code, self.snapshot()), (1, before))
        self.assertIn("error", err)

    @OFFERS_GATEWAY
    def test_a_registry_without_the_gateway_is_an_error_after_the_other_steps(self):
        context = self.context(tty=True, answers=("1 2 3", "y"))
        context = Context(**{**context.__dict__, "registry": lambda: ()})
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["install"], context), 1)
        self.assertIn("not in the tool registry", err.getvalue())
        self.assertEqual(len(read_manifest(self.home).hooks), 1)


class DryRunTests(Sandbox):
    def test_install_dry_run_shows_diffs_and_writes_nothing(self):
        self.settings.write_bytes(REAL_SHAPE.encode("utf-8"))
        before = self.snapshot()
        code, out, _ = self.run_cli("install", "--dry-run", "--accept-license", "litellm")
        self.assertEqual((code, self.snapshot()), (0, before))
        for text in ("settings.json", "CLAUDE.md", "+++", "notostack.hook_handler", "gateway",
                     f"manifest: {self.home / 'manifest.json'}"):
            self.assertIn(text, out)

    def test_uninstall_says_it_keeps_the_hook_log_and_ledger_and_how_to_remove_them(self):
        self.install()
        kept = (self.home / "hook_log.jsonl", self.home / "ledger.json")
        for path in kept:
            path.write_text("{}\n", encoding="utf-8")
        code, out, _ = self.run_cli("uninstall", "--yes")
        self.assertEqual(code, 0)
        for path in kept:
            self.assertTrue(path.exists())
            self.assertIn(f"kept {path}", out)
        self.assertIn("delete them yourself", out)

    def test_uninstall_mentions_no_kept_files_when_there_are_none(self):
        self.install()
        code, out, _ = self.run_cli("uninstall", "--yes")
        self.assertEqual(code, 0)
        self.assertNotIn("kept", out)

    def test_uninstall_dry_run_writes_nothing(self):
        self.install()
        before = self.snapshot()
        code, out, _ = self.run_cli("uninstall", "--dry-run")
        self.assertEqual((code, self.snapshot()), (0, before))
        self.assertIn("settings.json", out)

    def test_uninstall_dry_run_shows_what_goes_as_a_diff(self):
        self.settings.write_bytes(REAL_SHAPE.encode("utf-8"))
        self.rules.write_text("my own line\n", encoding="utf-8")
        self.install()
        _, out, _ = self.run_cli("uninstall", "--dry-run")
        self.assertIn(f"--- {self.settings}", out)
        self.assertIn('-            "command": ', out.replace("\t", "    "))
        self.assertIn("-<!-- notostack:begin routing -->", out)
        self.assertNotIn("-my own line", out)
        self.assertNotIn("delete ", out)

    def test_uninstall_dry_run_names_files_it_would_delete(self):
        self.install()  # both files are new, so notostack created them
        _, out, _ = self.run_cli("uninstall", "--dry-run")
        self.assertIn(f"delete {self.settings} (notostack created it", out)
        self.assertIn(f"delete {self.rules} (notostack created it", out)

    def test_missing_claude_directory_says_what_to_do_next(self):
        self.claude.rmdir()
        code, _, err = self.run_cli("install", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("start `claude` once", err)
        self.assertIn("notostack install", err)


class InteractiveTests(Sandbox):
    @OFFERS_GATEWAY
    def test_one_menu_and_one_question_set_up_what_was_chosen(self):
        self.settings.write_bytes(REAL_SHAPE.encode("utf-8"))
        code, out, _ = self.run_cli("install", tty=True, answers=("1", "y"))
        self.assertEqual(code, 0)
        self.assertEqual(len(self.asked), 2)
        self.assertNotIn("rules:", out.split("doctor")[0])
        self.assertIn("PreToolUse", self.settings.read_text(encoding="utf-8"))
        self.assertFalse(self.rules.exists())
        self.assertEqual((read_manifest(self.home).blocks, self.uv.calls), ((), []))

    @OFFERS_GATEWAY
    def test_an_up_to_date_item_is_neither_asked_nor_applied(self):
        self.install()
        before = self.snapshot()
        code, out, _ = self.run_cli("install", tty=True, answers=("",))  # the menu only
        self.assertEqual((code, len(self.asked), self.snapshot()), (0, 1, before))
        self.assertNotIn("applied", out)
        self.assertIn("nothing to change", out)

    @OFFERS_GATEWAY
    def test_enter_leaves_the_gateway_out(self):
        code, out, _ = self.run_cli("install", tty=True, answers=("", "y"))
        self.assertEqual((code, self.uv.calls), (0, []))
        manifest = read_manifest(self.home)
        self.assertEqual((len(manifest.hooks), len(manifest.blocks), manifest.tools), (1, 1, ()))
        self.assertNotIn("gateway: not installed", out)

    @OFFERS_GATEWAY
    def test_the_whole_plan_is_shown_before_the_one_question(self):
        shown = {}
        context = self.context(tty=True, answers=("1 2 3", "n"))
        out = io.StringIO()

        def ask(prompt):
            shown[prompt] = out.getvalue()
            return context.ask(prompt)

        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(main(["install"], Context(**{**context.__dict__, "ask": ask})), 1)
        plan = shown["Apply all of the above? [y/N] "]
        for text in ("PreToolUse", ":begin routing", "gateway: not installed; will create"):
            self.assertIn(text, plan)

    def test_the_menu_starts_with_what_the_license_flag_names(self):
        self.run_cli("install", "--accept-license", "auto-handoff", tty=True, answers=("", "n"))
        self.assertIn("1 2 4" if GATEWAY_SUPPORTED else "1 2 3", self.asked[0])

    def test_a_dry_run_in_a_terminal_asks_nothing(self):
        self.assertEqual(self.run_cli("install", "--dry-run", tty=True)[0], 0)
        self.assertEqual(self.asked, [])

    def test_install_ends_with_the_doctor_summary(self):
        self.assertIn(f"OK   rules: in {self.rules}", self.install())
        self.assertNotIn("platform:", self.install())  # nothing was applied the second time

    def test_uninstall_asks_once(self):
        self.install()
        code, _, _ = self.run_cli("uninstall", tty=True, answers=("y",))
        self.assertEqual((code, len(self.asked), self.home.exists()), (0, 1, False))

    def test_declining_uninstall_changes_nothing(self):
        self.install()
        before = self.snapshot()
        code, _, _ = self.run_cli("uninstall", tty=True, answers=("n",))
        self.assertEqual((code, self.snapshot()), (1, before))


class GatewayStepTests(Sandbox):
    @OFFERS_GATEWAY
    def test_without_the_license_flag_the_gateway_is_skipped(self):
        out = self.install()
        self.assertIn("--accept-license litellm", out)
        self.assertEqual(self.uv.calls, [])

    @POSIX_ONLY
    def test_gateway_installs_and_uninstalls_with_everything_else(self):
        before = self.snapshot()
        self.install("--accept-license", "litellm")
        self.assertTrue((self.home / "gateway" / "venv").exists())
        tool = read_manifest(self.home).tools[0]
        self.assertEqual((tool.tool, tool.consent.accepted, tool.files_touched), ("litellm", True, (str(self.home / "gateway"),)))
        self.uninstall()
        self.assertEqual(self.snapshot(), before)

    @POSIX_ONLY
    def test_an_interrupted_install_is_fully_removable(self):
        self.uv = fake_uv(fail_on="venv")
        self.settings.write_bytes(AWKWARD.encode("utf-8"))
        before = self.snapshot()
        code, _, err = self.run_cli("install", "--yes", "--accept-license", "litellm")
        self.assertEqual(code, 1)
        self.assertIn("error", err)
        manifest = read_manifest(self.home)
        self.assertEqual((len(manifest.hooks), len(manifest.blocks), manifest.tools), (1, 1, ()))
        self.uninstall()
        self.assertEqual(self.snapshot(), before)

    @POSIX_ONLY
    def test_an_installed_gateway_is_reported_as_installed(self):
        self.install("--accept-license", "litellm")
        calls = len(self.uv.calls)
        for extra in ((), ("--accept-license", "litellm")):
            for argv in (("--dry-run",), ()):
                with self.subTest(extra=extra, argv=argv):
                    out = self.install(*argv, *extra)
                    self.assertIn(f"gateway: installed at {self.home / 'gateway'}", out)
                    self.assertNotIn("gateway: not installed", out)
                    self.assertNotIn("will create", out)
        self.assertEqual(len(self.uv.calls), calls)
        code, _, _ = self.run_cli("install", tty=True, answers=("",))  # the menu only
        self.assertEqual((code, len(self.asked)), (0, 1))

    @POSIX_ONLY
    @OFFERS_GATEWAY
    def test_the_dry_run_prints_no_license_once_consent_is_recorded(self):
        self.install("--accept-license", "litellm")
        shutil.rmtree(self.home / "gateway")  # consent stays in the manifest; the install would not ask again
        out = self.run_cli("install", "--dry-run", "--accept-license", "litellm")[1]
        self.assertIn("will create", out)
        self.assertNotIn("License:", out)

    @POSIX_ONLY
    def test_the_license_text_is_printed_before_the_flag_installs_anything(self):
        text = f"License: {load_bundled_registry()[0].license}"
        for tty in (False, True):
            with self.subTest(tty=tty):
                seen, fake = [], fake_uv()

                def run(command, *args, **kwargs):
                    seen.append(text in sys.stdout.getvalue())
                    return fake(command, *args, **kwargs)

                self.uv = run
                argv = ("install", "--accept-license", "litellm") + (() if tty else ("--yes",))
                code, out, err = self.run_cli(*argv, tty=tty, answers=("", "y") if tty else ())
                self.assertEqual(code, 0, err)
                self.assertTrue(seen and seen[0], out)
                self.assertEqual(out.count(text), 1)
                self.assertNotIn("Accept this license", " ".join(self.asked))
                self.uninstall()

    @POSIX_ONLY
    @OFFERS_GATEWAY
    def test_the_license_text_is_printed_before_the_interactive_license_question(self):
        text = f"License: {load_bundled_registry()[0].license}"
        code, out, err = self.run_cli("install", tty=True, answers=("1 2 3", "y", "n"))
        self.assertEqual(code, 0, err)
        self.assertIn(text, out)
        self.assertEqual(self.asked[-1], "Accept this license? [y/N] ")
        self.assertEqual(self.uv.calls, [])

    def test_no_license_text_when_the_gateway_is_not_offered(self):
        with mock.patch("notostack.setup_cli.GATEWAY_SUPPORTED", False):
            self.assertNotIn("License:", self.install("--accept-license", "litellm"))
        with OFFERS_GATEWAY:
            self.assertNotIn("License:", self.install())
            self.assertNotIn("License:", self.run_cli("install", "--dry-run")[1])

    @OFFERS_GATEWAY
    def test_the_dry_run_shows_the_license_text_and_records_nothing(self):
        spec = load_bundled_registry()[0]
        before = self.snapshot()
        code, out, err = self.run_cli("install", "--dry-run", "--accept-license", "litellm")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"Tool:    {spec.tool} {spec.pinned_version}", out)
        self.assertEqual(out.count(f"License: {spec.license}"), 1)
        self.assertIn(f"URL:     {spec.license_url}", out)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.home / "manifest.json").exists())
        self.assertEqual(self.uv.calls, [])

    def test_windows_skips_the_gateway(self):
        with mock.patch("notostack.setup_cli.GATEWAY_SUPPORTED", False):
            out = self.install("--accept-license", "litellm")
        self.assertIn("gateway: on Windows only in Docker", out)
        self.assertEqual(self.uv.calls, [])


class OnlyTests(Sandbox):
    def test_an_unknown_item_is_a_usage_error(self):
        before = self.snapshot()
        code, _, err = self.run_cli("install", "--yes", "--only", "nope")
        self.assertEqual((code, self.snapshot()), (2, before))
        self.assertIn("invalid choice", err)

    def test_only_hook_leaves_claude_md_and_the_gateway_alone(self):
        code, out, err = self.run_cli("install", "--dry-run", "--only", "hook")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("settings.json", out)
        for text in ("CLAUDE.md", "gateway", "--accept-license"):
            self.assertNotIn(text, out)

    def test_only_hook_writes_only_the_hook(self):
        self.run_cli("install", "--yes", "--only", "hook")
        self.assertFalse(self.rules.exists())
        manifest = read_manifest(self.home)
        self.assertEqual((len(manifest.hooks), manifest.blocks, manifest.tools), (1, (), ()))

    def test_only_rules_writes_only_the_claude_md_block(self):
        self.run_cli("install", "--yes", "--only", "rules")
        self.assertFalse(self.settings.exists())
        manifest = read_manifest(self.home)
        self.assertEqual((manifest.hooks, len(manifest.blocks), manifest.tools), ((), 1, ()))

    @OFFERS_GATEWAY
    def test_only_hook_interactively_asks_one_question(self):
        code, _, _ = self.run_cli("install", "--only", "hook", tty=True, answers=("n",))
        self.assertEqual((code, self.asked), (1, ["Apply all of the above? [y/N] "]))
        self.assertFalse(self.settings.exists())

    @OFFERS_GATEWAY
    def test_only_gateway_without_the_license_flag_says_how_to_install_it(self):
        self.claude.rmdir()
        code, out, err = self.run_cli("install", "--yes", "--only", "gateway")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("--accept-license litellm", out)
        self.assertEqual(self.uv.calls, [])

    @OFFERS_GATEWAY
    def test_only_gateway_is_offered_interactively_and_nothing_else_is_asked(self):
        self.run_cli("install", "--only", "gateway", tty=True, answers=("n",))
        self.assertEqual(self.asked, ["Apply all of the above? [y/N] "])
        self.assertFalse(self.settings.exists())

    @POSIX_ONLY
    @OFFERS_GATEWAY
    def test_only_gateway_with_the_license_installs_only_the_gateway(self):
        self.install("--only", "gateway", "--accept-license", "litellm")
        self.assertTrue((self.home / "gateway" / "venv").exists())
        self.assertFalse(self.settings.exists())
        manifest = read_manifest(self.home)
        self.assertEqual((manifest.hooks, manifest.blocks, len(manifest.tools)), ((), (), 1))

    @OFFERS_GATEWAY
    def test_repeated_only_flags_select_several_items(self):
        code, out, _ = self.run_cli("install", "--dry-run", "--only", "hook", "--only", "rules")
        self.assertEqual(code, 0)
        self.assertIn("CLAUDE.md", out)
        self.assertNotIn("gateway", out)

    @OFFERS_GATEWAY
    def test_naming_every_item_is_the_same_as_naming_none(self):
        plain = self.run_cli("install", "--dry-run", "--accept-license", "litellm")
        named = self.run_cli(
            "install", "--dry-run", "--accept-license", "litellm",
            "--only", "hook", "--only", "rules", "--only", "gateway", "--only", "handoff",
            "--only", "observer", "--only", "ponytail", "--only", "caveman",
        )
        self.assertEqual(named, plain)

    def test_help_says_what_yes_and_only_do_together(self):
        code, out, _ = self.run_cli("install", "--help")
        self.assertEqual(code, 0)
        self.assertIn("--only", out)
        self.assertIn("with --only, applies only those items", " ".join(out.split()))

    @OFFERS_GATEWAY
    def test_yes_with_only_applies_only_the_named_items(self):
        out = self.install("--only", "rules")
        self.assertIn("applied: rules", out)
        self.assertNotIn("applied: hook", out)
        self.assertFalse(self.settings.exists())


class SecretsTests(Sandbox):
    def store_one(self):
        self.install()
        set_secret(SecretStore(home=self.home, backend=self.backend), "openai.key", "sk-test-value")

    def test_uninstall_keeps_secrets_and_their_entries_by_default(self):
        self.store_one()
        out = self.uninstall()
        self.assertIn("openai.key", out)
        self.assertIn("--purge-secrets", out)
        self.assertEqual(len(self.backend.data), 1)
        manifest = read_manifest(self.home)
        self.assertEqual(([s.name for s in manifest.secrets], manifest.hooks, manifest.blocks), (["openai.key"], (), ()))

    def test_purge_needs_a_yes_or_an_answer(self):
        self.store_one()
        before = self.snapshot()
        code, _, err = self.run_cli("uninstall", "--purge-secrets")
        self.assertEqual((code, self.snapshot()), (1, before), err)

    def test_purge_lists_asks_once_and_deletes(self):
        self.store_one()
        code, out, _ = self.run_cli("uninstall", "--purge-secrets", tty=True, answers=("y",))
        self.assertEqual((code, len(self.asked), self.backend.data, self.home.exists()), (0, 1, {}, False))
        self.assertIn("openai.key", out)
        self.assertIn("openai.key", self.asked[0])

    def test_purge_with_yes(self):
        self.store_one()
        self.uninstall("--purge-secrets")
        self.assertEqual((self.backend.data, self.home.exists()), ({}, False))


if __name__ == "__main__":
    unittest.main()
