"""Claude Code PreToolUse hook: holds Claude's own edits back until Hermes has done a large job.

sorting.py calls ``begin`` when it finds a large piece of work in the user's message (setting `hand-over`: force). From
then on Claude cannot edit files of the project in this session, until `notostack delegate --to hermes` has ended, well or
badly, or the user writes again. The hook also asks Claude to give the work of its own subagents to Hermes (setting
`agents-to-hermes`): the first call with a task is refused with that advice, the same call again goes through. This is a reminder that Claude cannot overlook, not a lock against a hostile agent. It
runs before every command and edit, so it imports little and asks nobody. Any fault of its own lets the edit through.
"""

import hashlib
import json
import os
import re
import shutil
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

EVENT = "PreToolUse"
DIRNAME, LOCK_FILENAME = "handovers", "handovers.lock"
EDITS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
SHELLS = ("Bash", "PowerShell")
AGENTS = ("Agent", "Task")
GENERAL_AGENTS = (None, "", "general-purpose", "Explore")  # the others have instructions of their own, or this conversation
TOLD_SUFFIX = ".agents"
REPORT_SUFFIX = ".report"
FIX_SECONDS = 1800  # so long after a report, the first edit of Claude is asked to go to Hermes
AFTER_FAILURE_SECONDS = 1800  # so long Claude's subagents work without a question
SESSION_ENV = "CLAUDE_CODE_SESSION_ID"  # Claude Code gives it to the commands it runs
START_SECONDS = 30  # a handover that has not begun by then was refused, or failed at once
SPARE_SECONDS = 120  # after the time limit of the handover, for one that was killed
KEPT_SECONDS = 86_400
READS = frozenset(("cat", "cd", "cut", "diff", "du", "echo", "false", "file", "find", "grep", "head", "jq", "ls", "pwd", "rg", "sleep",
                   "sort", "stat", "tail", "tree", "true", "uniq", "wc", "which"))
NOTOSTACK_READS = frozenset(("doctor", "gateway status", "help", "ledger show", "models", "report", "secret list", "settings", "version"))
GIT_READS = frozenset(("blame", "diff", "grep", "log", "ls-files", "show", "status"))
HANDOVER = re.compile(r"\bnotostack\s+delegate\b")
QUIET = re.compile(r"\d?>>?\s*(?:/dev/null|&\d)")
WHY = """[notostack] The user has set that Hermes does large jobs, and this message holds one, so {what} waits for Hermes. Hand the
work over now: `notostack delegate --to hermes --apply "TASK"`, with run_in_background: true. As soon as that command
has ended, well or badly, you can edit again. Do not look for a way around this. If Hermes cannot do the job, tell the user why in one
sentence and stop: the user's next message lifts this."""
AGENT_WHY = """[notostack] Give this to Hermes instead: it works on free and local models and does not use the Claude quota.
`notostack delegate --to hermes "TASK"` reads and reports; add `--apply` when it shall change files. Run it with
run_in_background: true, one command for each part, all parts at once, and leave --model out. Hermes sees the files of the
repository but not this conversation, and has no web access{shell}. If this task needs one of those, or is a quick look
at a few files, start the same subagent again with the same prompt: it then goes through."""


FIX_WHY = """[notostack] Hermes reported just now and you are about to edit. If this edit fixes something it found, hand the fix
to Hermes instead, which does not use the Claude quota: `notostack delegate --to hermes --apply "Fix these: ..."`, with
run_in_background: true. If the edit is your own work, or Hermes cannot do it, make the same edit again: it then goes through."""


def _path(home: Path, session: Any) -> Path | None:
    return home / DIRNAME / session if isinstance(session, str) and re.fullmatch(r"[\w-]{1,100}", session) else None


def _read(path: Path) -> dict[str, Any] | None:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else None
    except (OSError, ValueError):
        return None


def _change(path: Path, change: Callable[[dict[str, Any]], dict[str, Any] | None]) -> None:
    """One change at a time, because parts of a job can end together. None: the hold ends."""
    from notostack.fileio import atomic_write_text, file_lock  # only here: most calls of the hook write nothing

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with file_lock(path.parent.parent / LOCK_FILENAME):
        before = _read(path) or {}
        after = change(before)
        if after is None:
            path.unlink(missing_ok=True)
        elif after != before:
            atomic_write_text(path, json.dumps(after))


def begin(home: Path, session: Any, project: Path, now: float) -> bool:
    """From now on this session's edits in the project wait. False when that cannot be."""
    path = _path(home, session)
    if path is None:
        return False
    if path.parent.is_dir():
        for old in path.parent.iterdir():
            if now - old.stat().st_mtime > KEPT_SECONDS:
                old.unlink(missing_ok=True)
    _change(path, lambda _: {"project": os.path.realpath(project), "until": now + KEPT_SECONDS})
    return True


def end(home: Path, session: Any) -> None:
    path = _path(home, session)
    if path is not None:
        path.unlink(missing_ok=True)


def started(home: Path, session: Any, part: str, seconds: float, now: float) -> None:
    """Hermes is at work on this part, for so long at most."""
    path = _path(home, session)
    if path and path.exists():
        _change(path, lambda state: {**state, "until": now, "running": {
            **state.get("running", {}), part: now + seconds + SPARE_SECONDS}} if state else None)


def ended(home: Path, session: Any, part: str, now: float) -> None:
    """The hold ends with the last part that is at work."""
    def change(state: dict[str, Any]) -> dict[str, Any] | None:
        running = {name: until for name, until in state.get("running", {}).items() if name != part and until > now}
        return {**state, "running": running} if running else None

    path = _path(home, session)
    if path and path.exists():
        _change(path, change)


def _told(home: Path, session: Any) -> Path | None:
    path = _path(home, session)
    return path.with_name(path.name + TOLD_SUFFIX) if path else None


def failed(home: Path, session: Any, now: float) -> None:
    """A handover went wrong, so Claude may use its own subagents for a while."""
    path = _told(home, session)
    if path:
        _change(path, lambda state: {**state, "failed_at": now})


def reported(home: Path, session: Any, project: Path, now: float) -> None:
    """Hermes read and reported, and changed nothing: what it found is its own to fix."""
    path = _path(home, session)
    if path:
        from notostack.free_tier import project_root

        _change(path.with_name(path.name + REPORT_SUFFIX),
                lambda _: {"project": os.path.realpath(project_root(project)), "until": now + FIX_SECONDS})


def _fix_advice(home: Path, payload: dict[str, Any], given: dict[str, Any], now: float) -> str | None:
    """Once after a report: the edit that would follow it goes to Hermes."""
    path = _path(home, payload.get("session_id"))
    if path is None or payload.get("tool_name") not in EDITS:
        return None
    path = path.with_name(path.name + REPORT_SUFFIX)
    state = _read(path)
    if state is None:
        return None
    if now > state["until"]:
        path.unlink(missing_ok=True)
        return None
    if _waits(payload.get("tool_name"), given, state["project"], payload.get("cwd")) is None or not _can_hand_over(home, payload.get("cwd")):
        return None
    path.unlink(missing_ok=True)
    return FIX_WHY


def _agent_advice(home: Path, payload: dict[str, Any], given: dict[str, Any], now: float) -> str | None:
    """Why Claude shall not start this subagent, or None. Imports here: this runs for few calls."""
    from notostack.claude_adapter import STARTED_ENV

    path, task = _told(home, payload.get("session_id")), given.get("prompt")
    if (path is None or not isinstance(task, str) or given.get("subagent_type") not in GENERAL_AGENTS
            or os.environ.get("NOTOSTACK_DELEGATED") or os.environ.get(STARTED_ENV)):
        return None
    name = hashlib.sha256(" ".join(task.split()).encode()).hexdigest()[:16]
    state = _read(path) or {}
    if name in state.get("told", ()) or now - state.get("failed_at", 0) < AFTER_FAILURE_SECONDS or not _can_hand_over(home, payload.get("cwd")):
        return None
    _change(path, lambda state: {**state, "told": [*state.get("told", ()), name]})
    return AGENT_WHY.format(shell="" if "--shell" in task else " and no shell")


def _can_hand_over(home: Path, cwd: Any) -> bool:
    """Whether Hermes and a model that may work in this project are there. The gateway is not started for this."""
    from notostack import gateway
    from notostack.agents import AGENTS as TOOLS
    from notostack.agents import HERMES
    from notostack.free_tier import project_root
    from notostack.settings import OFF, read
    from notostack.sorting import pick_model

    settings = read(home)
    return (isinstance(cwd, str) and settings["agents-to-hermes"] and settings["hand-over"] != OFF
            and bool(shutil.which(TOOLS[HERMES].command)) and (project_root(Path(cwd)) / ".git").exists()
            and pick_model(home, Path(cwd)) is not None and gateway.status(home).healthy)


def is_alone(home: Path, session: Any, part: str) -> bool:
    """Whether no other part of the job is at work."""
    path = _path(home, session)
    state = _read(path) if path else None
    return not state or not set(state.get("running", {})) - {part}


def _only_reads(command: str) -> bool:
    text = QUIET.sub("", command)
    if any(sign in text for sign in (">", "`", "$(", "<<", " -exec", " -delete", " -ok", " -fprint", " --output")):
        return False
    for part in re.split(r"[;&|\n]+", text):
        words = part.split()
        if words and not (words[0] in READS or words[0] == "git" and len(words) > 1 and words[1] in GIT_READS
                          or words[0] == "notostack" and _notostack_only_reads(words[1:])):
            return False
    return True


def _notostack_only_reads(words: list[str]) -> bool:
    names = " ".join(word for word in words if not word.startswith("-"))
    return "--check" not in words and (names in NOTOSTACK_READS or "--help" in words)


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
    if payload.get("tool_name") in AGENTS and isinstance(given, dict):
        advice = _agent_advice(home, payload, given, now)
        return _refusal(advice) if advice else None
    if state is None and isinstance(given, dict):
        advice = _fix_advice(home, payload, given, now)
        return _refusal(advice) if advice else None
    if state is None or not isinstance(given, dict):
        return None
    if now > max([state["until"], *state.get("running", {}).values()]):
        path.unlink(missing_ok=True)
        return None
    if payload.get("tool_name") in SHELLS and HANDOVER.search(str(given.get("command"))):
        _change(path, lambda state: {**state, "until": now + START_SECONDS})  # `delegate` itself makes it longer
        return None
    what = _waits(payload.get("tool_name"), given, state["project"], payload.get("cwd"))
    return _refusal(WHY.format(what=what)) if what else None


def _refusal(why: str) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": EVENT, "permissionDecision": "deny", "permissionDecisionReason": why}}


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
