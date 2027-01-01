"""Hostile commands in the sandbox. They run for real, where Bubblewrap works."""
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from notostack import delegate, sandbox
from notostack.agent_models import HERMES_PLUGIN
from notostack.delegate import Snapshot, _git
from notostack.joining import Copy
from notostack.settings import save
from test_delegate import DelegateSandbox

REAL_RUN = delegate._run

try:
    sandbox.require()
    WHY_NOT = ""
except sandbox.SandboxError as exc:
    WHY_NOT = str(exc)


@unittest.skipIf(WHY_NOT, WHY_NOT)
class SandboxTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path.home() / ".cache" if (Path.home() / ".cache").is_dir() else None)
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.copy, self.outside = self.base / "copy", self.base / "project"
        self.copy.mkdir()
        self.outside.mkdir()
        (self.outside / "secret").write_text("hunter2")

    def run_inside(self, script, env=None, **more):
        env = {"PATH": os.environ["PATH"], **(env or {})}
        done = subprocess.run(sandbox.wrap(["/bin/sh", "-c", script], self.copy, env, writable=(self.copy,), **more), env=env,
                              capture_output=True, text=True, timeout=30)
        return done.returncode, done.stdout + done.stderr

    def test_the_copy_can_be_changed_and_nothing_else_seen_or_written(self):
        self.assertEqual(self.run_inside("echo hi > made && cat made"), (0, "hi\n"))
        (self.copy / "link").symlink_to(self.outside / "secret")
        for script in (f"cat {self.outside}/secret", "cat link", "cat ../project/secret", "cat ~/.ssh/* ~/.bashrc ~/.notostack/*", "ls /run/user /var/run/docker.sock",
                       "echo x > /etc/x", "echo x > /usr/x", f"kill -9 {os.getpid()}", "cat /proc/%d/environ" % os.getpid()):
            with self.subTest(script):
                code, out = self.run_inside(script)
                self.assertNotEqual(code, 0, out)
                self.assertNotIn("hunter2", out)
        self.run_inside(f"mkdir -p {self.outside}; echo x > {self.outside}/new; rm -rf {self.outside}")
        self.assertEqual([path.name for path in self.outside.iterdir()], ["secret"])

    def test_gits_own_file_in_the_copy_cannot_be_changed(self):
        (self.copy / ".git").write_text("gitdir: x")
        for script in ("echo y > .git", "rm -f .git", "mv .git other"):
            self.assertNotEqual(self.run_inside(script)[0], 0)
        self.assertEqual((self.copy / ".git").read_text(), "gitdir: x")

    def test_keys_of_the_environment_stay_outside(self):
        env = sandbox.clean_env({"OPENAI_API_KEY": "a", "GH_TOKEN": "b", "SSH_AUTH_SOCK": "c", "DB_PASSWORD": "d", "LANG": "C", "PATH": "/bin",
                                 "CLAUDE_CODE_USER_EMAIL": "a@example.invalid", "CLAUDE_CODE_ACCOUNT_UUID": "f",
                                 "DATABASE_URL": "postgres://app:hunter2@db/prod", "MYSQL_PWD": "e", "PWD_OF": "gh" + "p_" + "q7Zt9KfL2m" * 4})
        self.assertEqual(env, {"LANG": "C", "PATH": "/bin"})

    def test_only_the_gateway_can_be_reached(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"answer " * 50_000)

            def log_message(self, *args):
                pass

        servers = [http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) for _ in range(2)]
        for server in servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        allowed, other = (server.server_port for server in servers)
        ask = f"""import sys, urllib.request
for _ in range(3):
    print(len(urllib.request.urlopen('http://127.0.0.1:{allowed}', timeout=9).read()))
try:
    urllib.request.urlopen('http://127.0.0.1:{other}', timeout=3)
except OSError:
    print('closed')
sys.exit(5)"""
        python = os.path.realpath(sys.executable)
        env = {"PATH": "/usr/bin:/bin"}
        with sandbox.Gateway(allowed) as way:
            call = sandbox.wrap(way.command(python, [python, "-I", "-c", ask]), self.copy, env, writable=(self.copy,),
                                readable=(way.folder, Path(python).parents[1]))
            done = subprocess.run(call, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual((done.returncode, done.stdout.split()), (5, ["350000"] * 3 + ["closed"]), done.stderr)
        self.assertFalse(way.folder.exists())

    def test_a_check_in_a_boxed_copy_sees_only_the_copy(self):
        for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "one"]):
            _git(self.outside, *args)
        commit = _git(self.outside, "rev-parse", "HEAD").decode().strip()
        worktree = self.base / "tree"
        _git(self.outside, "worktree", "add", "--detach", "--quiet", str(worktree), commit)
        copy = Copy("n", worktree, (worktree / ".git").read_bytes(), Snapshot(self.outside, commit, ()), worktree, self.base / "p", True)
        check = f"test -n \"$NOTOSTACK_PORT\" && touch \"$TMPDIR/x\" && ! cat {self.outside}/secret && test -z \"$MY_TOKEN\""
        with mock.patch.dict(os.environ, {"MY_TOKEN": "x"}):
            self.assertEqual(copy.check(check, self.outside, 60)[0], True)
        self.assertEqual(copy.check("exit 3", self.outside, 60)[0], False)

    def test_an_active_virtual_environment_comes_whole(self):
        (self.outside / ".venv" / "bin").mkdir(parents=True)
        (self.outside / ".venv" / "pyvenv.cfg").write_text("x")
        (self.outside / ".venv" / "lib").write_text("packages")
        path = {"PATH": f"{self.outside}/.venv/bin:{os.environ['PATH']}"}
        self.assertEqual(self.run_inside(f"cat {self.outside}/.venv/lib", path), (0, "packages"))
        self.assertNotEqual(self.run_inside(f"cat {self.outside}/secret", path)[0], 0)


class WithoutBubblewrapTests(unittest.TestCase):
    def test_a_missing_program_is_an_error_and_not_a_run_without_a_sandbox(self):
        with mock.patch("notostack.sandbox.shutil.which", return_value=None), self.assertRaisesRegex(sandbox.SandboxError, "not installed"):
            sandbox.require()


STAND_IN = """import json, os, pathlib, sys, urllib.request
args, home = sys.argv[1:], pathlib.Path(os.environ["HERMES_HOME"])
pathlib.Path(args[args.index("--usage-file") + 1]).write_text(json.dumps({"model": "m", "total_tokens": 9, "api_calls": 1}))
(home / "state.db").touch()
pathlib.Path("made.txt").write_text("made\\n")
def can(what):
    try:
        what()
        return True
    except OSError:
        return False
base = "http://127.0.0.1:%s"
print(json.dumps({
    "gateway": urllib.request.urlopen(base % os.environ["TEST_PORT"], timeout=9).read().decode(), "key": os.environ["NOTOSTACK_SANDBOX_KEY"],
    "token": os.environ.get("MY_TOKEN"), "project": can(lambda: os.listdir(os.environ["TEST_PROJECT"])),
    "home": can(lambda: os.listdir(pathlib.Path.home() / ".notostack" / "gateway")), "git": can(lambda: open(".git", "a")),
}))
"""


@unittest.skipIf(WHY_NOT, WHY_NOT)
class HandoverTests(DelegateSandbox):
    """``notostack delegate`` with the setting on, and a program in the place of Hermes."""

    def test_an_agent_in_the_sandbox_has_its_copy_and_the_gateway_and_nothing_else(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"yes")

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        plugin = self.root / "h" / HERMES_PLUGIN / "__init__.py"
        plugin.parent.mkdir(parents=True)
        plugin.write_text("# NOTOSTACK_SANDBOX_KEY")
        self.home.mkdir(exist_ok=True)
        save(self.home, {"sandbox": True})
        routed = mock.Mock(id="loc", tier="local", limits=None)
        python = os.path.realpath(sys.executable)
        env = {"HERMES_HOME": str(self.root / "h"), "MY_TOKEN": "x", "TEST_PORT": str(server.server_port), "TEST_PROJECT": str(self.repo)}
        with mock.patch.dict(os.environ, env), \
                mock.patch("notostack.delegate._run", REAL_RUN), mock.patch("notostack.delegate._helper", lambda *_: None), \
                mock.patch("notostack.delegate._separate_hermes", lambda: [python, "-I", "-c", STAND_IN]), \
                mock.patch.object(delegate._Worker, "_take", lambda *_: (routed, lambda: None)), \
                mock.patch("notostack.delegate._count", lambda *_: None), \
                mock.patch.object(delegate._Worker, "_box", lambda worker: delegate.Box(worker.copy, worker.usage, server.server_port, "k")):
            code, out, err = self.delegate("--write", "look")
        self.assertEqual(code, 0, err)
        said = json.loads(next(line for line in out.splitlines() if line.startswith("{")))
        self.assertEqual(said, {"gateway": "yes", "key": "k", "token": None, "project": False, "home": False, "git": False})
        self.assertIn("made.txt", out)
        self.assertFalse((self.repo / "made.txt").exists())
