"""`notostack install` and `notostack uninstall`: wire the pieces that edit the user's machine.

Each piece records itself in the manifest (hook group, CLAUDE.md block, gateway), so `uninstall`
only reads the manifest and calls the same pieces in reverse order. Nothing is written without
the user's yes: a diff per item and one question each, `--yes`, or nothing (DECISIONS di to dr).
"""

import argparse
import difflib
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from notostack import claude_hooks, gateway, shared_rules
from notostack.consent import has_consent, is_accepted_answer, license_lines
from notostack.gateway import GatewayError
from notostack.hook_log import LOCK_FILENAME, LOG_FILENAME, ROTATED_FILENAME
from notostack.ledger import LEDGER_FILENAME
from notostack.manifest import LOCK_SUFFIX, Manifest, ManifestError, read_manifest
from notostack.jsonkey import parse_object, serialize_like
from notostack.markers import HTML_STYLE, upsert_block
from notostack.paths import MANIFEST_FILENAME
from notostack.registry import ToolSpec, find_tool
from notostack.secretstore import SecretsError, delete_secret

if TYPE_CHECKING:
    from notostack.cli import Context

FAILURE_EXIT_CODE = 1
USAGE_EXIT_CODE = 2
GATEWAY_TOOL = "litellm"
# The gateway runs on Linux and macOS only (DECISIONS O12). A module constant so a test can flip it.
GATEWAY_SUPPORTED = os.name != "nt"
APPLY_PROMPT = "Apply this change? [y/N] "
GATEWAY_PROMPT = "Install the gateway (uses the network)? [y/N] "
HOOK_ITEM = "hook"
RULES_ITEM = "rules"
GATEWAY_ITEM = "gateway"
ONLY_CHOICES = (HOOK_ITEM, RULES_ITEM, GATEWAY_ITEM)
HANDLED_ERRORS = (claude_hooks.HooksError, shared_rules.SharedRulesError, GatewayError, SecretsError, ValueError, OSError)


@dataclass(frozen=True)
class Item:
    label: str
    path: Path
    before: str
    after: str
    apply: Callable[[], None]
    adopts: bool = False  # already in the file but not in the manifest: only the manifest changes


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    install = subcommands.add_parser("install", help="add the routing hook, the CLAUDE.md block and (optionally) the gateway")
    install.add_argument("--dry-run", action="store_true", help="show each change as a diff and write nothing")
    install.add_argument(
        "--yes", action="store_true",
        help="apply every change without asking (does not accept licenses); with --only, applies only those items",
    )
    install.add_argument(
        "--accept-license", action="append", default=[], metavar="TOOL",
        help="accept a tool's license and install it (repeatable; today: litellm)",
    )
    install.add_argument(
        "--only", action="append", default=[], choices=ONLY_CHOICES, metavar="ITEM",
        help="plan only this item (repeatable; one of: hook, rules, gateway; default: all of them)",
    )
    uninstall = subcommands.add_parser("uninstall", help="remove everything the manifest records, in reverse order")
    uninstall.add_argument("--dry-run", action="store_true", help="show what would be removed, with diffs, and write nothing")
    uninstall.add_argument("--yes", action="store_true", help="remove without asking")
    uninstall.add_argument("--purge-secrets", action="store_true", help="also delete the stored secrets (kept by default)")


def _diff(item: Item) -> str:
    source = f"{item.path}" if item.path.exists() else f"{item.path} (new)"
    lines = difflib.unified_diff(
        item.before.splitlines(), item.after.splitlines(), fromfile=source, tofile=f"{item.path}", lineterm="",
    )
    return "\n".join(lines)


def _relays(path: Path, text: str) -> bool:
    """True when writing the file back would change its layout even with no edit (DECISIONS dt)."""
    return bool(text) and serialize_like(parse_object(text), text) != text


def _plan_hook(home: Path, claude: Path, manifest: Manifest) -> Item:
    settings = claude / claude_hooks.SETTINGS_FILENAME
    group = claude_hooks.hook_group(home)
    previous = next((h for h in manifest.hooks if (h.path, h.event) == (str(settings), claude_hooks.EVENT)), None)
    hook_before, hook_after, _ = claude_hooks.plan_hook(settings, group, previous)
    if settings.exists() and _relays(settings, hook_before):
        print(f"note: {settings} is laid out differently from how notostack writes JSON; the whole file will be "
              "re-laid-out (same data), and uninstall will not restore the old layout")
    return Item(HOOK_ITEM, settings, hook_before, hook_after, lambda: claude_hooks.install(home, claude),
                adopts=previous is None and hook_before == hook_after)


def _plan_rules(home: Path, claude: Path, manifest: Manifest) -> Item:
    target = shared_rules.TARGETS["claude-code"]
    rules = claude / target.filename
    has_block = any((b.path, b.block_id) == (str(rules), target.block_id) for b in manifest.blocks)
    rules_before = rules.read_bytes().decode("utf-8") if rules.exists() else ""
    rules_after = upsert_block(rules_before, target.block_id, shared_rules.render(home), HTML_STYLE)
    return Item(
        RULES_ITEM, rules, rules_before, rules_after, lambda: shared_rules.install(home, {"claude-code": claude}),
        adopts=not has_block and rules_before == rules_after,
    )


def _plan_items(home: Path, claude: Path, wanted: frozenset[str]) -> list[Item]:
    """The wanted Claude Code items, hook first. Claude Code must exist only when one of them is wanted."""
    if not wanted & {HOOK_ITEM, RULES_ITEM}:
        return []
    if not claude.is_dir():
        raise claude_hooks.HooksError(claude_hooks.missing_claude_message(claude))
    manifest = read_manifest(home)
    planned = []
    if HOOK_ITEM in wanted:
        planned.append(_plan_hook(home, claude, manifest))
    if RULES_ITEM in wanted:
        planned.append(_plan_rules(home, claude, manifest))
    return planned


def _approved(ctx: "Context", prompt: str) -> bool:
    try:
        return is_accepted_answer(ctx.ask(prompt))
    except EOFError:
        return False


def _gateway_plan(accepted: frozenset[str], home: Path) -> tuple[str, bool]:
    """The line to print for the gateway step, and whether the flag asks for it."""
    if not GATEWAY_SUPPORTED:
        return "gateway: not offered on this OS (Windows)", False
    if gateway.is_installed(home):
        return f"gateway: installed at {home / 'gateway'}", False
    if GATEWAY_TOOL not in accepted:
        return f"gateway: not installed (pass --accept-license {GATEWAY_TOOL} to install it)", False
    return (f"gateway: not installed; will create {home / 'gateway'} with uv "
            f"(hash-pinned {GATEWAY_TOOL}; uses the network)"), True


def _gateway_spec(ctx: "Context") -> ToolSpec:
    spec = find_tool(ctx.registry(), GATEWAY_TOOL)
    if spec is None:
        raise GatewayError(f"{GATEWAY_TOOL} is not in the tool registry")
    return spec


def _install_gateway(ctx: "Context", accepted: frozenset[str], interactive: bool) -> bool:
    return gateway.install(
        ctx.home(), _gateway_spec(ctx), accepted=accepted, ask=ctx.ask if interactive else None, write=print,
        clock=ctx.clock, run=ctx.gateway_run,
    )


def _preview_license(ctx: "Context", home: Path) -> None:
    """Dry run: print the license text the install would show before installing the gateway. Records nothing.

    Like the install, it prints nothing when consent is already recorded.
    """
    spec = _gateway_spec(ctx)
    if has_consent(read_manifest(home), spec.tool, spec.pinned_version):
        return
    for line in license_lines(spec):
        print(line)


def _selected(args: argparse.Namespace) -> frozenset[str]:
    """The items to act on: the --only names, or every item when none was named."""
    return frozenset(args.only) or frozenset(ONLY_CHOICES)


def _show_items(planned: list[Item], items: list[Item]) -> None:
    for item in planned:
        if item not in items:
            print(f"{item.label}: already present in {item.path}")
    for item in items:
        print(f"{item.label}: {item.path}\n" + (
            "already present in the file; it will be adopted into the manifest (the file is not changed)"
            if item.adopts else _diff(item)))


def _report_gateway(wanted: frozenset[str], accepted: frozenset[str], home: Path) -> bool:
    """Print the gateway's status line when the gateway is wanted. True when the flag asks for it."""
    if GATEWAY_ITEM not in wanted:
        return False
    line, requested = _gateway_plan(accepted, home)
    print(line)
    return requested


def _apply_items(ctx: "Context", items: list[Item], yes: bool) -> list[Item]:
    applied = [item for item in items if yes or _approved(ctx, APPLY_PROMPT)]
    for item in applied:
        item.apply()
        print(f"applied: {item.label}")
    return applied


def _gateway_step(
    ctx: "Context", wanted: frozenset[str], requested: bool, accepted: frozenset[str], interactive: bool, home: Path,
) -> bool:
    """Install the gateway when the flag asked for it or, interactively, the user says yes. True when installed."""
    offered = (GATEWAY_ITEM in wanted and not requested and GATEWAY_SUPPORTED and interactive
               and not gateway.is_installed(home))
    if not (requested or (offered and _approved(ctx, GATEWAY_PROMPT))):
        return False
    return _install_gateway(ctx, accepted, interactive)


def run_install(args: argparse.Namespace, ctx: "Context") -> int:
    accepted = frozenset(args.accept_license)
    unknown = sorted(name for name in accepted if find_tool(ctx.registry(), name) is None)
    if unknown:
        print(f"unknown tool: {', '.join(unknown)}", file=sys.stderr)
        return USAGE_EXIT_CODE
    interactive = ctx.is_tty() and not args.yes
    if not (args.dry_run or args.yes or interactive):
        print("error: not a terminal, so nothing was changed; pass --yes to apply, or --dry-run to preview", file=sys.stderr)
        return FAILURE_EXIT_CODE
    home = ctx.home()
    wanted = _selected(args)
    try:
        planned = _plan_items(home, ctx.claude_dir(), wanted)
        items = [item for item in planned if item.before != item.after or item.adopts]
        _show_items(planned, items)
        requested = _report_gateway(wanted, accepted, home)
        if items or requested:
            print(f"manifest: {home / MANIFEST_FILENAME} records these changes (used by uninstall)")
        if args.dry_run:
            if requested:
                _preview_license(ctx, home)
            print("dry run: nothing was written")
            return 0
        applied = _apply_items(ctx, items, args.yes)
        gateway_done = _gateway_step(ctx, wanted, requested, accepted, interactive, home)
    except HANDLED_ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    if items and not applied and not gateway_done:
        print("nothing was applied", file=sys.stderr)
        return FAILURE_EXIT_CODE
    return 0


def _uninstall_lines(manifest: Manifest, purge: bool) -> list[str]:
    lines = [f"remove the hook group from {h.path}" for h in manifest.hooks]
    lines += [f"remove the {b.block_id} block from {b.path}" for b in manifest.blocks]
    lines += [f"remove {t.tool}: {', '.join(t.files_touched)}" for t in manifest.tools]
    verb = "delete" if purge else "keep (use --purge-secrets to delete)"
    lines += [f"{verb} secret {s.name}" for s in manifest.secrets]
    return lines


def _removal_diffs(manifest: Manifest) -> list[str]:
    """What uninstall would do to each of the user's files that is still there."""
    plans = [(Path(h.path), *claude_hooks.plan_removal(h)[:2]) for h in manifest.hooks if Path(h.path).exists()]
    plans += [(Path(b.path), *shared_rules.plan_removal(b)) for b in manifest.blocks if Path(b.path).exists()]
    return [
        f"delete {path} (notostack created it and nothing else is in it)" if after is None
        else _diff(Item("", path, before, after, lambda: None))
        for path, before, after in plans if before != after
    ]


def _remove_empty_manifest(home: Path) -> None:
    manifest = read_manifest(home)
    if manifest.tools or manifest.hooks or manifest.blocks or manifest.secrets:
        return
    (home / MANIFEST_FILENAME).unlink(missing_ok=True)
    (home / (MANIFEST_FILENAME + LOCK_SUFFIX)).unlink(missing_ok=True)
    try:
        home.rmdir()  # only when empty: a ledger or catalog override is the user's
    except OSError:
        pass


def _kept_lines(home: Path) -> list[str]:
    """Usage data that uninstall leaves in place: the hook decision log and the ledger."""
    names = (LOG_FILENAME, ROTATED_FILENAME, LOCK_FILENAME, LEDGER_FILENAME, LEDGER_FILENAME + LOCK_SUFFIX)
    kept = [home / name for name in names if (home / name).exists()]
    if not kept:
        return []
    return [f"kept {path}" for path in kept] + [
        f"these hold your usage data; to remove them, delete them yourself (and then {home} if it is empty)"
    ]


def _uninstall_all(ctx: "Context", manifest: Manifest, purge: bool) -> None:
    home = ctx.home()
    if manifest.tools:
        gateway.uninstall(home)
    shared_rules.uninstall(home)
    for warning in claude_hooks.uninstall(home):
        print(f"warning: {warning}", file=sys.stderr)
    if purge and manifest.secrets:
        store = ctx.secret_store(home)
        for entry in manifest.secrets:
            delete_secret(store, entry.name)
    _remove_empty_manifest(home)


def run_uninstall(args: argparse.Namespace, ctx: "Context") -> int:
    home = ctx.home()
    if not (home / MANIFEST_FILENAME).exists():
        print("nothing to uninstall")
        return 0
    interactive = ctx.is_tty() and not args.yes
    if not (args.dry_run or args.yes or interactive):
        print("error: not a terminal, so nothing was changed; pass --yes to remove, or --dry-run to preview", file=sys.stderr)
        return FAILURE_EXIT_CODE
    try:
        manifest = read_manifest(home)
        lines = _uninstall_lines(manifest, args.purge_secrets)
        print("\n".join(lines) if lines else "the manifest records nothing to remove")
        if args.dry_run:
            print("\n".join([*_removal_diffs(manifest), "dry run: nothing was written"]))
            return 0
        names = ", ".join(s.name for s in manifest.secrets) if args.purge_secrets else ""
        prompt = "Remove the above" + (f" and delete the secrets {names}" if names else "") + "? [y/N] "
        if interactive and not _approved(ctx, prompt):
            print("nothing was removed", file=sys.stderr)
            return FAILURE_EXIT_CODE
        _uninstall_all(ctx, manifest, args.purge_secrets)
    except HANDLED_ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    print("\n".join(["uninstalled", *_kept_lines(home)]))
    return 0
