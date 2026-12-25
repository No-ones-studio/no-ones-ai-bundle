"""The screen for the settings, in `notostack install` and as `notostack settings`, and ``change``, which puts a change
into effect: the gateway, the agents' files and the handoff plugins follow it. ``change`` asks nothing, so another
program can call it. The list itself and its file are in settings.py.
"""

import argparse
import json
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from notostack import gateway, handoff
from notostack.catalog import LOCAL_TIER, load_models
from notostack.consent import is_accepted_answer
from notostack.free_models import QUESTIONS, test_local
from notostack.gateway import LOCAL_PORTS, auto_model, is_agent_sized
from notostack.gateway_resume import bring_up, choose_options, local_models
from notostack.manifest import read_manifest
from notostack.menu import choose_one
from notostack.settings import (
    CHOICE, DEFAULTS, LOCAL_FIRST, LOCAL_ONLY, NUMBER, ORDER, ORDERS, SETTINGS,
    SETTINGS_FILENAME, SWITCH, Setting, SettingsError, check, describe, find, read, save, text,
)

if TYPE_CHECKING:
    from notostack.cli import Context

FAILURE_EXIT_CODE = 1
USAGE_EXIT_CODE = 2
AGENT_SETTINGS = ("lead", "helpers", "agent-picks-model", "final-check", "claude-review", "skip-models", "local-model", "local-context", "gateway-port")


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    parser = subcommands.add_parser("settings", help="see and change every setting, for example which model leads")
    parser.add_argument("name", nargs="?", help="one setting; without it: a screen on a terminal, else the list")
    parser.add_argument("value", nargs="?", help="its new value")
    parser.add_argument("--reset", action="store_true", help="back to the default: this setting, or without a name all")
    parser.add_argument("--list", action="store_true", help="print the list, without the screen")
    parser.add_argument("--json", action="store_true", help="print every setting with its choices, machine-readable")


def parse_pairs(pairs: list[str]) -> dict[str, Any]:
    """``NAME=VALUE`` from the command line."""
    changes = {}
    for pair in pairs:
        name, separator, value = pair.partition("=")
        if not separator:
            raise SettingsError(f"{pair!r} must be NAME=VALUE")
        changes[name] = check(name, value)
    return changes


def _shown(setting: Setting, value: Any) -> str:
    label = dict(setting.choices).get(value) if isinstance(value, str) else None
    return label or text(setting.name, value) or "none"


def _line(setting: Setting, value: Any) -> str:
    mark = "" if value == setting.default else " (yours)"
    return f"{setting.label}: {_shown(setting, value)}{mark}"


def _ask_value(setting: Setting, value: Any, ask: Callable[[str], str], home: Path) -> Any:
    """The new value, or the present one after Enter. Only a value that ``check`` takes is returned."""
    if setting.help:
        print(f"\n{setting.help}")
    if setting.kind in (CHOICE, ORDER, SWITCH):
        options = [(True, "on"), (False, "off")] if setting.kind == SWITCH else list(setting.choices)
        if setting.kind == ORDER:
            options += [(model.id, f"{model.id} first") for model in load_models(home)
                        if model.provider == gateway.TOOL and is_agent_sized(model)]
        values = [option for option, _ in options]
        picked = choose_one(ask, setting.label, [label for _, label in options], values.index(value) if value in values else 0)
        return values[picked]
    if setting.name == "local-model":
        found = local_models(_local_port(home))
        if found:
            options = ["", *found]
            picked = choose_one(ask, setting.label, ["none, or the ones in models.json", *found],
                                options.index(value) if value in options else 0)
            return options[picked]
        print("no program with local models answers on this computer now, so type the name")
    hint = "Enter keeps it, a minus sign empties it" if setting.kind != NUMBER else "Enter keeps it"
    while True:
        answer = ask(f"{setting.label} [{text(setting.name, value) or 'none'}; {hint}]: ").strip()
        if not answer:
            return value
        try:
            return check(setting.name, "" if answer == "-" and setting.kind != NUMBER else answer)
        except SettingsError as exc:
            print(exc)


def _local_port(home: Path) -> int:
    profile, port = choose_options(home, None, None)
    return port or LOCAL_PORTS[profile]


def offer_local_model(home: Path, ask: Callable[[str], str]) -> None:
    """Before the menu of `install`: without any model for the gateway, name one that a program here serves."""
    if any(model.provider == gateway.TOOL for model in load_models(home)) or not local_models(_local_port(home)):
        return
    print("\nThis computer serves local models, which your agents can use for free.")
    for name in ("local-model", "local-context"):
        save(home, {name: _ask_value(find(name), read(home)[name], ask, home)})
        if not read(home)["local-model"]:
            return


def _is_local(value: str, home: Path) -> bool:
    return value in (LOCAL_FIRST, LOCAL_ONLY) or any(m.id == value and m.tier == LOCAL_TIER for m in load_models(home))


def _offer_local_test(home: Path, ask: Callable[[str], str]) -> None:
    """One request with the questions of `notostack models --check`, so that the user knows before choosing."""
    model = next((m for m in load_models(home) if m.tier == LOCAL_TIER and m.provider == gateway.TOOL), None)
    if model is None:
        print("There is no local model yet: choose one under \"Local model\".")
        return
    if not is_accepted_answer(ask(f"Test {model.id} now? It is loaded for that and gets {len(QUESTIONS)} questions. [y/N] ")):
        return
    print("testing, up to 5 minutes...")
    found = test_local(_local_port(home), model.upstream or model.id)
    if not found.has_tools:
        print(f"{model.id} did not use its tool ({f'HTTP {found.status}' if found.status != 200 else 'wrong answer format'}), "
              "so it cannot lead an agent.")
        return
    verdict = "" if found.score >= 4 else " That is weak for leading; free models are the safer choice."
    print(f"{model.id}: {found.score} of {len(QUESTIONS)} right in {found.seconds:.0f} s, and it can use tools.{verdict}")


def edit(home: Path, ask: Callable[[str], str], groups: tuple[str, ...] | None = None) -> bool:
    """The screen: a numbered list, and a question for each number, until Enter. Saves each change; True after one."""
    is_changed = shows_all = False
    while True:
        values = read(home)
        shown = [s for s in SETTINGS if (groups is None or s.group in groups) and (shows_all or not s.is_advanced)]
        print(f"\nSettings (in {home / SETTINGS_FILENAME}):")
        for number, setting in enumerate(shown, start=1):
            print(f"  {number}. {_line(setting, values[setting.name])}")
        more = len(shown) + 1
        if not shows_all:
            print(f"  {more}. more: time limits, ports and other details")
        answer = ask("Number to change [Enter: done]: ").strip()
        if not answer:
            return is_changed
        if answer == str(more) and not shows_all:
            shows_all = True
            continue
        if not (answer.isdecimal() and 1 <= int(answer) <= len(shown)):
            print("please answer with a number from the list")
            continue
        setting = shown[int(answer) - 1]
        value = _ask_value(setting, values[setting.name], ask, home)
        if value == values[setting.name]:
            continue
        save(home, {setting.name: value})
        is_changed = True
        if setting.name == "lead" and _is_local(value, home):
            _offer_local_test(home, ask)


def differences(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    return [f"{s.name}: {text(s.name, before[s.name]) or 'none'} -> {text(s.name, after[s.name]) or 'none'}"
            for s in SETTINGS if before[s.name] != after[s.name]]


def warnings(home: Path) -> list[str]:
    """Settings that cannot do what they say with the models there are."""
    values, catalog, found = read(home), load_models(home), []
    names = {model.id for model in catalog}
    for name in ("lead", "helpers"):
        if values[name] not in ORDERS and values[name] not in names:
            found.append(f"{name}: there is no model {values[name]!r}; `notostack models` lists them")
        elif auto_model(catalog) and not auto_model(catalog, values[name]):
            found.append(f"{name}: no model fits {values[name]} (it needs a window of {gateway.AGENT_CONTEXT_TOKENS} tokens)")
    if values["local-model"] and values["local-context"] < gateway.AGENT_CONTEXT_TOKENS:
        found.append(f"local-context: agents need {gateway.AGENT_CONTEXT_TOKENS} or more, so they do not get {values['local-model']}")
    return found


def apply(ctx: "Context", before: Mapping[str, Any]) -> list[str]:
    """Bring the saved settings into what is installed. Returns what was done."""
    from notostack.setup_cli import refresh_agent_models  # it offers this module's screen

    home, after = ctx.home(), read(ctx.home())
    done = handoff.apply_settings(home, ctx.claude_dir(), before, after, ctx.claude_run)
    if any(before[name] != after[name] for name in AGENT_SETTINGS):
        done += refresh_agent_models(ctx)
    if before[gateway.DOCKER_SETTING] != after[gateway.DOCKER_SETTING] and gateway.is_recorded(home):
        try:
            done += gateway.move(home, ctx.gateway_run)
        except (gateway.GatewayError, OSError):
            save(home, {gateway.DOCKER_SETTING: before[gateway.DOCKER_SETTING]})  # the old one still runs
            raise
    if gateway.is_usable(home):
        restarted = bring_up(home, ctx.secret_store)
        done += [restarted] if restarted else []
    return done


def shown(line: str) -> str:
    return line if line.startswith(handoff.LEFT_ALONE) else f"applied: {line}"


def change(ctx: "Context", changes: Mapping[str, Any]) -> list[str]:
    """Save the changes (None: back to the default) and put them into effect. Returns what was done."""
    before = read(ctx.home())
    save(ctx.home(), changes)
    return apply(ctx, before)


def _print_list(home: Path) -> None:
    values, group = read(home), None
    for setting in SETTINGS:
        if setting.group != group:
            group = setting.group
            print(f"\n{group}")
        value = values[setting.name]
        print(f"  {setting.name:<21} {text(setting.name, value) or 'none':<16} {setting.label}"
              + ("" if value == setting.default else f" (default: {text(setting.name, setting.default) or 'none'})"))
    print(f"\nchange one: notostack settings NAME VALUE      explain one: notostack settings NAME\nfile: {home / SETTINGS_FILENAME}")


def _print_one(home: Path, name: str) -> None:
    setting = find(name)
    print(_line(setting, read(home)[name]))
    if setting.help:
        print(setting.help)
    for value, label in setting.choices:
        print(f"  {value}: {label}")
    if setting.kind == NUMBER:
        print(f"from {setting.minimum} to {setting.maximum}, default {setting.default}")


def run(args: argparse.Namespace, ctx: "Context") -> int:
    from notostack.setup_cli import HANDLED_ERRORS

    home = ctx.home()
    try:
        if args.json:
            print(json.dumps(describe(home), ensure_ascii=False))
            return 0
        if args.name and args.value is None and not args.reset:
            _print_one(home, args.name)
            return 0
        before = read(home)
        if args.reset:
            save(home, dict.fromkeys([args.name] if args.name else DEFAULTS))
        elif args.name:
            save(home, {args.name: args.value})
        elif ctx.is_tty() and not args.list:
            try:
                edit(home, ctx.ask)
            except EOFError:
                print()
        else:
            _print_list(home)
            return 0
        lines = differences(before, read(home))
        print("\n".join(lines) if lines else "nothing changed")
        for warning in warnings(home) if lines else ():
            print(f"warning: {warning}", file=sys.stderr)
        for line in apply(ctx, before) if lines else ():
            print(shown(line))
    except HANDLED_ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    return 0
