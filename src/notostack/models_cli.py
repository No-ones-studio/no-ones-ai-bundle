"""`notostack models`: which models the agents can use and how each did in the last check; ``--check`` tests again."""

import argparse
import json
import sys
import time
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from notostack import gateway
from notostack.catalog import FOUND_FILENAME, LOCAL_TIER, CatalogError, load_models, read_found
from notostack.free_models import BUSY, QUESTIONS, check, is_due, save
from notostack.free_providers import load_free_providers
from notostack.gateway import GatewayError
from notostack.gateway_resume import bring_up
from notostack.manifest import ManifestError, read_manifest
from notostack.secretstore import SecretsError, get_secret

if TYPE_CHECKING:
    from notostack.cli import Context

FAILURE_EXIT_CODE = 1
HANDLED_ERRORS = (CatalogError, GatewayError, ManifestError, SecretsError, OSError, ValueError)
NOT_TESTED = "not tested"


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    parser = subcommands.add_parser("models", help="the local and free models, and how each did in the last check")
    parser.add_argument("--check", action="store_true",
                        help="find the free models of every provider you have a key for and send each one test request")
    parser.add_argument("--json", action="store_true", help="print machine-readable output")


def run_check(ctx: "Context", home: Path) -> int:
    """Look for free models and test them. Returns how many can be used; 0 leaves the last result as it was."""
    store = cache(lambda: ctx.secret_store(home))
    stored = {entry.name for entry in read_manifest(home).secrets}
    print("testing free models: one request with made-up questions each, nothing of your projects", file=sys.stderr)
    results = check(load_free_providers(home), lambda name: get_secret(store(), name) if name in stored else None,
                    write=lambda line: print(line, file=sys.stderr))
    usable = sum(tested.is_usable for _, tested in results)
    if usable:
        save(home, results, ctx.epoch(), stored)
    print(f"{usable} of {len(results)} can be used" + (f" (in {home / FOUND_FILENAME})" if usable else ""), file=sys.stderr)
    return usable


def check_when_due(ctx: "Context", home: Path) -> None:
    """For `install`: a new key or a result older than a week. A failure is a warning only."""
    try:
        stored = {entry.name for entry in read_manifest(home).secrets}
        if gateway.is_installed(home) and is_due(home, load_free_providers(home), stored, ctx.epoch()):
            run_check(ctx, home)
    except HANDLED_ERRORS as exc:
        print(f"warning: the free models were not tested: {exc}\nTry it with `notostack models --check`", file=sys.stderr)


def _result(found: dict) -> str:
    if found["tools"]:
        return "ok"
    return {BUSY: "busy", 200: "no tools", 0: "no answer"}.get(found["status"], f"HTTP {found['status']}")


def _rows(home: Path) -> list[dict]:
    tested = {item["model"].get("upstream"): item for item in read_found(home).get("models", ())}
    health = gateway.model_health(home)
    rows = []
    for model in load_models(home):
        if model.provider != gateway.TOOL:
            continue
        found, seen = tested.get(model.upstream) if model.tier != LOCAL_TIER else None, health.get(model.id)
        rows.append({
            "id": model.id, "tier": model.tier, "provider": model.secret, "context_tokens": model.context_tokens,
            "score": found["score"] if found and found["tools"] else None, "of": len(QUESTIONS),
            "seconds": found["seconds"] if found else None,
            "result": _result(found) if found else NOT_TESTED,
            "failing": seen.error if seen and seen.retry_at > time.time() else None,
        })
    return sorted(rows, key=lambda row: (row["tier"] != LOCAL_TIER, row["score"] is None, -(row["score"] or 0), row["seconds"] or 0))


def _show(home: Path) -> None:
    print(f"{'model':<44} {'provider':<11} {'context':>9} {'test':>10} {'time':>6}")
    for row in _rows(home):
        context = f"{row['context_tokens'] // 1000}K" if row["context_tokens"] else "?"
        score = f"{row['score']} of {row['of']}" if row["score"] is not None else row["result"]
        seconds = f"{row['seconds']:.0f} s" if row["seconds"] is not None and row["score"] is not None else ""
        failing = f"  now failing: {row['failing']}" if row["failing"] else ""
        print(f"{row['id']:<44} {row['provider'] or row['tier']:<11} {context:>9} {score:>10} {seconds:>6}{failing}")
    when = read_found(home).get("checked_at")
    print(f"\nlast check: {time.strftime('%Y-%m-%d %H:%M', time.localtime(when)) if when else 'never'}; "
          "`notostack models --check` tests again")


def run(args: argparse.Namespace, ctx: "Context") -> int:
    home = ctx.home()
    try:
        if args.check:
            if not run_check(ctx, home):
                print("error: no free model can be used now; `notostack keys` adds a provider", file=sys.stderr)
                return FAILURE_EXIT_CODE
            if gateway.is_supported() and gateway.is_installed(home):
                done = bring_up(home, ctx.secret_store)
                print(done or "the gateway already has these models", file=sys.stderr)
        if args.json:
            print(json.dumps({"checked_at": read_found(home).get("checked_at"), "models": _rows(home)}, ensure_ascii=False))
        else:
            _show(home)
    except HANDLED_ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    return 0
