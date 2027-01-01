"""``notostack plan``: a large job as parts that a program can check before any of them starts, and one command that runs them.

The parts are data: a goal, the files that the part owns, the parts it needs, and how to tell that it is done. ``problems``
refuses circles, missing parts, a file with two owners at the same time, private files, and more parts than the limits allow.
Each part is a ``notostack delegate --to hermes --apply`` that may change its own files only. One command, so the agent that
planned waits once and reads one result."""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from notostack import handover, private
from notostack.agents import HERMES
from notostack.delegate import DIRNAME, MAX_TASK_CHARS, PART, RUNNING_ENV, DelegateError, Stopped, _git, _some, _stop, _stop_signals, cut, save_whole, still_open
from notostack.joining import covers
from notostack.ledger import warn_stderr
from notostack.settings import SettingsError, read

FAILURE_EXIT_CODE, USAGE_EXIT_CODE = 1, 2
MAX_PARTS = 12  # more is a plan that nobody reads
AT_ONCE = 5
START = "from notostack.cli import main; raise SystemExit(main())"
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,30}")
PATH = re.compile(r"(?<![\w/.:@-])(?:[\w.-]+/)+[\w-]+(?:\.\w+)+")
FIELDS = {"name": str, "goal": str, "files": list, "done": str, "needs": list}
OPTIONAL = ("needs",)
FORM = '{"parts": [{"name": "stock", "goal": "...", "files": ["depot/stock.py"], "needs": [], "done": "..."}]}'
REFUSED = ("The plan is refused, and nothing has started. Correct these points and give it once more. If it is refused again, show the "
           "user what is left and ask.")
CLEAN = ("A fresh Claude has compared each of these parts with its task and found no fault, and the project's check, where one is saved, "
         "succeeds. So do not read their changes, the task's description or the files again. Their whole reports are in {folder}:")
TASK = """{goal}

It is done when: {done}

Create or change only these files, because other parts of the same job are at work on the rest: {files}. A change to any other file is
thrown away. If the task cannot be done without one, say which and why."""


class PlanError(Exception):
    """The plan cannot be read, with the reason."""


@dataclass(frozen=True)
class Part:
    name: str
    goal: str
    files: tuple[str, ...]  # files and folders, from the project's folder
    done: str
    needs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Result:
    part: Part
    is_good: bool
    text: str
    seconds: float = 0.0
    files: tuple[str, ...] = ()  # what it changed, as whole paths
    failed_before: bool = False  # its change is in, and the project's check fails as it did without it
    line: str = ""  # all there is to say about a part that a review passed

    @property
    def is_in(self) -> bool:
        """Whether the parts that need it can start."""
        return self.is_good or self.failed_before

    @property
    def state(self) -> str:
        return "done" if self.is_good else "applied, and the project's check fails as it did before" if self.failed_before else "NOT done"


def parse(text: str) -> tuple[Part, ...]:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise PlanError(f"this is not JSON ({exc}). The form is {FORM}") from None
    if not isinstance(data, dict) or set(data) != {"parts"} or not isinstance(data["parts"], list) or not data["parts"]:
        raise PlanError(f"the form is {FORM}")
    return tuple(_part(entry, number) for number, entry in enumerate(data["parts"], 1))


def _part(entry: Any, number: int) -> Part:
    if not isinstance(entry, dict):
        raise PlanError(f"part {number} is not an object. The form is {FORM}")
    where = f"part {entry['name']!r}" if isinstance(entry.get("name"), str) else f"part {number}"
    unknown, missing = sorted(set(entry) - set(FIELDS)), [name for name in FIELDS if name not in entry and name not in OPTIONAL]
    if unknown or missing:
        raise PlanError(f"{where}: " + "; ".join([*(f"unknown field {name!r}" for name in unknown), *(f"{name!r} is missing" for name in missing)]))
    for name, kind in FIELDS.items():
        value = entry.get(name, [])
        if name in entry and not isinstance(value, kind) or kind is list and not all(isinstance(item, str) for item in value):
            raise PlanError(f"{where}: {name!r} must be {'text' if kind is str else 'a list of texts'}")
    files = tuple(dict.fromkeys(PurePosixPath(name).as_posix() if name.strip() else "" for name in entry["files"]))
    return Part(entry["name"], entry["goal"].strip(), files, entry["done"].strip(), tuple(dict.fromkeys(entry.get("needs", ()))))


def _before(parts: Sequence[Part]) -> dict[str, set[str]]:
    """For each part, all parts that end before it starts. A part in a circle comes before itself."""
    needs = {part.name: {name for name in part.needs} for part in parts}
    found = {name: set(direct) for name, direct in needs.items()}
    for _ in parts:
        found = {name: earlier.union(*(needs.get(other, set()) for other in earlier)) for name, earlier in found.items()}
    return found


def problems(parts: Sequence[Part], project: Path) -> tuple[list[str], list[str]]:
    """Why this plan must not start, and what is only worth a look."""
    names = [part.name for part in parts]
    wrong = [f"{len(parts)} parts, and at most {MAX_PARTS} are allowed: put small ones together"] if len(parts) > MAX_PARTS else []
    wrong += [f"two parts are called {name!r}" for name in dict.fromkeys(names) if names.count(name) > 1]
    for part in parts:
        wrong += [f"{part.name}: {problem}" for problem in _faults(part, names)]
    if wrong:
        return wrong, []  # the rest would only repeat this
    before = _before(parts)
    circle = [name for name in names if name in before[name]]
    if circle:
        return [f"these parts need each other in a circle: {', '.join(circle)}"], []
    notes = []
    for number, part in enumerate(parts):
        at_once = [other for other in parts if other.name not in before[part.name] and part.name not in before[other.name] and other != part]
        for other in at_once:
            if other in parts[number:]:
                shared = sorted({min(a, b, key=len) if "." not in (a, b) else max(a, b, key=len) for a in part.files for b in other.files
                                 if covers(a, b) or covers(b, a)})
                wrong += [f"{part.name} and {other.name} both own {name}: give it to one of them, or let one need the other" for name in shared]
        for path in _named(part.goal, [name for other in at_once for name in other.files]):
            if any(covers(own, path) for own in part.files):
                continue
            is_there = (project / path).exists()
            for other in at_once:
                if not any(covers(own, path) for own in other.files):
                    continue
                if is_there:
                    notes.append(f"{part.name} names {path}, which {other.name} changes at the same time")
                else:
                    wrong.append(f"{part.name} names {path}, which {other.name} makes: if it uses that file, it must need {other.name}")
    return wrong or _private(parts, project), notes


def _named(goal: str, owned: Sequence[str]) -> list[str]:
    """The paths in this text, and the files of other parts. A name like `tests` or `docs` is also a word, so it does not count."""
    found = [PurePosixPath(path).as_posix() for path in PATH.findall(goal)]
    found += [name for name in owned if name != "." and not (name.isalpha() and name.islower())
              and re.search(rf"(?<![\w/.-])(?:\./)?{re.escape(name)}(?![\w/-]|\.\w)", goal)]
    return list(dict.fromkeys(found))


def _faults(part: Part, names: Collection[str]) -> list[str]:
    found = [] if NAME.fullmatch(part.name) else ["the name may have small letters, digits, `-` and `_`, up to 31"]
    found += [f"{name!r} is empty" for name in ("goal", "files", "done") if not getattr(part, name)]
    if len(_task(part)) > MAX_TASK_CHARS:
        found.append(f"the goal is longer than {MAX_TASK_CHARS} characters; name files instead")
    for name in part.files:
        if not name or name.startswith(("/", "~")) or ".." in name.split("/") or "\\" in name or "*" in name:
            found.append(f"the file {name!r} must be a path inside the project, from its folder, without `..` or `*`")
    return found + [f"it needs {name!r}, and there is no such part" for name in part.needs if name not in names]


def _private(parts: Sequence[Part], project: Path) -> list[str]:
    """The files that no agent gets (private.py), also those that do not exist yet."""
    owned = [name for part in parts for name in part.files if not (project / name).is_dir()]
    try:
        root = _root(project)
        _git(root, "rev-parse", "--verify", "HEAD")
        inside = project.resolve().relative_to(root).as_posix()
        listed = private.listed_names(_git, root, [(PurePosixPath(inside) / name).as_posix() for name in owned])
    except DelegateError as exc:
        return [f"this needs a git repository with at least one commit ({exc})"]
    return [f"{name} is on the list of private files, which no agent gets" for name in owned if (PurePosixPath(inside) / name).as_posix() in listed]


def _root(project: Path) -> Path:
    return Path(os.fsdecode(_git(project, "rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve()


def _task(part: Part) -> str:
    return TASK.format(goal=part.goal, done=part.done, files=", ".join(f"`{name}`" for name in part.files))


def _command(part: Part, earlier: Sequence[Result], project: Path, timeout: float | None) -> list[str]:
    """Files of the parts before it may be new to git, so they are named: what they own, and what they really made."""
    names = [name for one in (part, *(result.part for result in earlier)) for name in one.files if name != "."]
    owned = [project / name for name in names if (project / name).exists()]
    made = [name for result in earlier for name in result.files if Path(name).is_file() and not any(Path(name).is_relative_to(own) for own in owned)]
    there = dict.fromkeys([*(name for name in names if (project / name).exists()), *made])
    return [
        sys.executable, "-I", "-c", START, "delegate", "--to", HERMES, "--apply", "--json",
        *(f"--only={name}" for name in part.files), *(f"--include={name}" for name in there),
        *([f"--timeout={timeout:g}"] if timeout else []), "-"]


class Runner:
    """Starts the parts, each as soon as the ones it needs have ended well."""

    def __init__(self, home: Path, project: Path, parts: Sequence[Part], timeout: float | None, clock: Callable[[], float]) -> None:
        self.home, self.project, self.parts, self.timeout, self.clock = home, project, parts, timeout, clock
        self.root, self.before = _root(project), _before(parts)
        self.results: dict[str, Result] = {}
        self._running: set[subprocess.Popen] = set()
        self._is_stopped = False
        self._lock = threading.Lock()  # a part that starts just now is stopped too

    def run(self) -> list[Result]:
        results = self.results
        waiting, at_work = list(self.parts), {}
        with ThreadPoolExecutor(AT_ONCE) as pool:
            try:
                while waiting or at_work:
                    for part in list(waiting):
                        bad = [name for name in part.needs if name in results and not results[name].is_in]
                        if bad:
                            results[part.name] = Result(part, False, f"not started, because it needs {', '.join(bad)}")
                        elif all(name in results for name in part.needs):
                            at_work[pool.submit(self._run_part, part)] = part
                        else:
                            continue
                        waiting.remove(part)
                    if at_work:
                        for future in wait(at_work, return_when=FIRST_COMPLETED).done:
                            results[at_work.pop(future).name] = self._shown(future)
            except BaseException:
                self.stop()
                raise
        return [results[part.name] for part in self.parts]

    def stop(self) -> None:
        """Each part saves what it has made so far and takes its copy away."""
        with self._lock:
            self._is_stopped = True
            for process in self._running:
                process.terminate()

    def _shown(self, future: "Future[Result]") -> Result:
        result = future.result()
        print(f"part {result.part.name}: {result.state} after {result.seconds:.0f} s", file=sys.stderr, flush=True)
        return result

    def _run_part(self, part: Part) -> Result:
        try:
            return self._hand_over(part)
        except Exception as exc:  # the other parts go on
            return Result(part, False, f"it failed: {exc}")

    def _hand_over(self, part: Part) -> Result:
        begun = self.clock()
        code, out, err = self._start(part)
        seconds = self.clock() - begun
        try:
            said = json.loads(out)
        except ValueError:
            said = {}
        if "report" not in said:
            return Result(part, False, f"it failed: {said.get('error') or err.strip()[-600:] or f'exit {code}'}", seconds)
        path, where = save_whole(self.home, part.name, begun, said["report"], said["whole_result"])
        is_good, result = code == 0 and bool(said["files"]), said["result"] or "nothing was changed"
        line = f"- {part.name}: {_some(said['files'])} ({path.name})" if is_good and said["is_clean"] and path and not said.get("thrown_away") else ""
        points = still_open(said["report"]) if line else ""
        line += f"\n  Hermes says is open: {points}" if points else ""
        return Result(part, is_good, f"{result}\n\nIts report:\n{cut(said['report'])}\n\n{where}", seconds,
                      tuple(str(self.root / name) for name in said["files"]), said["failed_before"], line)

    def _start(self, part: Part) -> tuple[int, str, str]:
        earlier = [self.results[one.name] for one in self.parts if one.name in self.before[part.name]]
        command, task = _command(part, earlier, self.project, self.timeout), _task(part).encode()
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:  # files: a full pipe would hold the part up
            with self._lock:
                if self._is_stopped:
                    return FAILURE_EXIT_CODE, "", "stopped"
                # In a session of its own: Ctrl-C reaches it only through stop(), and then it saves what it has.
                process = subprocess.Popen(command, cwd=self.project, stdin=subprocess.PIPE, stdout=out, stderr=err,
                                           start_new_session=os.name != "nt")
                self._running.add(process)
            try:
                process.communicate(task)
            finally:
                with self._lock:
                    self._running.discard(process)
            texts = []
            for file in (out, err):
                file.seek(0)
                texts.append(file.read().decode("utf-8", "replace"))
        return process.returncode, texts[0], texts[1]


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    parser = subcommands.add_parser("plan", help="check a large job that is split into parts, and let Hermes do them side by side")
    actions = parser.add_subparsers(dest="action", required=True)
    for name, text in (("check", "say whether the plan can start, and start nothing"), ("run", "check the plan, and hand each part to Hermes")):
        action = actions.add_parser(name, help=text, description=f"The plan is JSON: {FORM}")
        action.add_argument("plan", help="the file with the plan, or - to read it from stdin")
        if name == "run":
            action.add_argument("--timeout", type=float, metavar="SECONDS", help="for each part; default: the setting delegate-seconds")


def run(args: argparse.Namespace, home: Path, clock: Callable[[], float] = time.time, env: Mapping[str, str] = os.environ) -> int:
    project = Path.cwd()
    try:
        parts = parse(sys.stdin.read() if args.plan == "-" else Path(args.plan).read_text(encoding="utf-8"))
        wrong, notes = problems(parts, project)
    except (OSError, UnicodeDecodeError, PlanError) as exc:
        wrong, notes = [str(exc)], []
    for note in notes:
        warn_stderr(note)
    if wrong:
        print("\n".join([REFUSED, *(f"- {problem}" for problem in wrong)]))
        return FAILURE_EXIT_CODE
    if args.action == "check":
        print(f"The plan can start: {len(parts)} parts.")
        return 0
    if env.get(RUNNING_ENV):
        print("error: this agent was itself started by notostack, so it cannot hand work on", file=sys.stderr)
        return USAGE_EXIT_CODE
    if args.timeout is not None and not args.timeout > 0:
        print("error: --timeout must be more than 0", file=sys.stderr)
        return USAGE_EXIT_CODE
    return _run_all(home, project, parts, args.timeout, clock, env.get(handover.SESSION_ENV))


def _run_all(home: Path, project: Path, parts: Sequence[Part], timeout: float | None, clock: Callable[[], float], session: str | None) -> int:
    try:
        seconds = timeout or read(home)["delegate-seconds"]
    except SettingsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    runner = Runner(home, project, parts, timeout, clock)
    before = {number: signal.signal(number, _stop) for number in _stop_signals()}
    try:
        if session:  # between two parts none may be at work, and Claude's edits still wait
            handover.started(home, session, PART, seconds * len(parts), clock())
        results = runner.run()
    except (Stopped, KeyboardInterrupt):
        print("error: stopped. What each part had made is in <home>/delegate", file=sys.stderr)
        return FAILURE_EXIT_CODE
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
        if session:
            handover.ended(home, session, PART, clock())
    good = sum(result.is_good for result in results)
    print(f"{good} of {len(results)} parts are done.")
    passed = [result.line for result in results if result.line]
    if passed:
        print("\n".join([CLEAN.format(folder=home / DIRNAME), *passed]))
    for result in results:
        if result.line:
            continue
        print(f"\n## {result.part.name}: {result.state}\n\n{result.text}")
    return 0 if good == len(results) else FAILURE_EXIT_CODE
