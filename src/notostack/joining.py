"""How a change of `notostack delegate --apply` gets from the copy into the project.

The project's check runs in the copy first, and the agent repairs there. Only a change that passes goes on. Changes join
one after the other: when the project moved meanwhile, the change is brought up to date in the copy and checked again.
A file for each run says what it is doing, so that the next command can clear up after one that was killed.
"""

import json
import os
import re
import shlex
import signal
import socket
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from notostack import sandbox
from notostack.adapters import AdapterError
from notostack.agents import CLAUDE_CODE, HERMES
from notostack.catalog import CatalogError
from notostack.delegate import (
    DIRNAME,
    MIN_RETRY_SECONDS,
    DelegateError,
    Snapshot,
    _collect,
    _git,
    _is_alive,
    _is_safe_for_git,
    take_snapshot,
)
from notostack.fileio import atomic_write_text, file_lock
from notostack.gateway import GatewayError
from notostack.ledger import warn_stderr
from notostack.private import FILENAME, MARK, brings_mark
from notostack.settings import SettingsError
from notostack.task_log import patch_size
from notostack.work import CHECK_TIMEOUT_SECONDS, OUT_OF_TIME, SHOWN_CHARS, run_check

LOCK_FILENAME = "delegate.lock"
JOINED_FILENAME = "delegate-joined.json"  # the files new to git that changes have brought, for each repository
LOCK_SECONDS = 120  # held only while a snapshot is taken or a patch goes in
RUNNING, CHECKING, REPAIRING, REVIEWING, WAITING, READY, APPLYING = (
    "running", "checking", "repairing", "reviewing", "waiting", "ready", "applying")
NO_FAULT = ("A fresh Claude has compared the whole change with the task and found no fault. So do not read the change, the task's "
            "description or the files again: tell the user what was built, and that this review was done.")
LEFT = ("A fresh Claude has compared the whole change with the task. These faults are left. Look only at the places it names, and repair "
        "what is really wrong:\n{faults}")
REPAIRS = {HERMES: 2, CLAUDE_CODE: 1}  # Claude's cost the plan
MAX_JOINS = 10  # so often the project may move while a change is checked
RESERVE_SECONDS = 300  # what a part that waits for the others keeps for its own repair
WAIT_SECONDS = 1
MAX_CHANGE_CHARS = 12_000  # a change up to this size is printed, so that the caller need not ask for it
SHOWN_FILES = 20
DEPENDENCIES = "node_modules"
# Such a check would write into the project's own folder through a link.
# ponytail: only what the command itself says; a script that installs is not seen, give the check a copy if that ever happens
INSTALLS = re.compile(r"\b(?:ci|i|install|add|update|upgrade|sync|uv)\b|\b(?:yarn|pnpm|bun)\s*(?:$|[;&|]|-)")
FAILED = re.compile(r"fail|error|exception|assert|not ok|✗|✕|×", re.IGNORECASE)
PASSED = re.compile(r"\b(?:ok|pass(?:ed|es)?|success\w*)\b|✓|✔|\[ *\d+%\]", re.IGNORECASE)
WHOLE_OUTPUT = 1_000_000
PORT_ENV = "NOTOSTACK_PORT"


@contextmanager
def _lock(home: Path) -> Iterator[None]:
    # ponytail: one lock for all projects; one for each if holding it ever takes more than a moment
    with file_lock(home / LOCK_FILENAME, LOCK_SECONDS):
        yield


@contextmanager
def _undisturbed() -> Iterator[None]:
    """A request to stop waits until the files are written: git, which inherits this, must not end between two of them."""
    if not hasattr(signal, "pthread_sigmask"):
        yield
        return
    before = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGHUP, signal.SIGINT})
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)


def snapshot(home: Path, project: Path, task: str, include: Sequence[str]) -> Snapshot:
    """The project as it is, never with half of another run's change in it."""
    with _lock(home):
        found = take_snapshot(project, task, include)
    asked = {Path(os.path.normpath(project / name)).resolve() for name in include}
    for name in found.listed:
        if (found.root / name).resolve() in asked:
            raise DelegateError(f"--include {name}: this is on the list of private files. If it holds nothing private, "
                                f"write a line with `!` and its name into {FILENAME}")
    return found


class Journal:
    """What one run is doing, in ``<home>/delegate/<name>.pid``: its process, the repository, and the rest as JSON."""

    def __init__(self, home: Path, name: str, root: Path, **facts: Any) -> None:
        self.path = home / DIRNAME / f"{name}.pid"
        self._root, self._facts = root, facts
        self._since, self._seconds = time.monotonic(), {}

    @property
    def state(self) -> str:
        return self._facts.get("state", RUNNING)

    def seconds(self) -> dict[str, float]:
        """How long the run has been in each state."""
        now = time.monotonic()
        return {**self._seconds, self.state: self._seconds.get(self.state, 0.0) + now - self._since}

    def add(self, state: str, seconds: float) -> None:
        """Time for a step that the file does not name, because it says what to do after the run was killed."""
        self._seconds = {**self._seconds, state: self._seconds.get(state, 0.0) + seconds}

    def write(self, **facts: Any) -> None:
        self._seconds, self._since = self.seconds(), time.monotonic()
        self._facts = {**self._facts, **facts}
        atomic_write_text(self.path, f"{os.getpid()}\n{self._root}\n{json.dumps(self._facts)}")

    def is_first(self) -> bool:
        """Whether no other part of the same job is at work. Of parts that wait for each other, the oldest goes on."""
        if os.name == "nt":  # asking about a process would end it there
            return True
        caller = self._facts.get("caller")
        for path in self.path.parent.glob("*.pid") if caller else ():
            try:
                pid, root, facts = read_journal(path)
            except (OSError, ValueError):
                continue
            if (path != self.path and root == self._root and facts.get("caller") == caller and facts.get("applies")
                    and (facts.get("state") != WAITING or path.name < self.path.name) and _is_alive(pid)):
                return False
        return True


def read_journal(path: Path) -> tuple[int, Path, dict[str, Any]]:
    pid, root, *rest = path.read_text(encoding="utf-8").split("\n", 2)
    facts = json.loads(rest[0]) if rest else {}
    return int(pid), Path(root), facts if isinstance(facts, dict) else {}


def _fits(root: Path, patch: Path, *options: str) -> bool:
    try:
        _git(root, "apply", "--check", *options, str(patch))
        return True
    except DelegateError:
        return False


def _undo_half(root: Path, patch: Path, files: Sequence[str]) -> str:
    """After a run was killed while its change went in: all of it, or nothing, is in the project."""
    if _fits(root, patch, "-R"):
        patch.unlink(missing_ok=True)
        return "a run was killed just after its change went into the project; the check has not run"
    if not _fits(root, patch):
        only = {name: "--include=" + re.sub(r"([*?\[\\])", r"\\\1", name) for name in files}
        undone = [name for name in files if _fits(root, patch, "-R", only[name])]
        for name in undone:
            _git(root, "apply", "-R", only[name], str(patch))
        if not _fits(root, patch):
            unclear = ", ".join(name for name in files if name not in undone and not _fits(root, patch, only[name]))
            return f"a run was killed while its change went in. Look at these files, which may hold a part of it: {unclear}; the change is {patch}"
    return f"a run was killed before its change was in the project, and nothing of it is there; the change is {patch}"


def recover(home: Path, name: str, root: Path, facts: dict[str, Any]) -> None:
    """Keep what a killed run had made, and take half a change out of the project."""
    patch, worktree = home / DIRNAME / f"{name}.patch", home / DIRNAME / name
    if facts.get("state") == APPLYING and patch.is_file():
        warn_stderr(_undo_half(root, patch, facts.get("files", ())))
        return
    if facts.get("writes") and facts.get("state") in (RUNNING, REPAIRING) and worktree.is_dir():
        copy = Copy(name, worktree, facts["pointer"].encode(), Snapshot(root, facts["commit"], ()), worktree, patch, only=tuple(facts.get("only", ())))
        if not copy.collect():
            return
    if patch.is_file():
        warn_stderr(f"a run was killed; it may not have finished, but its changes so far are in {patch}")


def _plain(line: str) -> str:
    """A line of a check's output without what differs from run to run."""
    return " ".join(re.sub(r"0x[0-9a-f]+|\d+\.\d+ ?m?s\b|\btmp\w{8}\b", "#", line).split())


def _is_same(before: str, now: str) -> bool:
    return [_plain(line) for line in before.splitlines()] == [_plain(line) for line in now.splitlines()]


def _adds_no_failure(before: str, now: str) -> bool:
    """Whether a check that failed without the change fails with it in the same way. In doubt it does not."""
    def lines(output: str) -> list[str]:  # without numbers and rows of dots, which a new test changes
        return [re.sub(r"(.)\1+", r"\1", re.sub(r"\d+", "#", _plain(line))) for line in output.splitlines()]

    def counts(output: str) -> list[str]:
        return re.findall(r"(?i)(?:fail|error)\w*\W{0,3}\d+|\d+ (?:\w+ )?(?:fail|error)", output)

    if OUT_OF_TIME in (before[:len(OUT_OF_TIME)], now[:len(OUT_OF_TIME)]):
        return False  # a check that did not end says nothing about the change
    known = set(lines(before))
    return counts(before) == counts(now) and all(
        line in known or PASSED.search(line) and not FAILED.search(line) for line in lines(now))


def _joined(home: Path) -> dict[str, list[str]]:
    try:
        found = json.loads((home / JOINED_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _remember_joined(home: Path, root: Path, files: Sequence[str]) -> None:
    """So that a part which began earlier finds them: git does not know new files, and a copy gets only named ones."""
    joined = _joined(home)
    names = {name for name in (*joined.get(str(root), ()), *files) if (root / name).is_file()}
    atomic_write_text(home / JOINED_FILENAME, json.dumps({**joined, str(root): sorted(names)}))


def _free_port() -> int:
    with socket.socket() as found:
        found.bind(("127.0.0.1", 0))
        return found.getsockname()[1]


@dataclass
class Copy:
    """The agent's copy of the repository, and the state of the project that its change is made against."""
    name: str
    worktree: Path
    pointer: bytes
    snapshot: Snapshot
    folder: Path  # the project's folder in it
    patch: Path
    is_boxed: bool = False  # the setting `sandbox`: its check sees nothing else
    size: tuple[int, int] = (0, 0)  # lines added and removed by the last change that was collected
    names: tuple[str, ...] = ()  # and its files
    only: tuple[str, ...] = ()  # the files and folders that it may change; none named: all
    outside: tuple[str, ...] = ()  # what else it changed, which was thrown away

    def _git(self, *args: str) -> bytes:
        if not _is_safe_for_git(self.worktree, self.pointer):
            raise DelegateError("git's own files in the copy were touched, so git does not run there any more")
        return _git(self.worktree, *args)

    def freeze(self) -> str:
        self._git("add", "--all")
        return self._git("write-tree").decode().strip()

    def restore(self, tree: str) -> None:
        """Only what is in the tree: files that git ignores would pass from a check with the change to one without it."""
        pointer = self.worktree / ".git"
        if pointer.is_symlink() or not pointer.is_file() or pointer.read_bytes() != self.pointer:
            raise DelegateError("git's own files in the copy were touched, so git does not run there any more")
        _git(self.worktree, "clean", "-ffdxq")  # first: a repository that a check made may be removed, but not run
        self._git("read-tree", "--reset", "-u", tree)
        self.folder.mkdir(parents=True, exist_ok=True)  # git keeps no empty folder

    def _keep_only(self) -> None:
        """Put back what is not this part's to change."""
        self._git("add", "--all")
        def changed(kinds: str) -> list[str]:
            found = self._git("diff", "--cached", "--name-only", "--no-renames", f"--diff-filter={kinds}", "-z", self.snapshot.commit)
            return [name for name in map(os.fsdecode, filter(None, found.split(b"\0"))) if not any(covers(own, name) for own in self.only)]

        new, old = changed("A"), changed("a")
        # The new ones first: a file may have become a folder, or a folder a file.
        for names, args in ((new, ("rm", "-r", "-f", "-q")), (old, ("restore", f"--source={self.snapshot.commit}", "--staged", "--worktree"))):
            for start in range(0, len(names), 200):
                self._git("--literal-pathspecs", *args, "--", *names[start:start + 200])
        self.folder.mkdir(parents=True, exist_ok=True)  # git takes an empty folder away
        self.outside = tuple(sorted({*self.outside, *new, *old}))

    def said(self) -> list[str]:
        return [f"it also changed {_names(self.outside)}. That is not in the change, because this task may not change it"] if self.outside else []

    def collect(self) -> tuple[str, ...]:
        if self.only:
            self._keep_only()
        files = _collect(self.worktree, self.pointer, self.snapshot, self.patch)[1]
        if files:
            self.size, self.names = patch_size(self.patch), files
        return files

    def tree(self, commit: str) -> str:
        return _git(self.snapshot.root, "rev-parse", f"{commit}^{{tree}}").decode().strip()

    @contextmanager
    def _dependencies(self, command: str, project: Path) -> Iterator[None]:
        """Packages that git ignores, for the time of a check. Nothing else that git ignores comes into the copy."""
        link, target = self.folder / DEPENDENCIES, project / DEPENDENCIES
        is_wanted = target.is_dir() and not link.exists() and not INSTALLS.search(command)
        try:
            if is_wanted:
                link.symlink_to(target.resolve(), target_is_directory=True)
        except OSError:  # Windows allows links only to some users
            is_wanted = False
        try:
            yield
        finally:
            if is_wanted and link.is_symlink():
                link.unlink()

    def check(self, command: str, project: Path, seconds: float) -> tuple[bool, str]:
        """Run the project's check here, and take away what it leaves behind."""
        if self.only:
            self._keep_only()  # what is judged must be what goes in
        tree = self.freeze()
        self.restore(tree)
        with self._dependencies(command, project), tempfile.TemporaryDirectory(
                prefix=f"notostack-{self.name}-", ignore_cleanup_errors=True) as scratch:
            # Without bytecode: two versions of a file in the same second would look the same to Python.
            env = {**os.environ, "TMPDIR": scratch, "TEMP": scratch, "TMP": scratch, PORT_ENV: str(_free_port()), "PYTHONDONTWRITEBYTECODE": "1"}
            if self.is_boxed:
                env = {**sandbox.clean_env(env)}
                packages = [folder / DEPENDENCIES for folder in (project, self.snapshot.root)]  # the second for a part of a workspace
                command = shlex.join(sandbox.wrap(["/bin/sh", "-c", command], self.folder, env, writable=(self.worktree, Path(scratch)),
                                                  readable=[path for folder in packages if folder.is_dir() for path in (folder, folder.resolve())]))
            is_good, output = run_check(command, self.folder, min(CHECK_TIMEOUT_SECONDS, max(seconds, MIN_RETRY_SECONDS)), env, WHOLE_OUTPUT)
        self.restore(tree)
        return is_good, output.replace(scratch, "TMP")

    def patch_for(self, now: Snapshot) -> bytes:
        """The change as it fits the project's own files, in which the keys are that the copy has a mark for."""
        if not {*self.names} & {*now.cleaned}:
            return self.patch.read_bytes()
        try:
            mine = self._git("commit-tree", self.freeze(), "-p", now.commit, "-m", "notostack: for one task").decode().strip()
            whole = _git(now.root, "merge-tree", "--write-tree", f"--merge-base={now.commit}", now.source, mine).decode().split()[0]
        except DelegateError:
            raise DelegateError("the change touches a line beside a key that was replaced in the copy, so it needs a look first") from None
        return _git(now.root, "diff", "--binary", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color", now.source, whole)

    def check_before(self, command: str, project: Path, seconds: float) -> tuple[bool, str]:
        """The same check without the agent's change."""
        tree = self.freeze()
        self.restore(self.tree(self.snapshot.commit))
        try:
            return self.check(command, project, seconds)
        finally:
            self.restore(tree)

    def bring_up_to_date(self, now: Snapshot) -> str | None:
        """Put the change on top of the project as it is now. Returns why it does not fit."""
        self.restore(self.tree(now.commit))
        try:
            self._git("apply", "--3way", str(self.patch))
        except DelegateError as exc:
            names = self._git("diff", "--name-only", "--diff-filter=U", "-z").decode("utf-8", "replace").strip("\0").split("\0")
            return f"others changed the same lines of {', '.join(names)}" if names[0] else str(exc)
        self.snapshot = now
        return None

    def go_on(self) -> None:
        """What is in the copy is in the project now: a later change is made against that."""
        commit = self._git("-c", "commit.gpgSign=false", "commit-tree", self.freeze(), "-p", self.snapshot.commit, "-m", "notostack: for one task")
        self.snapshot = replace(self.snapshot, commit=commit.decode().strip())


@dataclass(frozen=True)
class Outcome:
    is_good: bool
    text: str
    is_applied: bool
    changes: tuple[str, ...] = ()  # the changes as printed in ``text``
    failed_before: bool = False  # it is applied, and the project's check fails as it did without it
    is_read: bool = False  # a review has read the change
    is_clean: bool = False  # and found no fault in it
    repairs: tuple[str, ...] = ()  # the reports of the repairs, as printed in ``text``

    @property
    def short(self) -> str:
        """The text without the changes themselves."""
        text = self.text
        for change in self.changes:
            text = text.replace(f"\n{change}", "")
        return text

    @property
    def brief(self) -> str:
        """Without the reports of the repairs too, when a review found nothing that is left to look at."""
        text = self.short
        for repair in self.repairs if self.is_clean else ():
            text = text.replace(f"{repair}\n", "")
        return text


@dataclass
class Joiner:
    home: Path
    project: Path
    copy: Copy
    journal: Journal
    task: str
    include: Sequence[str]
    command: str | None  # the project's check
    max_repairs: int
    repair: Callable[[str, int, Sequence[str]], str]  # the failure, which repair this is, the changed files; the agent's report
    note: Callable[[str], None]
    left: Callable[[], float]
    review: Callable[[Sequence[str], Path], str | None] | None = None  # the faults that a fresh Claude finds in the change, or None

    def __post_init__(self) -> None:
        self.repairs, self._failure, self._said = 0, "", []
        self._is_applied = self._failed_before = False
        self._changes: list[str] = []
        self._reports: list[str] = []  # of the repairs
        self.checked: bool | None = None  # what the last check said
        self._open = ""  # how the check fails in the project, while the agent repairs that
        self._new = frozenset(self.copy.snapshot.missing)  # files that git did not know, and this copy did not get
        self._was_there = False  # the project had the whole change when it was brought up to date
        self._is_read, self._faults = False, ""  # a review has read the change, so the caller need not; what it found
        self._verdict = ""  # what the review said, for the caller
        self._before: dict[str, tuple[bool, str]] = {}  # the check without the change, for each state of the project

    def _state(self, state: str, **facts: Any) -> None:
        self.journal.write(state=state, commit=self.copy.snapshot.commit, **facts)
        self.note(state)

    def run(self) -> Outcome:
        try:
            return self._run()
        except (DelegateError, OSError) as exc:
            return self._refuse(str(exc))

    def _run(self) -> Outcome:
        for number in range(MAX_JOINS):
            files = self.copy.collect()
            if number and self.left() <= 0:
                return self._refuse("the project changed again, and no time is left to check once more")
            if not files and self._open:
                return self._done(False, self._open)
            if not files and not self._was_there:
                return self._outcome(False, "NOT applied: the agent took its own change back", False)
            if not files:
                return self._done(True, "the project has this change already, so nothing was left to apply")
            judged = self._pass_check() if self.command else None
            if isinstance(judged, Outcome):
                return judged
            if self.review and not self._verdict:
                self._review(may_repair=judged is not False)
            self._state(READY)
            files = self.copy.collect()
            if not files:
                continue
            now, problem = self._apply_if_unmoved(files)
            if now:
                problem = self._follow(now)
                if problem:
                    return self._refuse(problem)
                self.note("the project changed meanwhile: the change was brought up to date and is checked again")
                continue
            if problem:
                return self._refuse(problem)
            outcome = self._after(files, judged)
            if outcome:
                return outcome
        return self._refuse("the project kept changing")

    def _review(self, may_repair: bool) -> None:
        """A fresh Claude compares the change with the task. The agent gets one try at the faults, and a try that the check
        does not like is taken back.
        ponytail: a change that is only brought up to date afterwards is checked again, and not reviewed again"""
        files, faults = self.copy.collect(), None
        if not files:
            return
        try:
            self._state(REVIEWING)
            faults = self.review(files, self.copy.patch)
            if faults and may_repair and self._repair_faults(faults):
                self._state(REVIEWING)
                faults = self.review(self.copy.collect(), self.copy.patch)
            self._is_read = True
            self._verdict = LEFT.format(faults=faults) if faults else NO_FAULT
        except (AdapterError, CatalogError, SettingsError) as exc:
            self._verdict = f"The change was not reviewed to the end, because Claude gave no answer ({exc})"
            if faults:
                self._verdict += f". Before the last repair a review had found:\n{faults}"
        self._faults = faults or ""
        self.note(self._verdict)

    def _repair_faults(self, faults: str) -> bool:
        if self.left() < 2 * MIN_RETRY_SECONDS:
            return False
        tree, said = self.copy.freeze(), list(self._said)
        try:
            if not self._let_repair(f"a review reports:\n{faults}", "a review found faults"):
                return False
            if self.copy.collect():
                self._state(CHECKING)
                if self.command is None or self.copy.check(self.command, self.project, self.left())[0]:
                    return True
            why = "the check fails with it"
        except (DelegateError, OSError) as exc:  # the change was good before it
            why = str(exc)
        self.copy.restore(tree)
        self.copy.collect()
        self._said = [*said, f"a repair after the review was taken back: {why}\n"]
        return False

    def _follow(self, now: Snapshot) -> str | None:
        problem = self.copy.bring_up_to_date(now)
        self._was_there = problem is None and self.copy.tree(now.commit) == self.copy.freeze()
        return problem

    def _pass_check(self) -> bool | Outcome:
        """True: the check succeeds in the copy. False: it cannot tell there, because it fails the same way without the change."""
        while True:
            self._state(CHECKING)
            is_good, output = self.copy.check(self.command, self.project, self.left())
            self.checked = is_good
            if is_good:
                if self.repairs:
                    self.note("the repair helped: the check succeeds")
                return True
            shown = output[-SHOWN_CHARS:]
            if self.left() < MIN_RETRY_SECONDS:
                return self._refuse(f"no time is left for another try, and the check `{self.command}` fails with it. It ends with:\n{shown}")
            base = self.copy.snapshot.commit
            if base not in self._before:
                self._before[base] = self.copy.check_before(self.command, self.project, self.left())
            if not self._before[base][0] and _adds_no_failure(self._before[base][1], output):
                if self.copy.is_boxed:  # then no check would have seen the change
                    return self._refuse(f"in the sandbox the check `{self.command}` also fails without the change, so it says nothing. "
                                        f"It ends with:\n{shown}")
                return False
            if (self.journal.is_first() or self._wait()) and self._has_moved():
                continue  # what was missing may have come from another part
            if not self._repair(output, self.max_repairs):
                return self._refuse(f"the check `{self.command}` fails with it, after {self.repairs} repairs, and ends with:\n{shown}")

    def _wait(self) -> bool:
        """Another part of the job may bring what is missing here."""
        self._state(WAITING)
        while not self.journal.is_first():
            if self.left() < RESERVE_SECONDS:
                return False
            time.sleep(WAIT_SECONDS)
        return True

    def _has_moved(self) -> bool:
        """Whether the project changed, and the change now stands on top of that. A conflict is found again when it joins."""
        files = self.copy.collect()
        with _lock(self.home):
            now = self._now(files)
        if self.copy.tree(now.commit) == self.copy.tree(self.copy.snapshot.commit):
            return False
        tree = self.copy.freeze()
        if self._follow(now) is None:
            return True
        self.copy.restore(tree)
        return False

    def _repair(self, output: str, most: int) -> bool:
        """Let the agent repair the change in the copy. False when that is over: too often, no time, or the same error again."""
        is_same = bool(self._failure) and _is_same(self._failure, output)
        if self.repairs:
            self.note("the same error came back" if is_same else "the repair did not help enough")
        if is_same or self.repairs >= most or self.left() < MIN_RETRY_SECONDS:
            return False
        self._failure = output
        return self._let_repair(f"the check `{self.command}` FAILS and ends with:\n{output[-SHOWN_CHARS:]}", "the check failed")

    def _let_repair(self, why: str, short: str) -> bool:
        self._is_read, self._verdict, self._faults = False, "", ""  # what was reviewed is changed now
        tree = self.copy.freeze()
        self._state(REPAIRING)
        try:
            report = self.repair(why, self.repairs + 1, self.copy.collect())
        except (AdapterError, GatewayError, SettingsError, CatalogError) as exc:
            self.copy.restore(tree)
            self.copy.collect()  # the patch too: it may hold what a model left that broke off
            warn_stderr(f"a repair broke off: {exc}")
            return False
        self.repairs += 1
        self._reports.append(f"repair {self.repairs}, because {short}:\n{report}\n")
        self._said.append(self._reports[-1])
        return True

    def _now(self, files: Sequence[str]) -> Snapshot:
        """The project as it is, with the new files in it that this change would write too, or that others have brought since."""
        root = self.copy.snapshot.root
        brought = [name for name in _joined(self.home).get(str(root), ()) if name not in self._new]
        present = [str(root / name) for name in {*files, *brought} if (root / name).is_file() and not any(part.startswith(".") for part in name.split("/"))]
        wanted = [name for name in self.include if (self.project / name).exists()]
        return take_snapshot(self.project, self.task, [*wanted, *present])

    def _apply_if_unmoved(self, files: Sequence[str]) -> tuple[Snapshot | None, str | None]:
        """Put the change in when the project is still what it was checked against. Else the project as it is now."""
        with _lock(self.home):
            now = self._now(files)
            if self.copy.tree(now.commit) != self.copy.tree(self.copy.snapshot.commit):
                return now, None
            if brings_mark(self.copy.patch.read_bytes()):
                return None, f"it would write `{MARK}` where a key was, so it needs a look first"
            fresh = [name for name in files if not (self.copy.snapshot.root / name).exists()]
            shown, patch, own = _change(self.copy.patch), self.copy.patch.read_bytes(), self.copy.patch_for(now)
            self._state(APPLYING, files=list(files))
            with _undisturbed():
                try:
                    if own != patch:  # in the file, so that a run which is killed here can be cleared up
                        self.copy.patch.chmod(0o600)
                        self.copy.patch.write_bytes(own)
                    _git(self.copy.snapshot.root, "apply", str(self.copy.patch))
                except DelegateError as exc:
                    self.copy.patch.write_bytes(patch)
                    self.journal.write(state=READY)
                    return None, str(exc)
                self._said.append("\n".join(filter(None, (f"applied to {_names(files)}", shown, self._verdict))) + "\n")
                self._changes.append(shown)
                self._is_applied = True
                self.note(f"applied to {_names(files)}")
                print(f"applied to {_names(files)}", file=sys.stderr)  # now: the run may be stopped before it says so at its end
                if fresh:
                    _remember_joined(self.home, self.copy.snapshot.root, fresh)
                self.copy.patch.unlink(missing_ok=True)
                self.journal.write(state=READY)
        return None, None

    def _after(self, files: Sequence[str], judged: bool | None) -> Outcome | None:
        """Run the check in the project too: files that git does not know, or an installed package, can make a difference.
        None: the agent repaired once more, because the copy could not tell."""
        if self.command is None:
            return self._done(True, "no check is saved for this project, so run its tests")
        if self.copy.is_boxed:
            return self._done(True, f"the check `{self.command}` succeeds in the copy. With the setting `sandbox` it does not run in the project")
        begun = time.monotonic()
        is_good, output = run_check(self.command, self.project, min(CHECK_TIMEOUT_SECONDS, max(self.left(), MIN_RETRY_SECONDS)),
                                    shown=WHOLE_OUTPUT)
        self.journal.add(CHECKING, time.monotonic() - begun)
        self.checked = is_good or bool(judged and output.startswith(OUT_OF_TIME))
        shown = output[-SHOWN_CHARS:]
        if judged and output.startswith(OUT_OF_TIME):
            return self._done(True, f"the check `{self.command}` succeeded in the copy; here it did not end ({output})")
        if is_good:
            return self._done(True, f"the check `{self.command}` succeeds")
        why = "it succeeded in the copy, so look at what differs here" if judged else "in the copy it failed the same way without the change"
        failure = f"the check `{self.command}` FAILS ({why}) and ends with:\n{shown}"
        self._failed_before = judged is False
        if judged is False and self.journal.is_first():
            self.copy.go_on()
            self._open = failure
            if self._repair(output, 1):
                return None
        return self._done(False, failure)

    def _done(self, is_good: bool, text: str) -> Outcome:
        return self._outcome(is_good, text, True)

    def _outcome(self, is_good: bool, text: str, is_applied: bool) -> Outcome:
        return Outcome(is_good, "\n".join([*self._said, *self.copy.said(), text]), is_applied, tuple(self._changes),
                       is_applied and not is_good and self._failed_before, self._is_read,
                       is_good and self._is_read and not self._faults, tuple(self._reports))

    def _refuse(self, why: str) -> Outcome:
        where = f"\nThe change is in {shlex.quote(str(self.copy.patch))}" if self.copy.patch.is_file() else ""
        if self._faults and where:
            where += f"\nA review found in it:\n{self._faults}"
        if self._is_applied:
            return self._outcome(False, f"The change above IS in the files, and in the project {self._open or 'its check has not run'}\n"
                                        f"Its repair did not go in: {why}{where}", True)
        return self._outcome(False, f"NOT applied: {why}{where}", False)


def covers(owner: str, path: str) -> bool:
    """Whether ``path`` is this file, or in this folder."""
    return owner in (".", path) or path.startswith(f"{owner}/")


def _names(files: Sequence[str]) -> str:
    return f"{len(files)} files: {', '.join(files[:SHOWN_FILES])}"


def _change(patch: Path) -> str:
    """The change itself, for the caller's one look at it, or how to see one that is too long to print."""
    text = patch.read_text(encoding="utf-8", errors="replace")
    if len(text) > MAX_CHANGE_CHARS or "\nGIT binary patch\n" in text:
        return "the change is too long, or not text, so it is not printed here: read it with `git diff`, and the files that are new to git"
    return f"the whole change, new files included, so there is no need to read it again:\n{text.rstrip()}"
