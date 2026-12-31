import argparse
import json
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from notostack import task_log
from notostack.adapters import Adapter, ProviderConfigError
from notostack.catalog import TASK_TYPES, CatalogError, load_models, load_rules
from notostack.free_tier import current_project, is_allowed
from notostack.ledger import (
    EMPTY_LEDGER,
    LEDGER_FILENAME,
    LedgerTooNew,
    UnknownModel,
    dumps_ledger,
    load_ledger,
    record,
    warn_stderr,
)
from notostack.reservations import load, reserved
from notostack.router import FREE_TIER, NoRoute, RouteError, route
from notostack.runner import TaskFailed, run_task
from notostack.settings import SettingsError, read

FAILURE_EXIT_CODE = 1
USAGE_EXIT_CODE = 2
NO_ROUTE_EXIT_CODE = 3
HEADER_SEPARATOR = ":"
STDIN_PROMPT = "-"


def _non_negative_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer: {text!r}") from exc
    if value < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return value


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    router = subcommands.add_parser("route", help="pick a tier and model for a task (read-only)")
    router.add_argument("--task-type", required=True, choices=TASK_TYPES)
    router.add_argument("--size", required=True, type=_non_negative_int, help="task size in tokens")
    router.add_argument("--json", action="store_true", help="print machine-readable output")
    ledger = subcommands.add_parser("ledger", help="inspect or update the quota ledger")
    actions = ledger.add_subparsers(dest="ledger_command", required=True)
    show = actions.add_parser("show", help="print the ledger (read-only)")
    show.add_argument("--json", action="store_true", help="print machine-readable output")
    writer = actions.add_parser("record", help="record usage for a model (the only ledger writer)")
    writer.add_argument("--model", required=True)
    writer.add_argument("--requests", type=_non_negative_int, default=0)
    writer.add_argument("--tokens", type=_non_negative_int, default=0)
    writer.add_argument("--header", action="append", default=[], metavar="'Name: value'")
    runner = subcommands.add_parser("run", help="route a task, run it on the chosen model, record usage")
    runner.add_argument("--task-type", required=True, choices=TASK_TYPES)
    runner.add_argument("--size", type=_non_negative_int, help="task size in tokens (default: estimated)")
    runner.add_argument("--json", action="store_true", help="print machine-readable output")
    runner.add_argument("prompt", help="the task text, or - to read it from stdin")


def _route(args: argparse.Namespace, home: Path, now: float) -> int:
    catalog = load_models(home)
    rules = load_rules(home, warn_stderr)
    ledger = load(home)
    has_free = any(model.tier == FREE_TIER for model in catalog)
    free_allowed = has_free and is_allowed(home, current_project(), warn_stderr)  # the answer `run` would give here
    try:
        decision = route(args.task_type, args.size, catalog, rules, ledger, now, free_allowed=free_allowed)
    except NoRoute as exc:
        skipped = [list(pair) for pair in exc.skipped]
        if args.json:
            print(json.dumps({"error": "no_route", "reason": exc.reason, "skipped": skipped}))
        print(f"no route: {exc.reason}", file=sys.stderr)
        return NO_ROUTE_EXIT_CODE
    if args.json:
        payload = {
            "tier": decision.tier,
            "model": decision.model_id,
            "reason": decision.reason,
            "skipped": [list(pair) for pair in decision.skipped],
        }
        print(json.dumps(payload))
    else:
        print(f"tier: {decision.tier}\nmodel: {decision.model_id}\nreason: {decision.reason}")
    return 0


def _show(args: argparse.Namespace, home: Path) -> int:
    ledger = load_ledger(home / LEDGER_FILENAME)
    text = dumps_ledger(ledger)
    if args.json:
        print(text, end="")
        return 0
    if ledger is EMPTY_LEDGER or not ledger.models:
        print("ledger is empty")
        return 0
    for model_id, usage in ledger.models.items():
        print(
            f"{model_id}: requests={usage.requests} tokens={usage.tokens} "
            f"window_start={usage.window_start} blocked_until={usage.blocked_until}"
        )
    for model_id, held in reserved(home).items():
        print(f"{model_id}: reserved by runs at work: requests={held.requests} tokens={held.tokens}")
    return 0


def _parse_header_args(raw: list[str]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for item in raw:
        name, separator, value = item.partition(HEADER_SEPARATOR)
        if not separator or not name.strip():
            warn_stderr(f"ignoring malformed header {item!r}; expected 'Name: value'")
            continue
        headers[name.strip()] = value.strip()
    return headers


def _record(args: argparse.Namespace, home: Path, clock: Callable[[], float]) -> int:
    catalog = load_models(home)
    try:
        record(
            home / LEDGER_FILENAME,
            catalog,
            args.model,
            args.requests,
            args.tokens,
            clock,
            headers=_parse_header_args(args.header),
        )
    except UnknownModel as exc:
        print(f"error: {exc}", file=sys.stderr)
        return USAGE_EXIT_CODE
    print(f"recorded {args.requests} requests and {args.tokens} tokens for {args.model}")
    return 0


def run(args: argparse.Namespace, home: Path, clock: Callable[[], float]) -> int:
    try:
        if args.command == "route":
            return _route(args, home, clock())
        if args.ledger_command == "show":
            return _show(args, home)
        return _record(args, home, clock)
    except (CatalogError, RouteError, LedgerTooNew, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE


def _attempts_json(attempts: tuple) -> list[dict[str, str | None]]:
    return [{"tier": a.tier, "model": a.model_id, "error": a.error} for a in attempts]


def run_task_command(
    args: argparse.Namespace,
    home: Path,
    clock: Callable[[], float],
    build_adapters: Callable[[Path], Mapping[str, Adapter]],
) -> int:
    prompt = sys.stdin.read() if args.prompt == STDIN_PROMPT else args.prompt
    if not prompt.strip():
        print("error: prompt is empty", file=sys.stderr)
        return USAGE_EXIT_CODE
    begun = clock()

    def write_down(end: str, attempts: tuple, tokens: int | None = None, cost_usd: float | None = None) -> None:
        now = clock()
        seconds = round(now - begun, 1)
        task_log.write(
            home, now=now, kind=task_log.RUN, agent="notostack run", asks=args.task_type,
            model=attempts[-1].model_id if attempts else None, models=sorted({attempt.model_id for attempt in attempts}),
            tries=len(attempts), repairs=0, check=task_log.NO_CHECK, end=end, files=0, added=0, removed=0,
            seconds=seconds, steps={"working": seconds}, tokens=tokens, cost_usd=cost_usd)

    try:
        result = run_task(
            prompt, args.task_type, home=home, adapters=build_adapters(home), clock=clock, size_tokens=args.size,
            max_attempts=read(home)["run-tiers"],
        )
    except NoRoute as exc:
        if args.json:
            print(json.dumps({"error": "no_route", "reason": exc.reason}))
        print(f"no route: {exc.reason}", file=sys.stderr)
        return NO_ROUTE_EXIT_CODE
    except TaskFailed as exc:
        write_down(task_log.BROKEN, exc.attempts)
        if args.json:
            print(json.dumps({"error": "failed", "reason": exc.reason, "attempts": _attempts_json(exc.attempts)}))
        print(f"error: {exc.reason}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    except (CatalogError, ProviderConfigError, RouteError, LedgerTooNew, SettingsError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    write_down(task_log.FINISHED, result.attempts, result.tokens or None, result.cost_usd)
    if args.json:
        payload = {
            "tier": result.tier,
            "model": result.model_id,
            "actual_model": result.actual_model,
            "tokens": result.tokens,
            "cost_usd": result.cost_usd,
            "text": result.text,
            "attempts": _attempts_json(result.attempts),
        }
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(result.text)
        summary = f"model: {result.model_id} ({result.tier}), ran as {result.actual_model}, {result.tokens} tokens"
        if result.cost_usd > 0:
            summary += f", ${result.cost_usd:.4f} (list-price estimate)"
        print(summary, file=sys.stderr)
    return 0
