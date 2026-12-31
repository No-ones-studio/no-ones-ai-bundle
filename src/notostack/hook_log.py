"""Decision log of the PreToolUse hook: one JSON line per Agent/Task decision in ``<home>/hook_log.jsonl``.

Records hold routing metadata only (ids, tool and task names, token estimate, tiers). Never the prompt.
"""

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from notostack.fileio import file_lock, replace_with_retry

LOG_FILENAME = "hook_log.jsonl"
ROTATED_FILENAME = LOG_FILENAME + ".1"
MAX_LOG_BYTES = 5 * 1024 * 1024
LOG_FILE_MODE = 0o600
SORTED_FIELD = "sorted"  # only in the records of sorting.py, which are about messages and not about subagents
LOCK_FILENAME = LOG_FILENAME + ".lock"
LOCK_TIMEOUT_SECONDS = 1.0  # the hook holds up Claude Code, so it waits only briefly
# ponytail: ceiling is one rotated file, so history is capped near 10 MB. Longer history needs a real log store.


def _too_big(path: Path) -> bool:
    try:
        return path.stat().st_size > MAX_LOG_BYTES
    except FileNotFoundError:
        return False


def _rotate(home: Path, name: str) -> None:
    """Move a full log to ``.1``. The size is read again under the lock, because another hook may have just
    rotated. A log that cannot be rotated now (busy lock, file open on Windows) stays, and the next call tries."""
    path = home / name
    try:
        with file_lock(home / (name + ".lock"), timeout=LOCK_TIMEOUT_SECONDS):
            if _too_big(path):
                replace_with_retry(str(path), home / (name + ".1"))
    except OSError:
        pass


def append_record(home: Path, record: Mapping[str, Any], name: str = LOG_FILENAME) -> None:
    """Append one line. Rotates to ``.1`` first when the current file is over the ceiling."""
    path = home / name
    if _too_big(path):
        _rotate(home, name)
    line = json.dumps(dict(record), ensure_ascii=False) + "\n"
    # Never creates the home: open fails when it is missing. A new file is 0600; a broader one is tightened.
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, LOG_FILE_MODE)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        if os.name != "nt" and os.fstat(fd).st_mode & ~LOG_FILE_MODE & 0o777:
            os.fchmod(fd, LOG_FILE_MODE)
        handle.write(line)


def _parse_lines(path: Path) -> tuple[list[dict[str, Any]], int]:
    records: list[dict[str, Any]] = []
    skipped = 0
    try:
        handle = path.open(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return records, skipped
    with handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                skipped += 1
                continue
            if isinstance(value, dict):
                records.append(value)
            else:
                skipped += 1
    return records, skipped


def read_records(home: Path, name: str = LOG_FILENAME) -> tuple[tuple[dict[str, Any], ...], int]:
    """Records from the rotated file, then the current one, and how many lines were skipped. Read-only."""
    old, old_skipped = _parse_lines(home / (name + ".1"))
    current, current_skipped = _parse_lines(home / name)
    return tuple(old + current), old_skipped + current_skipped
