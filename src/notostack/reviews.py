"""Claude's review of what Hermes built, before Hermes ends, and the list of reviews that wait for Claude's quota.

The plugin in Hermes (agent_models.hermes_choice) starts this module when the agent wants to end after changing files.
First the project's check runs, which costs nothing. Then Claude reads the change, with tools that only read. On a fault
Hermes gets one try. If the result is still wrong, Claude repairs the files itself, without a shell. When Claude cannot
answer, for example because the plan is used up, Hermes ends without it and the review waits in ``<home>/reviews.json``,
for `notostack reviews --run`.

Hermes waits for its plugins only so long and then ends without them. So everything here has to end before that, and no
file may change afterwards: the time left bounds each step, and when Hermes ends first, this stops with it.
"""

import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from notostack.activity import HANDOVER, PROMPT, Agent, RunLog
from notostack.adapters import AdapterError, Completion
from notostack.agents import AGENTS, CLAUDE_CODE
from notostack.catalog import CatalogError, load_models
from notostack.delegate import FAILURE_EXIT_CODE, RUNNING_ENV, _count, ask_claude
from notostack.fileio import LockTimeout, atomic_write_text, file_lock
from notostack.free_tier import current_project, project_root
from notostack.handover import SESSION_ENV
from notostack.ledger import warn_stderr
from notostack.manifest import ManifestError, read_manifest
from notostack.project import ProjectError, saved_check
from notostack.settings import BY_TASK, OFF, SettingsError, read
from notostack.shared_rules import COOPERATION_BLOCK_ID
from notostack.work import CHECK_TIMEOUT_SECONDS, _lock_path, run_check

MODULE = "notostack.reviews"
HOME_FLAG = "--home"
FILENAME, LOCK_FILENAME = "reviews.json", "reviews.json.lock"
MAX_WAITING = 50
MAX_TASK_CHARS = 20_000
MAX_DIFF_CHARS = 60_000
SHOWN_FILES = 40
FAULT_LISTED = re.compile(r"^\W*\d+[.)]\s|\w\.\w+:\d", re.MULTILINE)  # a numbered point, or a file with a line
HANDOVER_SECONDS, HANDOVER_RESERVE = 300, 120  # for one look at a handed-over change, and what is kept for putting it in
MIN_SECONDS = 30  # with less time left, Claude does not begin

REVIEW = """Another coding agent, with a simpler model, has done the task below in this directory. Review its work. Read the
changed files, and what they depend on. Report only faults that matter: the task is not met, a wrong result, a broken
caller, lost data, a security hole, a test that accepts what the task forbids. No matters of style.

If there is none, answer with the single word OK. Otherwise list each fault, the worst first, at most 8: file and line,
what is wrong, and an input or a case that shows it.

# The task

{task}

# Changed files

{files}

# The change

{diff}"""
ONLY_THE_CHANGE = "\n\n(For the review: a fault that was there before the change, and that the task does not name, is none of this change.)"
REPAIR = """Another coding agent, with a simpler model, has done the task below in this directory, and faults are left. Repair
them in the files, with your file editing tool. Change nothing else, do not commit, and leave no notes behind. You have
no shell. End with a list of at most 10 lines: what you changed.

# The faults

{faults}

# The task

{task}

# Changed files

{files}"""
CHECK_FAILS = "The project's check `{check}` fails and ends with:\n```\n{output}\n```"
TRY_AGAIN = """[notostack] Your work is not finished.

{faults}

Look at each point in the files. Repair what is really wrong, and run the tests again. Then give your final answer, in full."""
FROM_CLAUDE = "Claude Code has reviewed the change and reports:\n\n{faults}"
REPAIRED = """[notostack] Faults were left, so Claude Code has repaired them in the files:

{report}
{check}
Change nothing more. Read the files that it changed, then give your final answer in full, and say in it what Claude Code repaired."""
STILL_FAILS = "\nThe check `{check}` still fails. Say so to the user.\n"
NOT_CHECKED = "\nNo time was left to run the check `{check}` again. Say so to the user.\n"
WAITS = """[notostack] Claude Code could not review this change ({reason}). {check}Change nothing more. Give your final answer in
full, and tell the user that the review by Claude is still missing: `notostack reviews --run` does it later."""
NOT_REPAIRED = """[notostack] Faults are left, and Claude Code could not repair them ({reason}):

{faults}

Claude Code may have changed files before it stopped, so look at them first. Repair what you can, and run the tests. Then give your final answer in full, and tell the user which faults are left and
that the review by Claude is still missing: `notostack reviews --run` does it later."""


@dataclass(frozen=True)
class Waiting:
    project: str
    task: str
    files: tuple[str, ...]
    commit: str | None  # the last commit when Hermes ended: the change is against it
    since: float
    told: str = ""  # the Claude Code session that was told of it


@dataclass(frozen=True)
class Change:
    root: Path
    task: str
    files: tuple[str, ...]
    commit: str | None = None
    patch: str | None = None  # the change itself, when it is known already


@dataclass(frozen=True)
class Verdict:
    """What Hermes is told. ``is_last``: Hermes ends after its next answer, without another review."""

    message: str | None = None
    is_last: bool = True


@dataclass
class Tools:
    """What a review uses, replaceable in tests."""

    claude: Callable[..., tuple[str, Completion]] = field(default=ask_claude)
    check: Callable[[str, Path, float], tuple[bool, str]] = field(default=run_check)
    clock: Callable[[], float] = field(default=time.time)
    end: float = math.inf  # on the clock: when Hermes stops waiting

    def left(self) -> float:
        return self.end - self.clock()

    def run_check(self, check: str, root: Path) -> tuple[bool, str]:
        return self.check(check, root, max(1, round(min(CHECK_TIMEOUT_SECONDS, self.left()))))


def _git(root: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def _head(root: Path) -> str | None:
    return (_git(root, "rev-parse", "--verify", "--quiet", "HEAD") or "").strip() or None


def _inside(root: Path, paths: Sequence[Any]) -> tuple[str, ...]:
    """The paths under the project's top folder, relative to it."""
    found = set()
    for path in paths:
        if isinstance(path, str) and path:
            full = Path(os.path.realpath(root / path))
            if full.is_relative_to(root):
                found.add(full.relative_to(root).as_posix())
    return tuple(sorted(found))


def _names(files: Sequence[str]) -> str:
    more = [f"- and {len(files) - SHOWN_FILES} more"] if len(files) > SHOWN_FILES else []
    return "\n".join([*(f"- {name}" for name in files[:SHOWN_FILES]), *more])


def _cut(text: str) -> str:
    return text if len(text) <= MAX_DIFF_CHARS else text[:MAX_DIFF_CHARS] + "\n[cut here: read the files]"


def _diff(change: Change) -> str:
    if change.patch is not None:
        return f"```diff\n{_cut(change.patch)}\n```"
    base = change.commit or _head(change.root)
    text = _git(change.root, "diff", "--no-ext-diff", "--no-textconv", base, "--", *change.files) if base else None
    known = set((_git(change.root, "ls-files", "-z", "--", *change.files) or "").split("\0"))
    new = [name for name in change.files if name not in known and (change.root / name).exists()]
    parts = [f"```diff\n{_cut(text)}\n```"] if text else []
    return "\n\n".join([*parts, *(["New files, read them: " + ", ".join(new[:SHOWN_FILES])] if new else [])]) or "Read the files."


def _ask(home: Path, change: Change, prompt: str, *, write: bool, tools: Tools, model: str | None = None) -> str:
    if tools.left() < MIN_SECONDS:
        raise AdapterError("no time was left before Hermes ends")
    settings = read(home)
    model, name = model or settings["review-model"], f"{int(tools.clock())}-review-{os.getpid()}"
    log = RunLog(home, name, Agent(f"{HANDOVER}:{name}", CLAUDE_CODE, HANDOVER, folder=str(change.root), model=model), tools.clock)
    log.note(PROMPT, ("Repair: " if write else "Review: ") + change.task)

    def count(answer: Completion) -> None:
        try:
            _count(home, load_models(home), model, 1, answer, tools.clock)
        except (CatalogError, OSError) as exc:
            warn_stderr(f"the usage was not recorded ({exc})")

    try:
        _, answer = tools.claude(prompt, change.root, write, model, min(settings["delegate-seconds"], tools.left()), log,
                                 "high" if write and settings["thinking"] == BY_TASK else None)
    except AdapterError as exc:
        if exc.completion:
            count(exc.completion)
        log.end(False, str(exc))
        raise
    count(answer)
    log.end(True, answer.text)
    return answer.text.strip()


def ask_review(home: Path, change: Change, tools: Tools, model: str | None = None) -> str | None:
    """The faults that Claude found, None when there are none. Raises AdapterError when Claude gives no answer."""
    said = _ask(home, change, REVIEW.format(task=change.task, files=_names(change.files), diff=_diff(change)), write=False, tools=tools, model=model)
    if not said:
        raise AdapterError("claude gave an empty answer")
    if not re.match(r"\W*(?:OK|no faults?)\b", said, re.IGNORECASE):
        return said
    if FAULT_LISTED.search(said):
        raise AdapterError("claude's answer says OK and names faults too")
    return None


def for_handover(home: Path, root: Path, task: str, tools: Tools) -> Callable[[Sequence[str], Path], str | None] | None:
    """The review of a change that Claude Code handed over, in the copy ``root``. None when there is to be none."""
    model = read(home)["handover-review"]
    if model == OFF or not os.environ.get(SESSION_ENV) or not shutil.which(AGENTS[CLAUDE_CODE].command):
        return None

    def ask(files: Sequence[str], patch: Path) -> str | None:
        text = patch.read_text(encoding="utf-8", errors="replace")
        limited = replace(tools, end=min(tools.end - HANDOVER_RESERVE, tools.clock() + HANDOVER_SECONDS))
        return ask_review(home, Change(root, task + ONLY_THE_CHANGE, tuple(files), patch=text), limited, model)

    return ask


def read_waiting(home: Path) -> list[Waiting]:
    try:
        items = json.loads((home / FILENAME).read_text(encoding="utf-8"))
        return [Waiting(**{**item, "files": tuple(item["files"])}) for item in items]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, TypeError, KeyError) as exc:
        warn_stderr(f"{home / FILENAME} cannot be read, so it is taken as empty: {type(exc).__name__}")
        return []


def _change_waiting(home: Path, change: Callable[[list[Waiting]], list[Waiting]]) -> None:
    with file_lock(home / LOCK_FILENAME):
        before = read_waiting(home)
        after = change(before)[-MAX_WAITING:]
        if after != before:
            atomic_write_text(home / FILENAME, json.dumps([asdict(item) for item in after], indent=2, ensure_ascii=False) + "\n")


def _wait(home: Path, change: Change, tools: Tools) -> None:
    item = Waiting(str(change.root), change.task, change.files, change.commit or _head(change.root), tools.clock())
    _change_waiting(home, lambda items: [*items, item])


def waiting_line(home: Path, project: Path, session: str) -> str | None:
    """What Claude is told, once in each session, about reviews that wait in this project."""
    root = str(project_root(project))
    if not (home / FILENAME).exists():
        return None
    mine = [item for item in read_waiting(home) if item.project == root and item.told != session]
    if not mine:
        return None
    _change_waiting(home, lambda items: [replace(item, told=session) if item in mine else item for item in items])
    files = sorted({name for item in mine for name in item.files})
    return (f"[notostack] {len(mine)} change(s) that Hermes made in this project have not been reviewed by Claude yet: "
            f"{', '.join(files[:10])}{' ...' if len(files) > 10 else ''}. Tell the user in one sentence, and that "
            "`notostack reviews --run` does it. Run it only when the user says so.")


def _is_worked_on(home: Path, root: Path) -> bool:
    """`notostack work` has its own check and its own turns."""
    path = _lock_path(home, root)
    if not path.exists():
        return False
    try:
        with file_lock(path, timeout=0):
            return False
    except LockTimeout:
        return True


def review(home: Path, change: Change, step: int, tools: Tools) -> Verdict:
    """``step`` 0: the first look. Later: Hermes has had its try, so Claude repairs what is left."""
    check = saved_check(home, change.root)
    is_good, output = tools.run_check(check, change.root) if check else (True, "")
    faults = None if is_good else CHECK_FAILS.format(check=check, output=output)
    if faults and step == 0:
        return Verdict(TRY_AGAIN.format(faults=faults), is_last=False)
    if not shutil.which(AGENTS[CLAUDE_CODE].command):
        return Verdict(TRY_AGAIN.format(faults=faults)) if faults else Verdict()
    try:
        if not faults:
            found = ask_review(home, change, tools)
            if found is None:
                return Verdict()
            faults = FROM_CLAUDE.format(faults=found)
            if step == 0:
                return Verdict(TRY_AGAIN.format(faults=faults), is_last=False)
    except AdapterError as exc:
        _wait(home, change, tools)
        return Verdict(WAITS.format(reason=exc, check=f"The check `{check}` succeeds. " if check else ""))
    try:
        report = _ask(home, change, REPAIR.format(faults=faults, task=change.task, files=_names(change.files)), write=True, tools=tools)
    except AdapterError as exc:
        _wait(home, change, tools)
        return Verdict(NOT_REPAIRED.format(reason=exc, faults=faults))
    still = ""
    if check and tools.left() < MIN_SECONDS:
        still = NOT_CHECKED.format(check=check)
    elif check and not tools.run_check(check, change.root)[0]:
        still = STILL_FAILS.format(check=check)
    return Verdict(REPAIRED.format(report=report, check=still))


def respond(request: Mapping[str, Any], home: Path, tools: Tools) -> Verdict:
    """The answer to Hermes's plugin. Outside a git repository there is no change to read, so nothing happens."""
    project, task = request.get("project"), request.get("task")
    if not project or RUNNING_ENV in os.environ or not read(home)["claude-review"]:
        return Verdict()
    root = project_root(Path(project))
    files = _inside(root, request.get("files") or ())
    if (not files or not (root / ".git").exists() or _is_worked_on(home, root)
            or not any(block.block_id == COOPERATION_BLOCK_ID for block in read_manifest(home).blocks)):
        return Verdict()
    seconds = request.get("seconds")
    if isinstance(seconds, (int, float)):
        tools = replace(tools, end=tools.clock() + seconds)
    task = task if isinstance(task, str) and task.strip() else "(not known: judge the change by itself)"
    return review(home, Change(root, task[:MAX_TASK_CHARS], files), int(request.get("step") or 0), tools)


def _end_with_input() -> None:
    """The plugin keeps the input open while it waits. When it ends, because the user stopped Hermes or Hermes is gone,
    this program stops, and with it the check or Claude."""
    while os.read(sys.stdin.fileno(), 1024):  # not sys.stdin.read: its lock would disturb the end of Python
        pass
    if os.name == "nt":  # a waiting thread hears no signal there
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(os.getpid())], capture_output=True)
    else:
        signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)


def main(argv: list[str] | None = None) -> int:
    """For the plugin: the request as one line of JSON on stdin, the answer as JSON on stdout. A fault here never holds Hermes up."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] != HOME_FLAG:
        print(f"usage: python -I -m {MODULE} {HOME_FLAG} HOME", file=sys.stderr)
        return 2
    if os.name != "nt":
        signal.signal(signal.SIGINT, signal.default_int_handler)  # a program in the background can inherit "ignore"
    try:
        request = json.loads(sys.stdin.buffer.readline().decode("utf-8"))
        threading.Thread(target=_end_with_input, daemon=True).start()
        verdict = respond(request, Path(args[1]), Tools())
    except KeyboardInterrupt:
        return FAILURE_EXIT_CODE
    except Exception as exc:  # noqa: BLE001 - Hermes must be able to end
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    print(json.dumps(asdict(verdict)))
    return 0


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    parser = subcommands.add_parser(
        "reviews", help="the changes by Hermes that still wait for a review by Claude",
        description="They wait when Claude could not answer, for example because the plan was used up.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--run", action="store_true", help="let Claude review those of this project now, and print what it finds")
    group.add_argument("--clear", action="store_true", help="forget those of this project")


def _print_waiting(items: Sequence[Waiting]) -> None:
    for item in items:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(item.since))
        print(f"{when}  {item.project}\n  {' '.join(item.task.split())[:100]}\n  {', '.join(item.files[:10])}"
              + (" ..." if len(item.files) > 10 else ""))


def run(args: argparse.Namespace, home: Path, tools: Tools | None = None) -> int:
    tools, project, items = tools or Tools(), current_project(), read_waiting(home)
    if not args.run and not args.clear:
        _print_waiting(items)
        print("in the project's folder: notostack reviews --run" if items else "no review is waiting")
        return 0
    root = str(project_root(project)) if project else ""
    mine = [item for item in items if item.project == root]
    if not mine:
        print("no review is waiting in this project")
        return 0
    if args.clear:
        _change_waiting(home, lambda items: [item for item in items if item.project != root])
        print(f"forgot {len(mine)}")
        return 0
    try:
        for item in mine:
            _print_waiting([item])
            found = ask_review(home, Change(Path(item.project), item.task, item.files, item.commit), tools)
            print(f"\n{found or 'Claude found no fault.'}\n")
            same = replace(item, told="")
            _change_waiting(home, lambda items: [other for other in items if replace(other, told="") != same])
    except (AdapterError, ManifestError, ProjectError, SettingsError, OSError) as exc:
        print(f"error: {exc}; the review still waits", file=sys.stderr)
        return FAILURE_EXIT_CODE
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
