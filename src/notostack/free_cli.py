"""The question whether free models may be used in a project, and `notostack free` to answer or change it.

The user is asked once per project, on a terminal: by `install`, `keys`, `run`, `delegate`, and by an interactive
Hermes at its start (`python -I -m notostack.free_cli --home <home>`). An agent has no terminal, so it is never
asked: until the user has answered, the answer is no.
"""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from notostack import gateway
from notostack.catalog import CatalogError, load_models
from notostack.free_tier import (
    ANSWER_HINT, FREE_TIER_FILENAME, answer, current_project, is_allowed, is_unanswered, project_root,
)
from notostack.free_providers import FreeProvider, load_free_providers
from notostack.ledger import warn_stderr
from notostack.manifest import ManifestError, read_manifest

MODULE = "notostack.free_cli"
FAILURE_EXIT_CODE = 1
YES, NO = frozenset({"y", "yes"}), frozenset({"n", "no"})
HANDLED_ERRORS = (CatalogError, ManifestError, OSError, ValueError)


def _receivers(home: Path) -> list[str]:
    """Who would get the prompts: the free models that have a key, with what their provider does with the data."""
    stored = {entry.name for entry in read_manifest(home).secrets}
    known: dict[str | None, FreeProvider] = {provider.secret: provider for provider in load_free_providers(home)}
    models = [model for model in load_models(home)
              if (model.tier, model.provider) == ("free", gateway.TOOL) and (model.secret is None or model.secret in stored)]
    return list(dict.fromkeys(f"{known[m.secret].label}: {known[m.secret].data_note}" if m.secret in known else m.id
                              for m in models))


def ask_once(home: Path, ask: Callable[[str], str], write: Callable[[str], None] = print) -> None:
    """Ask about the current project unless it was answered, or no free model could be used anyway."""
    project = current_project()
    try:
        if not is_unanswered(home, project) or not gateway.is_installed(home):
            return
        receivers = _receivers(home)
        if not receivers:
            return
        root = project_root(project)
        write(f"\nMay free models be used in {root} and the folders below it?")
        write("They are remote and get your prompts and the code an agent reads there:")
        for receiver in receivers:
            write(f"  - {receiver}")
        given = ask("Allow them here? [y/n, Enter asks again next time] ").strip().lower()
        if given in YES | NO:
            answer(home, root, given in YES)
            write(f"{'allowed' if given in YES else 'not allowed'}; `notostack free {'no' if given in YES else 'yes'}` changes it")
        else:
            write("not allowed for now")
    except EOFError:
        write("\nnot allowed for now")
    except HANDLED_ERRORS as exc:
        warn_stderr(f"free models stay off here: {exc}")


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    parser = subcommands.add_parser("free", help="say whether free models may be used in this project")
    parser.add_argument("answer", nargs="?", choices=("yes", "no"), help="without it: show the present answer")


def run(args: argparse.Namespace, home: Path, is_tty: Callable[[], bool]) -> int:
    project = current_project()
    try:
        if project is None:
            raise ValueError("the current directory no longer exists")
        root = project_root(project)
        if args.answer is None:
            state = "not answered yet, so no" if is_unanswered(home, project) else (
                "yes" if is_allowed(home, project, warn_stderr) else "no")
            print(f"free models in {root}: {state}")
            return 0
        if not is_tty():  # keeps an agent from giving itself the permission by mistake
            print(f"error: {ANSWER_HINT}", file=sys.stderr)
            return FAILURE_EXIT_CODE
        answer(home, root, args.answer == "yes")
    except HANDLED_ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    print(f"free models in {root}: {args.answer} (in {home / FREE_TIER_FILENAME})")
    return 0


def main(argv: list[str] | None = None) -> int:
    """For the Hermes plugin. It may stop this process after a while, so the terminal is read without line editing."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] != "--home":
        print(f"usage: python -I -m {MODULE} --home HOME", file=sys.stderr)
        return 2

    def ask(prompt: str) -> str:
        print(prompt, end="", flush=True)
        return sys.stdin.readline()

    if sys.stdin.isatty() and sys.stdout.isatty():
        ask_once(Path(args[1]), ask)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
