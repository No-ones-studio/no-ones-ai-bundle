"""Text and JSON output for ``notostack report``. Unknown costs show as "unknown" in text and null in JSON."""

import json
from dataclasses import asdict
from typing import Any

from notostack.report import NOT_ROUTED, DecisionRow, Report

JSON_INDENT = 2
JSON_COST_DECIMALS = 6
TEXT_COST_DECIMALS = 4
UNKNOWN_TEXT = "unknown"
NOT_STATED_TEXT = "not stated"
COLUMN_GAP = "  "


def _round_floats(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, JSON_COST_DECIMALS)
    if isinstance(value, dict):
        return {key: _round_floats(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_round_floats(item) for item in value]
    return value


def render_json(report: Report) -> str:
    data = asdict(report)
    if report.agents is None:
        del data["agents"]
    return json.dumps(_round_floats(data), indent=JSON_INDENT) + "\n"


def _money(value: float | None) -> str:
    return UNKNOWN_TEXT if value is None else f"{value:.{TEXT_COST_DECIMALS}f}"


def _column_widths(headers: list[str], rows: list[list[str]]) -> list[int]:
    columns = zip(headers, *rows) if rows else ((header,) for header in headers)
    return [max(len(cell) for cell in column) for column in columns]


def _table(headers: list[str], rows: list[list[str]]) -> list[str]:
    widths = _column_widths(headers, rows)
    lines = [COLUMN_GAP + COLUMN_GAP.join(h.ljust(w) for h, w in zip(headers, widths))]
    lines += [COLUMN_GAP + COLUMN_GAP.join(c.ljust(w) for c, w in zip(row, widths)) for row in rows]
    return lines


def _usage_section(report: Report) -> list[str]:
    stats = report.transcripts
    lines = [
        f"Claude Code usage ({stats.files} transcript files, {stats.responses} responses, "
        f"{stats.duplicates} duplicates skipped, {stats.skipped_lines} unparseable lines, "
        f"{stats.meta_errors} subagents without meta)"
    ]
    if not report.usage:
        return lines + [COLUMN_GAP + "no responses in the window"]
    rows = [
        [row.model, row.origin, str(row.responses), f"{row.input:,}", f"{row.output:,}",
         f"{row.cache_write_5m:,}", f"{row.cache_write_1h:,}", f"{row.cache_read:,}", _money(row.cost_usd)]
        for row in report.usage
    ]
    headers = ["model", "origin", "responses", "input", "output", "cache 5m", "cache 1h", "cache read", "USD"]
    return lines + _table(headers, rows)


def _decision_section(report: Report) -> list[str]:
    stats = report.hook_log
    lines = [f"Hook decisions ({stats.records} records in the window, {stats.skipped_lines} unparseable lines)"]
    if not report.decisions:
        return lines + [COLUMN_GAP + "no subagent decisions in the window"]
    rows = [
        [row.pair, str(row.changed), str(row.unchanged), str(row.matched), f"{row.tokens:,}",
         _money(row.actual_cost_usd), *_counterfactual_cells(row)]
        for row in report.decisions
    ]
    headers = ["requested -> routed", "changed", "unchanged", "matched", "tokens", "actual USD",
               "counterfactual USD", "difference USD (estimate)", "counterfactual basis"]
    return lines + _table(headers, rows)


def _counterfactual_cells(row: DecisionRow) -> list[str]:
    if row.counterfactual_basis == NOT_ROUTED:
        return [NOT_STATED_TEXT, NOT_STATED_TEXT, NOT_ROUTED]
    if row.counterfactual_basis is None:
        return [NOT_STATED_TEXT, NOT_STATED_TEXT, "no requested model, no baseline"]
    return [_money(row.counterfactual_cost_usd), _money(row.difference_usd), row.counterfactual_basis]


def _ledger_section(report: Report) -> list[str]:
    lines = ["notostack ledger (current quota-window counters, updated inside the window)"]
    lines += [f"  warning: {warning}" for warning in report.ledger_warnings]
    if not report.ledger:
        return lines + [COLUMN_GAP + "no ledger entries updated in the window"]
    rows = [[row.tier, str(row.calls), f"{row.tokens:,}", _money(row.cost_usd)] for row in report.ledger]
    return lines + _table(["tier", "calls", "tokens", "USD"], rows)


def _agents_section(report: Report) -> list[str]:
    lines = ["Other agents (from ccusage)"]
    if not report.agents:
        return lines + [COLUMN_GAP + "neither Codex CLI nor Hermes was found"]
    rows = []
    for usage in report.agents:
        if usage.error:
            lines.append(f"  warning: {usage.agent}: {usage.error}")
            continue
        rows += [[usage.agent, m.model, f"{m.input:,}", f"{m.output:,}", f"{m.cache_write:,}", f"{m.cache_read:,}", ""]
                 for m in usage.models]
        total = [f"{sum(getattr(m, name) for m in usage.models):,}"
                 for name in ("input", "output", "cache_write", "cache_read")]
        rows.append([usage.agent, "total", *total, _money(usage.cost_usd)])
        if usage.unpriced:
            lines.append(f"  {usage.agent}: no price for {', '.join(usage.unpriced)}")
    headers = ["agent", "model", "input", "output", "cache write", "cache read", "USD"]
    return lines + (_table(headers, rows) if rows else [])


def render_text(report: Report) -> str:
    header = f"notostack report: last {report.days} day(s), {report.since} to {report.until}"
    sections = [
        [header],
        _usage_section(report),
        _decision_section(report),
        *([] if report.agents is None else [_agents_section(report)]),
        _ledger_section(report),
        ["Notes:"] + [f"  - {note}" for note in report.notes],
    ]
    return "\n\n".join("\n".join(section) for section in sections) + "\n"
