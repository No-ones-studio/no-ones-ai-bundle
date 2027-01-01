"""Claude Code SessionStart and Stop hooks: short notes between sessions, in a folder of Markdown files (an Obsidian vault).

When Claude ends a turn, the start of its last answer becomes the session's note: about twelve lines, written without a model.
A new session in the same project gets the list of the last notes, one line each, and reads the one it needs instead of
the code or an old conversation. Only in projects of `notostack add`, and keys are taken out. Everything here fails open.
"""

import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from notostack.claude_adapter import STARTED_ENV
from notostack.delegate import RUNNING_ENV
from notostack.fileio import atomic_write_text, file_lock, make_private_dir
from notostack.free_tier import project_root
from notostack.hook_handler import HOME_FLAG, VAULT_EVENTS as EVENTS
from notostack.paths import notostack_home
from notostack.private import redact
from notostack.project import read_projects
from notostack.settings import read

START_EVENT, STOP_EVENT = EVENTS
NEW_SESSIONS = ("startup", "clear")  # the others bring their own context along
DIRNAME, INDEX, LOCK_FILENAME = "vault", "index.md", "vault.lock"
MAX_LINES, MAX_CHARS, TITLE_CHARS = 12, 2_000, 90
MIN_CHARS = 80  # a shorter answer, such as "You're welcome", does not take the place of a note
LISTED = 10
HEAD_LINES = 200  # of a conversation's file: its first message is near the top
NOTE = """---
agent: claude-code
when: {when}
confirmed: no
---
# {title}

{text}
"""
START = """[notostack] The last sessions in this project, newest first. When the user's message goes on with one of them, read its note \
first (about twelve lines): it replaces reading the code again to find out where things stand. Otherwise read none. A note says \
how things were then, as the agent saw it. They are in {folder}:
{lines}"""


def folder(home: Path, root: Path) -> Path:
    """The project's own folder in the vault. Two projects can have the same name."""
    name = re.sub(r"[^\w.-]+", "-", root.name).strip("-.") or "project"
    return home / DIRNAME / f"{name}-{hashlib.sha256(str(root).encode()).hexdigest()[:6]}"


def short(text: str) -> str:
    """The first lines of an answer, without empty lines and code blocks."""
    lines = [line.rstrip() for line in re.sub(r"```.*?(?:```|\Z)", "", text, flags=re.DOTALL).splitlines() if line.strip()]
    kept = "\n".join(lines[:MAX_LINES])
    is_cut = len(lines) > MAX_LINES or len(kept) > MAX_CHARS
    return kept[:MAX_CHARS].rstrip() + (" ..." if is_cut else "")


def first_message(transcript: Any) -> str:
    """What the user first asked for, from Claude Code's file of the conversation."""
    try:
        with open(transcript, encoding="utf-8", errors="replace") as file:
            for _, line in zip(range(HEAD_LINES), file):
                record = json.loads(line)
                content = (record.get("message") or {}).get("content") if record.get("type") == "user" else None
                if isinstance(content, list):
                    content = " ".join(item["text"] for item in content if item.get("type") == "text")
                if isinstance(content, str) and content.strip() and not record.get("isMeta") and not content.lstrip().startswith("<"):
                    return content
    except (OSError, TypeError, ValueError, AttributeError, KeyError):
        pass
    return ""


def _title(path: Path) -> str:
    return next((line[2:].strip() for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("# ")), path.stem)


def index(where: Path) -> str:
    """One line for each of the last notes, newest first. Obsidian shows the names as links."""
    notes = sorted((path for path in where.glob("*.md") if path.name != INDEX), key=lambda path: path.stat().st_mtime, reverse=True)
    return "\n".join(f"- {datetime.fromtimestamp(path.stat().st_mtime):%Y-%m-%d %H:%M} [[{path.stem}]] {_title(path)}" for path in notes[:LISTED])


def write(home: Path, root: Path, session: str, title: str, text: str, now: float) -> Path:
    """The note of this session, one for all its turns, and the index."""
    where = folder(home, root)
    make_private_dir(where)
    with file_lock(home / LOCK_FILENAME):
        when = datetime.fromtimestamp(now).astimezone()
        path = next(where.glob(f"*-{session[:8]}.md"), where / f"{when:%Y-%m-%d}-{session[:8]}.md")
        title = " ".join(redact(title).split())
        title = title if len(title) <= TITLE_CHARS else title[:TITLE_CHARS].rstrip() + " ..."
        atomic_write_text(path, NOTE.format(when=when.isoformat(timespec="minutes"), title=title or "Untitled", text=short(redact(text))))
        atomic_write_text(where / INDEX, index(where) + "\n")
    return path


def respond(payload: Any, home: Path, now: float) -> dict[str, Any] | None:
    if not isinstance(payload, dict) or os.environ.get(RUNNING_ENV) or os.environ.get(STARTED_ENV):
        return None  # a helper's session is part of another one
    event, cwd, session = (payload.get(name) for name in ("hook_event_name", "cwd", "session_id"))
    if not isinstance(cwd, str) or not isinstance(session, str) or not re.fullmatch(r"[\w-]{8,100}", session):
        return None
    root = project_root(Path(cwd))
    if str(root) not in read_projects(home) or not read(home)["session-notes"]:
        return None
    if event == START_EVENT and payload.get("source") in NEW_SESSIONS:
        where = folder(home, root)
        lines = index(where) if where.is_dir() else ""
        return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": START.format(folder=where, lines=lines)}} if lines else None
    answer = payload.get("last_assistant_message")
    if event == STOP_EVENT and isinstance(answer, str) and len(answer.strip()) >= MIN_CHARS and not payload.get("background_tasks"):
        write(home, root, session, first_message(payload.get("transcript_path")), answer, now)
    return None


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        home = Path(args[args.index(HOME_FLAG) + 1]) if HOME_FLAG in args else notostack_home()
        output = respond(json.loads(sys.stdin.buffer.read().decode("utf-8")), home, time.time())
        if output is not None:
            sys.stdout.write(json.dumps(output))
    except Exception:  # noqa: BLE001 - fail open by design
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
