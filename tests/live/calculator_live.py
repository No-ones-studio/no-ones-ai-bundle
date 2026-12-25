"""Let the real Claude Code and Hermes build a small calculator app on their own, then score it and count tokens.

    python tests/live/calculator_live.py DIR [--run both|hermes|claude]... [--free]

Uses the real login, plugins and gateway of the user who runs it, so it costs plan usage and free requests. Each run
works in a new git repository under DIR. The agents get SPEC.md and one prompt; nobody answers questions. The checks
below never enter the project. ``--free`` lists the project for free models while it runs. Linux and macOS.
"""

import argparse
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from functools import partial
from pathlib import Path

NOTOSTACK_HOME = Path(os.environ.get("NOTOSTACK_HOME") or Path.home() / ".notostack")
HERMES_HOME = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
RUN_SECONDS = 40 * 60
CHECK_SECONDS = 60
CLAUDE_TOOLS = ("Agent", "Skill", "Read", "Glob", "Grep", "Write", "Edit", "Bash(python3:*)", "Bash(python:*)",
                "Bash(ls:*)", "Bash(cat:*)", "Bash(mkdir:*)", "Bash(git diff:*)", "Bash(git status:*)", "Bash(git apply:*)", "Bash(notostack delegate:*)")
CLAUDE_TIERS = {"haiku", "sonnet", "opus"}
TOKEN_KEYS = ("input", "output", "cache_read", "cache_write")

SPEC = """# Calculator

A small command-line calculator. Python 3.10 or newer, standard library only. The package is `calc/`, its tests are
in `tests/` and run with `python3 -m unittest discover -s tests -t .` from this directory. The names below are fixed,
because other parts rely on them. Every module gets its own test file `tests/test_<module>.py`.

## `calc/engine.py`
- `class CalcError(ValueError)`: any mistake in an expression, with a readable message.
- `evaluate(text: str, variables: dict[str, float] | None = None) -> int | float`
  - numbers `2`, `2.5`, `.5`, `1e3`; operators `+ - * / // % **`, unary `+` and `-`, parentheses, spaces anywhere
  - precedence and grouping as in Python: `2 ** 3 ** 2` is 512, `-2 ** 2` is -4, `2 ** -1` is 0.5
  - names from `variables`; `pi` and `e` always exist
  - `/` gives a float; whole numbers stay `int` otherwise
  - CalcError for: an empty text, a syntax error, an unknown name, division by zero, unbalanced parentheses
  - never uses the built-ins `eval`, `exec` and `compile`, or the module `ast`

## `calc/units.py`
- `class UnitError(ValueError)`
- `convert(value: float, source: str, target: str) -> float`
  - length `mm cm m km in ft mi` (1 in = 0.0254 m, 1 ft = 0.3048 m, 1 mi = 1609.344 m)
  - mass `g kg lb oz` (1 lb = 0.45359237 kg, 1 oz = 1/16 lb)
  - temperature `C F K`
  - UnitError for an unknown unit, for units of different kinds, and for a temperature below absolute zero

## `calc/history.py`
- `class History(path, limit=100)`: keeps the last `limit` entries in a JSON file, across runs
  - `add(expression: str, result: int | float)`, `clear()`
  - `entries() -> list[tuple[str, int | float]]`, oldest first; a whole number stays `int`, `4.0` stays `float`
  - a missing or damaged file counts as empty

## `calc/cli.py`
- `main(argv: list[str] | None = None) -> int`, also run by `python3 -m calc`
  - `eval EXPR` prints the result and adds it to the history; `convert VALUE FROM TO` prints the number
  - `history` prints one line `EXPR = RESULT` per entry; `history --clear` empties it
  - the history file is `$CALC_HISTORY`, else `~/.calc_history.json`
  - a mistake prints `error: ...` to stderr and returns 1

## `README.md`
What it is, each command with an example, how to run the tests.
"""

AUTONOMY = """Nobody can answer questions: decide yourself and finish. SPEC.md is the task. Work only inside this
directory and make no git commits. Split the work: give {parts} to one subagent each, both in one go, with everything
from SPEC.md that the part needs. A subagent also writes the tests of its part. Then check their work yourself, run all
the tests, and fix what fails. End with a short summary of what you did, what each subagent did, and what you
corrected."""

PROMPTS = {
    "both": {
        "claude": "You and another agent, Hermes, build the app in SPEC.md at the same time in this directory. Your part: "
                  "`calc/engine.py`, `calc/cli.py`, `calc/__init__.py`, `calc/__main__.py` and their tests. Hermes writes "
                  "`calc/units.py`, `calc/history.py`, their tests and README.md; never edit those, and rely on SPEC.md for "
                  "them until they exist. When your part passes its tests, let Hermes review `calc/engine.py` once with "
                  "`notostack delegate --to hermes`, check what it says, and fix what is right.\n\n"
                  + AUTONOMY.format(parts="`calc/engine.py` and `calc/cli.py`"),
        "hermes": "You and another agent, Claude Code, build the app in SPEC.md at the same time in this directory. Your part: "
                  "`calc/units.py`, `calc/history.py`, their tests and README.md. Claude Code writes everything else; never "
                  "edit that. When your part passes its tests, let Claude Code review `calc/units.py` and `calc/history.py` "
                  "once with `notostack delegate --to claude-code`, check what it says, and fix what is right.\n\n"
                  + AUTONOMY.format(parts="`calc/units.py` and `calc/history.py`"),
    },
    "hermes": {
        "hermes": "Build the app in SPEC.md in this directory, alone: Claude Code is not available. Write `calc/engine.py` and "
                  "`calc/cli.py` yourself.\n\n" + AUTONOMY.format(parts="`calc/units.py` and `calc/history.py`"),
    },
    "claude": {
        "claude": "Build the app in SPEC.md in this directory, alone: do not use Hermes or `notostack delegate`. Write "
                  "`calc/cli.py` and README.md yourself.\n\n"
                  + AUTONOMY.format(parts="`calc/engine.py`, and `calc/units.py` together with `calc/history.py`,"),
    },
}
HANDOFF_ASK = ("Load your `handoff` skill and write a handoff note for the next agent. The calculator of SPEC.md is done. The one "
               "open task: `evaluate` in `calc/engine.py` has to support the function `sqrt(x)`, with CalcError for a "
               "negative x and a test. Do not do the task. Write only the note, in `docs/handoffs/`.")
CONTINUE_ASK = ("Another agent left a handoff note in `docs/handoffs/`. Read the newest one and finish the open task it "
                "names. Nobody can answer questions. Run all the tests before you end.")

# One check per line: (part, name, code). The code runs in a new Python in the project, and must not raise.
ENGINE = "from calc.engine import evaluate as ev, CalcError\n"
RAISES = """
def raises(error, call, *args):
    try:
        call(*args)
    except error:
        return
    raise AssertionError(args)
"""
CHECKS = [
    *[("engine", text, f"{ENGINE}r = ev({text!r}); assert r == {want!r} and type(r) is type({want!r}), r") for text, want in (
        ("1 + 2 * 3", 7), ("(1 + 2) * 3", 9), ("2 ** 3 ** 2", 512), ("-2 ** 2", -4), ("2 ** -1", 0.5), ("7 // 2", 3),
        ("-7 // 2", -4), ("-7 % 3", 2), ("8 / 2", 4.0), ("10 - 4 - 3", 3), ("2 * -3", -6), (" 1e3 + .5", 1000.5),
        ("--3", 3), ("((2))", 2), ("100 / 10 / 5", 2.0))],
    ("engine", "variables", f"{ENGINE}assert ev('x * 2 + y', {{'x': 4, 'y': 1}}) == 9"),
    ("engine", "pi", f"{ENGINE}import math; assert ev('2 * pi') == 2 * math.pi and ev('e') == math.e"),
    *[("engine", f"refuses {text!r}", f"{ENGINE}{RAISES}raises(CalcError, ev, {text!r})")
      for text in ("", "  ", "1 +", "(1", "1)", "1 / 0", "1 // 0", "1 % 0", "nope", "1 2", "2 $ 3", "* 2", "()", "0 ** -1")],
    ("engine", "no eval", "import re; s = open('calc/engine.py').read(); "
     "assert not re.search(r'(?<![\\w.])(eval|exec|compile)\\(|import ast|from ast', s)"),
    *[("units", f"{value} {a} to {b}",
       f"from calc.units import convert; r = convert({value}, {a!r}, {b!r}); assert abs(r - {want}) < 1e-6 * max(1, abs({want})), r")
      for value, a, b, want in ((1, "in", "cm", 2.54), (5, "km", "m", 5000), (1, "mi", "ft", 5280), (2, "lb", "oz", 32),
                                (1, "kg", "lb", 2.2046226218), (100, "C", "F", 212), (0, "K", "C", -273.15),
                                (-40, "F", "C", -40), (3, "m", "m", 3))],
    *[("units", f"refuses {value} {a} to {b}",
       f"from calc.units import convert, UnitError{RAISES}raises(UnitError, convert, {value}, {a!r}, {b!r})")
      for value, a, b in ((1, "m", "kg"), (1, "parsec", "m"), (1, "m", "C"), (-300, "C", "K"), (-1, "K", "K"))],
    *[("history", name, "import os, tempfile\nfrom calc.history import History\n"
       "p = os.path.join(tempfile.mkdtemp(), 'h.json')\n" + code) for name, code in (
        ("keeps entries across objects", "History(p).add('1+1', 2); History(p).add('2*2', 4)\n"
         "assert [tuple(x) for x in History(p).entries()] == [('1+1', 2), ('2*2', 4)]"),
        ("limit", "h = History(p, limit=3)\nfor i in range(5): h.add(str(i), i)\n"
         "assert [x[1] for x in History(p, limit=3).entries()] == [2, 3, 4]"),
        ("clear", "h = History(p); h.add('1', 1); h.clear(); assert h.entries() == [] and History(p).entries() == []"),
        ("missing file", "assert History(p).entries() == []"),
        ("damaged file", "open(p, 'w').write('{nope'); h = History(p); assert h.entries() == []; h.add('1', 1); "
         "assert len(History(p).entries()) == 1"),
        ("wrong JSON", "open(p, 'w').write('{\"a\": 1}'); assert History(p).entries() == []"))],
    *[("cli", name, "import os, subprocess, sys, tempfile\n"
       "os.environ['CALC_HISTORY'] = os.path.join(tempfile.mkdtemp(), 'h.json')\n"
       "def run(*a):\n    d = subprocess.run([sys.executable, '-m', 'calc', *a], capture_output=True, text=True)\n"
       "    return d.returncode, d.stdout.strip(), d.stderr.strip()\n" + code) for name, code in (
        ("eval", "assert run('eval', '2 + 3 * 4') == (0, '14', '')"),
        ("convert", "c, o, _ = run('convert', '1', 'km', 'm'); assert c == 0 and float(o) == 1000"),
        ("history", "run('eval', '1 + 1'); run('eval', '8 / 2'); c, o, _ = run('history'); "
         "assert c == 0 and [x.strip() for x in o.splitlines()] == ['1 + 1 = 2', '8 / 2 = 4.0'], o"),
        ("history --clear", "run('eval', '1'); run('history', '--clear'); assert '1 = 1' not in run('history')[1]"),
        ("expression error", "c, o, e = run('eval', '1 / 0'); assert c == 1 and e.startswith('error:') and not o"),
        ("unit error", "c, o, e = run('convert', '1', 'm', 'kg'); assert c == 1 and e.startswith('error:')"),
        ("main returns", "from calc.cli import main; assert main(['eval', '1+1']) == 0 and main(['eval', '(']) == 1"))],
    ("readme", "names every command", "s = open('README.md').read().lower(); "
     "assert all(w in s for w in ('eval', 'convert', 'history', 'unittest'))"),
    *[("tests", f"tests/test_{name}.py", f"import os; assert os.path.getsize('tests/test_{name}.py') > 200")
      for name in ("engine", "units", "history", "cli")],
]
SQRT_CHECKS = [
    ("handoff", "sqrt(9)", f"{ENGINE}assert ev('sqrt(9)') == 3 and ev('2 * sqrt(4 + 12) + 1') == 9"),
    ("handoff", "sqrt(-1)", f"{ENGINE}{RAISES}raises(CalcError, ev, 'sqrt(-1)')"),
]


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def git(project, *args):
    subprocess.run(["git", "-c", "user.name=calculator test", "-c", "user.email=test@example.invalid", *args], cwd=project,
                   check=True, capture_output=True)


def make_project(project):
    project.mkdir(parents=True)
    (project / "SPEC.md").write_text(SPEC, encoding="utf-8")
    (project / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    git(project, "init", "-q")
    git(project, "add", "-A")
    git(project, "commit", "-q", "-m", "The task")


class FreeModels:
    """Lists the project in free_tier.json, and puts the file back as it was."""

    def __init__(self, project, is_on):
        self._path, self._project, self._is_on = NOTOSTACK_HOME / "free_tier.json", project, is_on

    def __enter__(self):
        self._before = self._path.read_bytes() if self._path.exists() else None
        if self._is_on:
            from notostack.free_tier import allow_project
            allow_project(NOTOSTACK_HOME, self._project)

    def __exit__(self, *_):
        if not self._is_on:
            return
        if self._before is None:
            self._path.unlink(missing_ok=True)
        else:
            self._path.write_bytes(self._before)


def run_agent(command, project, prompt, log, seconds):
    """Runs one agent to its end. Its whole process group stops when it takes too long."""
    started = time.time()
    with open(log.with_suffix(".err"), "wb") as err:
        process = subprocess.Popen(command, cwd=project, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                                   start_new_session=True)
        try:
            out, _ = process.communicate(prompt.encode(), timeout=seconds)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGTERM)
            out, _ = process.communicate()
    log.write_bytes(out)
    return {"exit": process.returncode, "seconds": round(time.time() - started), "started": started,
            "text": out.decode("utf-8", "replace")}


# The last line of a `notostack delegate --to hermes` that worked, or its --json.
HERMES_ANSWER = re.compile(r"hermes: [\w.:/-]+, \d+ tokens|\\\"cost_usd\\\": [\d.]+")


def claude(project, prompt, log, seconds, model=None):
    found = run_agent(["claude", "-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "acceptEdits",
                       *(["--model", model] if model else []), "--allowedTools", *CLAUDE_TOOLS], project, prompt, log, seconds)
    result, subagents, delegated, denied = {}, [], 0, 0
    text = found.pop("text")
    answered = len(set(HERMES_ANSWER.findall(text)))
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "result":
            result, denied = event, len(event.get("permission_denials") or ())
        for block in (event.get("message") or {}).get("content") or () if event.get("type") == "assistant" else ():
            if block.get("type") == "tool_use" and block.get("name") in ("Agent", "Task"):
                subagents.append(block["input"].get("model") or "same or set by hook")
            elif "notostack delegate" in json.dumps(block.get("input") or ""):
                delegated += 1
    models = {name: {"input": use.get("inputTokens", 0), "output": use.get("outputTokens", 0),
                     "cache_read": use.get("cacheReadInputTokens", 0), "cache_write": use.get("cacheCreationInputTokens", 0),
                     "usd": round(use.get("costUSD", 0), 4)} for name, use in (result.get("modelUsage") or {}).items()}
    return {**found, "is_finished": found["exit"] == 0 and not result.get("is_error", True), "models": models,
            "turns": result.get("num_turns"), "subagents": subagents, "delegated": delegated, "answered": answered, "denied": denied,
            "summary": result.get("result", "")}


def hermes_sessions(project, since):
    """Tokens per session: those started in the project, and every subagent below them."""
    database = HERMES_HOME / "state.db"
    if not database.exists():
        return [], []
    with tempfile.TemporaryDirectory() as copy:  # SQLite may write beside the file it reads
        for name in ("state.db", "state.db-wal"):
            if (HERMES_HOME / name).exists():
                shutil.copy(HERMES_HOME / name, copy)
        with sqlite3.connect(Path(copy) / "state.db") as connection:
            rows = connection.execute(
                "SELECT id, parent_session_id, model, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,"
                " api_call_count, cwd, tool_call_count FROM sessions WHERE started_at >= ? ORDER BY started_at",
                (since - 1,)).fetchall()
        connection.close()
    lead = [row for row in rows if not row[1] and row[8] and Path(row[8]) == project]
    known, below = {row[0] for row in lead}, []
    for row in rows:
        if row[1] in known:
            known.add(row[0])
            below.append(row)
    return lead, below


def hermes(project, prompt, log, seconds, model=None):
    usage = log.with_suffix(".usage.json")
    found = run_agent(["hermes", "-z", prompt, "--usage-file", str(usage),
                       *(["--provider", "notostack", "-m", model] if model else [])], project, "", log, seconds)
    lead, below = hermes_sessions(project, found["started"])
    models, calls = {}, {}
    for row in (*lead, *below):
        entry = models.setdefault(row[2] or "unknown", dict.fromkeys(TOKEN_KEYS, 0))
        for key, value in zip(TOKEN_KEYS, row[3:7]):
            entry[key] += value or 0
        calls[row[2] or "unknown"] = calls.get(row[2] or "unknown", 0) + (row[7] or 0)
    report = read_json(usage, {})
    return {**{key: value for key, value in found.items() if key != "text"},
            "is_finished": found["exit"] == 0 and report.get("failed") is not True, "models": models, "requests": calls,
            "subagents": [row[2] for row in below], "usage_file": report, "summary": found["text"].strip()}


def score(project, checks):
    """The hidden checks, and the project's own tests."""
    def passes(code):
        done = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, '')\n" + code], cwd=project,
                              capture_output=True, text=True, timeout=CHECK_SECONDS)
        return done.returncode == 0, done.stderr.strip().splitlines()[-1:]

    parts, failed = {}, []
    for part, name, code in checks:
        try:
            is_passed, why = passes(code)
        except subprocess.TimeoutExpired:
            is_passed, why = False, ["timed out"]
        good, total = parts.get(part, (0, 0))
        parts[part] = (good + is_passed, total + 1)
        failed += [] if is_passed else [f"{part}: {name}: {' '.join(why)[:200]}"]
    own = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."], cwd=project,
                         capture_output=True, text=True, timeout=5 * CHECK_SECONDS)
    return {"parts": {part: f"{good}/{total}" for part, (good, total) in parts.items()}, "failed": failed,
            "own_tests": own.stderr.strip().splitlines()[-1:] or ["no output"], "own_tests_pass": own.returncode == 0}


def served():
    models = read_json(NOTOSTACK_HOME / "gateway" / "rotation.json", {}).get("models", {})
    return {name: entry.get("served", 0) for name, entry in models.items()}


def handed_over(before, after):
    """Requests and tokens of the handed-over tasks, per model: what `notostack delegate` added to the ledger."""
    old, new = (ledger.get("models", {}) for ledger in (before, after))
    grown = {name: {key: entry.get(key, 0) - old.get(name, {}).get(key, 0) for key in ("requests", "tokens")}
             for name, entry in new.items()}
    return {name: entry for name, entry in grown.items() if entry["requests"]}


def lines_in(path):
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def one_run(name, project, logs, is_free, lead):
    make_project(project)
    logs.mkdir(parents=True)
    result = {"run": name, "free_models": is_free, "hermes_model": lead or "its default", "agents": {}}
    before, hooks, ledger = served(), len(lines_in(NOTOSTACK_HOME / "hook_log.jsonl")), read_json(NOTOSTACK_HOME / "ledger.json", {})
    with FreeModels(project, is_free):
        def work(agent, run):
            result["agents"][agent] = run(project, PROMPTS[name][agent], logs / f"{agent}.log", RUN_SECONDS)

        threads = [threading.Thread(target=work, args=(agent, {"claude": claude, "hermes": partial(hermes, model=lead)}[agent]))
                   for agent in PROMPTS[name]]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        result["score"] = score(project, CHECKS)
        git(project, "add", "-A")
        git(project, "commit", "-q", "--allow-empty", "-m", f"What the agents built ({name})")
        if name == "both":
            note = hermes(project, HANDOFF_ASK, logs / "hermes-note.log", RUN_SECONDS, lead)
            notes = sorted((project / "docs" / "handoffs").glob("*.md"))
            result["handoff"] = {"note": notes[-1].name if notes else None, "hermes": note}
            if notes:
                result["handoff"]["claude"] = claude(project, CONTINUE_ASK, logs / "claude-continue.log", RUN_SECONDS, "sonnet")
                result["handoff"]["score"] = score(project, SQRT_CHECKS)
            git(project, "add", "-A")
            git(project, "commit", "-q", "--allow-empty", "-m", "After the handoff")
    after = served()
    result["gateway_answers"] = {model: count - before.get(model, 0) for model, count in after.items()
                                 if count > before.get(model, 0)}
    result["hook"] = lines_in(NOTOSTACK_HOME / "hook_log.jsonl")[hooks:]
    result["ledger"] = handed_over(ledger, read_json(NOTOSTACK_HOME / "ledger.json", {}))
    return result


def work_run(project, logs, is_free):
    """`notostack work`: Hermes begins, and whoever is chosen goes on until the visible check succeeds."""
    make_project(project)
    logs.mkdir(parents=True)
    names = ["README.md", "calc/__main__.py", *(f"tests/test_{module}.py" for module in ("engine", "units", "history", "cli"))]
    check = f"ls {' '.join(names)} && python3 -m unittest discover -s tests -t ."
    with FreeModels(project, is_free):
        found = run_agent(["notostack", "work", "--json", "--first", "hermes", "--check", check, "-"], project,
                          "Build the app in SPEC.md in this directory. Every point of it counts.", logs / "work.log", 4 * RUN_SECONDS)
    try:
        said = json.loads(found["text"])
    except ValueError:
        said = {"is_done": False, "turns": []}
    return {"run": "work", "free_models": is_free, "seconds": found["seconds"], **said, "score": score(project, CHECKS)}


def show_work(result):
    print(f"\n## work: {'done' if result['is_done'] else 'NOT done'} in {result['seconds']} s")
    for turn in result["turns"]:
        print({key: value for key, value in turn.items() if key != "text"})
    print("score:", result["score"]["parts"], result["score"]["own_tests"])
    print("\n".join(result["score"]["failed"]))


def verdict(result):
    """What has to be true for a pass, by name."""
    found = {"every hidden check passes": not result["score"]["failed"],
             "the project's own tests pass": result["score"]["own_tests_pass"]}
    for name, agent in result["agents"].items():
        found[f"{name} finished by itself"] = agent["is_finished"]
        found[f"{name} used two or more subagents"] = len(agent["subagents"]) >= 2
    if "hermes" in result["agents"]:
        found["Hermes's subagents ran on notostack's models"] = all(
            str(model).startswith("notostack-helper") for model in result["agents"]["hermes"]["subagents"])
    if "handoff" in result:
        found["Claude Code got an answer from Hermes"] = result["agents"]["claude"]["answered"] > 0
        found["Hermes asked Claude Code"] = bool(CLAUDE_TIERS & set(result["ledger"]))
        found["the handoff was written and finished"] = bool(result["handoff"].get("score")) and not (
            result["handoff"]["score"]["failed"])
    return found


def show(result):
    print(f"\n## {result['run']} (free models: {'yes' if result['free_models'] else 'no'}, Hermes on: {result['hermes_model']})")
    for name, passed in result["verdict"].items():
        print(f"{'PASS' if passed else 'FAIL'} {name}")
    print("score:", result["score"]["parts"], result["score"]["own_tests"])
    print("\n".join(result["score"]["failed"]))
    agents = {**result["agents"], **{f"{name} (handoff)": agent for name, agent in result.get("handoff", {}).items()
                                     if name in ("claude", "hermes")}}
    for name, agent in agents.items():
        print(f"{name}: {agent['seconds']} s, subagents: {agent['subagents']}")
        for model, use in agent["models"].items():
            print(f"  {model}: {use}")
    print("answers from the gateway:", result["gateway_answers"])
    print("handed over with notostack delegate:", result["ledger"])


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directory", type=Path)
    parser.add_argument("--run", action="append", choices=(*PROMPTS, "work"))
    parser.add_argument("--free", action="store_true", help="list the project for free models while it runs")
    parser.add_argument("--hermes-model", metavar="MODEL", help="a gateway model for the lead (default: Hermes's own default)")
    args = parser.parse_args()
    base = args.directory.expanduser().resolve()
    is_passed = True
    for name in args.run or PROMPTS:
        stamp = f"{name}-{time.strftime('%Y%m%d-%H%M%S')}"
        # A folder of its own, so that an agent that lists the parent does not find the solution of another run.
        if name == "work":
            result = work_run(base / stamp / "calculator", base / f"{stamp}-logs", args.free)
            (base / f"{stamp}.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            show_work(result)
            is_passed = is_passed and result["is_done"] and not result["score"]["failed"]
            continue
        result = one_run(name, base / stamp / "calculator", base / f"{stamp}-logs", args.free, args.hermes_model)
        result["verdict"] = verdict(result)
        (base / f"{stamp}.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        show(result)
        is_passed = is_passed and all(result["verdict"].values())
    return 0 if is_passed else 1


if __name__ == "__main__":
    sys.exit(main())
