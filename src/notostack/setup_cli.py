"""`notostack install` and `notostack uninstall`: wire the pieces that edit the user's machine.

Each piece records itself in the manifest (hook group, rules blocks, gateway), so `uninstall`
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

from notostack import claude_hooks, gateway, handoff, shared_rules
from notostack.agents import AGENTS, CLAUDE_CODE, CODEX, CODEX_OVERRIDE, Agent, agent_root, found_agents, missing_message
from notostack.consent import has_consent, is_accepted_answer, license_lines
from notostack.gateway import GatewayError
from notostack.hook_log import LOCK_FILENAME, LOG_FILENAME, ROTATED_FILENAME
from notostack.ledger import LEDGER_FILENAME
from notostack.manifest import LOCK_SUFFIX, Manifest, ManifestError, read_manifest
from notostack.jsonkey import parse_object, serialize_like
from notostack.menu import choose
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
HANDOFF_PROMPT = "Install the idle handoff plugins (uses the network)? [y/N] "
HOOK_ITEM = "hook"
RULES_ITEM = "rules"
GATEWAY_ITEM = "gateway"
HANDOFF_ITEM = "handoff"
ONLY_CHOICES = (HOOK_ITEM, RULES_ITEM, GATEWAY_ITEM, HANDOFF_ITEM)
CLAUDE_ONLY_ITEMS = frozenset({HOOK_ITEM, HANDOFF_ITEM})
HANDLED_ERRORS = (
    claude_hooks.HooksError, shared_rules.SharedRulesError, GatewayError, handoff.HandoffError, SecretsError,
    ValueError, OSError,
)


@dataclass(frozen=True)
class Item:
    label: str
    path: Path
    before: str
    after: str
    apply: Callable[[], None]
    adopts: bool = False  # already in the file but not in the manifest: only the manifest changes


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    install = subcommands.add_parser(
        "install", help="set up the agents found here: the routing hook, the rules block and, optionally, the gateway "
                        "and the idle handoff",
    )
    install.add_argument(
        "--agent", action="append", default=[], choices=tuple(AGENTS), metavar="AGENT",
        help=f"set up only this agent (repeatable; one of: {', '.join(AGENTS)}; default: ask, or with --yes "
             "Claude Code if it is found and otherwise every agent found)",
    )
    install.add_argument("--dry-run", action="store_true", help="show each change as a diff and write nothing")
    install.add_argument(
        "--yes", action="store_true",
        help="apply every change without asking (does not accept licenses); with --only, applies only those items",
    )
    install.add_argument(
        "--accept-license", action="append", default=[], metavar="TOOL",
        help="accept a tool's license and install it (repeatable; today: litellm, auto-handoff)",
    )
    install.add_argument(
        "--only", action="append", default=[], choices=ONLY_CHOICES, metavar="ITEM",
        help="plan only this item (repeatable; one of: hook, rules, gateway, handoff; default: all of them)",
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


def _plan_rules(home: Path, agent: Agent, root: Path, manifest: Manifest, planned: list[Path]) -> Item:
    path, before, after = shared_rules.plan(home, agent, root, (*shared_rules.recorded_paths(manifest), *planned))
    override = root / CODEX_OVERRIDE
    if agent.name == CODEX and override.is_file() and override.stat().st_size:
        print(f"note: {override} exists, so Codex reads it instead of {agent.rules_file} and will not see this block")
    return Item(
        RULES_ITEM if agent.name == CLAUDE_CODE else f"{RULES_ITEM} ({agent.label})", path, before, after,
        lambda: shared_rules.install(home, {agent.name: root}),
        adopts=path not in shared_rules.recorded_paths(manifest) and before == after,
    )


def _plan_items(home: Path, claude: Path, wanted: frozenset[str], agents: tuple[Agent, ...]) -> list[Item]:
    """The wanted items that edit the agents' files, the hook first."""
    manifest = read_manifest(home)
    planned = []
    if HOOK_ITEM in wanted:
        if not claude.is_dir():
            raise claude_hooks.HooksError(claude_hooks.missing_claude_message(claude))
        planned.append(_plan_hook(home, claude, manifest))
    if RULES_ITEM in wanted:
        rules: list[Item] = []
        for agent in agents:
            paths = [item.path for item in rules]
            rules.append(_plan_rules(home, agent, agent_root(agent, claude), manifest, paths))
        planned += rules
    return planned


def _set_up_before(home: Path, claude: Path, agent: Agent) -> bool:
    return agent_root(agent, claude) / agent.rules_file in shared_rules.recorded_paths(read_manifest(home))


def _choose_agents(ctx: "Context", names: list[str], asks: bool) -> tuple[Agent, ...]:
    """The agents to set up: the ones named, or chosen from those found. Raises when a named one is missing."""
    claude = ctx.claude_dir()
    found = found_agents(claude)
    if names:
        chosen = tuple(agent for agent in AGENTS.values() if agent.name in names)
        for agent in chosen:
            if agent not in found:
                raise shared_rules.SharedRulesError(missing_message(agent, agent_root(agent, claude)))
        return chosen
    if asks and len(found) > 1:
        picked = choose(ctx.ask, "Agents found:", [agent.label for agent in found], range(len(found)))
        return tuple(found[index] for index in picked)
    if AGENTS[CLAUDE_CODE] not in found:
        return found
    chosen = tuple(a for a in found if a.name == CLAUDE_CODE or _set_up_before(ctx.home(), claude, a))
    for agent in found:
        if agent not in chosen:
            print(f"note: {agent.label} was found too; to set it up, run notostack install --agent {agent.name}")
    return chosen


def _none_found_message(claude: Path) -> str:
    others = " and ".join(f"{a.label} ({agent_root(a, claude)})" for a in AGENTS.values() if a.name != CLAUDE_CODE)
    return f"{claude_hooks.missing_claude_message(claude)}. Also looked for {others}"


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


def _spec(ctx: "Context", tool: str) -> ToolSpec:
    spec = find_tool(ctx.registry(), tool)
    if spec is None:
        raise GatewayError(f"{tool} is not in the tool registry")
    return spec


def _install_gateway(ctx: "Context", accepted: frozenset[str], interactive: bool) -> bool:
    return gateway.install(
        ctx.home(), _spec(ctx, GATEWAY_TOOL), accepted=accepted, ask=ctx.ask if interactive else None, write=print,
        clock=ctx.clock, run=ctx.gateway_run,
    )


def _preview_license(ctx: "Context", home: Path, tool: str) -> None:
    """Dry run: print the license text the install would show before installing the tool. Records nothing.

    Like the install, it prints nothing when consent is already recorded.
    """
    spec = _spec(ctx, tool)
    if has_consent(read_manifest(home), spec.tool, spec.pinned_version):
        return
    for line in license_lines(spec):
        print(line)


def _selected(args: argparse.Namespace, has_claude: bool) -> frozenset[str]:
    """The items to act on: the --only names, or every item the chosen agents can have when none was named."""
    return frozenset(args.only) or frozenset(ONLY_CHOICES) - (frozenset() if has_claude else CLAUDE_ONLY_ITEMS)


def _asks_for_claude_only(args: argparse.Namespace) -> list[str]:
    """The things named in the flags that only Claude Code can have."""
    named = [f"--only {item}" for item in args.only if item in CLAUDE_ONLY_ITEMS]
    return named + [f"--accept-license {tool}" for tool in args.accept_license if tool == handoff.TOOL]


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


def _report_handoff(
    ctx: "Context", wanted: frozenset[str], accepted: frozenset[str], home: Path,
) -> tuple[bool, bool]:
    """Print the handoff's status line when it is wanted: whether the flag asks for it, and whether it can be offered."""
    if HANDOFF_ITEM not in wanted:
        return False, False
    planned = handoff.plan(home, ctx.claude_dir())
    if planned.is_installed:
        print(f"handoff: installed at {home / handoff.DIRNAME}")
        return False, False
    if not planned.plugins and not planned.sets_window:
        print("handoff: already set up outside notostack; left alone")
        return False, False
    window = (f"set {handoff.WINDOW_KEY} to {handoff.WINDOW_TOKENS}" if planned.sets_window
              else f"keep your {handoff.WINDOW_KEY}")
    is_requested = handoff.TOOL in accepted
    how = "will" if is_requested else f"pass --accept-license {handoff.TOOL} to"
    print(f"handoff: not installed; {how} copy its catalog to {home / handoff.DIRNAME}, install these plugins with "
          f"`claude plugin`: {', '.join(planned.plugins) or 'none'} (obie/auto-handoff is pinned to one commit; "
          f"uses the network), and {window} in {ctx.claude_dir() / claude_hooks.SETTINGS_FILENAME}")
    return is_requested, True


def _handoff_step(ctx: "Context", requested: bool, offered: bool, accepted: frozenset[str], interactive: bool) -> bool:
    if not (requested or (offered and interactive and _approved(ctx, HANDOFF_PROMPT))):
        return False
    done = handoff.install(
        ctx.home(), ctx.claude_dir(), _spec(ctx, handoff.TOOL), accepted=accepted,
        ask=ctx.ask if interactive else None, write=print, clock=ctx.clock, run=ctx.claude_run,
    )
    if done:
        print("applied: handoff (restart open Claude Code sessions to load it)")
    return done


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
    try:
        agents = _choose_agents(ctx, args.agent, asks=interactive and not args.dry_run)
        has_claude = AGENTS[CLAUDE_CODE] in agents
        claude_only = _asks_for_claude_only(args)
        if agents and claude_only and not has_claude:
            print(f"{', '.join(claude_only)}: for Claude Code only, which is not among the agents to set up",
                  file=sys.stderr)
            return USAGE_EXIT_CODE
        wanted = _selected(args, has_claude or bool(claude_only))
        if not agents and wanted & {HOOK_ITEM, RULES_ITEM}:
            raise claude_hooks.HooksError(_none_found_message(ctx.claude_dir()))
        planned = _plan_items(home, ctx.claude_dir(), wanted, agents)
        items = [item for item in planned if item.before != item.after or item.adopts]
        _show_items(planned, items)
        requested = _report_gateway(wanted, accepted, home)
        handoff_requested, handoff_offered = _report_handoff(ctx, wanted, accepted, home)
        if items or requested or handoff_requested:
            print(f"manifest: {home / MANIFEST_FILENAME} records these changes (used by uninstall)")
        if args.dry_run:
            if requested:
                _preview_license(ctx, home, GATEWAY_TOOL)
            if handoff_requested:
                _preview_license(ctx, home, handoff.TOOL)
            print("dry run: nothing was written")
            return 0
        applied = _apply_items(ctx, items, args.yes)
        gateway_done = _gateway_step(ctx, wanted, requested, accepted, interactive, home)
        handoff_done = _handoff_step(ctx, handoff_requested, handoff_offered, accepted, interactive)
    except HANDLED_ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    if items and not applied and not gateway_done and not handoff_done:
        print("nothing was applied", file=sys.stderr)
        return FAILURE_EXIT_CODE
    return 0


def _uninstall_lines(manifest: Manifest, purge: bool) -> list[str]:
    lines = [f"remove the hook group from {h.path}" for h in manifest.hooks]
    lines += [f"remove the {b.block_id} block from {b.path}" for b in manifest.blocks]
    keys = [(k.path, k.key) for t in manifest.tools for k in t.json_keys]
    lines += [f"remove {key} from {path} (kept if you changed it)" for path, key in keys]
    edited = {path for path, _ in keys}  # files that only lose a key, so they are not listed as removed
    removed = [(t.tool, [f for f in t.files_touched if f not in edited]) for t in manifest.tools]
    lines += [f"remove {tool}: {', '.join(files)}" for tool, files in removed if files]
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
        for warning in handoff.uninstall(home, ctx.claude_run):
            print(f"warning: {warning}", file=sys.stderr)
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
