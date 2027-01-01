"""`notostack delegate`: one agent hands one task to the other, Claude Code or Hermes.

The other agent works in a throwaway git worktree that holds the project's tracked files as they are now, uncommitted
changes included, and the files new to git that the task names. The caller gets its report and, with ``--write``, a patch file. Nothing in the project
changes, unless the caller asks for that with ``--apply``. An agent that was itself started here cannot hand work on.
"""

import argparse
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

from notostack import gateway, handover, limits, private, reservations, sandbox, task_log
from notostack.activity import END, FAILED, HANDOVER, POLL_SECONDS, PROMPT, RUNS_DIRNAME, TEXT, Agent, Event, RunLog
from notostack.adapters import AdapterError, Completion
from notostack.agent_models import BLOCK_ID as GATEWAY_MODELS_BLOCK
from notostack.agent_models import HERMES_CHOICE, HERMES_PLUGIN, PROVIDER, gateway_models
from notostack.agents import AGENTS, CLAUDE_CODE, HERMES
from notostack.catalog import LOCAL_TIER, CatalogError, Model, is_small, load_models
from notostack.claude_adapter import child_environment, parse_result
from notostack.fileio import atomic_write_text, make_private_dir
from notostack.free_tier import current_project, is_allowed
from notostack.gateway import GatewayError
from notostack.gateway_key import PROJECT_ENV, SANDBOX_KEY_ENV, agent_key
from notostack.gateway_resume import resume
from notostack.ledger import LEDGER_FILENAME, LedgerTooNew, record, remaining, warn_stderr
from notostack.manifest import ManifestError, read_manifest
from notostack.router import FREE_TIER
from notostack.secretstore import SecretsError
from notostack.settings import BY_TASK, DEFAULTS, FREE_ONLY, LOCAL_FIRST, LOCAL_ONLY, SettingsError, read

if TYPE_CHECKING:
    from notostack.joining import Copy, Outcome

DIRNAME = "delegate"
RUNNING_ENV = "NOTOSTACK_DELEGATED"
MAX_TASK_CHARS = 100_000  # Hermes takes the task as one argument, and Linux allows 128 KiB for one
MAX_REPORT_CHARS = 12_000  # the report goes into the caller's context, which is what this should save
BRIEF_CHARS = 1_200  # of a report that is saved in a file, when little in it needs a look
CLAUDE_MODEL = "sonnet"
PEERS = (CLAUDE_CODE, HERMES)
READ_TOOLS = "Read,Grep,Glob"
FAILURE_EXIT_CODE = 1
USAGE_EXIT_CODE = 2
STOP_WAIT_SECONDS = 5
REPORT_REQUEST = (
    "\n\nYou work alone in a temporary copy of the repository, and another agent reads your answer. {rule} "
    "{form}"
)
# Short, because every line is read by an agent that pays for it. The open points come first: a long report loses its end.
WRITE_FORM = (
    "End with a report of these lines and nothing else, without an introduction or a summary. What went well needs no word.\n"
    "done: yes, partly or no, and if not yes, what is missing\n"
    "open: one line for each fault or doubt the reader must know of, with path:line, also outside your files. Write `open: none` "
    "when there is none, and do not list here that nothing was run\n"
    "changed: one line for each file: path:lines, and what, in at most 15 words"
)
READ_FORM = (
    "End with a report of at most 40 lines that holds the answer and nothing else, without an introduction or a summary: one line for "
    "each finding, as path:line and what it is. Do not list what is in order. If you could not check something, say so in a last "
    "line that begins with `open:`."
)
OPEN = re.compile(r"^\W*open\W*:\W*(.*?)(?=^\W*(?:changed|done)\W*:|\Z)", re.IGNORECASE | re.MULTILINE | re.DOTALL)
OPEN_CHARS = 400
READ_RULE = "Do not change any file."
WRITE_RULE = (
    "Make the change yourself, in the files of the working directory, with your file editing tool: describing it "
    "changes nothing. Do not commit. Everything left there becomes part of the patch, so leave no notes or helper "
    "scripts behind."
)
NO_SHELL_RULE = (
    " Nobody here can run anything, neither you nor a subagent: there is no shell. So write no script to check your work, ask no "
    "subagent to run tests, and never say that a test or a command passed."
)
MISSING = "\n\nThese files of the project are new and not in your copy. If you need one, say so and do not look for it: {names}"
PRIVATE = ("\n\nThe user keeps these files from you, because they may hold secrets. Do not look for them, and do not write new ones in "
           "their place: {names}")
CLEANED = (f"\n\nIn these files `{private.MARK}` stands for a key that you must not see. Leave those lines as they are, and copy "
           "none of them: {names}")
MAX_MISSING_NAMES = 20
MIN_RETRY_SECONDS = 60
ATTEMPTS = 3  # models that try the task when the one before breaks off
GO_ON = """{task}

# Where this stands

Another agent began this task and broke off. {state}"""
BEGUN = """It has changed these files, and may not have finished any of them: {files}
Read them first, then go on from there and finish the task."""
NOT_BEGUN = "It has left nothing behind, so begin from the start."
GIT_LOCK_SECONDS = 10  # another git command in the project holds its lock for a moment only
# The second: on Windows, two that store the same content at once.
GIT_LOCKED = re.compile(r"index\.lock|another git process|unable to write file .*/objects/.*permission denied", re.IGNORECASE)
PROGRESS_SECONDS = 60
UNCHECKED = ("[notostack] Hermes had no shell in this run. It has run no test and no command, whatever the report below says, "
             "so check its claims yourself.")
FIX_IT = ("[notostack] If this report names faults, let Hermes fix them, not yourself: `notostack delegate --to hermes --apply "
          "\"Fix these: ...\"`, with the findings in the task.")
HELPERS = (
    "\n\nYou can hand parts of this to subagents with `delegate_task`; they run on free and local models and cost nothing. Do so "
    "when there are two or more parts that do not depend on each other, such as modules, or groups of files to read: all of "
    "them in the `tasks` of one call. They see nothing of this conversation, so give each the full path of the working "
    "directory ({cwd}), the files it may write, and the names that others rely on. Never give two of them the same file. "
    "Read what they wrote before you report."
)
HELPERS_NO_SHELL = (
    " Tell each of them that it cannot run anything either: it must not report a test as passed, and must write no script to try "
    "something out, because nobody here can delete a file again."
)
HELPERS_AT_ONCE = 3
RETRY = """{task}

# What is left to do

You have done the task above in these files: {files}
Now {failure}

Find the cause and repair it. Change a test only when the test itself is wrong."""
NO_CHANGE = "no files were changed: the report may only describe the work, so do not take it as done"
# Newer Hermes versions hand each run to a background process of their home, which keeps the environment that the first
# run gave it. So the limits set here reach it only in a home of its own.
LAST_SINGLE_PROCESS_HERMES = (0, 19)
HERMES_PID_FILE = "gateway.pid"
HERMES_PROBE_TIMEOUT_SECONDS = 60
PROBE_ATTEMPTS = 3
HERMES_PYTHON = """import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from pm.environments import committed_venv, venv_python
print(venv_python(committed_venv(Path(sys.argv[1]))))"""


class DelegateError(Exception):
    pass


class Stopped(BaseException):
    """Someone ended this command. Not an Exception, so that nothing tries again, and every `finally` runs."""


def _stop(number: int, _frame: Any) -> None:
    signal.signal(number, signal.SIG_IGN)  # a second one must not cut the cleaning up short
    raise Stopped


def _is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return True


def _end_log(home: Path, name: str) -> None:
    """An end for a log whose command cannot write it any more. The same lines as activity.RunLog writes."""
    path, states = home / RUNS_DIRNAME / f"{name}.jsonl", {}
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            record = json.loads(line)
            if record.get("event", {}).get("type") == END:
                return
            if "agent" in record:
                states[record["agent"]["id"]] = record["agent"]
        except (ValueError, AttributeError, KeyError, TypeError):
            continue
    if not states:
        return
    why = "it was stopped"
    lines = [{"agent": {**state, "state": FAILED}} for state in states.values()]
    lines.append({"event": asdict(Event(time.time(), next(iter(states)), END, text=why, ok=False, full=why))})
    with open(path, "a", encoding="utf-8", newline="\n") as file:
        file.writelines(json.dumps(line) + "\n" for line in lines)


def sweep(home: Path) -> None:
    """Close the runs whose command was killed: an end in their log, no copy or Hermes home left behind, what they had
    made kept as a patch, and never half of a change in the project."""
    from notostack.joining import _lock, read_journal, recover  # imported here: it imports this module

    if os.name == "nt":  # asking about a process would end it there
        return
    for owner in (home / DIRNAME).glob("*.pid"):
        try:
            if _is_alive(read_journal(owner)[0]):
                continue
            with _lock(home):  # runs that start together must not clear up the same one twice
                if not owner.is_file():
                    continue
                _, root, facts = read_journal(owner)
                name = owner.stem
                for leftover in Path(tempfile.gettempdir()).glob(f"notostack-{name}-*"):
                    if not facts.get("is_boxed"):  # its number belongs to another process out here
                        _stop_background_hermes(leftover, False)
                    shutil.rmtree(leftover, ignore_errors=True)
                try:
                    recover(home, name, root, facts)
                except (DelegateError, OSError, KeyError) as exc:
                    warn_stderr(f"the changes of a run that was killed were not saved: {exc}")
                shutil.rmtree(home / DIRNAME / name, ignore_errors=True)
                if root.is_dir():
                    _git(root, "worktree", "prune")
                _end_log(home, name)
                owner.unlink()
        except (OSError, ValueError, DelegateError) as exc:
            warn_stderr(f"a stopped run was not cleaned up: {exc}")


@dataclass(frozen=True)
class Snapshot:
    root: Path  # the project's repository
    commit: str
    missing: tuple[str, ...]  # files new to git that are not in the commit
    listed: tuple[str, ...] = ()  # private files that were left out (private.py)
    cleaned: tuple[str, ...] = ()  # files in which a key was replaced
    source: str = ""  # the commit before that


@dataclass(frozen=True)
class Report:
    text: str
    model: str
    tokens: int
    cost_usd: float
    patch: Path | None
    files: tuple[str, ...]
    outcome: "Outcome | None" = None  # with ``--apply``: what became of the change
    outside: str = ""  # what ``--only`` threw away; an outcome says it too


def _git(cwd: Path, *args: str, index: Path | None = None, stdin: bytes = b"", allowed: Collection[int] = (0,)) -> bytes:
    # No hooks: a checkout in the temporary copy must not start the project's own scripts.
    end = time.monotonic() + GIT_LOCK_SECONDS
    call = ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "user.name=notostack", "-c",
            "user.email=notostack@localhost", "-C", str(cwd), *args]
    while True:
        try:
            done = subprocess.run(call, capture_output=True, input=stdin,
                                  env={**os.environ, "GIT_INDEX_FILE": str(index)} if index else None)
        except OSError as exc:
            raise DelegateError(f"cannot run git: {type(exc).__name__}") from None
        if done.returncode in allowed or not GIT_LOCKED.search(done.stderr.decode("utf-8", "replace")) or time.monotonic() > end:
            break
        time.sleep(0.5)
    if done.returncode not in allowed:
        raise DelegateError(f"git {args[0]} failed: {done.stderr.decode('utf-8', 'replace').strip()[-300:]}")
    return done.stdout


def _is_named(path: str, starts: Sequence[str], task: str) -> bool:
    """Whether the task names this file, its folder (`src/` or in quotes), or a file beside it in a folder. A hidden
    file such as .env has to be named itself: what goes into the copy can reach a provider."""
    def has(name: str, end: str) -> bool:
        return name in task and any(re.search(rf"(?<![\w/.-]){re.escape(start + name)}{end}", task) for start in starts)

    if has(path, r"(?![\w/-]|\.\w)"):
        return True
    folders = path.split("/")[:-1]
    if any(part.startswith(".") for part in path.split("/")):
        return False
    return any(has("/".join(folders[:depth]), r"(?:/[\w.+-]*(?![\w/.+-])|(?=[`'\"]))") for depth in range(1, len(folders) + 1))


def _is_included(path: str, wanted: str) -> bool:
    """Whether ``wanted`` is this file or a folder above it. A hidden file counts only when it is itself named."""
    if path == wanted:
        return True
    inside = path if wanted == "." else path[len(wanted) + 1:] if path.startswith(f"{wanted}/") else ""
    return bool(inside) and not any(part.startswith(".") for part in inside.split("/"))


def _included(root: Path, project: Path, files: Sequence[str], include: Sequence[str]) -> set[str]:
    """The new files that ``--include`` names. A name that stands for nothing is an error before any model is asked."""
    found: set[str] = set()
    for name in include:
        full = Path(os.path.normpath(project / name))
        if not full.exists():
            raise DelegateError(f"--include {name}: there is no such file or folder")
        try:
            wanted = full.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            raise DelegateError(f"--include {name}: it is outside the repository") from None
        found |= {path for path in files if _is_included(path, wanted)}
    return found


def take_snapshot(project: Path, task: str = "", include: Sequence[str] = ()) -> Snapshot:
    """The tracked files as they are now and the new ones that the task or ``include`` names, without what is private, as a
    commit no branch points to. The project is not touched."""
    try:
        root = Path(os.fsdecode(_git(project, "rev-parse", "--show-toplevel").rstrip(b"\n")))
        head = _git(root, "rev-parse", "--verify", "HEAD").decode().strip()
    except DelegateError as exc:
        raise DelegateError(f"this needs a git repository with at least one commit ({exc})") from None
    try:
        commit = _git(root, "stash", "create").decode().strip() or head
    except DelegateError:  # git also fails, now and then, on a file that was written again with the text it had
        if _git(root, "diff", "--name-only", "--no-ext-diff", "HEAD"):
            raise
        commit = head
    untracked = [name for name in _git(root, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0") if name]
    names = [os.fsdecode(name) for name in untracked]
    files = [name for name in names if not name.endswith("/")]  # the others are repositories of their own
    inside = project.resolve().relative_to(root.resolve()).as_posix()
    starts = ["", "./", f"{root.as_posix()}/"]
    included = _included(root, project, files, include)
    named = [name for name in files if name in included or _is_named(name, starts, task) or inside != "." and name.startswith(f"{inside}/")
             and _is_named(name[len(inside) + 1:], starts[:2], task)]
    hidden = private.new_files_kept_out(_git, root, named)
    named = [name for name in named if name not in hidden]
    if named:
        commit = _with_files(root, commit, named)
    source, (commit, listed, cleaned) = commit, private.take_out(_git, root, commit)
    return Snapshot(root, commit, tuple(name for name in names if name not in named), (*listed, *sorted(hidden)), cleaned, source)


def _inside(root: Path, project: Path, name: str) -> str:
    """The path from the repository's top folder."""
    path = os.path.relpath(os.path.normpath(project.resolve() / name), root.resolve())
    if path.split(os.sep)[0] == ".." or os.path.isabs(path):
        raise DelegateError(f"--only {name}: it is outside the repository")
    return Path(path).as_posix()


def _with_files(root: Path, commit: str, names: Sequence[str]) -> str:
    """The commit with these files added, made in an index of its own."""
    with tempfile.TemporaryDirectory() as directory:
        index = Path(directory, "index")
        _git(root, "read-tree", commit, index=index)
        for start in range(0, len(names), 200):
            _git(root, "--literal-pathspecs", "add", "--", *names[start:start + 200], index=index)
        tree = _git(root, "write-tree", index=index).decode().strip()
    return _git(root, "commit-tree", tree, "-p", commit, "-m", "notostack: for one task").decode().strip()


def _kill(process: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=STOP_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        pass


def _run(command: Sequence[str], cwd: Path, env: Mapping[str, str], timeout: float, stdin: str = "",
         on_line: Callable[[str], None] | None = None) -> tuple[int, str, str]:
    """Run the agent and wait. On a timeout or an interrupt, everything it started is stopped too.
    ``on_line`` gets each line it prints as it comes."""
    executable = shutil.which(command[0])
    if executable is None:
        raise AdapterError(f"{command[0]} not found on PATH")
    try:
        process = subprocess.Popen(
            [executable, *command[1:]], cwd=cwd, env=dict(env), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", start_new_session=os.name != "nt",
        )
    except (OSError, ValueError) as exc:  # such as a task too long for one argument: the limit counts bytes
        raise AdapterError(f"{command[0]} cannot be started: {exc}") from None
    out, err, end = [], [], time.monotonic() + timeout

    def write() -> None:
        try:
            with process.stdin:
                process.stdin.write(stdin)
        except OSError:
            pass  # it ended, or closed its input, without reading everything

    def read_lines(stream: TextIO, lines: list[str], tell: Callable[[str], None] | None) -> None:
        with stream:
            for line in stream:
                lines.append(line)
                if tell is not None:
                    tell(line)

    threads = [threading.Thread(target=target, args=args, daemon=True) for target, args in (
        (write, ()), (read_lines, (process.stdout, out, on_line)), (read_lines, (process.stderr, err, None)))]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:  # the output ends when everything the agent started has ended too
            thread.join(max(0.0, end - time.monotonic()))
        if any(thread.is_alive() for thread in threads):
            raise subprocess.TimeoutExpired(command[0], timeout)
        process.wait(max(0.0, end - time.monotonic()))
    except subprocess.TimeoutExpired:
        _kill(process)
        raise AdapterError(f"{command[0]} was stopped after {timeout:g} s") from None
    except BaseException:
        _kill(process)
        raise
    return process.returncode, "".join(out), "".join(err)


def _snippet(text: str) -> str:
    return " ".join(text.split())[-300:]


def _result(out: str) -> str:
    """The last line of Claude's stream that is a result, or everything when there is none."""
    for line in reversed(out.split("\n")):
        try:
            if json.loads(line)["type"] == "result":
                return line
        except (ValueError, TypeError, LookupError):
            continue
    return out


def ask_claude(task: str, cwd: Path, write: bool, model: str | None, timeout: float, log: RunLog,
               thinking: str | None = None, notostack_home: Path | None = None) -> tuple[str, Completion]:
    model, task = model or CLAUDE_MODEL, private.redact(task)
    # --restricted keeps the file tools inside the working directory and loads no hooks or project settings.
    command = [
        "claude", "-p", "--model", model, "--output-format", "stream-json", "--verbose", "--no-session-persistence",
        "--restricted", "--strict-mcp-config", "--disable-slash-commands", "--tools", f"{READ_TOOLS},Edit,Write" if write else READ_TOOLS,
        *(["--permission-mode", "acceptEdits"] if write else []), *(["--effort", thinking] if thinking else []),
    ]
    env = {**child_environment(os.environ), RUNNING_ENV: "1"}
    code, out, err = _run(command, cwd, env, timeout, stdin=task, on_line=log.claude_line())
    if notostack_home:
        limits.save(notostack_home, limits.from_output(out, time.time()), time.time())
    out = _result(out)
    failure = f"claude exit {code}: {_snippet(err or out)}" if code else None
    try:
        said = json.loads(out).get("result") if code else None
        failure = f"claude: {_snippet(said)}" if isinstance(said, str) and said.strip() else failure
    except (ValueError, AttributeError):
        pass
    return model, parse_result(out, model, warn_stderr, failure)


def pick_gateway_model(home: Path, project: Path, now: float, wanted: str | None = None) -> Model | None:
    """The rotating free model where allowed, else the first local gateway model with budget left; or the one ``wanted``.
    None: Hermes uses its own providers."""
    recorded = {block.path for block in read_manifest(home).blocks if block.block_id == GATEWAY_MODELS_BLOCK}
    plugin = AGENTS[HERMES].root() / HERMES_PLUGIN / "__init__.py"
    if str(plugin) not in recorded or not gateway.can_run(home) or not resume(home).healthy:
        return None
    if wanted:
        catalog, settings = load_models(home), read(home)
        model = next((model for model in gateway_models(catalog, settings) if model.id == wanted), None)
        auto = gateway.auto_model(catalog, settings["lead"])
        if model is None or auto is None or wanted in gateway.OWN_MODELS:
            return model
        if model.tier != LOCAL_TIER and not is_allowed(home, project, warn_stderr):
            raise DelegateError(f"{wanted} is a free model, and this project is not listed for free models: `notostack free yes` "
                                "there allows them; only the user may decide that")
        return replace(auto, id=f"{gateway.AUTO_MODEL}:{wanted}")  # tried first, and another one when it fails
    ledger = reservations.load(home)
    is_free_allowed = is_allowed(home, project, warn_stderr)
    models = [model for model in gateway_models(load_models(home)) if model.id not in (gateway.AUTO_MODEL, gateway.HELPER_MODEL)]
    free = [model for model in models if model.tier != LOCAL_TIER] if is_free_allowed else []
    local = [model for model in models if model.tier == LOCAL_TIER]
    lead = read(home)["lead"]
    order = {LOCAL_FIRST: (*local, *free), LOCAL_ONLY: local, FREE_ONLY: free}.get(lead, (*free, *local))
    order = sorted(order, key=lambda model: model.id != lead)
    # What only other runs have reserved is shared as a last resort: Hermes's own provider could cost money.
    return next((model for known in (ledger, replace(ledger, reserved={})) for model in order
                 if remaining(known, model, now).usable), None)


def _another(home: Path, project: Path, used: Collection[str]) -> Model | None:
    """The gateway model for the next attempt: the best one that has not tried yet and does not rest, and behind it all
    the others."""
    catalog, settings, health = load_models(home), read(home), gateway.model_health(home)
    auto = gateway.auto_model(catalog, settings["lead"])
    is_free_allowed = is_allowed(home, project, warn_stderr)
    if auto is None or not is_free_allowed and auto.tier != LOCAL_TIER:
        return None
    tiers = {LOCAL_ONLY: (LOCAL_TIER,), FREE_ONLY: (FREE_TIER,)}.get(settings["lead"], (LOCAL_TIER, FREE_TIER))
    facts = gateway.free_facts(home, catalog)

    def place(model: Model) -> tuple[bool, bool, int, float]:
        known = facts.get(model.id, {})
        return is_small(model.upstream or model.id), known.get("is_scarce", False), -known.get("score", 0), known.get("seconds", 99)

    able = [model for model in gateway_models(catalog, settings)
            if model.id not in gateway.OWN_MODELS and model.id not in used and model.tier in tiers
            and (is_free_allowed or model.tier == LOCAL_TIER)
            and (model.id not in health or health[model.id].retry_at <= time.time())]
    return replace(auto, id=f"{gateway.AUTO_MODEL}:{min(able, key=place).id}") if able else auto


def _helper(home: Path, project: Path) -> Model | None:
    """The gateway model for the subagents of a handed-over Hermes, or None when it shall have none."""
    settings = read(home)
    helper = gateway.helper_model(load_models(home), settings["helpers"]) if settings["delegate-subagents"] else None
    return helper if helper and (helper.tier == LOCAL_TIER or is_allowed(home, project, warn_stderr)) else None


def _hermes_usage(path: Path) -> tuple[str, int, int, bool]:
    """The model that ran, tokens, requests and whether the run failed, from Hermes's usage file."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return (str(data.get("model") or "unknown"), int(data.get("total_tokens") or 0),
                int(data.get("api_calls") or 0), data.get("failed") is True)
    except (OSError, ValueError, TypeError, AttributeError):
        return "unknown", 0, 0, False


def _stop_background_hermes(home: Path, may_be_starting: bool) -> None:
    """Stop the process that Hermes left running for this home."""
    end = time.monotonic() + (STOP_WAIT_SECONDS if may_be_starting and (home / "logs").is_dir() else 0)
    while True:
        try:
            data = json.loads((home / HERMES_PID_FILE).read_text(encoding="utf-8"))
            pid = int(data["pid"])
            break
        except (OSError, ValueError, TypeError, KeyError):
            if time.monotonic() >= end:
                return
            time.sleep(0.2)
    if pid <= 1:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
        return
    try:
        os.kill(pid, signal.SIGTERM)  # it stops the commands it started, which run in groups of their own
        end = time.monotonic() + STOP_WAIT_SECONDS
        while time.monotonic() < end:
            time.sleep(0.1)
            os.kill(pid, 0)
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass  # it has ended


def _probe(*command: str) -> str:
    try:
        for attempt in range(1, PROBE_ATTEMPTS + 1):
            try:  # a cold Hermes checks its own files first, and keeps the result: the next try is quick
                done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                      timeout=HERMES_PROBE_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL)
                break
            except subprocess.TimeoutExpired:
                if attempt == PROBE_ATTEMPTS:
                    raise
                warn_stderr("Hermes was slow to start; asking it again")
    except (OSError, subprocess.SubprocessError) as exc:
        raise DelegateError(f"cannot ask Hermes about its installation: {type(exc).__name__}") from None
    return done.stdout if done.returncode == 0 else ""


def _separate_hermes() -> list[str] | None:
    """The command that runs Hermes in a home of its own, or None for a version that has no background process.

    It is Hermes's own start command on the environment that Hermes prepared: its launcher would make a new one."""
    hermes = shutil.which("hermes") or "hermes"
    about = _probe(hermes, "--version")
    version = re.search(r"Hermes Agent v(\d+)\.(\d+)", about)
    if version and (int(version[1]), int(version[2])) <= LAST_SINGLE_PROCESS_HERMES:
        return None
    root = re.search(r"^Install directory: (.+)$", about, re.MULTILINE)
    try:
        start = json.loads(_probe(hermes, "--print-runtime-command"))
        python = _probe(start[0], "-I", "-c", HERMES_PYTHON, root[1].strip()).strip()
        if Path(python).is_file():
            return [python, *start[1:]]
    except (ValueError, TypeError, LookupError):
        pass
    raise DelegateError("this Hermes version cannot be kept inside the temporary copy, so it was not started")


@contextmanager
def _following(poll: Callable[[], None]) -> Iterator[None]:
    """Call ``poll`` every moment meanwhile, and once at the end."""
    is_over = threading.Event()

    def follow() -> None:
        while not is_over.wait(POLL_SECONDS):
            poll()
        poll()

    thread = threading.Thread(target=follow, daemon=True)
    thread.start()
    try:
        yield
    finally:
        is_over.set()
        thread.join(STOP_WAIT_SECONDS)


def _progress(poll: Callable[[], None], log: RunLog) -> Callable[[], None]:
    """``poll``, and once a minute a line on stderr, so that whoever waits sees that the agent is at work."""
    started, told = time.monotonic(), [time.monotonic()]
    seen: list[Any] = [None, started]  # what the agents had done, and when that last changed

    def tell() -> None:
        poll()
        now = time.monotonic()
        state = [(agent.now, sum(agent.tokens.values())) for agent in (log.agent, *log.helpers_at_work())]
        if state != seen[0]:
            seen[:] = state, now
        if now - told[0] >= PROGRESS_SECONDS:
            told[0] = now
            for place, agent in enumerate((log.agent, *log.helpers_at_work())):
                print(f"[{now - started:.0f} s] {'  subagent: ' if place else ''}{agent.model or 'no model yet'}, "
                      f"{sum(agent.tokens.values()):,} tokens; last: {agent.now[:120] or 'nothing yet'}"
                      + (f"; nothing new for {now - seen[1]:.0f} s" if now - seen[1] >= PROGRESS_SECONDS else ""), file=sys.stderr, flush=True)

    return tell


def _own_settings(helper: Model | None, thinking: str | None = None) -> dict[str, Any]:
    """Hermes's config.yaml for one handed-over task, as JSON, which YAML readers accept."""
    settings: dict[str, Any] = {"compression": {"prepare_ahead": False}}  # see agent_models.SHORTENING_KEY
    if thinking:
        settings["agent"] = {"reasoning_effort": thinking}
    if helper:
        settings["delegation"] = {"provider": PROVIDER, "model": helper.id, "max_concurrent_children": HELPERS_AT_ONCE,
                                  "oneshot_max_children": HELPERS_AT_ONCE, "orchestrator_enabled": False,
                                  **({"reasoning_effort": "low"} if thinking else {})}  # else they think as long as the lead
    return settings


def _hermes_parts(command: Sequence[str]) -> list[Path]:
    """The folders that ``_separate_hermes``'s command needs: its Python, its packages and its own code."""
    python = Path(command[0])
    named = [Path(name) for name in re.findall(r"'(/[^']+)'", command[command.index("-c") + 1])]
    return [python.parents[1], python.resolve().parents[1], *(path for path in named if path.is_dir())]


@dataclass(frozen=True)
class Box:
    """What a Hermes in a sandbox gets of what is outside: its copy, the file for its usage, and the gateway."""
    copy: Path
    usage: Path
    port: int
    key: str


def _run_in_sandbox(box: Box, command: list[str], cwd: Path, home: Path, env: Mapping[str, str], timeout: float) -> tuple[int, str, str]:
    if SANDBOX_KEY_ENV not in (home / HERMES_PLUGIN / "__init__.py").read_text(encoding="utf-8"):
        raise DelegateError("the setting `sandbox` needs the present Hermes plugin: run `notostack install --only agent-models`")
    box.usage.touch(mode=0o600)
    inside = {**sandbox.clean_env(env), SANDBOX_KEY_ENV: box.key, "TMPDIR": "/tmp"}
    with sandbox.Gateway(box.port) as way:
        wrapped = sandbox.wrap(way.command(command[0], command), cwd, inside, writable=(home, box.copy, box.usage),
                               readable=(way.folder, *_hermes_parts(command)))
        return _run(wrapped, cwd, inside, timeout)


def _run_separately(command: list[str], cwd: Path, env: dict[str, str], timeout: float, log: RunLog, helper: Model | None,
                    can_choose: bool, thinking: str | None = None, box: Box | None = None) -> tuple[int, str, str]:
    """Run Hermes in a home with the gateway plugin and none of the user's settings, memory or accounts."""
    home, is_done = Path(tempfile.mkdtemp(prefix=f"notostack-{log.agent.id.rpartition(':')[2]}-")), False
    try:
        shutil.copytree(AGENTS[HERMES].root() / HERMES_PLUGIN, home / HERMES_PLUGIN,
                        ignore=shutil.ignore_patterns("__pycache__"))
        settings, choice = _own_settings(helper, thinking), AGENTS[HERMES].root() / HERMES_CHOICE
        if helper and can_choose and choice.is_dir():  # the agent picks a model for each subagent
            shutil.copytree(choice, home / HERMES_CHOICE, ignore=shutil.ignore_patterns("__pycache__"))
            settings["delegation"]["backend"], settings["plugins"] = PROVIDER, {"enabled": [PROVIDER]}
        (home / "config.yaml").write_text(json.dumps(settings), encoding="utf-8")
        state = home / "state"
        state.mkdir()
        with _following(_progress(log.hermes_poll(home / "state.db"), log)):
            env = {**env, "HERMES_HOME": str(home), "HERMES_INSTALL_STATE_DIR": str(state), "HERMES_DISABLE_LAZY_INSTALLS": "1"}
            result = _run_in_sandbox(box, command, cwd, home, env, timeout) if box else _run(command, cwd, env, timeout)
        is_done = True
        return result
    except AdapterError as exc:
        raise AdapterError(str(exc).replace(command[0], "hermes")) from None
    finally:
        if box is None:  # else it ended with the sandbox, and its number belongs to another process out here
            _stop_background_hermes(home, not is_done)
        shutil.rmtree(home, ignore_errors=True)


def ask_hermes(
    task: str, cwd: Path, project: Path, usage: Path, tools: str, model: str | None, routed: Model | None,
    timeout: float, log: RunLog, helper: Model | None = None, can_choose: bool = False,
    thinking: str | None = None, box: Box | None = None,
) -> str:
    task = private.redact(task)
    chosen = ["--provider", PROVIDER, "-m", routed.id] if routed else ["-m", model] if model else []
    # HERMES_WRITE_SAFE_ROOT: Hermes's own switch that keeps its file tools from writing anywhere else.
    env = {**os.environ, RUNNING_ENV: "1", PROJECT_ENV: str(project), "HERMES_WRITE_SAFE_ROOT": str(cwd)}
    if "terminal" not in tools:  # else Hermes keeps asking for a check script that it cannot run
        env["HERMES_VERIFY_ON_STOP"] = "0"
    separate = _separate_hermes()
    if separate is None or routed is None:
        helper = None
    if helper:
        tools, task = f"{tools},delegation", task + HELPERS.format(cwd=cwd) + ("" if "terminal" in tools else HELPERS_NO_SHELL)
    options = [*chosen, "-t", tools, "--usage-file", str(usage), "-z", task]
    if separate is None and box:
        raise DelegateError("the setting `sandbox` needs a newer Hermes, with the notostack gateway")
    if separate is None:
        code, out, err = _run(["hermes", *options], cwd, env, timeout)
    elif routed is None:
        raise DelegateError(
            "this Hermes version can be kept inside the temporary copy only on the notostack gateway: run "
            "`notostack install --only agent-models`, start the gateway, and check `notostack gateway status`"
            + (f". It has no model called {model!r}, as `notostack models` shows; without --model it takes one that works" if model else ""))
    else:
        code, out, err = _run_separately([*separate, *options], cwd, env, timeout, log, helper, can_choose, thinking, box)
    if code or not out.strip() or _hermes_usage(usage)[3]:  # Hermes exits 0 even when its model never answered
        raise AdapterError(f"hermes exit {code}: {_snippet(err or out)}")
    return out.strip()


def _count_rotated(home: Path, catalog: Sequence[Model], before: Mapping[str, gateway.Health], tokens: int,
                   clock: Callable[[], float]) -> str | None:
    """Count a run on the rotating model for the models that answered it, and return the one that did most.

    ponytail: other sessions that use the gateway meanwhile are counted here too, and all tokens go to that one."""
    served = {name: health.served - (before[name].served if name in before else 0)
              for name, health in gateway.model_health(home).items()}
    ranked = sorted((name for name, count in served.items() if count > 0), key=lambda name: -served[name])
    for name in ranked:
        _count(home, catalog, name, served[name], Completion("", name, tokens if name == ranked[0] else 0), clock)
    return ranked[0] if ranked else None


def _count(home: Path, catalog: Sequence[Model], model_id: str, requests: int, answer: Completion,
           clock: Callable[[], float]) -> None:
    """Add the run to the ledger. It is already paid for, so a problem here only warns."""
    if not any(model.id == model_id for model in catalog):
        return
    try:
        record(home / LEDGER_FILENAME, catalog, model_id, requests, answer.tokens, clock, cost_usd=answer.cost_usd,
               actual_model=answer.model)
    except (OSError, LedgerTooNew) as exc:
        warn_stderr(f"{model_id}: usage was not recorded ({exc})")


def _is_safe_for_git(worktree: Path, pointer: bytes) -> bool:
    """False when the agent changed the copy's ``.git`` or made another: git runs programs named in a repository's
    config, so that would let an agent with file tools alone start one."""
    top = worktree / ".git"
    try:
        if top.is_symlink() or top.read_bytes() != pointer:
            return False
    except OSError:
        return False
    return not any(
        name.lower() == ".git" and Path(directory, name) != top
        for directory, folders, names in os.walk(worktree) for name in (*folders, *names)
    )


def _collect(worktree: Path, pointer: bytes, snapshot: Snapshot, patch: Path) -> tuple[Path | None, tuple[str, ...]]:
    """Save what the agent changed as a patch against the snapshot."""
    if not _is_safe_for_git(worktree, pointer):
        raise DelegateError("the agent touched git's own files in its copy, so its changes were thrown away")
    (worktree / private.FILENAME).unlink(missing_ok=True)  # it was never in the copy: only the user writes that list
    _git(worktree, "add", "--all")
    names = _git(worktree, "diff", "--cached", "--name-only", "--no-renames", "-z", snapshot.commit).split(b"\0")
    files = tuple(os.fsdecode(name) for name in names if name)
    if not files:
        patch.unlink(missing_ok=True)  # of an attempt before
        return None, ()
    diff = _git(worktree, "diff", "--cached", "--binary", "--full-index", "--no-renames", "--no-color", "--no-ext-diff", "--no-textconv", snapshot.commit)
    patch.write_bytes(diff)
    return patch, files


def _caller(peer: str) -> str | None:
    """The conversation that hands the task over, as the observer names it. Each agent tells the commands it runs."""
    names = {CLAUDE_CODE: "CLAUDE_CODE_SESSION_ID", HERMES: "HERMES_SESSION_ID"}
    for agent in sorted(names, key=lambda agent: agent == peer):  # one started by the other passes on both
        if os.environ.get(names[agent]):
            return f"{agent}:{os.environ[names[agent]]}"
    return None


@dataclass
class _Worker:
    """The agent at work in one copy, for the task itself and for the repairs after it."""
    home: Path
    project: Path
    peer: str
    write: bool
    shell: bool
    model: str | None
    cwd: Path
    usage: Path
    catalog: Sequence[Model]
    log: RunLog
    end: float
    clock: Callable[[], float]
    collect: Callable[[], tuple[str, ...]]
    copy: Path | None = None  # with the setting `sandbox`: all of the project that the agent sees

    def __post_init__(self) -> None:
        self.used: set[str] = set()  # the models that have worked on this
        self.tokens, self.cost_usd, self.tries = 0, 0.0, 0
        self.is_known = True  # False: a call failed without saying what it used

    def ask(self, prompt: str, thinking: str | None, wants_another: bool = False) -> Completion:
        return (self._ask_claude if self.peer == CLAUDE_CODE else self._ask_hermes)(prompt, thinking, wants_another)

    def _ask_claude(self, prompt: str, thinking: str | None, _: bool) -> Completion:
        self.tries += 1
        self.used.add(self.model or CLAUDE_MODEL)
        try:
            model_id, answer = ask_claude(prompt, self.cwd, self.write, self.model, self.end - self.clock(), self.log, thinking,
                                          self.home)
        except AdapterError as exc:
            if exc.completion:
                _count(self.home, self.catalog, self.model or CLAUDE_MODEL, 1, exc.completion, self.clock)
                self.tokens, self.cost_usd = self.tokens + exc.completion.tokens, self.cost_usd + exc.completion.cost_usd
            else:
                self.is_known = False
            raise
        self.tokens, self.cost_usd = self.tokens + answer.tokens, self.cost_usd + answer.cost_usd
        _count(self.home, self.catalog, model_id, 1, answer, self.clock)
        return answer

    def _box(self) -> Box | None:
        if self.copy is None:
            return None
        try:
            return Box(self.copy, self.usage, resume(self.home).port, agent_key(self.home, self.project))
        except gateway.GatewayError as exc:
            raise DelegateError(f"the setting `sandbox` needs the notostack gateway: {exc}") from None

    def _hold(self, routed: Model) -> tuple[bool, reservations.Release]:
        """Reserve all that is left of a model's own limit, if it has one: nobody knows how often an agent will ask. The
        models behind the gateway's automatic ones are the gateway's to choose, and not reserved."""
        return reservations.hold(self.home, lambda ledger: (remaining(ledger, routed, self.clock()).usable, routed), 0, self.clock,
                                 takes_all=True)

    def _take(self, wants_another: bool) -> tuple[Model | None, reservations.Release]:
        """The model for a run of Hermes, reserved for it."""
        for attempt in range(1, ATTEMPTS + 1):
            routed = pick_gateway_model(self.home, self.project, self.clock(), self.model)
            if routed is None:
                return None, lambda: None
            if wants_another:
                routed = _another(self.home, self.project, self.used) or routed
            is_left, release = self._hold(routed)
            if is_left or self.model or attempt == ATTEMPTS:
                return routed, release
            release()  # another run took the rest of it just now, so the next choice may be a different one

    def _ask_hermes(self, asked: str, thinking: str | None, wants_another: bool) -> Completion:
        home, project, model, log, clock, catalog, usage = (
            self.home, self.project, self.model, self.log, self.clock, self.catalog, self.usage)
        routed, release = self._take(wants_another)
        helper = _helper(home, project) if routed else None
        tools = "file,terminal" if self.shell else "file"
        prompt, total = asked, 0
        for attempt in range(1, ATTEMPTS + 1):
            self.tries += 1
            before, answered = gateway.model_health(home), routed.id if routed else None
            if routed:
                log.agent.model, log.agent.provider = routed.id, PROVIDER
                log.add()
            usage.unlink(missing_ok=True)
            try:
                text = ask_hermes(prompt, self.cwd, project, usage, tools, model, routed, self.end - clock(), log, helper,
                                  read(home)["agent-picks-model"], thinking, self._box())
                break
            except AdapterError as exc:
                if attempt == ATTEMPTS or routed is None or self.end - clock() < MIN_RETRY_SECONDS:
                    raise
                broken = exc
            finally:
                ran, tokens, requests, _ = _hermes_usage(usage)
                total += tokens
                self.tokens += tokens
                own, _, named = routed.id.partition(":") if routed else ("", "", "")
                if own in gateway.OWN_MODELS:
                    answered = _count_rotated(home, catalog, before, tokens, clock) or answered
                elif routed and requests:
                    _count(home, catalog, routed.id, requests, Completion("", ran, tokens), clock)
                release()
                self.used |= {name for name in (answered, named) if name}
            other = _another(home, project, self.used)
            if other is None and attempt > 1:
                raise broken  # there is only this one model, and it has failed twice
            routed = other or routed
            release = self._hold(routed)[1]
            begun = self.collect() if self.write else ()
            prompt = GO_ON.format(task=asked, state=BEGUN.format(files=", ".join(begun)) if begun else NOT_BEGUN)
            said = f"{answered} broke off ({broken}); {routed.id.partition(':')[2] or 'another model'} goes on"
            warn_stderr(said)
            log.note(TEXT, said, ok=False)
        if model and named == model and answered not in (model, routed.id):
            warn_stderr(f"{model} did not do this, or only a part: most of it came from {answered}")
        return Completion(text, answered or ran, total)


def delegate(
    home: Path, project: Path, peer: str, task: str, *, write: bool, shell: bool, model: str | None, timeout: float,
    clock: Callable[[], float], include: Sequence[str] = (), thinking: str | None = None, apply: bool = False,
    only: Sequence[str] = (),
) -> Report:
    """``apply``: also check and repair the change in the copy, and put it into the project."""
    from notostack import effort, joining, reviews  # imported here: they import this module
    from notostack.project import ProjectError, saved_check

    is_boxed = read(home)["sandbox"]
    if is_boxed:
        try:
            sandbox.require()
        except sandbox.SandboxError as exc:
            raise DelegateError(str(exc)) from None
    sweep(home)  # first: a snapshot must not hold half of a killed run's change
    snapshot = joining.snapshot(home, project, task, include)
    only = tuple(_inside(snapshot.root, project, name) for name in only)
    missing, listed, cleaned = map(_some, (tuple(name for name in snapshot.missing if name not in snapshot.listed), snapshot.listed, snapshot.cleaned))
    if missing:
        warn_stderr(f"{len(set(snapshot.missing) - set(snapshot.listed))} untracked files are not in the copy the other agent sees: {missing}. "
                    "To include one, name it or its folder in the task, or use --include")
    if listed:
        warn_stderr(f"private files stay out of the copy: {listed}. The list is {private.FILENAME} and notostack's own")
    if cleaned:
        warn_stderr(f"text that looks like a key is replaced in the copy of: {cleaned}")
    try:
        check = saved_check(home, project) if apply else None
    except ProjectError as exc:
        raise DelegateError(str(exc)) from None
    catalog = load_models(home)
    name = f"{int(clock())}-{secrets.token_hex(3)}"
    base = home / DIRNAME
    make_private_dir(home)
    make_private_dir(base)
    worktree, usage = base / name, base / f"{name}.usage.json"
    rules = REPORT_REQUEST.format(rule=(WRITE_RULE if write else READ_RULE) + ("" if shell else NO_SHELL_RULE),
                                  form=WRITE_FORM if write else READ_FORM)
    rules += "".join(text.format(names=names) for text, names in ((MISSING, missing), (PRIVATE, listed), (CLEANED, cleaned)) if names)
    task = private.redact(task)
    end, caller = clock() + timeout, _caller(peer)
    log = RunLog(home, name, Agent(f"{HANDOVER}:{name}", peer, HANDOVER, caller, folder=str(project), model=model or ""), clock)
    log.note(PROMPT, task)
    is_by_task = thinking is None and read(home)["thinking"] == BY_TASK
    thinking = thinking or effort.judge(home, project, task)
    if thinking is None and is_by_task:
        log.note(TEXT, "effort for this task: the default, since no model said how hard it is")
    if thinking:
        log.note(TEXT, f"effort for this task: {thinking} (for models that know such a field)")
    failure: str | None = "it was stopped"
    journal = joining.Journal(home, name, snapshot.root, state=joining.RUNNING, commit=snapshot.commit, writes=write,
                              applies=apply, caller=caller, is_boxed=is_boxed, only=only)
    copy: joining.Copy | None = None
    worker: _Worker | None = None
    joiner: joining.Joiner | None = None
    ended, begun = task_log.STOPPED, clock()
    try:
        journal.write()
        _git(snapshot.root, "worktree", "add", "--detach", "--quiet", str(worktree), snapshot.commit)
        pointer = (worktree / ".git").read_bytes()
        journal.write(pointer=pointer.decode())
        cwd = worktree / project.resolve().relative_to(snapshot.root.resolve())
        cwd = cwd if cwd.is_dir() else worktree
        copy = joining.Copy(name, worktree, pointer, snapshot, cwd, base / f"{name}.patch", is_boxed, only=only)
        worker = _Worker(home, project, peer, write, shell, model, cwd, usage, catalog, log, end, clock, copy.collect, worktree if is_boxed else None)
        answer = worker.ask(task + rules, thinking)
        files = copy.collect() if write else ()
        outcome = None
        if apply and files:
            def repair(why: str, number: int, changed: Sequence[str]) -> str:
                asked = RETRY.format(task=task, files=", ".join(f"`{name}`" for name in changed), failure=why)
                warn_stderr(f"the check fails in the copy; repair {number}")
                return worker.ask(asked + rules, "high" if is_by_task else thinking, number > 1).text[:MAX_REPORT_CHARS]

            joiner = joining.Joiner(
                home, project, copy, journal, task, include, check, joining.REPAIRS[peer], repair,
                lambda text: log.note(TEXT, text), lambda: end - clock(),
                reviews.for_handover(home, worktree, task, reviews.Tools(clock=clock, end=end)) if peer == HERMES else None)
            outcome = joiner.run()
        log.agent.model = answer.model
        failure = None if outcome is None or outcome.is_applied else outcome.text[-1000:]
        log.agent.tokens["input"] = log.agent.tokens["input"] or worker.tokens
        patch = copy.patch if copy.patch.is_file() else None
        ended = (task_log.REPORTED if not files else task_log.PATCH if outcome is None
                 else task_log.APPLIED if outcome.is_applied else task_log.NOT_APPLIED)
        return Report(answer.text, answer.model, worker.tokens, worker.cost_usd, patch, files, outcome, "\n".join(copy.said()))
    except AdapterError as exc:
        failure, ended = str(exc), task_log.BROKEN
        if write and copy and copy.collect():
            raise DelegateError(f"{exc}; it may not have finished, but its changes so far are in {copy.patch}") from exc
        raise
    except Exception as exc:
        failure, ended = str(exc), task_log.BROKEN
        raise
    except Stopped:
        if write and copy:
            _keep_changes(copy, journal.state)
        raise
    finally:
        log.end(failure is None, failure or (outcome.text if outcome else answer.text))
        _write_down(home, peer, "apply" if apply else "patch" if write else "report", log.agent.model, thinking, ended,
                    clock() - begun, clock(), journal.seconds(), copy, worker, joiner)
        usage.unlink(missing_ok=True)
        remove = ("worktree", "remove", "--force", "--force", str(worktree))
        try:
            _git(snapshot.root, *remove)
        except DelegateError:
            try:  # git refuses when the agent changed the copy's .git file, but not when the copy is gone
                shutil.rmtree(worktree, ignore_errors=True)
                _git(snapshot.root, *remove)
            except DelegateError as exc:
                if worktree.exists():
                    warn_stderr(f"the temporary copy {worktree} was not removed: {exc}")
        journal.path.unlink(missing_ok=True)  # last: until then the next command clears up what is left


def _write_down(
    home: Path, peer: str, asks: str, model: str, thinking: str | None, ended: str, seconds: float, now: float,
    states: Mapping[str, float], copy: "Copy | None", worker: _Worker | None, joiner: "Joiner | None",
) -> None:
    """The task's line in the task log."""
    from notostack.joining import CHECKING, REPAIRING, REVIEWING, RUNNING, WAITING

    names = {RUNNING: "working", CHECKING: "checking", REPAIRING: "repairing", REVIEWING: "reviewing", WAITING: "waiting"}
    added, removed = copy.size if copy else (0, 0)
    # Hermes on a provider of its own does not say what it costs; the gateway's models are local or free.
    is_known = worker is not None and worker.is_known
    is_priced = is_known and (peer == CLAUDE_CODE or bool(worker.used))
    task_log.write(
        home, now=now, kind=task_log.HANDOVER, agent=peer, asks=asks, model=model, thinking=thinking,
        models=sorted(worker.used) if worker else [], tries=worker.tries if worker else 0,
        repairs=joiner.repairs if joiner else 0, check=task_log.check_word(joiner.checked if joiner else None), end=ended,
        files=len(copy.names) if copy else 0, added=added, removed=removed, seconds=round(seconds, 1),
        steps={name: round(states.get(state, 0.0), 1) for state, name in names.items()},
        tokens=worker.tokens or None if is_known else None, cost_usd=worker.cost_usd if is_priced else None)


def cut(report: str) -> str:
    report = report.strip()
    return report if len(report) <= BRIEF_CHARS else f"{report[:BRIEF_CHARS].rstrip()} ..."


def still_open(report: str) -> str:
    """The open points a report names, on one line. Empty when it names none, or does not keep to the form."""
    found = OPEN.search(report)
    text = " ".join(found[1].split()) if found else ""
    if re.fullmatch(r"(none|nothing|no|n/a)?\W*", text, re.IGNORECASE):
        return ""
    return text if len(text) <= OPEN_CHARS else f"{text[:OPEN_CHARS].rstrip()} ..."


def save_whole(home: Path, name: str, now: float, report: str, result: str) -> tuple[Path | None, str]:
    """Keep the whole report and the change for whoever wants them, and say where. Without a path they are not saved."""
    path = home / DIRNAME / f"{int(now)}-{name}.txt"
    try:
        atomic_write_text(path, f"{report}\n\n{result}\n")
    except (OSError, UnicodeError) as exc:  # the change itself may be in
        return None, f"The whole report could not be saved: {exc}"
    return path, f"The whole report and the change: {path}"


def _some(names: Sequence[str]) -> str:
    return ", ".join([*names[:MAX_MISSING_NAMES], *(["..."] if len(names) > MAX_MISSING_NAMES else [])])


def _keep_changes(copy: "Copy", state: str) -> None:
    """What a stopped run had made. During a check the patch is there already, and the copy may hold something else."""
    from notostack.joining import REPAIRING, RUNNING

    try:
        if state in (RUNNING, REPAIRING):
            copy.collect()
    except DelegateError as exc:
        warn_stderr(f"its changes were not saved: {exc}")
    if copy.patch.is_file():
        warn_stderr(f"it had not finished; its changes so far are in {copy.patch}")


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    parser = subcommands.add_parser("delegate", help="hand one task to the other agent, Claude Code or Hermes")
    parser.add_argument("--to", required=True, choices=PEERS, help="the agent that does the work")
    parser.add_argument("--write", action="store_true", help="let it edit its copy, and save the changes as a patch")
    parser.add_argument(
        "--shell", action="store_true",
        help="Hermes only: let it also run any command, unattended and with your user's rights",
    )
    parser.add_argument("--model", help=f"the model to use (default: {CLAUDE_MODEL}; for Hermes, a gateway model "
                                        "with budget left, else Hermes's own default)")
    parser.add_argument("--apply", action="store_true",
                        help="like --write, and put the changes into your files once the check saved by `notostack add` succeeds in the copy; "
                             "the agent repairs there, at most twice")
    parser.add_argument("--include", action="append", default=[], metavar="PATH",
                        help="a file or folder that is new to git and that the agent needs too; `.` means every one that is "
                             "not hidden. Can be given more than once")
    parser.add_argument("--only", action="append", default=[], metavar="PATH",
                        help="with --write or --apply: the change may hold only this file or folder, and the rest of it is thrown "
                             "away. Can be given more than once")
    parser.add_argument("--thinking", choices=("low", "medium", "high"),
                        help="how long it thinks before each step (default: a small model reads the task and decides)")
    parser.add_argument("--timeout", type=float, metavar="SECONDS", help="default: the setting delegate-seconds")
    parser.add_argument("--json", action="store_true", help="print machine-readable output")
    parser.add_argument("task", help="the task text, or - to read it from stdin")


PART = str(os.getpid())  # this command, among the parts of a job that Claude hands over


def _time_limit(home: Path) -> float:
    try:
        return read(home)["delegate-seconds"]
    except SettingsError:  # reported when the task starts
        return DEFAULTS["delegate-seconds"]


def run(args: argparse.Namespace, home: Path, clock: Callable[[], float]) -> int:
    session = os.environ.get(handover.SESSION_ENV)
    is_awaited = args.to == HERMES and session and not os.environ.get(RUNNING_ENV)
    before = {number: signal.signal(number, _stop) for number in _stop_signals()}
    try:
        if is_awaited:
            handover.started(home, session, PART, args.timeout or _time_limit(home), clock())
        code = _run_task(args, home, clock)
        if is_awaited and code == FAILURE_EXIT_CODE:
            handover.failed(home, session, clock())
        return code
    except Stopped:
        print("error: stopped", file=sys.stderr)
        return FAILURE_EXIT_CODE
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
        if is_awaited:
            handover.ended(home, session, PART, clock())


def _stop_signals() -> list[int]:
    """Only the main thread may set them."""
    if threading.current_thread() is not threading.main_thread():
        return []
    return [getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name)]


def _run_task(args: argparse.Namespace, home: Path, clock: Callable[[], float]) -> int:
    task = sys.stdin.read() if args.task == "-" else args.task
    problem = (
        "this agent was itself started by notostack delegate, so it cannot hand work on" if os.environ.get(RUNNING_ENV)
        else "the task is empty" if not task.strip()
        else f"the task is longer than {MAX_TASK_CHARS} characters; name files instead" if len(task) > MAX_TASK_CHARS
        else "--shell is for Hermes only" if args.shell and args.to != HERMES
        else "--only goes with --write or --apply" if args.only and not (args.write or args.apply)
        else "--timeout must be more than 0" if args.timeout is not None and not args.timeout > 0
        else None
    )
    if problem:
        print(f"error: {problem}", file=sys.stderr)
        return USAGE_EXIT_CODE
    project = current_project()
    try:
        if project is None:
            raise DelegateError("the working directory no longer exists")
        seconds = args.timeout or read(home)["delegate-seconds"]
        report = delegate(home, project, args.to, task, write=args.write or args.apply, shell=args.shell, model=args.model,
                          timeout=seconds, clock=clock, include=args.include, thinking=args.thinking, apply=args.apply, only=args.only)
    except (DelegateError, AdapterError, CatalogError, GatewayError, LedgerTooNew, ManifestError, SecretsError, SettingsError,
            OSError) as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}))
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    session = os.environ.get(handover.SESSION_ENV)
    if args.to == HERMES and session and not (args.write or args.apply) and not os.environ.get(RUNNING_ENV):
        handover.reported(home, session, project, clock())
    text = report.text
    if len(text) > MAX_REPORT_CHARS:
        text = text[:MAX_REPORT_CHARS] + f"\n[report cut at {MAX_REPORT_CHARS} characters]"
    if args.json:
        print(json.dumps({
            "agent": args.to, "model": report.model, "tokens": report.tokens, "cost_usd": report.cost_usd,
            "report": text, "patch": str(report.patch) if report.patch else None, "files": report.files,
            "warning": NO_CHANGE if (args.write or args.apply) and not report.files else None, "could_run_commands": args.shell,
            **({"thrown_away": report.outside} if report.outside else {}),
            **({"result": report.outcome.brief if report.outcome else report.outside, "whole_result": report.outcome.text if report.outcome else "",
                "applied": bool(report.outcome and report.outcome.is_applied),
                "is_clean": bool(report.outcome and report.outcome.is_clean),
                "failed_before": bool(report.outcome and report.outcome.failed_before)} if args.apply else {}),
        }, ensure_ascii=False))
        return 0 if report.outcome is None or report.outcome.is_good else FAILURE_EXIT_CODE
    is_good, is_saved = True, False
    if report.outcome and report.outcome.is_clean:
        is_saved, where = save_whole(home, f"{os.getpid()}-report", clock(), text, report.outcome.text)
        if is_saved:
            print(f"{cut(text)}\n\n{report.outcome.brief}\n{where}", flush=True)
        else:
            warn_stderr(where)
    if not is_saved:
        print(text if args.shell or args.to != HERMES else f"{UNCHECKED}\n\n{text}")
    if report.outcome and not is_saved:
        is_good = report.outcome.is_good
        print(f"\n{report.outcome.short if report.outcome.is_read else report.outcome.text}", flush=True)
    elif report.patch and not report.outcome:
        print(f"\nchanged {len(report.files)} files: {', '.join(report.files[:20])}\nnot applied. Read it, then from the "
              f"repository's top directory: git apply {shlex.quote(str(report.patch))}")
    elif (args.write or args.apply) and not report.outcome:
        print(f"\n{NO_CHANGE}")
    if report.outside and not report.outcome:
        print(report.outside)
    if args.to == HERMES and not (args.write or args.apply):
        print(f"\n{FIX_IT}")
    print(f"{args.to}: {report.model}, {report.tokens} tokens"
          + (f", ${report.cost_usd:.4f} (list-price estimate)" if report.cost_usd > 0 else ""), file=sys.stderr)
    return 0 if is_good else FAILURE_EXIT_CODE
