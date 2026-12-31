import argparse
import getpass
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

from notostack import __version__
from notostack.addons import run_command as run_addon_command
from notostack.addons_cli import add_parsers as add_addons_parsers
from notostack.addons_cli import run as run_addons
from notostack.adapters import Adapter, build_adapters
from notostack.ccusage import Fetch, RunReport, download
from notostack.ccusage import run_report as run_ccusage
from notostack.claude_hooks import claude_dir
from notostack.consent import Ask, grant_consent
from notostack.delegate import add_parsers as add_delegate_parsers
from notostack.delegate import run as run_delegate
from notostack.doctor import DoctorInputs, exit_code, real_inputs, render_json, render_text, run_checks
from notostack.gateway import Run, run_command
from notostack.limits import add_parsers as add_limits_parsers
from notostack.limits import run as run_statusline
from notostack.models_cli import add_parsers as add_models_parsers
from notostack.models_cli import run as run_models
from notostack.free_cli import add_parsers as add_free_parsers
from notostack.free_cli import ask_once
from notostack.free_cli import run as run_free
from notostack.gateway_cli import add_parsers as add_gateway_parsers
from notostack.gateway_cli import run as run_gateway
from notostack.keys_cli import add_parsers as add_keys_parsers
from notostack.keys_cli import run as run_keys
from notostack.manifest import empty_manifest
from notostack.observer import add_parsers as add_observer_parsers
from notostack.observer import run as run_observer
from notostack.observer_app import open_page
from notostack.paths import notostack_home
from notostack.plan import add_parsers as add_plan_parsers
from notostack.plan import run as run_plan
from notostack.project import add_parsers as add_project_parsers
from notostack.project import run as run_project
from notostack.registry import ToolSpec, find_tool, load_bundled_registry
from notostack.reviews import add_parsers as add_review_parsers
from notostack.reviews import run as run_reviews
from notostack.report_cli import add_parsers as add_report_parsers
from notostack.report_cli import run as run_report
from notostack.routing_cli import add_parsers as add_routing_parsers
from notostack.routing_cli import run as run_routing
from notostack.routing_cli import run_task_command
from notostack.secrets_cli import add_parsers as add_secret_parsers
from notostack.secrets_cli import run as run_secrets
from notostack.secretstore import SecretStore, default_passphrase, open_store
from notostack.setup_cli import add_parsers as add_setup_parsers
from notostack.setup_cli import run_install, run_uninstall
from notostack.settings_cli import add_parsers as add_settings_parsers
from notostack.settings_cli import run as run_settings
from notostack.work import add_parsers as add_work_parsers
from notostack.work import run as run_work

FAILURE_EXIT_CODE = 1


@dataclass(frozen=True)
class Context:
    is_tty: Callable[[], bool]
    ask: Ask
    registry: Callable[[], tuple[ToolSpec, ...]]
    environment: Callable[[tuple[ToolSpec, ...]], DoctorInputs]
    clock: Callable[[], datetime]
    home: Callable[[], Path] = notostack_home
    epoch: Callable[[], float] = time.time
    adapters: Callable[[Path], Mapping[str, Adapter]] = build_adapters
    secret_store: Callable[[Path], SecretStore] = lambda home: open_store(home, default_passphrase())
    read_secret: Callable[[str], str] = getpass.getpass
    claude_dir: Callable[[], Path] = claude_dir
    gateway_run: Run = run_command
    claude_run: Run = run_command
    fetch: Fetch = download
    ccusage_run: RunReport = run_ccusage
    open_page: Callable[[Path, str], None] = open_page
    addon_run: Callable[[Sequence[str], Path | None], None] = run_addon_command


def default_context() -> Context:
    return Context(
        is_tty=lambda: sys.stdin.isatty(),
        ask=input,
        registry=load_bundled_registry,
        environment=real_inputs,
        clock=lambda: datetime.now(timezone.utc),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="notostack", description="No One's AI bundle installer.")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("version", help="print the notostack version")
    doctor = subcommands.add_parser("doctor", help="check the environment (read-only)")
    doctor.add_argument("--json", action="store_true", help="print machine-readable output")
    consent = subcommands.add_parser("consent", help="review and accept a tool's license")
    consent.add_argument("tool")
    consent.add_argument("--accept-license", action="store_true", help="accept without prompting")
    add_routing_parsers(subcommands)
    add_report_parsers(subcommands)
    add_limits_parsers(subcommands)
    add_secret_parsers(subcommands)
    add_keys_parsers(subcommands)
    add_free_parsers(subcommands)
    add_models_parsers(subcommands)
    add_gateway_parsers(subcommands)
    add_delegate_parsers(subcommands)
    add_plan_parsers(subcommands)
    add_work_parsers(subcommands)
    add_project_parsers(subcommands)
    add_review_parsers(subcommands)
    add_settings_parsers(subcommands)
    add_observer_parsers(subcommands)
    add_addons_parsers(subcommands)
    add_setup_parsers(subcommands)
    return parser


def _run_doctor(args: argparse.Namespace, context: Context) -> int:
    inputs = replace(context.environment(context.registry()), home=context.home())
    checks = run_checks(inputs)
    print(render_json(checks) if args.json else render_text(checks), end="")
    return exit_code(checks)


def _run_consent(args: argparse.Namespace, context: Context) -> int:
    spec = find_tool(context.registry(), args.tool)
    if spec is None:
        print(f"unknown tool: {args.tool}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    interactive = not args.accept_license and context.is_tty()
    accepted = frozenset({spec.tool}) if args.accept_license else frozenset()
    _, granted = grant_consent(
        empty_manifest(),
        spec,
        accepted=accepted,
        ask=context.ask if interactive else None,
        write=print,
        clock=context.clock,
    )
    if not granted:
        hint = "" if interactive else " (non-interactive: pass --accept-license to accept)"
        print(f"declined; nothing recorded{hint}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    print(f"accepted {spec.tool} {spec.pinned_version}; not persisted yet (manifest writes come with install)")
    return 0


def main(argv: list[str] | None = None, context: Context | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "version":
        print(__version__)
        return 0
    active = context or default_context()
    if args.command == "doctor":
        return _run_doctor(args, active)
    if args.command == "consent":
        return _run_consent(args, active)
    if args.command in ("route", "ledger"):
        return run_routing(args, active.home(), active.epoch)
    if args.command == "statusline":
        return run_statusline(args, active.home(), active.epoch())
    if args.command == "gateway":
        return run_gateway(args, active.home(), active.secret_store)
    if args.command == "secret":
        return run_secrets(args, active.home(), active.secret_store, active.is_tty, active.read_secret)
    if args.command == "keys":
        return run_keys(args, active)
    if args.command == "models":
        return run_models(args, active)
    if args.command == "settings":
        return run_settings(args, active)
    if args.command == "observe":
        return run_observer(args, active)
    if args.command == "addons":
        return run_addons(args, active)
    if args.command in ("add", "remove"):
        return run_project(args, active)
    if args.command == "free":
        return run_free(args, active.home(), active.is_tty)
    if args.command in ("run", "delegate", "work") and active.is_tty() and sys.stdout.isatty():
        ask_once(active.home(), active.ask)
    if args.command == "plan":
        return run_plan(args, active.home(), active.epoch)
    if args.command == "delegate":
        return run_delegate(args, active.home(), active.epoch)
    if args.command == "reviews":
        return run_reviews(args, active.home())
    if args.command == "work":
        return run_work(args, active.home())
    if args.command == "run":
        return run_task_command(args, active.home(), active.epoch, active.adapters)
    if args.command == "report":
        return run_report(args, active.home(), active.claude_dir(), active.epoch(), active.ccusage_run)
    return run_install(args, active) if args.command == "install" else run_uninstall(args, active)
