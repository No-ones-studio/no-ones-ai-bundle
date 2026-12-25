"""`notostack add` and `notostack remove`: set up one existing project, and undo it.

notostack itself is installed once per computer. What belongs to one project is little: whether free models may see its
code, the command that tests it (the default ``--check`` of `notostack work`), and a note that tells Claude Code which
work to hand over there. The first two stay in notostack's home. The note is a file of its own in ``.claude/rules``: a
``CLAUDE.local.md`` would keep Claude Code from reading the project's ``AGENTS.md``. Git does not see it, unless the
user wants to share it. None of the project's own files is changed.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from string import Template
from typing import TYPE_CHECKING

from notostack import addons_cli, gateway, shared_rules
from notostack.addons import count_files
from notostack.agents import AGENTS, CLAUDE_CODE, HERMES, found_agents
from notostack.catalog import LOCAL_TIER, load_models, read_data
from notostack.consent import is_accepted_answer
from notostack.fileio import atomic_write_text, file_lock
from notostack.free_cli import ask_once
from notostack.free_tier import answer, current_project, forget, is_allowed, is_too_wide, is_unanswered, project_root
from notostack.ledger import warn_stderr
from notostack.manifest import LOCK_SUFFIX, OwnedBlock, read_manifest
from notostack.markers import HASH_STYLE, HTML_STYLE, remove_block, upsert_block
from notostack.textfile import write_user_file

if TYPE_CHECKING:
    from notostack.cli import Context

FILENAME = "projects.json"
TEMPLATE_FILENAME = "project_rules.md"
BLOCK_ID = "project"
RULES = Path(".claude", "rules", "notostack.md")
FAILURE_EXIT_CODE = 1
NO_TESTS = "no test specified"  # what `npm init` writes
APPLY_PROMPT = "Do this? [y/N] "


class ProjectError(Exception):
    pass


@dataclass(frozen=True)
class Project:
    """What `add` did in one project."""

    check: str | None = None
    rules_created: bool | None = None  # None: the note is not ours
    exclude: str | None = None  # the file that hides the note from git
    exclude_created: bool = False


def read_projects(home: Path) -> dict[str, Project]:
    """The projects that were added. Raises ProjectError for a broken file."""
    path = home / FILENAME
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))["projects"]
        found = {name: Project(**entry) for name, entry in data.items()}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ProjectError(f"{path} cannot be used: {type(exc).__name__}: {exc}") from None
    if any(entry.check is not None and not isinstance(entry.check, str) for entry in found.values()):
        raise ProjectError(f"{path} cannot be used: a check must be a text")
    return found


def _keep(home: Path, root: Path, project: Project | None) -> None:
    path = home / FILENAME
    with file_lock(path.with_name(path.name + LOCK_SUFFIX)):
        known = read_projects(home)
        known.pop(str(root), None)
        if project:
            known[str(root)] = project
        if known:
            data = {"projects": {name: asdict(entry) for name, entry in known.items()}}
            atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        else:
            path.unlink(missing_ok=True)


def saved_check(home: Path, directory: Path) -> str | None:
    """The project's own check, for `notostack work` started in the project's top folder."""
    found = read_projects(home).get(str(project_root(directory)))
    if found is None or found.check is None:
        return None
    if directory.resolve() != project_root(directory):
        warn_stderr(f"this project's check `{found.check}` is used only from {project_root(directory)}")
        return None
    return found.check


def _git(root: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return os.fsdecode(done.stdout).strip("\r\n") if done.returncode == 0 else None


def _text(root: Path, name: str) -> str:
    try:
        return (root / name).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def _npm_test(root: Path) -> str | None:
    try:
        script = json.loads(_text(root, "package.json"))["scripts"]["test"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(script, str) or not script.strip() or NO_TESTS in script:
        return None
    runners = {"pnpm-lock.yaml": "pnpm test", "yarn.lock": "yarn test", "bun.lock": "bun run test", "bun.lockb": "bun run test"}
    return next((command for lock, command in runners.items() if (root / lock).exists()), "npm test")


def _python_test(root: Path) -> str | None:
    python = "uv run python" if (root / "uv.lock").exists() else "python" if os.name == "nt" else "python3"
    settings = _text(root, "pyproject.toml") + _text(root, "setup.cfg") + _text(root, "tox.ini")
    if (root / "pytest.ini").exists() or "pytest" in settings or any(
            (root / name / "conftest.py").exists() for name in (".", "tests", "test")):
        return f"{python} -m pytest"
    folder = next((name for name in ("tests", "test") if any((root / name).glob("test*.py"))), None)
    return f"{python} -m unittest discover -s {folder}" if folder else None


def find_check(root: Path) -> str | None:
    """A guess at the command that tests the project, from the files in its top folder. Nothing is run."""
    if re.search(r"^test\s*:(?!=)", _text(root, "Makefile"), re.MULTILINE):
        return "make test"
    return (_npm_test(root) or _python_test(root) or ("cargo test" if (root / "Cargo.toml").exists() else None)
            or ("go test ./..." if (root / "go.mod").exists() else None))


def _note(home: Path, check: str | None) -> str:
    said = f"\nThe tests of this project: `{check}`. Name this command in a task that changes code." if check else ""
    return Template(read_data(home, TEMPLATE_FILENAME)[0]).substitute(check=said).rstrip("\n")


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8") if path.exists() else ""


@dataclass(frozen=True)
class Plan:
    project: Project
    writes: Mapping[Path, str]


def _own_path(root: Path) -> Path:
    path = root / RULES
    if not path.resolve().is_relative_to(root):  # a link in a cloned project must not lead our text elsewhere
        raise ProjectError(f"{path} leads out of the project, so nothing is written there")
    return path


def plan(home: Path, root: Path, before: Project, check: str | None, *, has_note: bool, is_shared: bool) -> Plan:
    """What `add` would write in the project. Files that already are as they should be are left out."""
    project, writes = replace(before, check=check), {}
    if not has_note:
        return Plan(project, writes)
    path = _own_path(root)
    text = _read(path)
    new = upsert_block(text, BLOCK_ID, _note(home, check), HTML_STYLE)
    if new != text:
        writes[path] = new
        if before.rules_created is None:
            project = replace(project, rules_created=not path.exists())
    exclude = _git(root, "rev-parse", "--git-path", "info/exclude")
    if exclude is None:
        return Plan(project, writes)
    hidden = root / exclude  # git answers with a path relative to root, or an absolute one
    lines = _read(hidden)
    if is_shared:
        shown = remove_block(lines, BLOCK_ID, HASH_STYLE)
        if before.exclude and shown != lines:
            writes[hidden] = shown
        project = replace(project, exclude=None, exclude_created=False)
    elif project.rules_created and not before.exclude and _git(root, "ls-files", "--", RULES.as_posix()) == "" and (
            _git(root, "check-ignore", "-q", "--", RULES.as_posix()) is None):
        writes[hidden] = upsert_block(lines, BLOCK_ID, f"/{RULES.as_posix()}", HASH_STYLE)
        project = replace(project, exclude=str(hidden), exclude_created=not hidden.exists())
    return Plan(project, writes)


def _write(home: Path, root: Path, planned: Plan) -> None:
    _keep(home, root, planned.project)  # first: what fails halfway can be removed
    for path, text in reversed(planned.writes.items()):  # hidden from git before it is there
        path.parent.mkdir(parents=True, exist_ok=True)
        write_user_file(path, text)


def _undo_files(home: Path, root: Path, project: Project) -> None:
    if project.rules_created is not None and (root / RULES).exists():
        path = _own_path(root)
        shared_rules.remove_owned(OwnedBlock(str(path), BLOCK_ID, project.rules_created))
        for folder in (path.parent, path.parent.parent):
            try:
                folder.rmdir()  # only when empty
            except OSError:
                break
    others = [entry.exclude for name, entry in read_projects(home).items() if name != str(root)]
    if project.exclude and project.exclude not in others and Path(project.exclude).exists():  # worktrees share one
        text = _read(Path(project.exclude))
        new = remove_block(text, BLOCK_ID, HASH_STYLE)
        if not new and project.exclude_created:
            Path(project.exclude).unlink()
        elif new != text:
            write_user_file(Path(project.exclude), new)


def undo_lines(home: Path) -> list[str]:
    """For `notostack uninstall`: what it takes out of the projects."""
    return [f"take notostack out of {name}" for name in read_projects(home)]


def undo_all(home: Path) -> list[str]:
    """For `notostack uninstall`. Returns what could not be undone."""
    warnings = []
    for name, project in read_projects(home).items():
        try:
            _undo_files(home, Path(name), project)
            _keep(home, Path(name), None)
        except (ProjectError, OSError, ValueError) as exc:
            warnings.append(f"{name}: {exc}")
    if not warnings:
        (home / (FILENAME + LOCK_SUFFIX)).unlink(missing_ok=True)
    return warnings


def readiness(ctx: "Context", root: Path) -> list[str]:
    """Which models can work in the project now, and what is missing for more."""
    home, lines = ctx.home(), []
    found = {agent.name for agent in found_agents(ctx.claude_dir())}
    blocks = {block.block_id for block in read_manifest(home).blocks}
    if not {CLAUDE_CODE, HERMES} <= found:
        missing = " and ".join(AGENTS[name].label for name in (CLAUDE_CODE, HERMES) if name not in found)
        lines.append(f"no: agents that hand work to each other; {missing} not found")
    elif shared_rules.COOPERATION_BLOCK_ID not in blocks:
        lines.append("no: agents that hand work to each other; `notostack install --only cooperate`")
    else:
        lines.append("yes: Claude Code and Hermes hand work to each other")
    if _git(root, "rev-parse", "--verify", "HEAD") is None:
        lines.append("no: `notostack delegate`; it needs a git repository with a commit")
    if not gateway.is_supported() or not gateway.is_installed(home):
        return [*lines, "no: free and local models; the gateway is not installed (`notostack install --only gateway`)"]
    health = gateway.model_health(home)
    models = [model for model in load_models(home) if model.provider == gateway.TOOL and gateway.is_agent_sized(model)]
    resting = {name for name, seen in health.items() if seen.retry_at > ctx.epoch()}
    is_free = is_allowed(home, root, warn_stderr)
    for kind, chosen, is_open, how in (
        ("free models", [m for m in models if m.tier != LOCAL_TIER], is_free, "not allowed here; `notostack free yes`"),
        ("local models", [m for m in models if m.tier == LOCAL_TIER], True, ""),
    ):
        ready = [model for model in chosen if model.id not in resting]
        if not chosen:
            lines.append(f"no: {kind} big enough for agents; none is set up")
        elif not is_open:
            lines.append(f"no: {kind}; {how}")
        else:
            lines.append(f"{'yes' if ready else 'not now'}: {len(ready)} of {len(chosen)} {kind}")
    if not gateway.status(home).running:
        lines.append("note: the gateway does not run now; it starts with the first task, or with `notostack gateway start`")
    return lines


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    adding = subcommands.add_parser("add", help="set up notostack in the project you are in; safe to repeat")
    adding.add_argument("--check", metavar="COMMAND", help="the command that tests the project, for `notostack work` "
                                                           "(default: found from the project's files; '' for none)")
    adding.add_argument("--no-note", action="store_true", help=f"do not write {RULES.as_posix()}")
    adding.add_argument("--share", action="store_true", help="let git see the note, so that you can commit it for others")
    removing = subcommands.add_parser("remove", help="undo `notostack add` in the project you are in")
    for parser in (adding, removing):
        parser.add_argument("--yes", action="store_true", help="do it without asking (never allows free models)")
        parser.add_argument("--dry-run", action="store_true", help="show what would be done, and do nothing")


def _root() -> Path:
    directory = current_project()
    if directory is None:
        raise ProjectError("the working directory no longer exists")
    root = project_root(directory)
    if is_too_wide(root):
        raise ProjectError(f"{root} is not one project; go to the project's folder first")
    return root


def _ask_check(ctx: "Context", suggested: str | None) -> str | None:
    print("\nWhich command tests this project? `notostack work` runs it to see whether a job is done.")
    given = ctx.ask(f"Command [{suggested or 'none'}; - for none]: ").strip()
    return None if given == "-" else given or suggested


def _try_check(ctx: "Context", root: Path, check: str) -> None:
    from notostack.work import run_check  # imported here: work imports this module

    if not is_accepted_answer(ctx.ask(f"Run `{check}` once now, to see that it works? [y/N] ")):
        return
    is_good, output = run_check(check, root)
    print("it succeeds" if is_good else f"it fails, so no job would count as done until it succeeds:\n{output}")


def _describe(root: Path) -> None:
    has_git = (root / ".git").exists()
    named = [name for name in ("CLAUDE.md", ".claude/CLAUDE.md", "AGENTS.md", ".hermes.md") if (root / name).exists()]
    print(f"project: {root}" + (f" ({count_files(root)} files in git)" if has_git else " (not a git repository)"))
    print(f"instructions for agents: {', '.join(named) or 'none'}" + ("; they stay as they are" if named else ""))


def _show(planned: Plan, before: Project) -> bool:
    """Print what changes. False when nothing does."""
    if planned.project.check != before.check:
        print(f"check for `notostack work`: {planned.project.check or 'none'}")
    for path, text in planned.writes.items():
        print(f"{'change' if path.exists() else 'create'} {path}:")
        known = set(_read(path).splitlines())
        print("\n".join(f"  + {line}" for line in text.splitlines() if line not in known) or "  - our lines")
    return bool(planned.writes) or planned.project != before


def _run_add(args: argparse.Namespace, ctx: "Context", asks: bool) -> int:
    home, root = ctx.home(), _root()
    known = read_projects(home)
    before = known.get(str(root), Project())
    _describe(root)
    is_new = str(root) not in known
    check = args.check.strip() or None if args.check is not None else before.check if not is_new else find_check(root)
    if asks and is_new and args.check is None:
        check = _ask_check(ctx, check)
    is_shared = args.share or before.rules_created is not None and before.exclude is None and not is_new
    can_hand_over = {CLAUDE_CODE, HERMES} <= {agent.name for agent in found_agents(ctx.claude_dir())}
    has_note = can_hand_over and not args.no_note
    planned = plan(home, root, before, check, has_note=has_note, is_shared=is_shared)
    print()
    is_change = _show(planned, before) or is_new
    if args.dry_run:
        print("dry run: nothing was written")
        return 0
    if is_change:
        if asks and not is_accepted_answer(ctx.ask(APPLY_PROMPT)):
            print("nothing was changed", file=sys.stderr)
            return FAILURE_EXIT_CODE
        _write(home, root, planned)
        print("added; `notostack remove` undoes it")
    else:
        print("already set up; nothing to change")
    if asks:
        _ask_more(ctx, root, check if is_change else None)
    elif is_unanswered(home, root):
        print("free models are off here until you say yes in a terminal: notostack free yes")
    print("\nWhat can work here now:")
    print("\n".join(f"  {line}" for line in readiness(ctx, root)))
    if can_hand_over:
        print('\nTry it: notostack delegate --to hermes "Summarise what this project does, with file names"')
    return 0


def _ask_more(ctx: "Context", root: Path, check: str | None) -> None:
    """The questions after the set-up. It is done by then, so an end of input here undoes nothing."""
    try:
        if check:
            _try_check(ctx, root, check)
        ask_once(ctx.home(), ctx.ask)
        addons_cli.offer_for_project(ctx)
    except EOFError:
        print("\nthe other questions were skipped")


def _run_remove(args: argparse.Namespace, ctx: "Context", asks: bool) -> int:
    home, root = ctx.home(), _root()
    project = read_projects(home).get(str(root))
    if project is None:
        print(f"{root} was not added; nothing to remove")
        return 0
    if project.rules_created is not None:
        print(f"take our lines out of {root / RULES}" + (" and delete it if nothing else is in it" if project.rules_created else ""))
    if project.exclude:
        print(f"take our lines out of {project.exclude}")
    if project.check:
        print(f"forget the check {project.check}")
    if is_allowed(home, root, warn_stderr):
        print("free models: no longer allowed here")
    if args.dry_run:
        print("dry run: nothing was changed")
        return 0
    if asks and not is_accepted_answer(ctx.ask(APPLY_PROMPT)):
        print("nothing was changed", file=sys.stderr)
        return FAILURE_EXIT_CODE
    _undo_files(home, root, project)
    forget(home, root)
    if is_allowed(home, root, warn_stderr):  # a folder above it is listed
        answer(home, root, False)
    _keep(home, root, None)
    print("removed")
    for name in addons_cli.on_in_project(ctx):
        print(f"{name} is still on here; `notostack addons off {name}` switches it off")
    return 0


def run(args: argparse.Namespace, ctx: "Context") -> int:
    from notostack.setup_cli import HANDLED_ERRORS  # imported here: setup_cli imports this module

    asks = ctx.is_tty() and not args.yes and not args.dry_run
    if not (asks or args.yes or args.dry_run):
        print("error: not a terminal, so nothing was changed; pass --yes to do it, or --dry-run to preview", file=sys.stderr)
        return FAILURE_EXIT_CODE
    action: Callable[..., int] = _run_add if args.command == "add" else _run_remove
    try:
        return action(args, ctx, asks)
    except EOFError:
        print("\nnothing was changed", file=sys.stderr)
    except (ProjectError, *HANDLED_ERRORS) as exc:
        print(f"error: {exc}", file=sys.stderr)
    return FAILURE_EXIT_CODE
