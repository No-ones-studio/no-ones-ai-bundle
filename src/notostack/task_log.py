"""One line for each task that notostack gave to a model or an agent, in ``<home>/tasks.jsonl``.

It holds what a task was like and how it went, never its text: the kind, the models, the tries, what the check said,
the size of the change, how it ended, and how long each step took.
"""

import statistics
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from notostack.hook_log import append_record, read_records
from notostack.ledger import warn_stderr
from notostack.transcripts import parse_timestamp

FILENAME = "tasks.jsonl"
HANDOVER, WORK, RUN = "handover", "work", "run"
PASSED, NOT_PASSED, NO_CHECK = "passed", "failed", "none"
APPLIED, NOT_APPLIED, PATCH, REPORTED, FINISHED = "applied", "not applied", "patch", "reported", "finished"
UNFINISHED, BROKEN, STOPPED = "not finished", "failed", "stopped"
GOOD_ENDS = (APPLIED, PATCH, REPORTED, FINISHED)
STEPS = ("working", "checking", "repairing", "reviewing", "waiting")
SLOWEST = 3


def check_word(is_good: bool | None) -> str:
    return {True: PASSED, False: NOT_PASSED, None: NO_CHECK}[is_good]


def patch_size(patch: Path) -> tuple[int, int]:
    """Lines added and removed. Of a file that is not text only its name is known."""
    try:
        lines = patch.read_bytes().split(b"\n")
    except OSError:
        return 0, 0
    added = removed = 0
    in_hunk = False
    for line in lines:
        if line.startswith((b"diff --git ", b"@@ ")):
            in_hunk = line.startswith(b"@@ ")
        elif in_hunk:
            added += line.startswith(b"+")
            removed += line.startswith(b"-")
    return added, removed


def write(home: Path, *, now: float, **facts: Any) -> None:
    """The task is over already, so a problem here only warns."""
    stamp = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")
    try:
        append_record(home, {"ts": stamp, **facts}, FILENAME)
    except OSError as exc:
        warn_stderr(f"the task was not recorded ({exc})")


@dataclass(frozen=True)
class TaskRow:
    kind: str
    agent: str
    model: str
    tasks: int
    ended_well: int
    check_passed: int
    check_failed: int
    tries: int
    repairs: int
    lines_changed: int
    median_seconds: float
    steps: Mapping[str, float]  # seconds in each step, of all the tasks together
    tokens: int | None  # None when one of them did not say
    cost_usd: float | None


@dataclass(frozen=True)
class SlowTask:
    ts: str
    agent: str
    model: str
    seconds: float
    end: str
    steps: Mapping[str, float]


def _number(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _steps(record: Mapping[str, Any]) -> dict[str, float]:
    found = record.get("steps")
    return {name: _number(found.get(name)) for name in STEPS} if isinstance(found, dict) else {}


def _total(records: Iterable[Mapping[str, Any]], name: str) -> int:
    return int(sum(_number(record.get(name)) for record in records))


def _sum_or_unknown(records: Iterable[Mapping[str, Any]], name: str) -> float | None:
    values = [record.get(name) for record in records]
    return None if any(value is None for value in values) else sum(_number(value) for value in values)


def _row(key: tuple[str, str, str], records: list[dict[str, Any]]) -> TaskRow:
    checks = [record.get("check") for record in records]
    steps = [_steps(record) for record in records]
    tokens = _sum_or_unknown(records, "tokens")
    return TaskRow(
        *key, tasks=len(records), ended_well=sum(record.get("end") in GOOD_ENDS for record in records),
        check_passed=checks.count(PASSED), check_failed=checks.count(NOT_PASSED), tries=_total(records, "tries"),
        repairs=_total(records, "repairs"), lines_changed=_total(records, "added") + _total(records, "removed"),
        median_seconds=statistics.median(_number(record.get("seconds")) for record in records),
        steps={name: sum(step.get(name, 0.0) for step in steps) for name in STEPS},
        tokens=None if tokens is None else int(tokens), cost_usd=_sum_or_unknown(records, "cost_usd"),
    )


def summary(home: Path, since: float, until: float) -> tuple[tuple[TaskRow, ...], tuple[SlowTask, ...], int]:
    """A row for each kind, agent and model; the slowest tasks; and how many lines could not be read."""
    found, skipped = read_records(home, FILENAME)
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    seen = []
    for record in found:
        moment = parse_timestamp(record.get("ts"))
        if moment is None or not since <= moment <= until:
            continue
        seen.append(record)
        key = tuple(str(record.get(name) or "unknown") for name in ("kind", "agent", "model"))
        groups.setdefault(key, []).append(record)
    slowest = sorted(seen, key=lambda record: -_number(record.get("seconds")))[:SLOWEST]
    return tuple(_row(key, groups[key]) for key in sorted(groups)), tuple(
        SlowTask(record["ts"], str(record.get("agent") or "unknown"), str(record.get("model") or "unknown"),
                 _number(record.get("seconds")), str(record.get("end") or "unknown"), _steps(record))
        for record in slowest), skipped
