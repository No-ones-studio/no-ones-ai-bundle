"""``notostack report --session``: what each message of one Claude Code session cost at list price. Read-only.

A token read again from the cache costs a small part of a new one, so token totals alone mislead. The start of a
session (system prompt, tools, rules, plugins, connectors and the first message) is shown apart, because it is paid
for once when it is written to the cache and again, cheaply, with every later request.
"""

import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from notostack.prices import PriceTable, TokenCounts, load_prices, response_cost
from notostack.report import _cost, _sum_counts
from notostack.report_render import _money, _round_floats, _table
from notostack.transcripts import (
    MAIN, PROJECTS_DIRNAME, SUBAGENT_DIRNAME, Item, Response, _dedupe, _item, _scan_file,
)

LATEST = "latest"
LABEL_CHARS = 50
BEFORE_ANY_MESSAGE = "(before the first message)"
WOKEN = "(woken by a background task)"
WOKEN_MARK = "<task-notification>"
SUBAGENTS = "(subagents)"
JSON_INDENT = 2


class SessionError(ValueError):
    pass


@dataclass(frozen=True)
class MessageRow:
    label: str
    requests: int
    counts: TokenCounts
    cost_usd: float | None


@dataclass(frozen=True)
class SessionReport:
    session: str
    rows: tuple[MessageRow, ...]
    total: MessageRow
    start_tokens: int  # the whole prompt of the first request
    start_cost_usd: float | None  # writing the start, and reading it again with every later request
    prices_as_of: str


def find_session(claude_dir: Path, wanted: str) -> Path:
    """The transcript whose id begins with ``wanted``, or the one written last for "latest"."""
    paths = list((claude_dir / PROJECTS_DIRNAME).glob("*/*.jsonl"))
    if wanted == LATEST:
        if not paths:
            raise SessionError("no Claude Code session was found")
        return max(paths, key=lambda path: path.stat().st_mtime)
    matches = [path for path in paths if path.stem.startswith(wanted)]
    if len(matches) != 1:
        raise SessionError(f"{len(matches) or 'no'} sessions begin with {wanted!r}")
    return matches[0]


def _label(record: Mapping[str, Any]) -> str | None:
    """The first words of a message that starts a turn, or None for tool results and Claude Code's own notes."""
    if record.get("type") != "user" or record.get("isMeta"):
        return None
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        blocks = [block for block in content if isinstance(block, dict)]
        if any(block.get("type") == "tool_result" for block in blocks):
            return None
        content = " ".join(str(block.get("text") or "") for block in blocks)
    if not isinstance(content, str) or not content.strip():
        return None
    if content.lstrip().startswith(WOKEN_MARK):
        return WOKEN
    words = "".join(char if char.isprintable() else " " for char in content)
    return " ".join(words.split())[:LABEL_CHARS]


def _groups(path: Path) -> list[tuple[str, list[Item]]]:
    groups: list[tuple[str, list[Item]]] = [(BEFORE_ANY_MESSAGE, [])]
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict):
                continue
            label = _label(record)
            if label is not None:
                groups.append((label, []))
            item = _item(record, MAIN, None)
            if item is not None and item[1].counts != TokenCounts():
                groups[-1][1].append(item)
    return groups


def _row(table: PriceTable, label: str, responses: Iterable[Response]) -> MessageRow:
    values = tuple(responses)
    return MessageRow(label, len(values), _sum_counts(item.counts for item in values),
                      _cost(table, ((item.model, item.counts) for item in values)))


def _start_cost(table: PriceTable, responses: tuple[Response, ...]) -> float | None:
    first, *later = responses
    size = first.counts.prompt_tokens
    # A long prompt can have its own price, so the share is taken from what the whole request cost.
    parts = [(first.model, first.counts, replace(first.counts, output=0))]
    parts += [(item.model, item.counts, TokenCounts(cache_read=min(item.counts.cache_read, size))) for item in later]
    costs = [_part_cost(table, *part) for part in parts]
    return None if any(cost is None for cost in costs) else sum(costs)


def _part_cost(table: PriceTable, model: str, whole: TokenCounts, part: TokenCounts) -> float | None:
    full = response_cost(table, model, whole)
    rest = response_cost(table, model, replace(whole, **{
        name: getattr(whole, name) - getattr(part, name) for name in asdict(part)}))
    return None if full is None or rest is None else full - rest


def build_session_report(claude_dir: Path, wanted: str) -> SessionReport:
    path = find_session(claude_dir, wanted)
    table = load_prices()
    groups = [(label, _dedupe(items)[0]) for label, items in _groups(path)]
    main = tuple(response for _, responses in groups for response in responses)
    if not main:
        raise SessionError(f"session {path.stem} has no answer of Claude yet")
    helpers = sorted((path.with_suffix("") / SUBAGENT_DIRNAME).glob("*.jsonl"))
    aside, _ = _dedupe(item for helper in helpers for item in _scan_file(helper).items)
    named = [*groups, (SUBAGENTS, aside)]
    return SessionReport(
        session=path.stem,
        rows=tuple(_row(table, label, responses) for label, responses in named if responses),
        total=_row(table, "total", (*main, *aside)),
        start_tokens=main[0].counts.prompt_tokens,
        start_cost_usd=_start_cost(table, main),
        prices_as_of=table.as_of,
    )


def render_session_json(report: SessionReport) -> str:
    return json.dumps(_round_floats(asdict(report)), indent=JSON_INDENT) + "\n"


def render_session_text(report: SessionReport) -> str:
    rows = [
        [row.label, str(row.requests), f"{row.counts.input:,}",
         f"{row.counts.cache_write_5m + row.counts.cache_write_1h:,}", f"{row.counts.cache_read:,}",
         f"{row.counts.output:,}", _money(row.cost_usd)]
        for row in (*report.rows, report.total)
    ]
    share = (f" ({report.start_cost_usd / report.total.cost_usd:.0%} of the total)"
             if report.start_cost_usd is not None and report.total.cost_usd else "")
    return "\n".join([
        f"Claude Code session {report.session}",
        *_table(["message", "requests", "new input", "cache write", "cache read", "output", "USD"], rows),
        "",
        f"The start of the session is {report.start_tokens:,} tokens. Writing it once and reading it again with every "
        f"request cost {_money(report.start_cost_usd)} USD{share}.",
        f"List prices of {report.prices_as_of}, not a bill. How a plan's limits count cache reads is not known.",
    ]) + "\n"
