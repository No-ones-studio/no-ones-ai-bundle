"""`notostack install` and `notostack uninstall`: wire the pieces that edit the user's machine.

Each piece records itself in the manifest (hook group, rules blocks, gateway), so `uninstall`
only reads the manifest and calls the same pieces in reverse order. Nothing is written without
the user's yes: menus, one plan and one question (licenses apart), `--yes`, or nothing (DECISIONS di to dr, hj).
"""

import argparse
import difflib
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from notostack import (
    addons, addons_cli, agent_models, ccusage, claude_hooks, docker_setup, gateway, handoff, handover, joining,
    limits, observer, project, reservations, reviews, shared_rules, skills, sorting, task_log,
)
from notostack.agents import AGENTS, CLAUDE_CODE, CODEX, CODEX_OVERRIDE, HERMES, Agent, agent_root, found_agents, missing_message
from notostack.catalog import Model, load_models
from notostack.consent import has_consent, is_accepted_answer, license_lines
from notostack.delegate import DIRNAME as DELEGATE_DIRNAME
from notostack.doctor import render_text, run_checks
from notostack.free_cli import ask_once
from notostack.gateway import HELPER_MODEL, GatewayError
from notostack.gateway_resume import bring_up, is_outdated
from notostack.hook_handler import HANDOVER_MODULE, SORTING_MODULE, VAULT_EVENTS, VAULT_MODULE
from notostack.hook_log import LOCK_FILENAME, LOG_FILENAME, ROTATED_FILENAME
from notostack.ledger import LEDGER_FILENAME
from notostack.models_cli import check_when_due
from notostack.manifest import LOCK_SUFFIX, Manifest, read_manifest
from notostack.jsonkey import parse_object, serialize_like
from notostack.menu import choose
from notostack.paths import MANIFEST_FILENAME
from notostack.registry import ToolSpec, find_tool
from notostack.settings import LIMITS, LOCAL, MODELS, SESSIONS, read, restore, save, stored_text
from notostack.settings_cli import apply as apply_settings
from notostack.settings_cli import differences, edit, offer_local_model, parse_pairs, shown, warnings
from notostack.secretstore import SecretsError, delete_secret

if TYPE_CHECKING:
    from notostack.cli import Context

FAILURE_EXIT_CODE = 1
USAGE_EXIT_CODE = 2
GATEWAY_TOOL = "litellm"
# Without Docker, the gateway runs on Linux and macOS only (DECISIONS O12). A module constant so a test can flip it.
GATEWAY_SUPPORTED = os.name != "nt"
APPLY_PROMPT = "Apply all of the above? [y/N] "
HOOK_ITEM = "hook"
RULES_ITEM = "rules"
GATEWAY_ITEM = "gateway"
HANDOFF_ITEM = "handoff"
CCUSAGE_ITEM = "ccusage"
OBSERVER_ITEM = "observer"
MODELS_ITEM = "agent-models"
COOPERATE_ITEM = "cooperate"
PONYTAIL_ITEM = "ponytail"
CAVEMAN_ITEM = "caveman"
HANDOFF_SKILL_ITEM = "handoff-skill"
COMPONENTS = {  # every item, in the order of the menu, with what the menu says about it
    HOOK_ITEM: "routing hook: sets the model of some Claude Code subagents",
    RULES_ITEM: "rules block: advice in each agent's own instructions file",
    GATEWAY_ITEM: "gateway to local and free models (third party: LiteLLM; about 700 MB)",
    HANDOFF_ITEM: "idle handoff: two Claude Code plugins (one is third party)",
    CCUSAGE_ITEM: "ccusage: Codex CLI and Hermes usage in `notostack report` (third party)",
    OBSERVER_ITEM: "observer: a page in the browser for the settings and to watch the agents (third party: FastAPI)",
    MODELS_ITEM: "gateway models for Codex CLI (`--profile notostack`) and Hermes (its default, if it has no provider yet)",
    COOPERATE_ITEM: "cooperation: Claude Code and Hermes hand tasks to each other, and Claude reviews what Hermes built",
    PONYTAIL_ITEM: "Ponytail: the simplest solution that works, in Claude Code and Hermes (third party)",
    CAVEMAN_ITEM: "Caveman: terse replies, in Claude Code and Hermes (third party)",
    HANDOFF_SKILL_ITEM: "handoff skill for Hermes: a note to continue from in a new session (third party)",
}
ONLY_CHOICES = tuple(COMPONENTS)
DEFAULT_ITEMS = (  # Enter at the menu; a license is still asked
    HOOK_ITEM, RULES_ITEM, HANDOFF_ITEM, MODELS_ITEM, COOPERATE_ITEM, PONYTAIL_ITEM, CAVEMAN_ITEM, HANDOFF_SKILL_ITEM)
LICENSED_ITEMS = {GATEWAY_ITEM: GATEWAY_TOOL, HANDOFF_ITEM: handoff.TOOL, CCUSAGE_ITEM: ccusage.TOOL,
                  OBSERVER_ITEM: observer.TOOL,
                  **{item: found.tool for item, found in skills.SETS.items()}}
PAGE_PROMPT = ("Do you want a page in the browser for the settings, so that you need no terminal for them? It also shows what your "
               "agents do, and runs only on this computer (FastAPI, about 12 MB). [Y/n] ")
OPT_IN_BLOCKS = {  # never part of a plain --yes; once chosen, later installs keep it up to date
    MODELS_ITEM: agent_models.BLOCK_ID, COOPERATE_ITEM: shared_rules.COOPERATION_BLOCK_ID,
}
CLAUDE_ONLY_ITEMS = frozenset({HOOK_ITEM, HANDOFF_ITEM})
HANDLED_ERRORS = (
    claude_hooks.HooksError, shared_rules.SharedRulesError, GatewayError, handoff.HandoffError,
    ccusage.CcusageError, agent_models.AgentModelsError, skills.SkillsError, addons.AddonsError, project.ProjectError, SecretsError, ValueError, OSError,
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
        "install", help="set up the agents found here: the routing hook, the rules block, the idle handoff and, "
                        "optionally, the gateway, ccusage and the observer",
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
        help="accept a tool's license and install it (repeatable; today: litellm, auto-handoff, ccusage, fastapi, ponytail, caveman)",
    )
    install.add_argument(
        "--only", action="append", default=[], choices=ONLY_CHOICES, metavar="ITEM",
        help=f"plan only this item (repeatable; one of: {', '.join(ONLY_CHOICES)}; default: ask, or all of them)",
    )
    install.add_argument(
        "--set", action="append", default=[], metavar="NAME=VALUE",
        help="choose a setting, for example lead=local-first (repeatable; `notostack settings --list` shows them all)",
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


def _plan_hook(
    home: Path, claude: Path, manifest: Manifest, name: str = HOOK_ITEM, module: str = claude_hooks.MODULE, event: str | None = None,
) -> Item:
    settings = claude / claude_hooks.SETTINGS_FILENAME
    group = claude_hooks.hook_group(home, module=module)
    event = event or claude_hooks.HOOKS[module][0]
    previous = claude_hooks.recorded(manifest, settings, module, event)
    hook_before, hook_after, _ = claude_hooks.plan_hook(settings, group, previous, event)
    if settings.exists() and _relays(settings, hook_before):
        print(f"note: {settings} is laid out differently from how notostack writes JSON; the whole file will be "
              "re-laid-out (same data), and uninstall will not restore the old layout")
    return Item(name, settings, hook_before, hook_after, lambda: claude_hooks.install(home, claude, module=module, event=event),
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


def _plan_cooperation(home: Path, claude: Path, manifest: Manifest) -> list[Item]:
    planned: list[Item] = []
    recorded = shared_rules.recorded_paths(manifest, shared_rules.COOPERATION_BLOCK_ID)
    for name in shared_rules.COOPERATION_TEMPLATES:
        agent, root = AGENTS[name], agent_root(AGENTS[name], claude)
        path, before, after = shared_rules.plan(
            home, agent, root, (*recorded, *(item.path for item in planned)), shared_rules.COOPERATION_BLOCK_ID)
        planned.append(Item(
            f"{COOPERATE_ITEM} ({agent.label})", path, before, after,
            lambda name=name, root=root: shared_rules.install(home, {name: root}, shared_rules.COOPERATION_BLOCK_ID),
            adopts=path not in recorded and before == after,
        ))
    return planned


def _has_gateway(home: Path) -> bool:
    return GATEWAY_SUPPORTED or gateway.uses_docker(home)


def _plan_agent_models(home: Path, claude: Path, agents: tuple[Agent, ...], manifest: Manifest) -> list[Item]:
    if not _has_gateway(home):
        raise agent_models.AgentModelsError(
            "on Windows the gateway runs only in Docker (`notostack settings gateway-docker on`), so there are no models to connect")
    found = [agent for agent in found_agents(claude) if agent.name in agent_models.SUPPORTED]
    recorded = shared_rules.recorded_paths(manifest, agent_models.BLOCK_ID)
    able = [agent for agent in found if agent in agents
            or any(path.is_relative_to(agent_root(agent, claude)) for path in recorded)] or found
    if not able:
        raise agent_models.AgentModelsError("neither Codex CLI nor Hermes was found")
    catalog, planned = load_models(home), []
    for agent in able:
        root = agent_root(agent, claude)
        planned += [
            Item(f"{MODELS_ITEM} ({agent.label})", path, before, after,
                 lambda agent=agent, root=root: agent_models.install(home, agent.name, root, catalog),
                 adopts=path not in recorded and before == after)
            for path, before, after in agent_models.plan(home, agent.name, root, catalog, manifest)
        ]
        if agent.name == HERMES:
            planned += _plan_hermes_default(home, root, catalog)
    return planned


def _plan_hermes_default(home: Path, root: Path, catalog: Sequence[Model]) -> list[Item]:
    try:
        change = agent_models.plan_default(home, catalog)
    except agent_models.AgentModelsError as exc:
        print(f"note: Hermes's default model was not looked at: {exc}")
        return []
    if change is None:
        print(f"note: Hermes has a provider of its own, which stays its default; ours is `hermes --provider "
              f"{agent_models.PROVIDER}`")
        return []
    before, after = ("".join(f"{key}: {value}\n" for key, value in side.items() if value) for side in change)
    return [Item(f"{MODELS_ITEM} (Hermes's default, set with `hermes config`)", root / "config.yaml", before, after,
                 lambda: agent_models.set_default(home, catalog)),
            *_plan_helpers(home, root, change[1])]


def _plan_helpers(home: Path, root: Path, settings: Mapping[str, str | None]) -> list[Item]:
    """The note that makes Hermes use its subagents on its own, once they have the smaller model."""
    if settings["delegation.model"] != HELPER_MODEL:
        return []
    block_id = shared_rules.HELPERS_BLOCK_ID
    try:
        path, before, after = shared_rules.plan(home, AGENTS[HERMES], root, block_id=block_id)
    except shared_rules.SharedRulesError as exc:
        print(f"note: Hermes gets no note about its subagents: {exc}")
        return []
    return [Item(f"{MODELS_ITEM} (Hermes's subagents)", path, before, after,
                 lambda: shared_rules.install(home, {HERMES: root}, block_id))]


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
    if COOPERATE_ITEM in wanted:
        planned += _plan_cooperation(home, claude, manifest)
        planned += [_plan_hook(home, claude, manifest, f"{COOPERATE_ITEM} (notes between sessions, {event})", VAULT_MODULE, event)
                    for event in VAULT_EVENTS]
        if _has_gateway(home):  # it asks a model of the gateway
            planned.append(_plan_hook(home, claude, manifest, f"{COOPERATE_ITEM} (sorts your messages)", SORTING_MODULE))
            planned.append(_plan_hook(home, claude, manifest, f"{COOPERATE_ITEM} (large jobs go to Hermes first)", HANDOVER_MODULE))
    if MODELS_ITEM in wanted:
        planned += _plan_agent_models(home, claude, agents, manifest)
    return planned


def _set_up_before(home: Path, claude: Path, agent: Agent) -> bool:
    return agent_root(agent, claude) / agent.rules_file in shared_rules.recorded_paths(read_manifest(home))


def _choose_agents(ctx: "Context", names: list[str], asks: bool, matters: bool) -> tuple[Agent, ...]:
    """The agents to set up: the ones named, or chosen from those found. Raises when a named one is missing.

    ``matters`` is false when no wanted item differs per agent: then nothing is asked or said about agents.
    """
    claude = ctx.claude_dir()
    found = found_agents(claude)
    if names:
        chosen = tuple(agent for agent in AGENTS.values() if agent.name in names)
        for agent in chosen:
            if agent not in found:
                raise shared_rules.SharedRulesError(missing_message(agent, agent_root(agent, claude)))
        return chosen
    if asks and matters and len(found) > 1:
        picked = choose(ctx.ask, "Agents found:", [agent.label for agent in found], range(len(found)))
        return tuple(found[index] for index in picked)
    if AGENTS[CLAUDE_CODE] not in found:
        return found
    chosen = tuple(a for a in found if a.name == CLAUDE_CODE or _set_up_before(ctx.home(), claude, a))
    for agent in found:
        if matters and agent not in chosen:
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


def _report_gateway(chosen: bool, home: Path) -> bool:
    """Print the gateway's status line. True when it is to be installed."""
    if not _has_gateway(home):
        print("gateway: on Windows only in Docker (`notostack settings gateway-docker on`)")
    elif gateway.is_installed(home):
        print(f"gateway: installed at {home / 'gateway'}")
    elif not chosen:
        print(f"gateway: not installed (pass --accept-license {GATEWAY_TOOL} to install it)")
    else:
        how = "build a Docker image" if gateway.uses_docker(home) else f"create {home / 'gateway'} with uv"
        print(f"gateway: not installed; will {how} (hash-pinned {GATEWAY_TOOL}; uses the network)")
        return True
    return False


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


def _choose_items(ctx: "Context", args: argparse.Namespace, agents: tuple[Agent, ...], asks: bool) -> frozenset[str]:
    """The items to act on: the --only names, else the ones picked in the menu, else all the agents can have."""
    if args.only:
        return frozenset(args.only)
    has_claude = AGENTS[CLAUDE_CODE] in agents
    left_out = frozenset() if has_claude else CLAUDE_ONLY_ITEMS
    if asks and _has_gateway(ctx.home()) and {agent.name for agent in agents} & set(agent_models.SUPPORTED):
        offer_local_model(ctx.home(), ctx.ask)
    if agents == (AGENTS[CLAUDE_CODE],) and ccusage.TOOL not in args.accept_license:
        left_out |= {CCUSAGE_ITEM}  # the report reads Claude Code itself
    blocks = {block.block_id for block in read_manifest(ctx.home()).blocks}
    chosen_before = {item for item, block_id in OPT_IN_BLOCKS.items() if block_id in blocks}
    names = {agent.name for agent in agents}
    found = {agent.name for agent in found_agents(ctx.claude_dir())}
    if not {CLAUDE_CODE, HERMES} <= (found if COOPERATE_ITEM in chosen_before else names):
        left_out |= {COOPERATE_ITEM}
    connectable = (found if MODELS_ITEM in chosen_before else names) & set(agent_models.SUPPORTED)
    if not _has_gateway(ctx.home()) or not connectable or not (
            agent_models.gateway_models(load_models(ctx.home()))):
        left_out |= {MODELS_ITEM}
    if HERMES not in names:
        left_out |= {HANDOFF_SKILL_ITEM}
    if not names & {CLAUDE_CODE, HERMES}:
        left_out |= {PONYTAIL_ITEM, CAVEMAN_ITEM}
    offered = [item for item in ONLY_CHOICES if item not in left_out]
    if not asks:
        return frozenset(item for item in offered if item not in OPT_IN_BLOCKS or item in chosen_before)
    offered = [item for item in offered if item != OBSERVER_ITEM and (item != GATEWAY_ITEM or _has_gateway(ctx.home()))]
    commands = {CLAUDE_CODE: handoff.has_claude_command(), HERMES: agent_models.has_hermes_command()}
    needs = {HANDOFF_ITEM: (CLAUDE_CODE,), **dict.fromkeys(skills.SETS, tuple(names & {CLAUDE_CODE, HERMES}))}
    usual = [item for item in DEFAULT_ITEMS if all(commands.get(name) for name in needs.get(item, ()))]
    if MODELS_ITEM in offered or gateway.is_installed(ctx.home()):
        usual.append(GATEWAY_ITEM)
    default = [index for index, item in enumerate(offered)
               if item in usual or item in chosen_before or LICENSED_ITEMS.get(item) in args.accept_license]
    picked = choose(ctx.ask, "What to set up:", [COMPONENTS[item] for item in offered], default)
    has_page = observer.is_installed(ctx.home()) or ctx.ask(PAGE_PROMPT).strip().lower() in ("", "y", "yes")
    return frozenset([*(offered[index] for index in picked), *([OBSERVER_ITEM] if has_page else [])])


def _asks_for_claude_only(args: argparse.Namespace) -> list[str]:
    """The things named in the flags that only Claude Code can have."""
    named = [f"--only {item}" for item in args.only if item in CLAUDE_ONLY_ITEMS]
    if HANDOFF_SKILL_ITEM in args.only or HERMES in args.agent:
        return named  # Hermes can have the skill of the same tool
    return named + [f"--accept-license {tool}" for tool in args.accept_license if tool == handoff.TOOL]


def _show_items(planned: list[Item], items: list[Item]) -> None:
    for item in planned:
        if item not in items:
            print(f"{item.label}: already present in {item.path}")
    for item in items:
        print(f"{item.label}: {item.path}\n" + (
            "already present in the file; it will be adopted into the manifest (the file is not changed)"
            if item.adopts else _diff(item)))


def _report_handoff(ctx: "Context", chosen: bool, home: Path) -> bool:
    """Print the handoff's status line. True when it is to be installed."""
    planned = handoff.plan(home, ctx.claude_dir())
    if planned.is_installed:
        print(f"handoff: installed at {home / handoff.DIRNAME}")
        return False
    if not planned.plugins and not planned.sets_window:
        print("handoff: already set up outside notostack; left alone")
        return False
    window = (f"set {handoff.WINDOW_KEY} to {read(home)[handoff.WINDOW_SETTING]}" if planned.sets_window
              else f"keep your {handoff.WINDOW_KEY}")
    how = "will" if chosen else f"pass --accept-license {handoff.TOOL} to"
    print(f"handoff: not installed; {how} copy its catalog to {home / handoff.DIRNAME}, install these plugins with "
          f"`claude plugin`: {', '.join(planned.plugins) or 'none'} (obie/auto-handoff is pinned to one commit; "
          f"uses the network), and {window} in {ctx.claude_dir() / claude_hooks.SETTINGS_FILENAME}")
    return chosen


def _install_handoff(ctx: "Context", accepted: frozenset[str], interactive: bool) -> bool:
    done = handoff.install(
        ctx.home(), ctx.claude_dir(), _spec(ctx, handoff.TOOL), accepted=accepted,
        ask=ctx.ask if interactive else None, write=print, clock=ctx.clock, run=ctx.claude_run,
    )
    if done:
        print("applied: handoff (restart open Claude Code sessions to load it)")
    return done


def _report_ccusage(ctx: "Context", chosen: bool, home: Path) -> bool:
    """Print ccusage's status line. True when it is to be installed."""
    spec = _spec(ctx, ccusage.TOOL)
    if ccusage.is_installed(home, spec.pinned_version):
        print(f"ccusage: installed at {home / ccusage.DIRNAME}")
        return False
    print(ccusage.plan_line(home, spec) if chosen
          else f"ccusage: not installed (pass --accept-license {ccusage.TOOL} to install it)")
    return chosen


def _install_ccusage(ctx: "Context", accepted: frozenset[str], interactive: bool) -> bool:
    done = ccusage.install(
        ctx.home(), _spec(ctx, ccusage.TOOL), accepted=accepted, ask=ctx.ask if interactive else None, write=print,
        clock=ctx.clock, fetch=ctx.fetch,
    )
    if done:
        print("applied: ccusage")
    return done


def _report_observer(chosen: bool, home: Path) -> bool:
    """Print the observer's status line. True when it is to be installed."""
    if observer.is_installed(home):
        print(f"observer: installed at {home / observer.DIRNAME}; open it from the app menu or with `notostack observe`")
        return False
    print(observer.plan_line(home) if chosen
          else f"observer: not installed (pass --accept-license {observer.TOOL} to install it)")
    return chosen


def _install_observer(ctx: "Context", accepted: frozenset[str], interactive: bool) -> bool:
    done = observer.install(
        ctx.home(), _spec(ctx, observer.TOOL), accepted=accepted, ask=ctx.ask if interactive else None, write=print,
        clock=ctx.clock, run=ctx.gateway_run,
    )
    if done:
        print("applied: observer (open it from the app menu or with `notostack observe`)")
    return done


def _skill_roots(ctx: "Context", item: str, agents: tuple[Agent, ...]) -> dict[str, Path]:
    """Where an item of ``skills`` goes: the chosen agents that can have it."""
    able = {HERMES, *((CLAUDE_CODE,) if skills.SETS[item].has_claude_plugin else ())}
    return {agent.name: agent_root(agent, ctx.claude_dir()) for agent in agents if agent.name in able}


def _caveman_style(ctx: "Context", roots: dict[str, Path]) -> Item | None:
    """The block that turns Caveman on in every Hermes session, when it is not there yet."""
    if HERMES not in roots:
        return None
    path, before, after = shared_rules.plan(
        ctx.home(), AGENTS[HERMES], roots[HERMES], block_id=shared_rules.CAVEMAN_BLOCK_ID)
    return Item(CAVEMAN_ITEM, path, before, after, lambda: None) if before != after else None


def _report_skills(ctx: "Context", item: str, chosen: bool, agents: tuple[Agent, ...]) -> bool:
    roots = _skill_roots(ctx, item, agents)
    planned = skills.plan(ctx.home(), item, roots)
    lines = skills.describe(item, planned)
    style = _caveman_style(ctx, roots) if item == CAVEMAN_ITEM else None
    if not (planned.claude or planned.copies or style):
        print("\n".join([f"{item}: already set up", *(f"  {line}" for line in lines)]))
        return False
    tool = skills.SETS[item].tool
    print("\n".join([f"{item}: {'will' if chosen else f'pass --accept-license {tool} to'} (uses the network)",
                     *(f"  {line}" for line in lines), *([_diff(style)] if style else [])]))
    return chosen


def _install_skills(
    ctx: "Context", item: str, agents: tuple[Agent, ...], accepted: frozenset[str], interactive: bool,
) -> bool:
    roots = _skill_roots(ctx, item, agents)
    done = skills.install(
        ctx.home(), item, roots, _spec(ctx, skills.SETS[item].tool), accepted=accepted,
        ask=ctx.ask if interactive else None, write=print, clock=ctx.clock, run=ctx.claude_run,
    )
    if done and item == CAVEMAN_ITEM and HERMES in roots:
        shared_rules.install(ctx.home(), {HERMES: roots[HERMES]}, shared_rules.CAVEMAN_BLOCK_ID)
    if done:
        print(f"applied: {item} (restart open Claude Code and Hermes sessions to load it)")
    return done


def _report_optional(
    ctx: "Context", chosen: frozenset[str], wanted: frozenset[str], agents: tuple[Agent, ...],
) -> list[str]:
    """Print a status line for each wanted third-party item, and return those to install."""
    home = ctx.home()
    reports = {
        GATEWAY_ITEM: lambda: _report_gateway(GATEWAY_ITEM in chosen, home),
        HANDOFF_ITEM: lambda: _report_handoff(ctx, HANDOFF_ITEM in chosen, home),
        CCUSAGE_ITEM: lambda: _report_ccusage(ctx, CCUSAGE_ITEM in chosen, home),
        OBSERVER_ITEM: lambda: _report_observer(OBSERVER_ITEM in chosen, home),
        **{item: lambda item=item: _report_skills(ctx, item, item in chosen, agents) for item in skills.SETS},
    }
    return [item for item, report in reports.items() if item in wanted and report()]


def _apply(
    ctx: "Context", items: list[Item], optional: list[str], accepted: frozenset[str], interactive: bool,
    agents: tuple[Agent, ...],
) -> bool:
    """Apply the plan. Each third-party part asks for its license. True when anything was applied."""
    for item in items:
        item.apply()
        print(f"applied: {item.label}")
    if _changes_hermes(items):
        print(agent_models.reload_hermes())
    installers = {GATEWAY_ITEM: _install_gateway, HANDOFF_ITEM: _install_handoff, CCUSAGE_ITEM: _install_ccusage,
                  OBSERVER_ITEM: _install_observer, **{
        item: lambda ctx, accepted, interactive, item=item: _install_skills(ctx, item, agents, accepted, interactive)
        for item in skills.SETS}}
    return any([bool(items), *[installers[name](ctx, accepted, interactive) for name in optional]])


def _changes_hermes(items: Sequence[Item]) -> bool:
    return any(item.label.startswith(f"{MODELS_ITEM} ({AGENTS[HERMES].label}") for item in items)


def refresh_agent_models(ctx: "Context") -> list[str]:
    """After a changed setting: write the agents' files again where `agent-models` is installed."""
    home, manifest = ctx.home(), read_manifest(ctx.home())
    if not shared_rules.recorded_paths(manifest, agent_models.BLOCK_ID):
        return []
    items = [item for item in _plan_agent_models(home, ctx.claude_dir(), (), manifest) if item.before != item.after]
    for item in items:
        item.apply()
    return [*(item.label for item in items), *([agent_models.reload_hermes()] if _changes_hermes(items) else [])]


def _choose_settings(ctx: "Context", args: argparse.Namespace, wanted: frozenset[str], asks: bool) -> None:
    """Save the settings of --set, and after the menu show the screen with the ones that matter for the chosen items."""
    save(ctx.home(), parse_pairs(args.set))
    groups = ((MODELS, LOCAL) if wanted & {MODELS_ITEM, GATEWAY_ITEM} else ()) + ((SESSIONS,) if HANDOFF_ITEM in wanted else ())
    if asks and groups and not args.only:
        edit(ctx.home(), ctx.ask, (*groups, LIMITS))


def _starts_gateway(home: Path, wanted: frozenset[str], optional: list[str]) -> bool:
    return _has_gateway(home) and bool(wanted & {GATEWAY_ITEM, MODELS_ITEM}) and (
        GATEWAY_ITEM in optional or is_outdated(home))


def _bring_up_gateway(ctx: "Context") -> None:
    """The items work only with a gateway that runs and knows the models. A failure leaves them installed."""
    try:
        done = bring_up(ctx.home(), ctx.secret_store)
    except HANDLED_ERRORS as exc:
        print(f"warning: the gateway was not started: {exc}\nStart it with `notostack gateway start`", file=sys.stderr)
    else:
        print(f"applied: {done}" if done else "gateway: runs with the current models, or has none to serve")


def _apply_settings(ctx: "Context", before: Mapping[str, Any]) -> None:
    try:
        for line in apply_settings(ctx, before):
            print(shown(line))
    except HANDLED_ERRORS as exc:
        print(f"warning: the settings are saved, but not all of them took effect: {exc}", file=sys.stderr)


def _print_doctor(ctx: "Context") -> None:
    print("\nnotostack doctor:")
    print(render_text(run_checks(replace(ctx.environment(ctx.registry()), home=ctx.home()))), end="")


def _open_page(ctx: "Context") -> None:
    try:
        ctx.open_page(ctx.home(), "settings")
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"warning: {exc}\nOpen the page with `notostack observe`", file=sys.stderr)
    else:
        print("The page with the settings is open in your browser.")


def _ask_last(ctx: "Context", args: argparse.Namespace) -> None:
    if not args.only:
        addons_cli.offer(ctx)
    ask_once(ctx.home(), ctx.ask)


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
    asks = interactive and not args.dry_run
    is_kept, before, changed = False, None, []
    try:
        before, before_text = read(home), stored_text(home)
        agents = _choose_agents(ctx, args.agent, asks, matters=not args.only or bool({RULES_ITEM, *skills.SETS} & set(args.only)))
        has_claude = AGENTS[CLAUDE_CODE] in agents
        claude_only = _asks_for_claude_only(args)
        if agents and claude_only and not has_claude:
            print(f"{', '.join(claude_only)}: for Claude Code only, which is not among the agents to set up",
                  file=sys.stderr)
            return USAGE_EXIT_CODE
        if not agents and (not args.only or set(args.only) & {HOOK_ITEM, RULES_ITEM}):
            raise claude_hooks.HooksError(_none_found_message(ctx.claude_dir()))
        if asks and not args.only and not GATEWAY_SUPPORTED:
            docker_setup.offer(home, ctx.ask, is_needed=True)
        wanted = _choose_items(ctx, args, agents, asks)
        if asks and GATEWAY_SUPPORTED and GATEWAY_ITEM in wanted and not gateway.is_recorded(home):
            docker_setup.offer(home, ctx.ask, is_needed=False)
        _choose_settings(ctx, args, wanted, asks)
        changed = differences(before, read(home))
        if not args.dry_run and MODELS_ITEM in wanted:
            check_when_due(ctx, home)  # first, because the agents' files name the models
        planned = _plan_items(home, ctx.claude_dir(), wanted, agents)
        items = [item for item in planned if item.before != item.after or item.adopts]
        _show_items(planned, items)
        print("".join(f"setting {line}\n" for line in changed), end="")
        for warning in warnings(home):
            print(f"warning: {warning}", file=sys.stderr)
        licensed = frozenset(item for item, tool in LICENSED_ITEMS.items() if asks or tool in accepted)
        optional = _report_optional(ctx, licensed, wanted, agents)
        starts_gateway = _starts_gateway(home, wanted, optional)
        if starts_gateway:
            print("gateway: will be started, or restarted to load new code or models")
        if items or optional:
            print(f"manifest: {home / MANIFEST_FILENAME} records these changes (used by uninstall)")
        if args.dry_run:
            for item in optional:
                _preview_license(ctx, home, LICENSED_ITEMS[item])
            print("dry run: nothing was written")
            return 0
        if not (items or optional or starts_gateway or changed):
            print("nothing to change")
            if asks:
                _ask_last(ctx, args)
            return 0
        is_applied = (args.yes or _approved(ctx, APPLY_PROMPT)) and (
            _apply(ctx, items, optional, accepted, interactive, agents) or starts_gateway or bool(changed))
        is_kept = is_applied
    except EOFError:
        is_applied = False
    except HANDLED_ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    finally:
        if before is not None and not is_kept:
            restore(home, before_text)
    if not is_applied:
        print("nothing was applied", file=sys.stderr)
        return FAILURE_EXIT_CODE
    if starts_gateway:
        _bring_up_gateway(ctx)
    if changed:
        _apply_settings(ctx, before)
    if asks:
        _ask_last(ctx, args)
    _print_doctor(ctx)
    if asks and OBSERVER_ITEM in optional and observer.is_installed(home):
        _open_page(ctx)
    return 0


def _uninstall_lines(manifest: Manifest, purge: bool) -> list[str]:
    lines = [f"remove the {h.event} hook group from {h.path}" for h in manifest.hooks]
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
    try:
        (home / DELEGATE_DIRNAME).rmdir()  # only when empty: a patch in it may not have been applied
    except OSError:
        pass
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
    """Usage data that uninstall leaves in place: the hook decision log, the task log, the seen limits and the ledger."""
    names = (LOG_FILENAME, ROTATED_FILENAME, LOCK_FILENAME, LEDGER_FILENAME, LEDGER_FILENAME + LOCK_SUFFIX,
             task_log.FILENAME, task_log.FILENAME + ".1", task_log.FILENAME + LOCK_SUFFIX, limits.FILENAME)
    kept = [home / name for name in names if (home / name).exists()]
    kept += sorted([*(home / DELEGATE_DIRNAME).glob("*.patch"), *(home / DELEGATE_DIRNAME).glob("*.txt")])
    kept += sorted((home / addons.DIRNAME).glob(f"*/{addons.FILENAME}"))
    if not kept:
        return []
    return [f"kept {path}" for path in kept] + [
        f"these hold your usage data, unapplied patches or add-ons you added; to remove them, delete them yourself (and then {home} if it is empty)"
    ]


def _uninstall_all(ctx: "Context", manifest: Manifest, purge: bool) -> None:
    home = ctx.home()
    for warning in (*project.undo_all(home), *addons.undo_all(addons_cli.environment(ctx)), *agent_models.restore_default(home), *skills.uninstall(home, ctx.claude_run)):
        print(f"warning: {warning}", file=sys.stderr)
    if manifest.tools:
        gateway.uninstall(home)
        ccusage.uninstall(home)
        observer.uninstall(home)
        for warning in handoff.uninstall(home, ctx.claude_run):
            print(f"warning: {warning}", file=sys.stderr)
    shared_rules.uninstall(home)
    agent_models.remove_leftovers(manifest)
    for warning in claude_hooks.uninstall(home):
        print(f"warning: {warning}", file=sys.stderr)
    for name in (reviews.FILENAME, reviews.LOCK_FILENAME, sorting.REST_FILENAME, handover.LOCK_FILENAME, joining.LOCK_FILENAME, joining.JOINED_FILENAME):
        (home / name).unlink(missing_ok=True)
    for name in (handover.DIRNAME, reservations.DIRNAME):
        shutil.rmtree(home / name, ignore_errors=True)
    if purge and manifest.secrets:
        store = ctx.secret_store(home)
        for entry in manifest.secrets:
            delete_secret(store, entry.name)
    _remove_empty_manifest(home)


def run_uninstall(args: argparse.Namespace, ctx: "Context") -> int:
    home = ctx.home()
    if not (home / MANIFEST_FILENAME).exists() and not (
            home / addons.DIRNAME / addons.STATE_FILENAME).exists() and not (home / project.FILENAME).exists():
        print("nothing to uninstall")
        return 0
    interactive = ctx.is_tty() and not args.yes
    if not (args.dry_run or args.yes or interactive):
        print("error: not a terminal, so nothing was changed; pass --yes to remove, or --dry-run to preview", file=sys.stderr)
        return FAILURE_EXIT_CODE
    try:
        manifest = read_manifest(home)
        lines = [*_uninstall_lines(manifest, args.purge_secrets), *addons.undo_lines(addons_cli.environment(ctx)), *skills.uninstall_lines(home),
                 *project.undo_lines(home)]
        if (home / agent_models.DEFAULT_FILENAME).exists():
            lines.append("give Hermes back the default model it had")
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
