"""`notostack addons`, and the same screen at the end of `notostack install`: install, switch on or off, remove, and add
one's own. Each change is shown line by line and needs a yes, and a tool's license is asked once (docs/ADDONS.md)."""

import argparse
import json
import re
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from notostack import addons, settings_cli
from notostack.addons import Addon, AddonsError, Env, Status
from notostack.consent import has_consent, grant_consent, is_accepted_answer, license_lines
from notostack.free_tier import current_project
from notostack.manifest import ToolEntry, read_manifest, update_manifest
from notostack.menu import choose, choose_one

if TYPE_CHECKING:
    from notostack.cli import Context

FAILURE_EXIT_CODE = 1
USAGE_EXIT_CODE = 2
ACTIONS = ("on", "off", "remove")
REMOTE = re.compile(r"(?P<repo>[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+)@(?P<commit>[0-9a-f]{40})(:(?P<path>.+))?")
SOURCE_HELP = "a JSON file, a folder with addon.json, or OWNER/REPO@COMMIT[:FOLDER] on GitHub (the full commit)"

Choice = tuple[Status, str]


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    parser = subcommands.add_parser(
        "addons", help="optional tools, skills, plugins, agents and presets: install, switch on or off, remove, add your own")
    parser.add_argument("--list", action="store_true", help="only show them")
    parser.add_argument("--json", action="store_true", help="show them as JSON")
    actions = parser.add_subparsers(dest="action")
    for name, text in (("on", "install or switch on"), ("off", "switch off, and keep what is installed"),
                       ("remove", "undo it completely; one you added yourself is also forgotten")):
        action = actions.add_parser(name, help=text)
        action.add_argument("names", nargs="+", metavar="NAME")
        action.add_argument("--yes", action="store_true", help="do it without asking (does not accept licenses)")
        action.add_argument("--dry-run", action="store_true", help="show what would be done, and do nothing")
        if name == "on":
            action.add_argument("--accept-license", action="append", default=[], metavar="NAME",
                                help="accept the license of this add-on (repeatable)")
    adding = actions.add_parser("add", help="add one that is not shipped with notostack; nothing of it runs until `on`")
    adding.add_argument("source", help=SOURCE_HELP)
    checking = actions.add_parser("check", help="check a definition you are writing, and show what it would do here")
    checking.add_argument("source", help="a JSON file, or a folder with addon.json")


def environment(ctx: "Context") -> Env:
    env = Env(home=ctx.home(), claude=ctx.claude_dir(), fetch=ctx.fetch, run=ctx.addon_run,
              change_settings=lambda changes: settings_cli.change(ctx, changes))
    return addons.in_project(env, current_project())


def _statuses(env: Env) -> list[Status]:
    found, broken = addons.load(env.home)
    for line in broken:
        print(f"warning: {line}", file=sys.stderr)
    return [addons.status(addon, env) for addon in found.values()]


def _line(found: Status) -> str:
    own = "" if found.addon.is_shipped else " (added by you)"
    return f"{found.addon.name}{own}: {found.state}{f' ({found.note})' if found.note else ''}"


def _print_list(found: Sequence[Status]) -> None:
    for status in found:
        print(f"{_line(status)}\n    {status.addon.title}. {status.addon.about}")
    print("\nchange one: notostack addons on|off|remove NAME      add your own: notostack addons add SOURCE")


def _as_json(found: Status) -> dict[str, Any]:
    addon = found.addon
    return {"name": addon.name, "title": addon.title, "about": addon.about, "scope": addon.scope, "state": found.state,
            "note": found.note, "actions": found.actions, "shipped": addon.is_shipped, "version": addon.version,
            "license": addon.license}


def _plan(found: Status, action: str, env: Env) -> list[str]:
    if action == "on":
        return addons.plan_on(found, env)
    lines = addons.plan_off(found, env, action == "remove")
    if action == "remove" and not found.addon.is_shipped:
        lines.append(f"forget the add-on: delete {found.addon.folder}")
    return lines


def _show(choices: Sequence[Choice], env: Env) -> list[Choice]:
    """Print the plan. Returns the choices that change something."""
    wanted = []
    for found, action in choices:
        lines = _plan(found, action, env)
        if not lines:
            print(f"{found.addon.name}: nothing to do, it is {found.state}{f' ({found.note})' if found.note else ''}")
            continue
        print("\n".join([f"{found.addon.name}, {action}:", *(f"  {line}" for line in lines)]))
        wanted.append((found, action))
    return wanted


def _has_license(ctx: "Context", addon: Addon, accepted: frozenset[str], is_asked: bool) -> bool:
    if addon.spec is None:
        return True
    with_consent, granted = grant_consent(
        read_manifest(ctx.home()), addon.spec, accepted=accepted, ask=ctx.ask if is_asked else None, write=print,
        clock=ctx.clock)
    if granted:
        entry = next(e for e in with_consent.tools if (e.tool, e.pinned_version) == (addon.name, addon.version))
        update_manifest(ctx.home(), lambda m: replace(m, tools=(*_others(m.tools, addon.name), entry)))
    return granted


def _others(tools: Sequence[ToolEntry], name: str) -> tuple[ToolEntry, ...]:
    return tuple(tool for tool in tools if tool.tool != name)


def _do(ctx: "Context", found: Status, action: str, env: Env, accepted: frozenset[str], is_asked: bool) -> bool:
    addon = found.addon
    if action == "on":
        if not _has_license(ctx, addon, accepted, is_asked):
            print(f"{addon.name}: its license was not accepted, so nothing was done"
                  + ("" if is_asked else f" (pass --accept-license {addon.name})"), file=sys.stderr)
            return False
        addons.turn_on(found, env)
        print(f"{addon.name}: on (restart open agent sessions to load it)")
        return True
    addons.turn_off(found, env, action == "remove")
    is_unused = not any(entry["name"] == addon.name for entry in addons.read_state(env.home))
    if action == "remove" and is_unused:
        if any(tool.tool == addon.name for tool in read_manifest(env.home).tools):
            update_manifest(env.home, lambda m: replace(m, tools=_others(m.tools, addon.name)))
        addons.forget(env.home, addon)
    print(f"{addon.name}: {'removed' if action == 'remove' else 'off'}")
    return True


def _carry_out(ctx: "Context", choices: Sequence[Choice], env: Env, accepted: frozenset[str], is_asked: bool) -> bool:
    """Do each one; a failure does not stop the next. True when all of them worked."""
    results = []
    for found, action in choices:
        try:
            results.append(_do(ctx, found, action, env, accepted, is_asked))
        except _errors() as exc:
            print(f"error: {found.addon.name}: {exc}", file=sys.stderr)
            results.append(False)
    return all(results)


def _errors() -> tuple[type[Exception], ...]:
    from notostack.setup_cli import HANDLED_ERRORS  # imported here: setup_cli imports this module

    return HANDLED_ERRORS


NEW_LABELS = {addons.MISSING: "install it", addons.OLD: "update it"}  # what "on" means in these states
LABELS = {"on": "switch it on", "off": "switch it off, and keep it installed", "remove": "remove it"}


def screen(ctx: "Context", title: str) -> None:
    """Show the add-ons that can be here and ask what to change; Enter changes nothing. EOFError passes through."""
    env = environment(ctx)
    known = _statuses(env)
    found = [status for status in known if status.actions]
    if env.project is None:
        for status in (one for one in known if one.addon.scope == addons.PROJECT):
            print(f"\n{status.addon.name} is set up per repository. Inside one, run: notostack addons on {status.addon.name}")
    if not found:
        return
    picked = choose(ctx.ask, title, [f"{_line(s)}\n       {s.addon.title}" for s in found], ())
    choices = []
    for status in (found[index] for index in picked):
        print(f"\n{status.addon.title}. {status.addon.about}")
        options = [NEW_LABELS.get(status.state, LABELS[action]) if action == "on" else LABELS[action] for action in status.actions]
        answer = choose_one(ctx.ask, f"{status.addon.name}:", [*options, "leave it as it is"], 0)
        if answer < len(options):
            choices.append((status, status.actions[answer]))
    wanted = _show(choices, env)
    if wanted and is_accepted_answer(ctx.ask("Do all of the above? [y/N] ")):
        _carry_out(ctx, wanted, env, frozenset(), is_asked=True)
    elif wanted:
        print("nothing was changed")


def offer(ctx: "Context") -> None:
    """The step of `notostack install`. The rest is installed by then, so nothing here makes it fail."""
    try:
        screen(ctx, "\nOptional tools, for example for big projects. Enter leaves them as they are:")
    except EOFError:
        print("\noptional tools: nothing was changed")
    except _errors() as exc:
        print(f"warning: optional tools: {exc}", file=sys.stderr)


def _in_project(ctx: "Context") -> tuple[Env, list[Status]]:
    env = environment(ctx)
    return env, [found for found in _statuses(env) if found.addon.scope == addons.PROJECT] if env.project else []


def offer_for_project(ctx: "Context") -> None:
    """For `notostack add`: the per-repository add-ons that are worth it at this size. EOFError passes through."""
    env, known = _in_project(ctx)
    for found in known:
        least = found.addon.suggest_from_files
        if "on" not in found.actions or not least or addons.count_files(env.project) < least:
            continue
        print(f"\n{found.addon.title}. {found.addon.about}")
        wanted = _show([(found, "on")], env)
        if wanted and is_accepted_answer(ctx.ask("Set it up here? [y/N] ")):
            _carry_out(ctx, wanted, env, frozenset(), is_asked=True)


def on_in_project(ctx: "Context") -> list[str]:
    return [found.addon.name for found in _in_project(ctx)[1] if found.state == addons.ON]


def _run_action(args: argparse.Namespace, ctx: "Context", env: Env) -> int:
    known, broken = addons.load(env.home)
    unknown = [name for name in (*args.names, *getattr(args, "accept_license", ())) if name not in known]
    if unknown:
        print(f"unknown add-on: {', '.join(unknown)}; `notostack addons --list` shows them"
              + "".join(f"\n{line}" for line in broken), file=sys.stderr)
        return USAGE_EXIT_CODE
    interactive = ctx.is_tty() and not args.yes
    if not (args.dry_run or args.yes or interactive):
        print("error: not a terminal, so nothing was changed; pass --yes to do it, or --dry-run to preview", file=sys.stderr)
        return FAILURE_EXIT_CODE
    choices = [(addons.status(known[name], env), args.action) for name in dict.fromkeys(args.names)]
    absent = [found for found, _ in choices if found.state == addons.ABSENT and args.action == "on"]
    for found in absent:
        print(f"error: {_line(found)}", file=sys.stderr)
    if absent:
        return FAILURE_EXIT_CODE
    wanted = _show(choices, env)
    if args.dry_run:
        for found, action in wanted:
            spec = found.addon.spec
            if action == "on" and spec and not has_consent(read_manifest(env.home), spec.tool, spec.pinned_version):
                print("\n".join(license_lines(spec)))
        print("dry run: nothing was changed")
        return 0
    if not wanted:
        return 0
    if interactive and not is_accepted_answer(ctx.ask("Do all of the above? [y/N] ")):
        print("nothing was changed", file=sys.stderr)
        return FAILURE_EXIT_CODE
    accepted = frozenset(getattr(args, "accept_license", ()))
    return 0 if _carry_out(ctx, wanted, env, accepted, interactive) else FAILURE_EXIT_CODE


def _add(source: str, env: Env) -> Addon:
    remote = REMOTE.fullmatch(source)
    if remote is None or Path(source).exists():
        return addons.add(env.home, Path(source).expanduser())
    with tempfile.TemporaryDirectory(prefix="notostack-") as directory:
        env.fetch_repo(remote["repo"], remote["commit"], Path(directory))
        folder = Path(directory).resolve()
        found = (folder / (remote["path"] or ".")).resolve()
        if not found.is_relative_to(folder):
            raise AddonsError(f"{remote['path']} is outside the repository")
        if not found.exists() or found.is_dir() and not (found / addons.FILENAME).exists():
            raise AddonsError(f"{remote['repo']} has no {addons.FILENAME} in {remote['path'] or 'its top folder'}")
        return addons.add(env.home, found)


def _run_add(source: str, env: Env) -> int:
    addon = _add(source, env)
    print(f"added {addon.name}: {addon.title}. Nothing of it has run.\n"
          f"see what it would do: notostack addons on {addon.name} --dry-run\nswitch it on: notostack addons on {addon.name}")
    return 0


def _run_check(source: str, env: Env) -> int:
    addon = addons.load_file(Path(source).expanduser())
    found = addons.status(addon, env)
    print(f"the definition is valid\nhere: {_line(found)}")
    if found.state != addons.ABSENT:
        print("\n".join(["switching it on would:", *(f"  {line}" for line in addons.plan_on(found, env) or ["change nothing"])]))
    return 0


def run(args: argparse.Namespace, ctx: "Context") -> int:
    try:
        env = environment(ctx)
        if args.action in ACTIONS:
            return _run_action(args, ctx, env)
        if args.action == "add":
            return _run_add(args.source, env)
        if args.action == "check":
            return _run_check(args.source, env)
        if args.json:
            print(json.dumps([_as_json(found) for found in _statuses(env)], indent=2, ensure_ascii=False))
        elif args.list or not ctx.is_tty():
            _print_list(_statuses(env))
        else:
            screen(ctx, "Add-ons. Enter leaves them as they are:")
        return 0
    except EOFError:
        print("\nnothing was changed", file=sys.stderr)
    except _errors() as exc:
        print(f"error: {exc}", file=sys.stderr)
    return FAILURE_EXIT_CODE
