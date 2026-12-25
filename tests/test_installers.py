import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from notostack import __version__

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL_SH = REPO_ROOT / "install.sh"
INSTALL_PS1 = REPO_ROOT / "install.ps1"
IS_WINDOWS = os.name == "nt"
PS_TIMEOUT_SECONDS = 30


def _isolated_env(home: Path, extra_path: str = "") -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["NOTOSTACK_HOME"] = str(home / ".notostack-test")
    if extra_path:
        env["PATH"] = extra_path + os.pathsep + env.get("PATH", "")
    return env


def _write_fake_tool(bin_dir: Path, name: str, marker: Path) -> None:
    script = bin_dir / name
    script.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)


def _write_uv_stub_sh(bin_dir: Path, marker: Path, list_stdout: str, list_stderr: str, list_status: int) -> None:
    script = bin_dir / "uv"
    script.write_text(
        "#!/bin/sh\n"
        'case "$1 $2" in\n'
        f'  "tool list") printf \'%s\' "{list_stdout}"; printf \'%s\' "{list_stderr}" >&2; exit {list_status} ;;\n'
        f'  "tool uninstall") touch \'{marker}\'; exit 0 ;;\n'
        "esac\n"
        'case "$1" in --version) echo "uv 0.0.0"; exit 0 ;; esac\n'
        "exit 0\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)


def _write_uv_stub_cmd(bin_dir: Path, marker: Path, list_stderr: str, list_status: int) -> None:
    (bin_dir / "uv.cmd").write_text(
        "@echo off\r\n"
        'if "%1"=="--version" (echo uv 0.0.0& exit /b 0)\r\n'
        f'if "%1"=="tool" if "%2"=="list" (echo {list_stderr} 1>&2& exit /b {list_status})\r\n'
        f'if "%1"=="tool" if "%2"=="uninstall" (echo called> "{marker}"& exit /b 0)\r\n'
        "exit /b 0\r\n",
        encoding="ascii",
    )


@unittest.skipIf(IS_WINDOWS, "POSIX installer")
class InstallShTests(unittest.TestCase):
    def test_syntax_is_valid_posix_sh(self):
        result = subprocess.run(["sh", "-n", str(INSTALL_SH)], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_dry_run_prints_plan_and_creates_no_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            result = subprocess.run(
                ["sh", str(INSTALL_SH), "--dry-run"],
                cwd=REPO_ROOT,
                env=_isolated_env(home),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Plan:", result.stdout)
            self.assertIn("Dry run: nothing was changed.", result.stdout)
            self.assertEqual(list(home.iterdir()), [])

    def test_dry_run_never_calls_curl_or_wget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            marker = root / "network-called"
            _write_fake_tool(bin_dir, "curl", marker)
            _write_fake_tool(bin_dir, "wget", marker)
            result = subprocess.run(
                ["sh", str(INSTALL_SH), "--dry-run"],
                cwd=REPO_ROOT,
                env=_isolated_env(root / "home", extra_path=str(bin_dir)),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(marker.exists(), "dry run must not reach the network")

    def test_uninstall_dry_run_prints_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                ["sh", str(INSTALL_SH), "--uninstall", "--dry-run"],
                cwd=REPO_ROOT,
                env=_isolated_env(Path(tmp)),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("uv tool uninstall notostack", result.stdout)

    def _run_uninstall_with_stub(self, list_stdout, list_stderr, list_status):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            marker = root / "uninstall-called"
            _write_uv_stub_sh(bin_dir, marker, list_stdout, list_stderr, list_status)
            result = subprocess.run(
                ["sh", str(INSTALL_SH), "--uninstall", "--yes"],
                cwd=REPO_ROOT,
                env=_isolated_env(root / "home", extra_path=str(bin_dir)),
                capture_output=True,
                text=True,
                check=False,
            )
            return result, marker.exists()

    def test_uninstall_with_no_tools_installed_exits_zero_without_uninstalling(self):
        result, uninstall_called = self._run_uninstall_with_stub("", "error: No tools installed\n", 1)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("notostack is not installed", result.stdout)
        self.assertFalse(uninstall_called)

    def test_uninstall_with_only_other_tools_reports_not_installed(self):
        result, uninstall_called = self._run_uninstall_with_stub("ruff v0.1.0\n- ruff\n", "", 0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("notostack is not installed", result.stdout)
        self.assertFalse(uninstall_called)

    def test_uninstall_runs_uv_uninstall_when_notostack_is_listed(self):
        result, uninstall_called = self._run_uninstall_with_stub("notostack v0.1.0\n- notostack\n", "", 0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("uv was left in place", result.stdout)
        self.assertTrue(uninstall_called)

    def _plan(self, *args):
        with tempfile.TemporaryDirectory() as tmp:
            return subprocess.run(
                ["sh", str(INSTALL_SH), "--dry-run", *args], cwd=REPO_ROOT, env=_isolated_env(Path(tmp)),
                capture_output=True, text=True, check=False,
            )

    def test_install_plan_has_the_next_step_and_no_claude_edit(self):
        result = self._plan()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("notostack install --dry-run", result.stdout)
        self.assertIn("do not edit ~/.claude", result.stdout)

    def test_the_secrets_extra_is_installed_unless_it_is_refused(self):
        self.assertNotIn("[secrets]", self._plan("--no-secrets").stdout)
        for flags in ((), ("--secrets",)):
            self.assertRegex(self._plan(*flags).stdout, r"notostack\[secrets\] @ file://")

    def test_secrets_flag_refuses_a_source_that_cannot_be_a_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**_isolated_env(Path(tmp)), "NOTOSTACK_SOURCE": "/tmp/a#b"}
            result = subprocess.run(
                ["sh", str(INSTALL_SH), "--dry-run", "--secrets"], cwd=REPO_ROOT, env=env,
                capture_output=True, text=True, check=False,
            )
        self.assertEqual(result.returncode, 1)
        self.assertIn("--secrets cannot use", result.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            env = {**_isolated_env(Path(tmp)), "NOTOSTACK_SOURCE": "/tmp/a#b"}
            result = subprocess.run(["sh", str(INSTALL_SH), "--dry-run"], cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False)
        self.assertIn('"/tmp/a#b"', result.stdout)

    def _uninstall_order(self, notostack_exit):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir, tool_bin, log = root / "bin", root / "toolbin", root / "log"
            bin_dir.mkdir()
            tool_bin.mkdir()
            uv = bin_dir / "uv"
            uv.write_text(
                "#!/bin/sh\n"
                f'case "$1 $2" in\n  "tool list") echo "notostack v0"; exit 0 ;;\n'
                f'  "tool dir") echo "{tool_bin}"; exit 0 ;;\n'
                f'  "tool uninstall") echo "uv tool uninstall" >> "{log}"; exit 0 ;;\nesac\nexit 0\n',
                encoding="utf-8",
            )
            fake = tool_bin / "notostack"
            fake.write_text(f'#!/bin/sh\necho "notostack $*" >> "{log}"\nexit {notostack_exit}\n', encoding="utf-8")
            for script in (uv, fake):
                script.chmod(script.stat().st_mode | stat.S_IXUSR)
            result = subprocess.run(
                ["sh", str(INSTALL_SH), "--uninstall", "--yes"], cwd=REPO_ROOT,
                env=_isolated_env(root / "home", extra_path=str(bin_dir)), capture_output=True, text=True, check=False,
            )
            return result, log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def test_uninstall_runs_notostack_uninstall_before_the_tool_is_removed(self):
        result, calls = self._uninstall_order(0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["notostack uninstall --yes", "uv tool uninstall"])

    def test_a_failed_notostack_uninstall_leaves_the_tool_in_place(self):
        result, calls = self._uninstall_order(1)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls, ["notostack uninstall --yes"])
        self.assertIn("left in place", result.stderr)

    def test_unknown_option_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                ["sh", str(INSTALL_SH), "--bogus"],
                cwd=REPO_ROOT,
                env=_isolated_env(Path(tmp)),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("unknown option", result.stderr)

    @unittest.skipIf(shutil.which("shellcheck") is None, "shellcheck is not installed")
    def test_shellcheck_passes_when_installed(self):
        result = subprocess.run(["shellcheck", str(INSTALL_SH)], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


def _run_in_terminal(command, cwd, env, answers):
    """Run a shell command whose controlling terminal is a pty, and type the answers into it."""
    import pty

    pid, terminal = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        os.execvpe("sh", ["sh", "-c", command], env)
    os.write(terminal, answers.encode())
    output = b""
    while True:
        try:
            chunk = os.read(terminal, 4096)
        except OSError:  # Linux reports the closed terminal as an error, macOS as an empty read
            break
        if not chunk:
            break
        output += chunk
    os.close(terminal)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), output.decode()


@unittest.skipIf(IS_WINDOWS, "POSIX installer")
class StandaloneAndOfferTests(unittest.TestCase):
    """The script away from its clone, and the offer to go on with `notostack install`. uv and notostack are stubs."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.log = self.root / "log"
        bin_dir, tool_bin = self.root / "bin", self.root / "toolbin"
        self.elsewhere = self.root / "else where"
        for path in (bin_dir, tool_bin, self.elsewhere, self.root / "home"):
            path.mkdir()
        self.env = _isolated_env(self.root / "home", extra_path=str(bin_dir))
        self._stub(bin_dir / "uv", f'[ "$1 $2" = "tool dir" ] && echo "{tool_bin}"\n'
                                   f'[ "$1 $2" = "tool install" ] && echo "uv: $4" >> "{self.log}"\nexit 0\n')
        self._stub(tool_bin / "notostack", f'[ -t 0 ] && t=terminal || t=no-terminal\n'
                                           f'echo "notostack $* $t" >> "{self.log}"\n[ "$1" != "$FAILS" ]\n')

    def _stub(self, path, body):
        path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        path.chmod(0o755)

    def calls(self):
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def alone(self):
        return shutil.copy(INSTALL_SH, self.elsewhere / "get.sh")

    def plan(self, command, **env):
        return subprocess.run(["sh", "-c", command], cwd=self.elsewhere, env={**self.env, **env}, input="",
                              capture_output=True, text=True, check=False)

    def test_the_pinned_release_is_this_version_in_both_scripts(self):
        for path, pattern in ((INSTALL_SH, r"^RELEASE_TAG=(\S+)$"), (INSTALL_PS1, r"^\$ReleaseTag = '(\S+)'$")):
            found = re.search(pattern, path.read_text(encoding="utf-8"), re.M)
            self.assertEqual(found.group(1), f"v{__version__}", path.name)

    def test_alone_it_plans_the_pinned_release_and_in_a_clone_the_clone(self):
        self.alone()
        url = f"archive/refs/tags/v{__version__}.tar.gz"
        self.assertIn(f'"notostack[secrets] @ https://github.com/No-ones-studio/no-ones-ai-bundle/{url}"',
                      self.plan("sh get.sh --dry-run").stdout)
        self.assertIn('"notostack @ https://', self.plan("sh get.sh --dry-run --no-secrets").stdout)
        self.assertIn(f"file://{REPO_ROOT}", self.plan(f"sh '{INSTALL_SH}' --dry-run").stdout)
        self.assertIn("file:///x", self.plan("sh get.sh --dry-run", NOTOSTACK_SOURCE="/x").stdout)

    def test_piped_it_never_takes_the_current_directory_as_the_source(self):
        (self.elsewhere / "pyproject.toml").write_text('name = "notostack"\n', encoding="utf-8")
        result = self.plan(f"cat '{INSTALL_SH}' | sh -s -- --dry-run")
        self.assertIn("archive/refs/tags/", result.stdout)

    def test_yes_never_offers_the_setup(self):
        code, output = _run_in_terminal(f"sh '{INSTALL_SH}' --yes", self.elsewhere, self.env, "")
        self.assertEqual(code, 0, output)
        self.assertNotIn("Set up your coding agents", output)
        self.assertEqual(self.calls()[1:], ["notostack doctor terminal"])

    def test_a_yes_goes_on_into_the_setup(self):
        code, output = _run_in_terminal(f"sh '{INSTALL_SH}'", self.elsewhere, self.env, "y\ny\n")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.calls()[-1], "notostack install terminal")
        self.assertNotIn("next:", output)

    def test_piped_it_reads_the_answers_from_the_terminal(self):
        code, output = _run_in_terminal(f"cat '{INSTALL_SH}' | sh", self.elsewhere, self.env, "y\ny\n")
        self.assertEqual(code, 0, output)
        self.assertIn("uv: notostack[secrets] @ https://", self.calls()[0])
        self.assertEqual(self.calls()[-1], "notostack install terminal")

    def test_a_no_and_a_setup_that_fails_both_leave_the_tool_and_name_the_next_step(self):
        for answers, fails in (("y\nn\n", ""), ("y\ny\n", "install")):
            with self.subTest(answers=answers):
                code, output = _run_in_terminal(
                    f"sh '{INSTALL_SH}'", self.elsewhere, {**self.env, "FAILS": fails}, answers)
                self.assertEqual(code, 0, output)
                self.assertIn("next: notostack install --dry-run", output)

    def test_without_a_terminal_an_answer_on_stdin_still_installs_and_nothing_is_offered(self):
        result = subprocess.run(["sh", str(INSTALL_SH)], cwd=self.elsewhere, env=self.env, input="y\ny\n",
                                capture_output=True, text=True, check=False, start_new_session=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls()[1:], ["notostack doctor no-terminal"])

    def test_piped_without_a_terminal_it_declines(self):
        result = subprocess.run(["sh"], cwd=self.elsewhere, env=self.env, input=INSTALL_SH.read_text(encoding="utf-8"),
                                capture_output=True, text=True, check=False, start_new_session=True)
        self.assertEqual((result.returncode, self.calls()), (1, []), result.stdout)


@unittest.skipUnless(IS_WINDOWS, "Windows PowerShell installer")
class InstallPs1Tests(unittest.TestCase):
    def test_dry_run_prints_plan_and_creates_no_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            result = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(INSTALL_PS1),
                    "-DryRun",
                ],
                cwd=REPO_ROOT,
                env=_isolated_env(home),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Plan:", result.stdout)
            self.assertIn("Dry run: nothing was changed.", result.stdout)
            entries = {entry.name for entry in home.iterdir()}
            self.assertNotIn(".local", entries)
            self.assertNotIn(".notostack", entries)
            self.assertFalse(Path(_isolated_env(home)["NOTOSTACK_HOME"]).exists())

    def test_plan_has_the_next_step_and_the_secrets_extra(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(INSTALL_PS1),
                 "-DryRun"],
                cwd=REPO_ROOT, env=_isolated_env(Path(tmp)), capture_output=True, text=True, check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("notostack install --dry-run", result.stdout)
        self.assertRegex(result.stdout, r"notostack\[secrets\] @ file:///")

    def test_redirected_stdin_without_yes_exits_one_without_prompting(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.devnull, "rb") as devnull:
                result = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(INSTALL_PS1)],
                    cwd=REPO_ROOT,
                    env=_isolated_env(Path(tmp)),
                    stdin=devnull,
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=PS_TIMEOUT_SECONDS,
                )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("non-interactive: pass -Yes to continue", result.stdout + result.stderr)

    def test_uninstall_with_no_tools_installed_exits_zero_without_uninstalling(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            marker = root / "uninstall-called"
            _write_uv_stub_cmd(bin_dir, marker, "error: No tools installed", 1)
            result = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(INSTALL_PS1),
                    "-Uninstall",
                    "-Yes",
                ],
                cwd=REPO_ROOT,
                env=_isolated_env(root / "home", extra_path=str(bin_dir)),
                capture_output=True,
                text=True,
                check=False,
                timeout=PS_TIMEOUT_SECONDS,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("notostack is not installed", result.stdout)
            self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
