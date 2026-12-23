"""ccusage: install with a stub download, and the report with output recorded from the real 20.1.3."""

import hashlib
import http.client
import io
import json
import os
import platform
import sys
import tarfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from notostack import ccusage
from notostack.cli import Context, main
from notostack.manifest import read_manifest
from notostack.registry import find_tool, load_bundled_registry
from test_agents import AgentSandbox

NOW = 1_798_070_400.0  # 2026-12-24T00:00:00Z
LICENSE = ("--accept-license", "ccusage")
# Recorded from ccusage 20.1.3 (2026-12-24) on made-up logs, with keys the report does not read left out.
CODEX = {
    "daily": [{"costUSD": 0.0028, "date": "2026-12-23", "models": {
        "gpt-5": {"cacheCreationTokens": 0, "cacheReadTokens": 400, "inputTokens": 600, "outputTokens": 200},
    }}, {"costUSD": 0.0028, "date": "2026-12-24", "models": {
        "gpt-5": {"cacheCreationTokens": 0, "cacheReadTokens": 400, "inputTokens": 600, "outputTokens": 200},
    }}],
    "totals": {"costUSD": 0.0056, "totalTokens": 2400},
}
HERMES = {
    "daily": [{"date": "2026-12-23", "modelBreakdowns": [
        {"cacheCreationTokens": 40, "cacheReadTokens": 300, "cost": 0.00624, "inputTokens": 1000,
         "modelName": "claude-sonnet-4-5", "outputTokens": 200},
        {"cacheCreationTokens": 0, "cacheReadTokens": 0, "cost": 0.0, "inputTokens": 500, "missingPricing": True,
         "modelName": "mystery-9", "outputTokens": 100},
    ], "totalCost": 0.00624}],
    "totals": {"totalCost": 0.00624, "unpricedModels": ["mystery-9"]},
}


def package(name="ccusage.exe" if os.name == "nt" else "ccusage", content=b"#!binary"):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for member, data in ((f"package/bin/{name}", content), ("package/LICENSE", b"MIT")):
            info = tarfile.TarInfo(member)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


class CcusageSandbox(AgentSandbox):
    def setUp(self):
        super().setUp()
        self.archive, self.urls, self.runs = package(), [], []
        self.outputs = {"codex": json.dumps(CODEX), "hermes": json.dumps(HERMES)}
        digest = hashlib.sha512(self.archive).hexdigest()
        patch = mock.patch.dict(ccusage.CHECKSUMS, {ccusage.target(): digest})
        patch.start()
        self.addCleanup(patch.stop)

    def context(self, tty=False, answers=()):
        def fetch(url):
            self.urls.append(url)
            return self.archive

        def run(argv, env, cwd):
            self.runs.append((argv, env, cwd))
            output = self.outputs[argv[1]]
            if isinstance(output, Exception):
                raise output
            return output

        base = super().context(tty, answers)
        return Context(**{**base.__dict__, "fetch": fetch, "ccusage_run": run, "epoch": lambda: NOW})

    def report(self, *argv):
        code, out, err = self.run_cli("report", "--days", "1", *argv)
        self.assertEqual(code, 0, err)
        return out


class InstallTests(CcusageSandbox):
    def test_round_trip(self):
        self.with_codex("mine\n")
        before = self.snapshot()
        out = self.install("--agent", "codex", *LICENSE)
        self.assertIn("License: MIT", out)
        self.assertRegex(self.urls[0], r"^https://registry\.npmjs\.org/@ccusage/ccusage-\S+-20\.1\.3\.tgz$")
        self.assertEqual(ccusage.binary(self.home).read_bytes(), b"#!binary")
        self.assertEqual((self.home / "ccusage" / "LICENSE").read_bytes(), b"MIT")
        if os.name != "nt":
            self.assertEqual(ccusage.binary(self.home).stat().st_mode & 0o777, 0o700)
        self.assertIn("ccusage: installed at", self.install("--agent", "codex", *LICENSE))
        self.assertEqual(len(self.urls), 1)
        self.uninstall()
        self.assertEqual(self.snapshot(), before)

    def test_it_is_never_installed_without_its_license(self):
        self.with_codex()
        self.assertIn("--accept-license ccusage", self.install("--agent", "codex"))
        code, _, _ = self.run_cli("install", "--only", "ccusage", tty=True, answers=("y", "n"))
        self.assertEqual((code, self.urls), (1, []))

    def test_claude_code_alone_never_hears_of_it(self):
        self.assertNotIn("ccusage", self.install())
        self.assertNotIn("ccusage", self.run_cli("install", tty=True, answers=("",))[1])

    def test_a_download_with_another_checksum_installs_nothing(self):
        self.archive += b"x"
        code, _, err = self.run_cli("install", "--yes", "--only", "ccusage", *LICENSE)
        self.assertEqual(code, 1)
        self.assertIn("SHA-512", err)
        self.assertFalse(self.home.exists())

    def test_a_package_without_the_binary_is_an_error(self):
        self.archive = package(name="other")
        with mock.patch.dict(ccusage.CHECKSUMS, {ccusage.target(): hashlib.sha512(self.archive).hexdigest()}):
            code, _, err = self.run_cli("install", "--yes", "--only", "ccusage", *LICENSE)
        self.assertEqual((code, self.home.exists()), (1, False))
        self.assertIn("expected files", err)

    def test_an_unknown_platform_is_an_error(self):
        with mock.patch.object(platform, "machine", return_value="riscv64"):
            code, _, err = self.run_cli("install", "--yes", "--only", "ccusage", *LICENSE)
        self.assertEqual(code, 1)
        self.assertIn("riscv64", err)

    def test_a_new_pinned_version_asks_again_and_replaces_the_old_entry(self):
        self.install("--only", "ccusage", *LICENSE)
        spec = find_tool(load_bundled_registry(), "ccusage")
        newer = type(spec)(**{**spec.__dict__, "pinned_version": "99.0.0"})
        self.assertFalse(ccusage.is_installed(self.home, newer.pinned_version))
        with redirect_stdout(io.StringIO()):
            done = ccusage.install(self.home, newer, accepted=frozenset({"ccusage"}), ask=None, write=print,
                                   clock=self.context().clock, fetch=lambda url: self.archive)
        self.assertTrue(done)
        self.assertEqual([t.pinned_version for t in read_manifest(self.home).tools], ["99.0.0"])

    def test_every_checksum_is_a_sha512(self):
        for value in ccusage.CHECKSUMS.values():
            self.assertRegex(value, r"^[0-9a-f]{128}$")


class ReportTests(CcusageSandbox):
    def test_without_ccusage_the_report_does_not_change(self):
        self.with_codex()
        self.assertNotIn("agents", json.loads(self.report("--json")))
        self.assertNotIn("ccusage", self.report())
        self.assertEqual(self.runs, [])

    def test_both_agents_are_read_offline_with_telemetry_off(self):
        self.with_codex()
        self.with_hermes()
        self.install("--only", "ccusage", *LICENSE)
        with mock.patch.dict(os.environ, {"CCUSAGE_OFFLINE": "0", "SECRET_KEY": "x"}):
            data = json.loads(self.report("--json"))["agents"]
        self.assertEqual([row["agent"] for row in data], ["codex", "hermes"])
        self.assertEqual(data[0]["models"], [
            {"model": "gpt-5", "input": 1200, "output": 400, "cache_write": 0, "cache_read": 800}])
        self.assertEqual((data[0]["cost_usd"], data[1]["cost_usd"]), (0.0056, None))  # mystery-9 has no price
        for argv, env, cwd in self.runs:
            self.assertIn("--offline", argv)
            self.assertEqual(argv[argv.index("--since") + 1], "2026-12-23")
            self.assertEqual((env["CCUSAGE_TELEMETRY_DISABLED"], env["DO_NOT_TRACK"]), ("1", "1"))
            self.assertNotIn("SECRET_KEY", env)
            self.assertTrue(Path(env["XDG_CONFIG_HOME"]).is_relative_to(self.home))
            self.assertEqual(Path(argv[argv.index("--config") + 1]).read_text(encoding="utf-8"), "{}\n")
        self.assertEqual(self.runs[0][1]["CODEX_HOME"], str(self.codex))
        self.assertEqual(self.runs[1][1]["HERMES_HOME"], str(self.hermes))

    def test_the_text_report_names_the_agents_and_the_limits(self):
        self.with_codex()
        self.with_hermes()
        self.install("--only", "ccusage", *LICENSE)
        out = self.report()
        self.assertRegex(out, r"codex +total +1,200 +400 +0 +800 +0\.0056")
        self.assertIn("hermes: no price for mystery-9", out)
        self.assertRegex(out, r"hermes +total .* unknown")
        self.assertIn("experimental", out)

    def test_a_failure_is_a_warning_and_the_rest_of_the_report_stays(self):
        self.with_codex()
        self.with_hermes()
        self.install("--only", "ccusage", *LICENSE)
        for broken in (ccusage.CcusageError("exit 2: boom"), "not json", "[]", '{"daily": [{}], "totals": {}}'):
            with self.subTest(broken=broken):
                self.outputs["codex"] = broken
                out = self.report()
                self.assertIn("warning: codex:", out)
                self.assertIn("claude-sonnet-4-5", out)
                self.assertIn("notostack ledger", out)

    def test_no_other_agent_on_the_machine(self):
        self.install("--only", "ccusage", *LICENSE)
        self.assertIn("neither Codex CLI nor Hermes", self.report())


class RunTests(unittest.TestCase):
    def test_a_broken_download_is_an_error(self):
        for broken in (OSError("no network"), http.client.IncompleteRead(b"")):
            with self.subTest(broken=broken), mock.patch("urllib.request.urlopen", side_effect=broken):
                with self.assertRaisesRegex(ccusage.CcusageError, "cannot download"):
                    ccusage.download("https://example.invalid/x")
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(b"data")):
            self.assertEqual(ccusage.download("https://example.invalid/x"), b"data")

    def test_a_process_that_fails_or_does_not_start_is_an_error(self):
        script = "import os,sys; print(os.environ['A']); sys.exit(int(os.environ['A']))"
        self.assertEqual(ccusage.run_report([sys.executable, "-c", script], {**os.environ, "A": "0"}, Path.cwd()), "0\n")
        with self.assertRaisesRegex(ccusage.CcusageError, "exit 3"):
            ccusage.run_report([sys.executable, "-c", script], {**os.environ, "A": "3"}, Path.cwd())
        with self.assertRaises(ccusage.CcusageError):
            ccusage.run_report([str(Path.cwd() / "no-such-program")], {}, Path.cwd())


if __name__ == "__main__":
    unittest.main()
