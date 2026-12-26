"""Reads Claude Code transcripts for ``notostack report``: API responses with their token counts. Read-only.

Main sessions are ``projects/<project>/<session>.jsonl``. Subagents are
``projects/<project>/<session>/subagents/agent-*.jsonl`` with a sibling ``.meta.json`` that names the
``toolUseId`` of the Agent call. Each file is streamed line by line. Unparseable lines are counted, not fatal.
"""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from notostack.prices import TokenCounts

PROJECTS_DIRNAME = "projects"
SUBAGENT_DIRNAME = "subagents"
META_SUFFIX = ".meta.json"
ASSISTANT_TYPE = "assistant"
MAIN = "main"
SUBAGENT = "subagent"
UNKNOWN_MODEL = "unknown"
UTC_SUFFIX = "Z"
FIVE_MINUTE_FIELD = "ephemeral_5m_input_tokens"
ONE_HOUR_FIELD = "ephemeral_1h_input_tokens"

DedupeKey = tuple[str, str] | None
Item = tuple[DedupeKey, "Response"]


@dataclass(frozen=True)
class Response:
    origin: str  # MAIN or SUBAGENT
    model: str
    timestamp: float | None  # epoch seconds; None when the line has no readable timestamp
    counts: TokenCounts
    tool_use_id: str | None = None  # subagents only, from the sibling meta file


@dataclass(frozen=True)
class ScanResult:
    responses: tuple[Response, ...]
    files: int
    skipped_lines: int
    duplicates: int
    meta_errors: int  # subagent files whose meta file is missing or unreadable


@dataclass(frozen=True)
class _FileScan:
    items: tuple[Item, ...]
    skipped_lines: int
    meta_error: bool


def parse_timestamp(value: Any) -> float | None:
    """ISO 8601 text to epoch seconds. A naive time is read as UTC. Anything else is None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith(UTC_SUFFIX):
        text = text[: -len(UTC_SUFFIX)] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def _count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return 0
    return int(value)


def usage_counts(usage: Any) -> TokenCounts:
    if not isinstance(usage, dict):
        return TokenCounts()
    split = usage.get("cache_creation")
    if isinstance(split, dict) and (FIVE_MINUTE_FIELD in split or ONE_HOUR_FIELD in split):
        write_5m, write_1h = _count(split.get(FIVE_MINUTE_FIELD)), _count(split.get(ONE_HOUR_FIELD))
    else:  # no TTL split: the total is treated as 5-minute writes
        write_5m, write_1h = _count(usage.get("cache_creation_input_tokens")), 0
    return TokenCounts(
        input=_count(usage.get("input_tokens")),
        output=_count(usage.get("output_tokens")),
        cache_write_5m=write_5m,
        cache_write_1h=write_1h,
        cache_read=_count(usage.get("cache_read_input_tokens")),
    )


def model_name(message: dict[str, Any]) -> str:
    model = message.get("model")
    return model if isinstance(model, str) and model else UNKNOWN_MODEL


def _item(record: dict[str, Any], origin: str, tool_use_id: str | None) -> Item | None:
    if record.get("type") != ASSISTANT_TYPE:
        return None
    message = record.get("message") if isinstance(record.get("message"), dict) else {}
    message_id, request_id = message.get("id"), record.get("requestId")
    key = (message_id, request_id) if isinstance(message_id, str) and isinstance(request_id, str) else None
    response = Response(
        origin=origin,
        model=model_name(message),
        timestamp=parse_timestamp(record.get("timestamp")),
        counts=usage_counts(message.get("usage")),
        tool_use_id=tool_use_id,
    )
    return key, response


def _meta_tool_use_id(transcript: Path) -> tuple[str | None, bool]:
    """The toolUseId from the sibling meta file, and whether that file was missing or unusable."""
    meta_path = transcript.with_name(transcript.stem + META_SUFFIX)
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, True
    tool_use_id = meta.get("toolUseId") if isinstance(meta, dict) else None
    if isinstance(tool_use_id, str) and tool_use_id:
        return tool_use_id, False
    return None, True


def _scan_file(path: Path) -> _FileScan:
    is_subagent = path.parent.name == SUBAGENT_DIRNAME
    origin = SUBAGENT if is_subagent else MAIN
    tool_use_id, meta_error = _meta_tool_use_id(path) if is_subagent else (None, False)
    items: list[Item] = []
    skipped = 0
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                skipped += 1
                continue
            if not isinstance(value, dict):
                skipped += 1
                continue
            item = _item(value, origin, tool_use_id)
            if item is not None:
                items.append(item)
    return _FileScan(tuple(items), skipped, meta_error)


def _dedupe(items: Iterable[Item]) -> tuple[tuple[Response, ...], int]:
    """One copy of each (message id, request id): the one with the most output tokens, in case a Claude Code
    version writes partial counts on earlier lines. Responses without both ids are never merged."""
    index: dict[tuple[str, str], int] = {}
    kept: list[Response] = []
    duplicates = 0
    for key, response in items:
        if key is None:
            kept.append(response)
        elif key in index:
            duplicates += 1
            if response.counts.output > kept[index[key]].counts.output:
                kept[index[key]] = response
        else:
            index[key] = len(kept)
            kept.append(response)
    return tuple(kept), duplicates


def transcript_paths(claude_dir: Path) -> tuple[Path, ...]:
    root = claude_dir / PROJECTS_DIRNAME
    if not root.is_dir():
        return ()
    return tuple(sorted(root.rglob("*.jsonl")))


def scan_transcripts(claude_dir: Path) -> ScanResult:
    paths = transcript_paths(claude_dir)
    scans = [_scan_file(path) for path in paths]
    responses, duplicates = _dedupe(item for scan in scans for item in scan.items)
    return ScanResult(
        responses=responses,
        files=len(paths),
        skipped_lines=sum(scan.skipped_lines for scan in scans),
        duplicates=duplicates,
        meta_errors=sum(scan.meta_error for scan in scans),
    )
