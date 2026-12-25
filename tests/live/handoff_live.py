"""Drive the real Claude Code terminal app through an idle handoff, against a stand-in API on this machine.

No login, no key and no model: ANTHROPIC_BASE_URL points at the server below. Everything happens in a throwaway
home. Needs `claude` and `notostack` on PATH, and pexpect (Linux, macOS) or pywinpty (Windows).
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

IDLE_MINUTES = 0.15
KEY = "sk-ant-stand-in-0000000000000000000000000000"
NOTE = "docs/handoffs/2026-01-01-0000-live-check.md"
SEEN = []
ANSI = re.compile(r"\x1b(\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(\x07|\x1b\\)|[@-Z\\-_=>78])")


class Api(BaseHTTPRequestHandler):
    project = None

    def log_message(self, *args):
        pass

    def reply(self, body, kind="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply(b"{}")

    do_HEAD = do_GET

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if "messages" not in data or "count_tokens" in self.path:
            return self.reply(b'{"input_tokens": 10}')
        messages = data["messages"]
        tools = [tool.get("name") for tool in data.get("tools", [])]
        last = json.dumps(messages[-1])
        if "Write" in tools:
            SEEN.append(messages)
        call = "Write" in tools and "Write one markdown file" in last and "tool_result" not in last
        events = [("message_start", {"message": {
            "id": "msg_1", "type": "message", "role": "assistant", "model": data["model"], "content": [],
            "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 50, "output_tokens": 1}}})]
        if call:
            given = json.dumps({"file_path": str(self.project / NOTE), "content": "# Goal\nlive check\n"})
            events += [("content_block_start", {"index": 0, "content_block": {
                "type": "tool_use", "id": "toolu_1", "name": "Write", "input": {}}}),
                ("content_block_delta", {"index": 0, "delta": {"type": "input_json_delta", "partial_json": given}})]
        else:
            events += [("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}),
                       ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": "STANDIN-ANSWER"}})]
        events += [("content_block_stop", {"index": 0}),
                   ("message_delta", {"delta": {"stop_reason": "tool_use" if call else "end_turn",
                                                "stop_sequence": None}, "usage": {"output_tokens": 5}}),
                   ("message_stop", {})]
        self.reply("".join(f"event: {name}\ndata: {json.dumps({'type': name, **body})}\n\n"
                           for name, body in events).encode(), "text/event-stream")


class Terminal:
    def __init__(self, command, cwd, env):
        self.text = ""
        if os.name == "nt":
            from winpty import PtyProcess
            self.process = PtyProcess.spawn(command, cwd=str(cwd), env=env, dimensions=(50, 160))
            read = lambda: self.process.read(4096)
        else:
            import pexpect
            self.process = pexpect.spawn(command[0], command[1:], cwd=str(cwd), env=env, dimensions=(50, 160),
                                         encoding="utf-8", codec_errors="replace")
            read = lambda: self.process.read_nonblocking(4096, timeout=None)

        def pump():
            try:
                while True:
                    self.text += read()
            except Exception:
                pass

        threading.Thread(target=pump, daemon=True).start()

    def shown(self):
        return ANSI.sub("", self.text)

    def write(self, text):
        self.process.write(text) if os.name == "nt" else self.process.send(text)

    def say(self, text):
        self.write(text)
        time.sleep(1)
        self.write("\r")


def main(is_restarted):
    """``is_restarted``: stop Claude Code after the clear and resume the new session, as the desktop app does."""
    SEEN.clear()
    sys.stdout.reconfigure(errors="replace")
    root = Path(tempfile.mkdtemp(prefix="handoff-live-")).resolve()
    claude, project = root / ".claude", root / "project"
    claude.mkdir()
    project.mkdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith(("CLAUDE", "ANTHROPIC"))}
    env.update(HOME=str(root), USERPROFILE=str(root), CLAUDE_CONFIG_DIR=str(claude), NOTOSTACK_HOME=str(root / ".notostack"),
               TERM="xterm-256color", DISABLE_AUTOUPDATER="1")
    install = ["notostack", "install", "--yes", "--only", "handoff", "--accept-license", "auto-handoff"]
    subprocess.run([shutil.which(install[0]), *install[1:]], env=env, check=True)
    settings = claude / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    data.setdefault("pluginConfigs", {})["auto-handoff@notostack"] = {"options": {"minutes": IDLE_MINUTES}}
    settings.write_text(json.dumps(data, indent=2), encoding="utf-8")
    state = {"hasCompletedOnboarding": True, "theme": "dark",
             "customApiKeyResponses": {"approved": [KEY[-20:]], "rejected": []},
             "projects": {str(p): {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}
                          for p in (project, project.as_posix())}}
    for path in (claude / ".claude.json", root / ".claude.json"):
        old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        path.write_text(json.dumps({**old, **state}), encoding="utf-8")

    Api.project = project
    server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env.update(ANTHROPIC_BASE_URL=f"http://127.0.0.1:{server.server_address[1]}", ANTHROPIC_API_KEY=KEY,
               NO_PROXY="127.0.0.1", no_proxy="127.0.0.1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
    terminal = Terminal([shutil.which("claude"), "--permission-mode", "acceptEdits"], project, env)

    def wait(what, is_done, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if is_done():
                print(f"ok: {what}", flush=True)
                return
            time.sleep(0.2)
        print(terminal.shown()[-6000:])
        print(json.dumps(SEEN[-1:])[-3000:])
        sys.exit(f"FAILED: {what}")

    try:
        time.sleep(8)
        terminal.say("FIRST-PROMPT")
        wait("the first prompt was answered", lambda: "STANDIN-ANSWER" in terminal.shown(), 60)
        wait("the idle timer wrote the handoff", (project / NOTE).is_file, 90)
        wait("a new session was started", lambda: "newsession" in re.sub(r"\s", "", terminal.shown()), 60)
        before = len(SEEN)
        time.sleep(2)
        if is_restarted:
            terminal.process.terminate(force=True)
            sessions = sorted((claude / "projects").rglob("*.jsonl"), key=lambda path: path.stat().st_mtime)
            terminal = Terminal([shutil.which("claude"), "--resume", sessions[-1].stem], project, env)
            time.sleep(8)
        terminal.say("SECOND-PROMPT")
        wait("the next prompt was sent", lambda: any(
            "SECOND-PROMPT" in json.dumps(messages) for messages in SEEN[before:]), 60)
        sent = json.dumps(next(m for m in SEEN[before:] if "SECOND-PROMPT" in json.dumps(m)))
        if "FIRST-PROMPT" in sent or "This session continues earlier work" not in sent or "live-check.md" not in sent:
            sys.exit(f"FAILED: the new session does not start from the handoff: {sent[-3000:]}")
        print("ok: it starts from the handoff, without the old conversation")
    finally:
        terminal.process.terminate(force=True)
        server.shutdown()


for restarted in (False, True):
    print(f"-- the session is {'stopped and resumed' if restarted else 'left open'} --", flush=True)
    main(restarted)
