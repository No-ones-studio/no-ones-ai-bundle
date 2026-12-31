"""`notostack models`: which models the agents can use and how each did in the last check; ``--check`` tests again."""

import argparse
import json
import subprocess
import sys
import time
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from notostack import gateway
from notostack.catalog import FOUND_FILENAME, LOCAL_TIER, CatalogError, load_models, parse_models, read_found
from notostack.free_models import BUSY, MIN_CONTEXT_TOKENS, QUESTIONS, check, check_local, is_due, make_room, save, save_local
from notostack.free_providers import load_free_providers
from notostack.gateway import GatewayError
from notostack.gateway_resume import bring_up, choose_options
from notostack.local_servers import OTHER, find
from notostack.manifest import ManifestError, read_manifest
from notostack.secretstore import SecretsError, get_secret
from notostack.settings import SettingsError, read

if TYPE_CHECKING:
    from notostack.cli import Context

FAILURE_EXIT_CODE = 1
HANDLED_ERRORS = (CatalogError, GatewayError, ManifestError, SecretsError, OSError, ValueError)
NOT_TESTED = "not tested"
LOCAL_CHECK_SECONDS = 5


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    parser = subcommands.add_parser("models", help="the local and free models, and how each did in the last check")
    parser.add_argument("--check", action="store_true",
                        help="find the free models of every provider you have a key for, and the models that programs on this "
                             "computer serve, and send each one test request")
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


def _may_run_local(home: Path) -> bool:
    """What the user's own command says (setting ``local-check``), as gateway_launcher.LocalCheck asks it."""
    command = read(home)["local-check"]
    try:
        return not command or subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                             timeout=LOCAL_CHECK_SECONDS).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def run_local_check(home: Path) -> int:
    """Test what every local server that answers has."""
    port = choose_options(home, None, None)[1]
    settings, results = read(home), []
    servers = [server for server in find([port] if port else []) if server.port != settings["gateway-port"]]
    for number, server in enumerate(servers):
        if server.kind == OTHER and server.port != settings["local-port"]:
            print(f"port {server.port}: this program does not say what it is, and it may pass requests on to another computer. If its models "
                  f"run here, `notostack settings local-port {server.port}` and check again", file=sys.stderr)
            continue
        print(f"testing the models of {server.kind} on port {server.port}: {len(server.names)}, one after the other", file=sys.stderr)
        tested = check_local(server, lambda: _may_run_local(home), lambda line: print(line, file=sys.stderr))
        if number + 1 < len(servers):
            make_room(server, tested)
        results += tested
    save_local(home, results)
    return sum(tested.has_tools for tested in results)


def check_when_due(ctx: "Context", home: Path) -> None:
    """For `install`: a new key or a result older than a week. A failure is a warning only."""
    try:
        stored = {entry.name for entry in read_manifest(home).secrets}
        if gateway.is_installed(home) and is_due(home, load_free_providers(home), stored, ctx.epoch()):
            run_check(ctx, home)
    except HANDLED_ERRORS as exc:
        print(f"warning: the free models were not tested: {exc}\nTry it with `notostack models --check`", file=sys.stderr)


def _refresh_agents(ctx: "Context") -> None:
    """Codex and Hermes hold a list of the models that `install` wrote; the check may have changed which ones they can use."""
    from notostack.setup_cli import HANDLED_ERRORS as SETUP_ERRORS, refresh_agent_models  # it imports this module

    try:
        for line in refresh_agent_models(ctx):
            print(f"applied: {line}", file=sys.stderr)
    except SETUP_ERRORS as exc:
        print(f"warning: the agents still have their old list of models: {exc}\nTry it with `notostack install`", file=sys.stderr)


def _result(found: dict) -> str:
    if found["model"]["tier"] == LOCAL_TIER and (found["model"].get("context_tokens") or MIN_CONTEXT_TOKENS) < MIN_CONTEXT_TOKENS:
        return "too small"
    if found["tools"]:
        return "ok"
    return {BUSY: "busy", 200: "no tools", 0: "no answer"}.get(found["status"], f"HTTP {found['status']}")


def _rows(home: Path) -> list[dict]:
    tested = {(item["model"]["tier"], item["model"].get("upstream")): item for item in read_found(home).get("models", ())}
    health = gateway.model_health(home)
    rows = []
    catalog = load_models(home)
    known = {model.upstream or model.id for model in catalog if model.tier == LOCAL_TIER}
    unused = [item["model"] for item in read_found(home).get("models", ()) if item["model"]["tier"] == LOCAL_TIER
              and not item["is_usable"] and item["model"]["upstream"] not in known]
    for model in (*catalog, *(parse_models(json.dumps(unused)) if unused else ())):
        if model.provider != gateway.TOOL:
            continue
        found, seen = tested.get((model.tier, model.upstream or model.id)), health.get(model.id)
        rows.append({
            "id": model.id, "name": found.get("name") if found else None, "tier": model.tier, "provider": model.secret or model.server, "context_tokens": model.context_tokens,
            "score": found["score"] if found and found["tools"] else None, "of": len(QUESTIONS),
            "seconds": found["seconds"] if found else None,
            "result": _result(found) if found else NOT_TESTED,
            "failing": seen.error if seen and seen.retry_at > time.time() else None,
        })
    return sorted(rows, key=lambda row: (row["tier"] != LOCAL_TIER, row["score"] is None, -(row["score"] or 0), row["seconds"] or 0))


def _show(home: Path) -> None:
    print(f"{'model':<44} {'provider':<11} {'context':>9} {'test':>10} {'time':>6}")
    rows = _rows(home)
    for row in rows:
        context = f"{row['context_tokens'] // 1000}K" if row["context_tokens"] else "?"
        score = f"{row['score']} of {row['of']}" if row["score"] is not None else row["result"]
        seconds = f"{row['seconds']:.0f} s" if row["seconds"] is not None and row["score"] is not None else ""
        failing = f"  now failing: {row['failing']}" if row["failing"] else ""
        name = f"{row['id']} = {row['name']}" if row["name"] else row["id"]
        print(f"{name:<44} {row['provider'] or row['tier']:<11} {context:>9} {score:>10} {seconds:>6}{failing}")
    if any(row["result"] == "too small" for row in rows):
        print(f"\ntoo small: the context window that the model is loaded with; an agent needs {MIN_CONTEXT_TOKENS}")
    when = read_found(home).get("checked_at")
    print(f"\nlast check: {time.strftime('%Y-%m-%d %H:%M', time.localtime(when)) if when else 'never'}; "
          "`notostack models --check` tests again")


def run(args: argparse.Namespace, ctx: "Context") -> int:
    home = ctx.home()
    try:
        if args.check:
            usable = run_check(ctx, home)
            if not usable + run_local_check(home):
                print("error: no free or local model can be used now; `notostack keys` adds a provider", file=sys.stderr)
                return FAILURE_EXIT_CODE
            if gateway.is_usable(home):
                done = bring_up(home, ctx.secret_store)
                print(done or "the gateway already has these models", file=sys.stderr)
            _refresh_agents(ctx)
        if args.json:
            print(json.dumps({"checked_at": read_found(home).get("checked_at"), "models": _rows(home)}, ensure_ascii=False))
        else:
            _show(home)
    except HANDLED_ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    return 0
