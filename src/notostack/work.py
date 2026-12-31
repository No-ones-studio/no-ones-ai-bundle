"""`notostack work`: one job that does not stop when one agent fails.

Hermes and Claude Code work on it in turn, in the project itself. Before each turn a small model reads the job and what
happened so far, and says who goes on and with which model. When a turn fails, runs out of time or leaves the check
failing, the next one starts from the files that are there, and never with a model that just failed. An agent's own
"done" is not trusted: a check command decides, or without one, another turn looks over the result. It also does when
the agents wrote or changed the tests themselves, because such a check only shows that they agree with themselves. The
number of turns is limited.

They pass each other a handoff note in the project's ``docs/handoffs/``. The agents keep its progress up to date while
they work, because one that is stopped cannot write it any more; notostack adds after each turn what it saw itself.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from notostack import gateway, task_log
from notostack.adapters import AdapterError, Completion
from notostack.agents import AGENTS, CLAUDE_CODE, HERMES
from notostack.catalog import CatalogError, load_models
from notostack.claude_adapter import child_environment, claude_cli, parse_result
from notostack.delegate import (
    FAILURE_EXIT_CODE,
    MAX_TASK_CHARS,
    PEERS,
    RUNNING_ENV,
    USAGE_EXIT_CODE,
    _count,
    _count_rotated,
    _hermes_usage,
    _kill,
    _run,
    _snippet,
)
from notostack.fileio import LockTimeout, file_lock
from notostack.free_tier import current_project, project_root
from notostack.ledger import warn_stderr
from notostack.private import redact
from notostack.project import ProjectError, saved_check
from notostack.settings import SettingsError, read

CHECK_TIMEOUT_SECONDS = 600
SHOWN_CHARS = 3_000
OUT_OF_TIME = "stopped after"  # what a check that did not end says, with the seconds
TIERS = ("haiku", "sonnet", "opus")  # Claude's models, the weakest first
AUTO, FALLBACK_TIER, JUDGE = "auto", "sonnet", "haiku"
JUDGE_SECONDS = 90
LIMIT = re.compile(r"\blimit\b", re.IGNORECASE)  # Claude Code's message when the plan is used up
JOB_CHARS = 20_000  # as much of the job as the judge reads
JUDGE_PROMPT = """Decide who does the next turn of a coding job. Answer with one line of JSON and nothing else:
{{"agent": "...", "model": "...", "why": "at most 15 words"}}

Choices:
{choices}

Take the cheapest one that will probably do it right. A repair of one or two clear faults needs less than the job as a
whole. Hidden traps, many files that depend on each other, or a fault that somebody already failed to repair need more.

What happened so far:
{history}

The job:
{task}"""
CHOICES = {
    HERMES: '- agent "hermes", model "auto": free and local models. Costs nothing. Good for clear, separate, routine work; '
            "loses the thread in long jobs with many rules.",
    CLAUDE_CODE: '- agent "claude-code", model "haiku": cheap; small and clear repairs.\n'
                 '- agent "claude-code", model "sonnet": most coding work.\n'
                 '- agent "claude-code", model "opus": expensive; hard faults, design, and what sonnet failed at.',
}
CLAUDE_TOOLS = ("Agent", "Read", "Glob", "Grep", "Write", "Edit", "Bash(git diff:*)", "Bash(git status:*)", "Bash(ls:*)")
RULES = "Work in this directory and ask no questions: nobody is there to answer."
NOTES = Path("docs", "handoffs")
SHOWN_FILES = 40
PROGRESS = "## Progress"
OPEN, DONE = "Status: in progress", "Status: done, nothing is left to hand over"
NOTE = """# Handoff: {title}

{status}
{check}
## The job

{task}

{progress}

Kept by the agents while they work.
"""
NOTE_RULE = (
    " You may be stopped at any time, and then another agent goes on from the handoff note `{note}`. So after each finished "
    "part, write there under `" + PROGRESS + "` in a few lines what is done, what is still open, and what you tried that "
    "failed. Leave the rest of the note as it is."
)
CHECK_RULE = " The job is done when this command succeeds here: `{check}`"
FIRST = "{task}\n\n{rules}"
GO_ON = (
    "{who} worked on the job below in this directory, but {why}.{note} Go on from the files that are there: keep what is right, "
    "repair what is wrong, add what is missing. Do not start over.\n{output}\n# The job\n\n{task}\n\n{rules}"
)
LOOK_OVER = (
    "{who} worked on the job below in this directory and {why}. That may be wrong.{note} Compare every point of "
    "the job with the files, and the files it names with what exists.{tests} Repair what is wrong and add what is missing; "
    "leave the rest as it is.\n\n# The job\n\n{task}\n\n{rules}"
)
OWN_TESTS = (
    " The check succeeds, but these tests were written or changed on the way, so they may accept what the job forbids: "
    "{names}. For each rule of the job, work out yourself what has to come out for a normal, an edge and a wrong input, "
    "and see what the code really does. Correct wrong tests, and add a test for each fault that you find."
)
TEST_FILE = re.compile(r"(^|/)(tests?|specs?|__tests__)/|(^|/)(test_|conftest)|[_.-](test|spec)s?\.\w+$", re.IGNORECASE)
SCRIPTS = (".sh", ".bat", ".cmd", ".ps1")
NOT_LOOKED_OVER = "The check succeeds with tests that the agents wrote or changed, and nobody has compared the result with the job."


@dataclass(frozen=True)
class Turn:
    agent: str
    asked: str | None  # the Claude model that was chosen
    model: str  # what ran
    seconds: int
    tokens: int
    cost_usd: float
    problem: str | None  # why it did not finish by itself
    is_checked: bool | None  # what the check said, None without one
    own_tests: tuple[str, ...]  # tests that the agents wrote or changed since the job began
    text: str


def _ask_hermes(prompt: str, project: Path, model: str | None, tools: tuple[str, ...], timeout: float) -> Completion:
    with tempfile.TemporaryDirectory() as directory:
        usage = Path(directory, "usage.json")
        command = ["hermes", "-z", redact(prompt), "--usage-file", str(usage), *(["-m", model] if model else [])]
        code, out, err = _run(command, project, os.environ, timeout)
        ran, tokens, _, is_failed = _hermes_usage(usage)
    answer = Completion(out.strip(), ran, tokens)
    if code or is_failed or not answer.text:  # Hermes exits 0 even when its model never answered
        raise AdapterError(f"it stopped with an error: {_snippet(err or out) or f'exit {code}'}", {}, answer)
    return answer


def _ask_claude(prompt: str, project: Path, model: str | None, tools: tuple[str, ...], timeout: float) -> Completion:
    command = ["claude", "-p", *(["--model", model] if model else []), "--output-format", "json",
               "--permission-mode", "acceptEdits", "--allowedTools", *CLAUDE_TOOLS, *tools]
    code, out, err = _run(command, project, child_environment(os.environ), timeout, stdin=redact(prompt))
    failure = None
    if code:
        try:
            said = str(json.loads(out)["result"])
        except (ValueError, KeyError, TypeError):
            said = err or out
        failure = f"it stopped with an error: {_snippet(said) or f'exit {code}'}"
    return parse_result(out, model or "", warn_stderr, failure)


ASK = {HERMES: _ask_hermes, CLAUDE_CODE: _ask_claude}


def run_check(check: str, project: Path, timeout: float | None = None, env: Mapping[str, str] | None = None,
              shown: int = SHOWN_CHARS) -> tuple[bool, str]:
    """Whether the user's command succeeds, and the end of what it printed."""
    timeout = timeout or CHECK_TIMEOUT_SECONDS
    process = subprocess.Popen(check, shell=True, cwd=project, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, start_new_session=os.name != "nt")
    try:
        out, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(process)  # with what the shell started, else it runs on beside the next agent
        return False, f"{OUT_OF_TIME} {timeout:g} s"
    except BaseException:
        _kill(process)
        raise
    return process.returncode == 0, out.decode("utf-8", "replace").strip()[-shown:]


def _allowed(check: str | None) -> tuple[str, ...]:
    """Claude Code may run the parts of the check, alone or with more arguments."""
    found = re.findall(r"""(?:'[^']*'|"[^"]*"|&(?!&)|\|(?!\|)|[^;&|'"])+""", check or "")
    parts = [part for part in (part.lstrip("&|").strip() for part in found) if part]
    return tuple(rule for part in parts for rule in (f"Bash({part})", f"Bash({part}:*)"))


def _note_text(task: str, check: str | None) -> str:
    title = " ".join(task.splitlines()[0].split())[:80]
    return NOTE.format(title=title, status=OPEN, check=f"Done when this succeeds: `{check}`\n" if check else "", task=task,
                       progress=PROGRESS)


def _names(files: Sequence[str]) -> str:
    more = f" and {len(files) - SHOWN_FILES} more" if len(files) > SHOWN_FILES else ""
    return ", ".join(f"`{name}`" for name in files[:SHOWN_FILES]) + more


def _changed_files(project: Path) -> list[str]:
    """New and changed files against the last commit. Empty outside a git repository."""
    names = []
    for args in (["diff", "--name-only", "--relative", "-z", "HEAD"], ["ls-files", "-z", "-o", "--exclude-standard"]):
        try:
            done = subprocess.run(["git", *args], cwd=project, capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            continue
        names += done.stdout.decode("utf-8", "replace").split("\0") if done.returncode == 0 else []
    return sorted({name for name in names if name and not name.startswith(NOTES.as_posix())})


def _tests(project: Path, check: str) -> dict[str, tuple[int, int]]:
    """The files that decide over the check, tests and the scripts that its command names, each with its time and size."""
    try:
        done = subprocess.run(["git", "ls-files", "-z", "-c", "-o", "--exclude-standard"], cwd=project, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=30)
        names = os.fsdecode(done.stdout).split("\0") if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        names = None
    if names is None:
        names = []
        for folder, folders, files in os.walk(project):
            folders[:] = [name for name in folders if not name.startswith(".") and name != "node_modules"]
            names += [Path(folder, name).relative_to(project).as_posix() for name in files]
    words, found = set(re.split(r"[\s;&|'\"]+", check)), {}
    for name in names:
        if TEST_FILE.search(name) or name.endswith(SCRIPTS) and (name in words or f"./{name}" in words):
            try:
                about = (project / name).stat()
            except OSError:
                continue
            found[name] = (about.st_mtime_ns, about.st_size)
    return found


class Note:
    """The handoff note of one job. A note that cannot be written does not stop the job."""

    def __init__(self, project: Path, task: str, check: str | None) -> None:
        self.project, self.blank = project, _note_text(task, check)
        self.name = NOTES / time.strftime("%Y-%m-%d-%H%M%S-notostack-work.md")
        self.is_there = self._write(self.blank)

    def _write(self, text: str) -> bool:
        path = self.project / self.name
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        except OSError as exc:
            warn_stderr(f"the handoff note was not written: {exc}")
            return False
        return True

    def add(self, place: int, turn: Turn, output: str, is_done: bool) -> None:
        """What notostack saw of a turn: how it ended, which files changed and what the check said."""
        try:
            text = (self.project / self.name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = self.blank  # an agent removed it
        lines = [f"## Turn {place}: {AGENTS[turn.agent].label} ({turn.model}), {turn.seconds} s", "",
                 f"- How it ended: {turn.problem or 'by itself'}"]
        if turn.is_checked is not None:
            lines.append(f"- The check: {'succeeds' if turn.is_checked else 'fails'}")
        if turn.own_tests:
            lines.append("- Tests that the agents wrote or changed: " + _names(turn.own_tests))
        files = _changed_files(self.project)
        if files:
            lines.append("- New or changed since the last commit: " + _names(files))
        if turn.text:
            lines.append(f"- Its last words: {_snippet(turn.text)}")
        if output and not turn.is_checked:
            lines += ["", "```", output, "```"]
        text = text.replace(OPEN, DONE, 1) if is_done else text
        self.is_there = self._write(text.rstrip() + "\n\n" + "\n".join(lines) + "\n")


def _history(turns: Sequence[Turn], output: str) -> str:
    lines = [f"- {AGENTS[turn.agent].label} ({turn.asked or 'its own model'}): {turn.problem or 'says it is done'}"
             + {None: "", False: "; the check fails",
                True: "; the check succeeds, but with tests that the agents wrote: somebody has to compare the result with "
                      "the job"}[turn.is_checked] for turn in turns]
    return "\n".join([*lines, *([f"The check ends with:\n{output}"] if output else [])]) or "nothing, this is the first turn"


def judge(home: Path, task: str, agents: Sequence[str], turns: Sequence[Turn], output: str) -> tuple[str, str | None]:
    """The agent and the model that a small Claude model picks. Raises AdapterError or ValueError without a usable answer."""
    prompt = JUDGE_PROMPT.format(choices="\n".join(CHOICES[agent] for agent in agents), history=_history(turns, output),
                                 task=task[:JOB_CHARS])
    said = claude_cli(home, timeout=JUDGE_SECONDS)(JUDGE, prompt).text
    found = re.search(r"\{.*?\}", said, re.DOTALL)
    data = json.loads(found[0]) if found else {}
    agent, model = data.get("agent"), data.get("model")
    if agent not in agents or agent == CLAUDE_CODE and model not in TIERS:
        raise ValueError("no usable choice")
    return agent, model if agent == CLAUDE_CODE else None


def choose(
    agents: Sequence[str], turns: Sequence[Turn], first: str | None, wanted: str, ask: Callable[[], tuple[str, str | None]],
) -> tuple[str, str | None]:
    """Who does the next turn. ``first`` and ``wanted`` are the user's choices of the first agent and the Claude model.

    After a failure it is never the same again: Hermes gives way to Claude Code, and a Claude model to the next stronger."""
    if first and not turns:
        return first, wanted if first == CLAUDE_CODE and wanted != AUTO else None
    is_used_up = any(turn.agent == CLAUDE_CODE and LIMIT.search(turn.problem or "") for turn in turns)
    if CLAUDE_CODE not in agents or is_used_up and HERMES in agents:
        return HERMES, None
    try:
        agent, model = ask()
    except (AdapterError, ValueError):  # nobody to ask: the free one begins, and Claude Code repairs
        agent, model = (HERMES, None) if HERMES in agents and not turns else (CLAUDE_CODE, FALLBACK_TIER)
    if turns and turns[-1].agent == HERMES == agent:
        agent, model = CLAUDE_CODE, FALLBACK_TIER
    if agent != CLAUDE_CODE:
        return agent, None
    if wanted != AUTO:
        # A named model that just failed gives way to Hermes, if it is there.
        return (HERMES, None) if HERMES in agents and turns and turns[-1].agent == CLAUDE_CODE else (agent, wanted)
    failed = [TIERS.index(turn.asked) for turn in turns if turn.asked in TIERS and _has_failed(turn)]
    lowest = min(max(failed) + 1, len(TIERS) - 1) if failed else 0
    return agent, TIERS[max(lowest, TIERS.index(model or FALLBACK_TIER))]


def _own_tests(before: Mapping[str, tuple[int, int]], now: Mapping[str, tuple[int, int]]) -> tuple[str, ...]:
    return tuple(sorted(name for name in {*before, *now} if before.get(name) != now.get(name)))


def _is_unseen(turns: Sequence[Turn]) -> bool:
    """Whether the job ended on a check with the agents' own tests, without a finished turn that looked over the result."""
    last = turns[-1]
    return bool(last.is_checked and last.own_tests) and (len(turns) == 1 or last.problem is not None or not turns[-2].is_checked)


def _has_failed(turn: Turn) -> bool:
    return turn.problem is not None or turn.is_checked is False


def work(
    project: Path, task: str, pick: Callable[[Sequence[Turn], str], tuple[str, str | None]], *, check: str | None, turns: int,
    seconds: float, clock: Callable[[], float] = time.monotonic,
    tell: Callable[[Turn], None] = lambda turn: None,
) -> tuple[bool, list[Turn]]:
    """Let the agents work in turn until the job is done. Returns whether it is, and what each turn did."""
    rules = RULES + (CHECK_RULE.format(check=check) if check else "")
    note = Note(project, task, check)
    if note.is_there:
        rules += NOTE_RULE.format(note=note.name.as_posix())
    prompt, done, output, is_look_over = FIRST.format(task=task, rules=rules), [], "", False
    before = _tests(project, check) if check else {}
    for place in range(turns):
        agent, model = pick(done, output)
        started, problem = clock(), None
        try:
            answer = ASK[agent](prompt, project, model, _allowed(check), seconds)
        except AdapterError as exc:
            answer = exc.completion or Completion("", model or "unknown", 0)
            problem = str(exc)
        is_good, output = run_check(check, project) if check else (None, "")
        turn = Turn(agent, model, answer.model, round(clock() - started), answer.tokens, answer.cost_usd, problem, is_good,
                    _own_tests(before, _tests(project, check)) if check else (), answer.text)
        done.append(turn)
        tell(turn)
        # One agent's word, or a check with its own tests, is not enough while another turn can look over the result.
        seems_done = is_good if check else problem is None
        is_seen = (is_look_over and problem is None or not turn.own_tests) if check else place > 0
        is_done = bool(seems_done and (is_seen or place + 1 == turns))
        note.add(place + 1, turn, output, is_done)
        if is_done:
            return True, done
        words = {"who": AGENTS[agent].label, "task": task, "rules": rules,
                 "note": f" Read the handoff note `{note.name.as_posix()}` first." if note.is_there else ""}
        is_look_over = bool(seems_done)
        if is_look_over:
            prompt = LOOK_OVER.format(**words, why=f"did not end by itself: {problem}" if problem else "says that it is done",
                                      tests=OWN_TESTS.format(names=_names(turn.own_tests)) if check else "")
        else:
            why = problem or "the check still fails"
            shown = f"\nThe check `{check}` fails and ends with:\n```\n{output}\n```\n" if check else ""
            prompt = GO_ON.format(**words, why=why, output=shown)
    return False, done


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    parser = subcommands.add_parser(
        "work", help="do a job with Hermes and Claude Code in turn: when one fails, the other goes on",
        description="The agents work in the current directory, unattended and with your rights. Commit your own work first.")
    parser.add_argument("--check", metavar="COMMAND", help="the job is done when this command succeeds, for example your tests "
                                                         "(default: the one from `notostack add`; '' for none)")
    parser.add_argument("--first", choices=PEERS, help="who begins (default: a small model decides by the job)")
    parser.add_argument("--model", choices=(AUTO, *TIERS), help="the Claude model (default: the setting takeover-model)")
    parser.add_argument("--json", action="store_true", help="print machine-readable output")
    parser.add_argument("task", help="the job, or - to read it from stdin")


def _count_turn(home: Path, turn: Turn, before: Mapping[str, gateway.Health]) -> None:
    """Add a turn to the ledger. The work is done already, so a problem here only warns."""
    try:
        catalog = load_models(home)
        if turn.agent == HERMES:
            _count_rotated(home, catalog, before, turn.tokens, time.time)
        elif turn.tokens:
            tier = next((name for name in TIERS if name == turn.asked or name in turn.model), FALLBACK_TIER)
            _count(home, catalog, tier, 1, Completion("", turn.model, turn.tokens, cost_usd=turn.cost_usd), time.time)
    except (CatalogError, OSError) as exc:
        warn_stderr(f"the usage was not recorded ({exc})")


def _write_down(home: Path, turns: Sequence[Turn], is_done: bool, check: str | None) -> None:
    """The job's line in the task log. The check's time is not measured apart here."""
    seconds = sum(turn.seconds for turn in turns)
    # Hermes says which model it used, not what that costs.
    is_priced = all(turn.agent == CLAUDE_CODE and turn.tokens for turn in turns)
    task_log.write(
        home, now=time.time(), kind=task_log.WORK, agent="+".join(sorted({turn.agent for turn in turns})), asks="job",
        model=turns[-1].model, models=sorted({turn.model for turn in turns}), tries=len(turns), repairs=0,
        check=task_log.check_word(turns[-1].is_checked), end=task_log.FINISHED if is_done else task_log.UNFINISHED,
        files=None, added=None, removed=None, seconds=seconds, steps={"working": seconds},
        tokens=sum(turn.tokens for turn in turns) if all(turn.tokens for turn in turns) else None,
        cost_usd=sum(turn.cost_usd for turn in turns) if is_priced else None)


def _line(place: int, turn: Turn) -> str:
    check = {True: "; the check succeeds", False: "; the check fails", None: ""}[turn.is_checked]
    cost = f", ${turn.cost_usd:.4f} (list-price estimate)" if turn.cost_usd > 0 else ""
    tokens = f"{turn.tokens} tokens" if turn.tokens else "tokens not known"  # a stopped agent does not report them
    return (f"{place}. {AGENTS[turn.agent].label} ({turn.model}), {turn.seconds} s, {tokens}{cost}: "
            f"{turn.problem or 'finished'}{check}")


def _lock_path(home: Path, project: Path) -> Path:
    """Held while the agents work, so that they cannot start `work` themselves. A mark in their environment would not
    do: Hermes's background process keeps the environment of its first run, for hours and for other projects."""
    root = os.path.normcase(project_root(project).resolve())
    return home / "work" / f"{hashlib.sha256(os.fsencode(root)).hexdigest()[:16]}.lock"


def run(args: argparse.Namespace, home: Path) -> int:
    task = (sys.stdin.read() if args.task == "-" else args.task).strip()
    installed = [name for name in (HERMES, CLAUDE_CODE) if shutil.which(AGENTS[name].command)]
    project = current_project()
    problem = (
        "an agent that notostack started cannot start others this way"
        if os.environ.get(RUNNING_ENV)
        else "the job is empty" if not task
        else f"the job is longer than {MAX_TASK_CHARS} characters; name files instead" if len(task) > MAX_TASK_CHARS
        else "the working directory no longer exists" if project is None
        else "neither the hermes nor the claude command is on PATH" if not installed
        else f"the {AGENTS[args.first].command} command is not on PATH" if args.first and args.first not in installed
        else None
    )
    if problem:
        print(f"error: {problem}", file=sys.stderr)
        return USAGE_EXIT_CODE
    try:
        settings = read(home)
        check = saved_check(home, project) if args.check is None else args.check.strip() or None
    except (SettingsError, ProjectError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
    count, before = iter(range(1, settings["takeovers"] + 2)), {}

    def tell(turn: Turn) -> None:
        print(_line(next(count), turn), file=sys.stderr, flush=True)
        _count_turn(home, turn, before)

    def pick(turns: Sequence[Turn], output: str) -> tuple[str, str | None]:
        before.clear()
        before.update(gateway.model_health(home))
        return choose(installed, turns, args.first, args.model or settings["takeover-model"],
                      lambda: judge(home, task, installed, turns, output))

    try:
        with file_lock(_lock_path(home, project), timeout=0):
            is_done, turns = work(
                project, task, pick, check=check, turns=settings["takeovers"] + 1, seconds=settings["turn-seconds"],
                tell=tell)
    except LockTimeout:
        print("error: another `notostack work` is at work in this project", file=sys.stderr)
        return USAGE_EXIT_CODE
    _write_down(home, turns, is_done, check)
    if args.json:
        print(json.dumps({"is_done": is_done, "turns": [asdict(turn) for turn in turns]}, ensure_ascii=False))
    else:
        print(turns[-1].text or "(no report)")
        if is_done and _is_unseen(turns):
            print(f"\n{NOT_LOOKED_OVER}")
        print("\ndone" if is_done else "\nNOT done: every turn is used up. Look at the files, then start it again to go on.")
    return 0 if is_done else FAILURE_EXIT_CODE
