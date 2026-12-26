"""Data for ``notostack report``: Claude Code usage, hook decisions and the notostack ledger. Read-only.

Costs are list-price estimates in USD. The counterfactual prices a routed subagent's own token counts on the
model it was asked for. The model might have used a different number of tokens, so that is an estimate.
A decision with no requested model has no observed counterfactual: it is priced only on an explicit
``--baseline`` tier, and every such figure says so. There is no default baseline.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from notostack.catalog import load_models
from notostack.ccusage import AgentUsage, RunReport, agent_usage, run_report
from notostack.hook_log import SORTED_FIELD, read_records
from notostack.ledger import LEDGER_FILENAME, Usage, load_ledger
from notostack.prices import PriceTable, TokenCounts, load_prices, response_cost
from notostack.transcripts import SUBAGENT, Response, parse_timestamp, scan_transcripts

DEFAULT_DAYS = 7
DAY_SECONDS = 86_400
UNKNOWN_TIER = "unknown"
NO_REQUEST = "none"
NOT_ROUTED = "not routed"  # a subagent type the hook leaves alone; its record has a null routed_tier
REQUESTED_BASIS = "requested"
NO_SAVING_NOTE = (
    "Decisions with no requested model: no saving can be stated, because the model Claude Code would have used "
    "is not recorded. Their counts and observed costs are shown. Pass --baseline <tier> to price them on an "
    "assumed tier."
)
COUNT_FIELDS = tuple(field.name for field in fields(TokenCounts))
AGENTS_NOTE = (
    "Other agents: read by ccusage from their local logs, in whole UTC days from the first day of the window. "
    "Costs are ccusage's list-price estimates. Its Codex support is a beta and its Hermes support experimental."
)
NOTES = (
    "Costs are list-price estimates in USD from data/prices.json, not a bill.",
    "Counterfactual: a routed subagent's own token counts priced on the requested model. The model might "
    "have used a different number of tokens, so the difference is an estimate.",
    "Ledger rows are the current quota-window counters per model (entries updated inside the window). The "
    "ledger keeps no per-call times, and cost_usd is 0 for entries written before ledger schema 2.",
)


@dataclass(frozen=True)
class TranscriptStats:
    files: int
    responses: int
    duplicates: int
    skipped_lines: int
    meta_errors: int


@dataclass(frozen=True)
class HookLogStats:
    records: int
    skipped_lines: int


@dataclass(frozen=True)
class UsageRow:
    model: str
    origin: str
    responses: int
    input: int
    output: int
    cache_write_5m: int
    cache_write_1h: int
    cache_read: int
    cost_usd: float | None


@dataclass(frozen=True)
class DecisionRow:
    pair: str
    requested: str | None
    routed: str
    changed: int
    unchanged: int
    matched: int
    tokens: int
    actual_cost_usd: float | None
    counterfactual_cost_usd: float | None
    difference_usd: float | None
    counterfactual_basis: str | None  # "requested", "assumed baseline: <tier> (not observed)", "not routed", or None


@dataclass(frozen=True)
class LedgerRow:
    tier: str
    calls: int
    tokens: int
    cost_usd: float


@dataclass(frozen=True)
class Report:
    days: int
    since: str
    until: str
    baseline: str | None
    transcripts: TranscriptStats
    usage: tuple[UsageRow, ...]
    hook_log: HookLogStats
    decisions: tuple[DecisionRow, ...]
    ledger: tuple[LedgerRow, ...]
    ledger_warnings: tuple[str, ...]
    notes: tuple[str, ...]
    agents: tuple[AgentUsage, ...] | None = None  # None without ccusage; the output then has no trace of it


def iso_utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds")


def _in_window(moment: float | None, since: float, until: float) -> bool:
    return moment is not None and since <= moment <= until


def _sum_counts(items: Iterable[TokenCounts]) -> TokenCounts:
    values = list(items)
    return TokenCounts(**{name: sum(getattr(item, name) for item in values) for name in COUNT_FIELDS})


def _cost(table: PriceTable, pairs: Iterable[tuple[str, TokenCounts]]) -> float | None:
    """Sum of list-price costs, or None when any response's model has no price."""
    costs = [response_cost(table, model, counts) for model, counts in pairs]
    return None if any(cost is None for cost in costs) else sum(costs)


def _usage_rows(table: PriceTable, responses: tuple[Response, ...]) -> tuple[UsageRow, ...]:
    groups: dict[tuple[str, str], list[Response]] = {}
    for response in responses:
        groups.setdefault((response.model, response.origin), []).append(response)
    rows = []
    for (model, origin) in sorted(groups):
        group = groups[(model, origin)]
        totals = _sum_counts(response.counts for response in group)
        rows.append(UsageRow(
            model=model, origin=origin, responses=len(group), input=totals.input, output=totals.output,
            cache_write_5m=totals.cache_write_5m, cache_write_1h=totals.cache_write_1h,
            cache_read=totals.cache_read,
            cost_usd=_cost(table, ((model, response.counts) for response in group)),
        ))
    return tuple(rows)


def _responses_by_tool(responses: tuple[Response, ...]) -> dict[str, tuple[Response, ...]]:
    groups: dict[str, list[Response]] = {}
    for response in responses:
        if response.origin == SUBAGENT and response.tool_use_id:
            groups.setdefault(response.tool_use_id, []).append(response)
    return {tool_use_id: tuple(group) for tool_use_id, group in groups.items()}


def assumed_label(baseline: str) -> str:
    return f"assumed baseline: {baseline} (not observed)"


def _routed(item: Mapping[str, Any]) -> str:
    """The routed tier of a log record; a null one means the hook did not route the call."""
    value = item.get("routed_tier", UNKNOWN_TIER)
    return NOT_ROUTED if value is None else value


def _pair_label(requested: str | None, routed: str) -> str:
    return f"{requested or NO_REQUEST} -> {routed}"


def _decision_row(
    table: PriceTable,
    pair: str,
    decisions: list[dict[str, Any]],
    by_tool: Mapping[str, tuple[Response, ...]],
    baseline: str | None,
) -> DecisionRow:
    first = decisions[0]
    requested, routed = first.get("requested_model"), _routed(first)
    changed = [item for item in decisions if item.get("changed") is True]
    matched = [response for item in changed for response in by_tool.get(item.get("tool_use_id"), ())]
    matched_items = sum(1 for item in changed if by_tool.get(item.get("tool_use_id")))
    actual = _cost(table, ((response.model, response.counts) for response in matched)) if matched else None
    if routed == NOT_ROUTED:
        basis = NOT_ROUTED
    else:
        basis = REQUESTED_BASIS if requested is not None else (assumed_label(baseline) if baseline else None)
    priced_as = requested if requested is not None else baseline
    counterfactual = None
    if matched and priced_as is not None:
        counterfactual = _cost(table, ((priced_as, response.counts) for response in matched))
    difference = None if actual is None or counterfactual is None else counterfactual - actual
    return DecisionRow(
        pair=pair, requested=requested, routed=routed, changed=len(changed),
        unchanged=len(decisions) - len(changed), matched=matched_items,
        tokens=sum(response.counts.prompt_tokens + response.counts.output for response in matched),
        actual_cost_usd=actual, counterfactual_cost_usd=counterfactual, difference_usd=difference,
        counterfactual_basis=basis,
    )


def _decision_rows(
    table: PriceTable, decisions: list[dict[str, Any]], responses: tuple[Response, ...], baseline: str | None
) -> tuple[DecisionRow, ...]:
    by_tool = _responses_by_tool(responses)
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in decisions:
        pair = _pair_label(item.get("requested_model"), _routed(item))
        groups.setdefault(pair, []).append(item)
    return tuple(_decision_row(table, pair, groups[pair], by_tool, baseline) for pair in sorted(groups))


def _ledger_rows(home: Path, since: float) -> tuple[tuple[LedgerRow, ...], tuple[str, ...]]:
    warnings: list[str] = []
    ledger = load_ledger(home / LEDGER_FILENAME, warnings.append)
    tiers = {model.id: model.tier for model in load_models(home)}
    groups: dict[str, list[Usage]] = {}
    for model_id, usage in ledger.models.items():
        if usage.updated_at is None or usage.updated_at < since:
            continue
        groups.setdefault(tiers.get(model_id, UNKNOWN_TIER), []).append(usage)
    rows = tuple(
        LedgerRow(
            tier=tier,
            calls=sum(usage.requests for usage in usages),
            tokens=sum(usage.tokens for usage in usages),
            cost_usd=sum(usage.cost_usd for usage in usages),
        )
        for tier, usages in sorted(groups.items())
    )
    return rows, tuple(warnings)


def _hook_decisions(home: Path, since: float, until: float) -> tuple[list[dict[str, Any]], HookLogStats]:
    records, skipped = read_records(home)
    in_window = [item for item in records if _in_window(parse_timestamp(item.get("ts")), since, until)
                 and SORTED_FIELD not in item]
    return in_window, HookLogStats(records=len(in_window), skipped_lines=skipped)


def build_report(
    home: Path, claude_dir: Path, now: float, days: int, baseline: str | None = None, run: RunReport = run_report,
) -> Report:
    """The report for the last ``days`` days up to ``now`` (epoch seconds). Reads only.

    ``baseline`` is the tier that decisions with no requested model are priced on; None prices none of them.
    """
    since, until = now - days * DAY_SECONDS, now
    table = load_prices()
    scan = scan_transcripts(claude_dir)
    responses = tuple(item for item in scan.responses if _in_window(item.timestamp, since, until))
    decisions, hook_stats = _hook_decisions(home, since, until)
    ledger_rows, ledger_warnings = _ledger_rows(home, since)
    decision_rows = _decision_rows(table, decisions, responses, baseline)
    unpriced = any(row.requested is None and row.routed != NOT_ROUTED for row in decision_rows) and baseline is None
    agents = agent_usage(home, iso_utc(since)[:10], run)
    return Report(
        days=days,
        since=iso_utc(since),
        until=iso_utc(until),
        baseline=baseline,
        transcripts=TranscriptStats(
            files=scan.files, responses=len(responses), duplicates=scan.duplicates,
            skipped_lines=scan.skipped_lines, meta_errors=scan.meta_errors,
        ),
        usage=_usage_rows(table, responses),
        hook_log=hook_stats,
        decisions=decision_rows,
        ledger=ledger_rows,
        ledger_warnings=ledger_warnings,
        notes=NOTES + ((NO_SAVING_NOTE,) if unpriced else ()) + ((AGENTS_NOTE,) if agents else ()),
        agents=agents,
    )
