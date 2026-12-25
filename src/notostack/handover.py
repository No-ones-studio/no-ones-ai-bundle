"""Claude Code PreToolUse hook: holds Claude's own edits back until Hermes has done a large job.

sorting.py calls ``begin`` when it finds a large piece of work in the user's message (setting `hand-over`: force). From
then on Claude cannot edit files of the project in this session, until `notostack delegate --to hermes` has ended, well or
badly, or the user writes again. This is a reminder that Claude cannot overlook, not a lock against a hostile agent. It
runs before every command and edit, so it imports little and asks nobody. Any fault of its own lets the edit through.
"""

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

EVENT = "PreToolUse"
DIRNAME = "handovers"
EDITS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
SHELLS = ("Bash", "PowerShell")
SESSION_ENV = "CLAUDE_CODE_SESSION_ID"  # Claude Code gives it to the commands it runs
START_SECONDS = 30  # a handover that has not begun by then was refused, or failed at once
SPARE_SECONDS = 120  # after the time limit of the handover, for one that was killed
KEPT_SECONDS = 86_400
READS = frozenset(("cat", "cd", "cut", "diff", "du", "echo", "false", "file", "find", "grep", "head", "jq", "ls", "pwd", "rg", "sleep",
                   "sort", "stat", "tail", "tree", "true", "uniq", "wc", "which"))
GIT_READS = frozenset(("blame", "diff", "grep", "log", "ls-files", "show", "status"))
HANDOVER = re.compile(r"\bnotostack\s+delegate\b")
QUIET = re.compile(r"\d?>>?\s*(?:/dev/null|&\d)")
WHY = """[notostack] The user has set that Hermes does large jobs, and this message holds one, so {what} waits for Hermes. Hand the
work over now: `notostack delegate --to hermes --apply "TASK"`, with a 10 minute timeout. As soon as that command has ended,
well or badly, you can edit again. Do not look for a way around this. If Hermes cannot do the job, tell the user why in one
sentence and stop: the user's next message lifts this."""


def _path(home: Path, session: Any) -> Path | None:
    return home / DIRNAME / session if isinstance(session, str) and re.fullmatch(r"[\w-]{1,100}", session) else None


def _read(path: Path) -> dict[str, Any] | None:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else None
    except (OSError, ValueError):
        return None


def _write(path: Path, state: dict[str, Any]) -> None:
    from notostack.fileio import atomic_write_text  # only here: most calls of the hook write nothing

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(state))


def begin(home: Path, session: Any, project: Path, now: float) -> bool:
    """From now on this session's edits in the project wait. False when that cannot be."""
    path = _path(home, session)
    if path is None:
        return False
    if path.parent.is_dir():
        for old in path.parent.iterdir():
            if now - old.stat().st_mtime > KEPT_SECONDS:
                old.unlink(missing_ok=True)
    _write(path, {"project": os.path.realpath(project), "until": now + KEPT_SECONDS})
    return True


def end(home: Path, session: Any) -> None:
    path = _path(home, session)
    if path is not None:
        path.unlink(missing_ok=True)


def started(home: Path, session: Any, seconds: float, now: float) -> None:
    """Hermes is at work, for this long at most."""
    path = _path(home, session)
    state = _read(path) if path else None
    if state:
        _write(path, {**state, "until": now + seconds + SPARE_SECONDS})


def _only_reads(command: str) -> bool:
    text = QUIET.sub("", command)
    if any(sign in text for sign in (">", "`", "$(", "<<", " -exec", " -delete", " -ok", " -fprint", " --output")):
        return False
    for part in re.split(r"[;&|\n]+", text):
        words = part.split()
        if words and not (words[0] in READS or words[0] == "git" and len(words) > 1 and words[1] in GIT_READS):
            return False
    return True


def _waits(tool: Any, given: dict[str, Any], project: str, cwd: Any) -> str | None:
    """What has to wait for Hermes, in words, or None."""
    if tool in EDITS:
        path = given.get("file_path") or given.get("notebook_path")
        if not isinstance(path, str):
            return None
        full = os.path.realpath(os.path.join(cwd if isinstance(cwd, str) else project, path))
        return "this edit" if full.startswith(project + os.sep) else None
    command = given.get("command")
    return "this command" if tool in SHELLS and isinstance(command, str) and not _only_reads(command) else None


def respond(payload: Any, home: Path, now: float) -> dict[str, Any] | None:
    if not isinstance(payload, dict) or payload.get("hook_event_name") != EVENT:
        return None
    path, given = _path(home, payload.get("session_id")), payload.get("tool_input")
    state = _read(path) if path else None
    if state is None or not isinstance(given, dict):
        return None
    if now > state["until"]:
        path.unlink(missing_ok=True)
        return None
    if payload.get("tool_name") in SHELLS and HANDOVER.search(str(given.get("command"))):
        _write(path, {**state, "until": now + START_SECONDS})  # `delegate` itself makes it longer
        return None
    what = _waits(payload.get("tool_name"), given, state["project"], payload.get("cwd"))
    return {"hookSpecificOutput": {"hookEventName": EVENT, "permissionDecision": "deny",
                                   "permissionDecisionReason": WHY.format(what=what)}} if what else None


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        output = respond(json.loads(sys.stdin.buffer.read().decode("utf-8")), Path(args[args.index("--home") + 1]), time.time())
        if output is not None:
            sys.stdout.write(json.dumps(output))
    except Exception:  # noqa: BLE001 - fail open by design
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
