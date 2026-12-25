"""`notostack keys`: a guided setup for free API keys.

For each provider the user picks: where to get a key, what it costs in limits and privacy, a hidden prompt for
the key, and the model's entry in <home>/models.json. Then, each after its own yes: this project's entry in
free_tier.json, and one short test request per model through the gateway. notostack itself contacts no provider.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from notostack import gateway
from notostack.adapters import AdapterError
from notostack.catalog import MODELS_FILENAME, CatalogError, load_models, parse_models, read_data
from notostack.consent import is_accepted_answer
from notostack.fileio import atomic_write_text, make_private_dir
from notostack.free_tier import FREE_TIER_FILENAME, allow_project, current_project, is_allowed
from notostack.gateway import PROFILES, GatewayError
from notostack.gateway_resume import choose_options, mark_stopped
from notostack.ledger import LEDGER_FILENAME, LedgerTooNew, record, warn_stderr
from notostack.manifest import ManifestError, read_manifest
from notostack.menu import choose
from notostack.secretstore import SecretsError, get_secret, set_secret

if TYPE_CHECKING:
    from notostack.cli import Context

PROVIDERS_FILENAME = "free_providers.json"
FAILURE_EXIT_CODE = 1
TEST_PROMPT = "Reply with the word ok."
FIELDS = frozenset({"secret", "label", "key_url", "limits_note", "data_note", "model"})
HANDLED_ERRORS = (CatalogError, GatewayError, LedgerTooNew, ManifestError, SecretsError, OSError, ValueError)


@dataclass(frozen=True)
class FreeProvider:
    secret: str
    label: str
    key_url: str
    limits_note: str
    data_note: str
    model: dict[str, Any]


def load_free_providers(home: Path) -> tuple[FreeProvider, ...]:
    text, source = read_data(home, PROVIDERS_FILENAME)
    try:
        entries = json.loads(text)
        providers = tuple(FreeProvider(**{name: entry[name] for name in FIELDS}) for entry in entries)
    except (ValueError, KeyError, TypeError) as exc:
        raise CatalogError(f"{source}: not a list of free providers: {exc!r}") from None
    models = parse_models(json.dumps([provider.model for provider in providers]), source)
    for provider, model in zip(providers, models):
        if (model.tier, model.provider, model.secret) != ("free", gateway.TOOL, provider.secret):
            raise CatalogError(f"{source}: {model.id!r} must be a free model of the gateway that uses its own secret")
    return providers


def add_model(home: Path, entry: dict[str, Any]) -> bool:
    """Add the model to <home>/models.json, one entry a line. False when its id is already there."""
    text, source = read_data(home, MODELS_FILENAME)
    parse_models(text, source)
    entries = json.loads(text)
    if any(item["id"] == entry["id"] for item in entries):
        return False
    lines = ",\n".join("  " + json.dumps(item, ensure_ascii=False) for item in [*entries, entry])
    updated = f"[\n{lines}\n]\n"
    parse_models(updated, MODELS_FILENAME)
    path = home / MODELS_FILENAME
    make_private_dir(home)
    atomic_write_text(path.resolve(), updated, **({"like": path.stat()} if path.exists() else {}))
    return True


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    parser = subcommands.add_parser("keys", help="guided setup for free API keys (needs notostack[secrets])")
    parser.add_argument("--test", action="store_true",
                        help="send one short request to each free model of the running gateway, and exit")
    parser.add_argument("--list", action="store_true", help="show the providers, their limits and links, and exit")
    parser.add_argument(
        "--profile", choices=PROFILES,
        help="for the test at the end: local models from laptop (Ollama) or pc (llama-swap); default as for `gateway start`",
    )
    parser.add_argument("--local-port", type=int, metavar="PORT", help="as for `notostack gateway start`")


def _describe(provider: FreeProvider, is_stored: bool) -> str:
    stored = " (a key is stored)" if is_stored else ""
    return (f"{provider.label}{stored}: {provider.model['id']}\n"
            f"     limits: {provider.limits_note}\n     your data: {provider.data_note}")


def _yes(ctx: "Context", question: str) -> bool:
    return is_accepted_answer(ctx.ask(f"{question} [y/N] "))


def _add_keys(ctx: "Context", home: Path, picked: Sequence[FreeProvider], stored: set[str]) -> list[FreeProvider]:
    store = cache(lambda: ctx.secret_store(home))
    ready = []
    for provider in picked:
        print(f"\n{provider.label}: create a key at {provider.key_url}")
        hint = "Enter keeps the stored one" if provider.secret in stored else "Enter skips it"
        value = ctx.read_secret(f"Paste the key (input hidden; {hint}): ").strip()
        if value:
            set_secret(store(), provider.secret, value)
            print(f"stored the key as {provider.secret}")
        elif provider.secret not in stored:
            print("skipped")
            continue
        added = add_model(home, provider.model)
        print(f"{provider.model['id']}: {'added to' if added else 'already in'} {home / MODELS_FILENAME}")
        ready.append(provider)
    return ready


def _offer_project(ctx: "Context", home: Path) -> None:
    project = current_project()
    if project is None or is_allowed(home, project, warn_stderr):
        return
    print(f"\nFree models get your prompts and code, so they are used only in projects listed in "
          f"{home / FREE_TIER_FILENAME}.")
    if _yes(ctx, f"Allow them in {project} and the folders below it?"):
        allow_project(home, project)
        print(f"allowed: {project}")


def _test(ctx: "Context", home: Path, ids: Sequence[str]) -> bool:
    """One request per model, recorded in the ledger. True when all answered."""
    catalog = load_models(home)
    ask = ctx.adapters(home)[gateway.TOOL]
    failed = 0
    for model_id in ids:
        try:
            answer = ask(model_id, TEST_PROMPT)
            headers, tokens = answer.headers, answer.tokens
            print(f"{model_id}: works ({tokens} tokens)")
        except AdapterError as exc:
            failed += 1
            headers, tokens = exc.headers, exc.completion.tokens if exc.completion else 0
            print(f"{model_id}: failed: {exc}")
        if headers is not None:
            record(home / LEDGER_FILENAME, catalog, model_id, 1, tokens, ctx.epoch, headers=headers)
    if failed:
        print(f"the provider's reason is near the end of {gateway.gateway_dir(home) / gateway.LOG_FILENAME}; "
              "to replace a wrong key, run this again")
    return not failed


def _offer_test(ctx: "Context", args: argparse.Namespace, home: Path, ready: Sequence[FreeProvider]) -> bool:
    if not gateway.is_supported() or not gateway.is_installed(home):
        print("\nThe models need the gateway: notostack install --only gateway (Linux and macOS)")
        return True
    profile, local_port = choose_options(home, args.profile, args.local_port)
    start = f"notostack gateway start --profile {profile}" + (f" --local-port {local_port}" if local_port else "")
    is_running = gateway.status(home).running
    print(f"\nA test {'restarts' if is_running else 'starts'} the gateway (profile {profile}) and sends "
          f"{TEST_PROMPT!r} once to each of: {', '.join(p.model['id'] for p in ready)}")
    if not _yes(ctx, "Run the test?"):
        print(f"to use the models, {'stop and start' if is_running else 'start'} the gateway: {start}")
        return True
    if is_running:
        gateway.stop(home)
    store = cache(lambda: ctx.secret_store(home))
    gateway.start(home, load_models(home), profile, lambda name: get_secret(store(), name),
                  local_port=local_port)
    mark_stopped(home, False)
    return _test(ctx, home, [provider.model["id"] for provider in ready])


def _test_all(ctx: "Context", home: Path) -> int:
    ids = [model.id for model in load_models(home) if (model.tier, model.provider) == ("free", gateway.TOOL)]
    if not ids:
        raise CatalogError("models.json has no free model of the gateway; add one with `notostack keys`")
    if not gateway.status(home).healthy:
        raise GatewayError("the gateway does not run; start it with `notostack gateway start`")
    return 0 if _test(ctx, home, ids) else FAILURE_EXIT_CODE


def run(args: argparse.Namespace, ctx: "Context") -> int:
    home = ctx.home()
    try:
        providers = load_free_providers(home)
        stored = {entry.name for entry in read_manifest(home).secrets}
        shown = [_describe(provider, provider.secret in stored) for provider in providers]
        if args.list:
            for provider, text in zip(providers, shown):
                print(f"{text}\n     key: {provider.key_url}")
            return 0
        if args.test:
            return _test_all(ctx, home)
        if not ctx.is_tty():
            print("error: this asks questions, so it needs a terminal; `notostack keys --list` does not",
                  file=sys.stderr)
            return FAILURE_EXIT_CODE
        picked = choose(ctx.ask, "Free API providers:", shown, ())
        ready = _add_keys(ctx, home, [providers[index] for index in picked], stored)
        if not ready:
            print("nothing was added")
            return 0
        _offer_project(ctx, home)
        is_working = _offer_test(ctx, args, home, ready)
        print("run `notostack install` again so that your agents' notes name the free models")
        return 0 if is_working else FAILURE_EXIT_CODE
    except EOFError:
        print("\nstopped; what was added so far stays", file=sys.stderr)
        return FAILURE_EXIT_CODE
    except HANDLED_ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
