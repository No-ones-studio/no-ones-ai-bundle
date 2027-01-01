"""Every setting of notostack in one list, and the one file that holds the user's choices: ``<home>/settings.json``.

The file has only what differs from the defaults. `notostack install` and `notostack settings` (settings_cli.py) are the
two screens for it; nothing here asks or prints, so that another program can use the same functions: ``describe`` for
what there is, ``check`` for one value, ``save`` to write. ``settings_cli.change`` also puts a change into effect.
"""

import json
import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from notostack.fileio import atomic_write_text, file_lock

SETTINGS_FILENAME = "settings.json"
LOCK_FILENAME = "settings.json.lock"
FREE_FIRST, LOCAL_FIRST, FREE_ONLY, LOCAL_ONLY = ORDERS = ("free-first", "local-first", "free-only", "local-only")
BY_TASK = "by-task"  # setting `thinking`
CHOICE, ORDER, NUMBER, SWITCH, TEXT, NAMES, COMMAND = "choice", "order", "number", "switch", "text", "names", "command"
FORCE, ADVICE, OFF = "force", "advice", "off"  # hand-over
FAST, BALANCED, SAVING = "fast", "balanced", "saving"  # pace
MODEL_NAME = re.compile(r"[^\s\"'\\]+")
MODELS, LOCAL, TOGETHER, SESSIONS, TAKEOVER, LIMITS = (
    "models", "local model", "Claude Code and Hermes together", "Claude Code sessions", "when an agent fails (notostack work)", "time and other limits")


class SettingsError(ValueError):
    pass


@dataclass(frozen=True)
class Setting:
    name: str
    group: str
    kind: str
    default: Any
    label: str
    help: str
    choices: tuple[tuple[str, str], ...] = ()
    minimum: int | None = None
    maximum: int | None = None
    is_advanced: bool = False


ORDER_CHOICES = (
    (FREE_FIRST, "free models first, a local one when none of them answers"),
    (LOCAL_FIRST, "the local model first, free ones when it cannot answer"),
    (FREE_ONLY, "free models only"),
    (LOCAL_ONLY, "local models only"),
)
SETTINGS = (
    Setting("lead", MODELS, ORDER, FREE_FIRST, "Who leads the work in Hermes and Codex CLI",
            "The models behind notostack-auto, their default. The name of one model puts that one first. A local model "
            "has to be strong to lead: a 4B model failed our test, in which it had to plan and hand out work.",
            ORDER_CHOICES),
    Setting("helpers", MODELS, ORDER, LOCAL_FIRST, "Who does the tasks that Hermes hands to its subagents",
            "The models behind notostack-helper. While the local model is at work for one task, the next one goes to a "
            "free model.", ORDER_CHOICES),
    Setting("agent-picks-model", MODELS, SWITCH, True, "Hermes picks a model for each subagent",
            "Its agent sees the list of `notostack models` with the test results. Off: every subagent follows `helpers`. "
            "Needs Hermes 0.22.5 or newer."),
    Setting("final-check", MODELS, SWITCH, True, "Hermes checks its work once before it ends",
            "After a change of files, a model of the gateway is asked to read the task again and to run its commands and "
            "tests. One more step for each task. Works while agent-picks-model is on."),
    Setting("spread", MODELS, SWITCH, True, "Spread tasks over the free providers",
            "Tasks that run side by side go to different providers, so each limit lasts longer. Off: always the best "
            "model that works.", is_advanced=True),
    Setting("thinking", MODELS, CHOICE, BY_TASK, "How long models think before each step",
            "By task: a small model reads what is handed over and says how hard it is, Hermes says it for each subagent, and a "
            "second try after a failing check thinks longer. It counts for NVIDIA's models and for what notostack lets Claude "
            "do. The other values are for NVIDIA's models alone.",
            ((BY_TASK, "short for routine work, long for hard work"), ("low", "always short"), ("high", "always long: few steps "
              "fit into the time of a task"), ("auto", "as the provider sets it, with which some think for minutes"))),
    Setting("skip-models", MODELS, NAMES, (), "Models that are never used",
            "Names from `notostack models`, separated by spaces.", is_advanced=True),
    Setting("check-days", MODELS, NUMBER, 7, "Days until `install` tests the free models again",
            "0: only when you run `notostack models --check`.", minimum=0, maximum=365, is_advanced=True),
    Setting("local-model", LOCAL, TEXT, "", "Local model",
            "Its name in Ollama or llama-swap. Empty: the local models of models.json."),
    Setting("local-context", LOCAL, NUMBER, 65_536, "Context window of that local model, in tokens",
            "What it is loaded with. With Ollama, notostack asks for this size; in llama-swap you set it yourself. Hermes "
            "needs 64000 or more.", minimum=2_048, maximum=2_000_000),
    Setting("local-server", LOCAL, CHOICE, "auto", "Program that serves the local models",
            "auto: the one that answers, or the one used last.",
            (("auto", "find it"), ("ollama", "Ollama"), ("llama-swap", "llama-swap, or another server like OpenAI's")),
            is_advanced=True),
    Setting("local-port", LOCAL, NUMBER, 0, "Port of that program on this computer",
            "0: the usual one, 11434 for Ollama and 8080 for llama-swap.", minimum=0, maximum=65_535, is_advanced=True),
    Setting("local-check", LOCAL, COMMAND, (), "Command that says whether local models may run now",
            "For example a script that fails while a game runs. Exit code 0 means yes; anything else sends the work to "
            "free models. Empty: always yes."),
    Setting("hand-over", TOGETHER, CHOICE, FORCE, "Large jobs that you give to Claude Code go to Hermes",
            "A free or local model reads each longer message first, so Claude waits a few seconds. In a project without "
            "free models only a local model reads it. To let Claude do one job itself, say so in the message. Needs the item `cooperate` and the "
            "gateway.",
            ((FORCE, "Claude cannot edit the project until Hermes has done its part"),
             (ADVICE, "Claude is told, and decides"), (OFF, "no message is sorted"))),
    Setting("pace", TOGETHER, CHOICE, BALANCED, "How soon your messages go to Hermes as the Claude plan fills",
            "Counts for the setting `hand-over`. Large work is something like a feature with several modules, middle-sized work a "
            "module with its tests. The share used is the fuller one of the 5-hour and the weekly limit, as Claude Code told it "
            "`notostack statusline` or in a handover. While it is unknown, it counts as under 60%.",
            ((FAST, "nothing under 60%, then large work, and middle-sized from 85%"),
             (BALANCED, "large work, middle-sized from 60%, and from 85% all that Hermes can do"),
             (SAVING, "large and middle-sized work, and from 60% all that Hermes can do"))),
    Setting("agents-to-hermes", TOGETHER, SWITCH, True, "Claude's own subagents: ask Hermes first",
            "When Claude wants to start a general subagent, a hook tells it once to give that task to Hermes. Asked again, "
            "the subagent starts. Custom subagents are left alone. Needs the item `cooperate` and the gateway."),
    Setting("delegate-subagents", TOGETHER, SWITCH, True, "A handed-over Hermes may use subagents",
            "They run on the models of the setting `helpers` and work in the same temporary copy. Needs Hermes 0.20 or newer."),
    Setting("sandbox", TOGETHER, SWITCH, False, "Handed-over work runs in a sandbox (Linux)",
            "For `notostack delegate`: Hermes, and the project's check, then see the copy and the system's programs, and none of your "
            "other files. The check has no network, and Hermes has only the gateway. After a change went in, the check does not run "
            "again in the project. Needs Bubblewrap (`bwrap`).", is_advanced=True),
    Setting("claude-review", TOGETHER, SWITCH, True, "Claude reviews the work of Hermes before Hermes ends",
            "After a change of files, notostack runs the project's check and Claude reads the change. On a fault Hermes "
            "gets one try, then Claude repairs it. Uses your Claude plan. Needs the item `cooperate`, and works while "
            "agent-picks-model is on."),
    Setting("review-model", TOGETHER, CHOICE, "sonnet", "Claude model for that review",
            "", (("haiku", "the cheapest"), ("sonnet", "in between"), ("opus", "the strongest"))),
    Setting("handover-review", TOGETHER, CHOICE, "haiku", "Claude model that compares a handed-over change with its task",
            "For `notostack delegate --apply` started in Claude Code. A new, small session reads the change, so that the long one need "
            "not. On a fault Hermes gets one try before the change goes into your files. Uses a little of your Claude plan.",
            (("haiku", "the cheapest"), ("sonnet", "in between, and about ten times the cost"), ("opus", "the strongest"), (OFF, "no such review"))),
    Setting("sort-seconds", TOGETHER, NUMBER, 20, "Longest wait for the model that reads your message",
            "Without an answer by then, Claude goes on as usual, and no message is sorted for the next 5 minutes.",
            minimum=2, maximum=25, is_advanced=True),
    Setting("session-notes", SESSIONS, SWITCH, True, "Short notes from one Claude Code session to the next",
            "In projects of `notostack add`: the start of Claude's last answer is kept as a note on this computer, and a new session "
            "gets one line for each of the last ten. Needs the item `cooperate`."),
    Setting("compact-at", SESSIONS, NUMBER, 300_000, "Compact a Claude Code session at this many tokens",
            "Smaller is cheaper, and Claude forgets details sooner. It is `autoCompactWindow` in Claude Code's settings.",
            minimum=100_000, maximum=1_000_000),
    Setting("idle-minutes", SESSIONS, NUMBER, 50, "Write a handoff note after this many idle minutes",
            "Claude's prompt cache lasts 60 minutes; after that, going on in a long session costs much more.",
            minimum=1, maximum=55),
    Setting("handoff-at", SESSIONS, NUMBER, 0, "Also hand off to a new session at this many tokens",
            "0: only after an idle break.", minimum=0, maximum=1_000_000),
    Setting("takeovers", TAKEOVER, NUMBER, 3, "How often another agent or model goes on with a failed job",
            "0: nobody takes over.", minimum=0, maximum=10),
    Setting("takeover-model", TAKEOVER, CHOICE, "auto", "Claude model for `notostack work`",
            "auto: a small model reads the job and chooses, and after a failure a stronger one goes on. A name: only that "
            "model.", (("auto", "chosen by the job"), ("haiku", "the cheapest"), ("sonnet", "in between"),
                       ("opus", "the strongest"))),
    Setting("turn-seconds", TAKEOVER, NUMBER, 1_800, "Time for one agent before the other goes on",
            "", minimum=60, maximum=86_400, is_advanced=True),
    Setting("patience-seconds", LIMITS, NUMBER, 45, "Wait for a free model to begin while another one is ready",
            "", minimum=5, maximum=600, is_advanced=True),
    Setting("answer-seconds", LIMITS, NUMBER, 180, "Wait for a model to begin when no other one is ready",
            "", minimum=10, maximum=1_800, is_advanced=True),
    Setting("whole-answer-seconds", LIMITS, NUMBER, 300, "Cut an answer of a free model after this time",
            "Some free models never stop writing.", minimum=30, maximum=3_600, is_advanced=True),
    Setting("rest-seconds", LIMITS, NUMBER, 300, "Leave a free model alone for this long after a failure",
            "Six times as long after the second failure in a row, then 24 and 72 times.", minimum=10, maximum=3_600,
            is_advanced=True),
    Setting("delegate-seconds", LIMITS, NUMBER, 1_500, "Time for a task that one agent hands to the other",
            "Claude Code stops a command in the foreground after 10 minutes, so it is told to run a handover in the background.", minimum=30, maximum=86_400, is_advanced=True),
    Setting("run-tiers", LIMITS, NUMBER, 3, "Tiers that `notostack run` tries before it gives up",
            "", minimum=1, maximum=5, is_advanced=True),
    Setting("gateway-docker", LIMITS, SWITCH, False, "Run the gateway in Docker",
            "It then has no access to your files, only to the network. Needs Docker, and about 1 GB of disk. The setting "
            "`local-check` does not work with it.", is_advanced=True),
    Setting("gateway-port", LIMITS, NUMBER, 4_000, "Port of the gateway on this computer",
            "", minimum=1_024, maximum=65_535, is_advanced=True),
)
BY_NAME = {setting.name: setting for setting in SETTINGS}
DEFAULTS: Mapping[str, Any] = {setting.name: setting.default for setting in SETTINGS}


def find(name: str) -> Setting:
    if name not in BY_NAME:
        raise SettingsError(f"no setting is called {name!r}; `notostack settings` lists them")
    return BY_NAME[name]


def _number(setting: Setting, value: Any) -> int:
    text = value.strip().replace(",", "").replace("_", "") if isinstance(value, str) else value
    if isinstance(text, str) and text.isascii() and text.isdigit():
        text = int(text)
    if isinstance(text, bool) or not isinstance(text, int) or not setting.minimum <= text <= setting.maximum:
        raise SettingsError(f"{setting.name} must be a whole number from {setting.minimum} to {setting.maximum}")
    if setting.name == "handoff-at" and 0 < text < 50_000:  # what the plugin accepts
        raise SettingsError("handoff-at must be 0 or at least 50000")
    return text


def _words(setting: Setting, value: Any) -> tuple[str, ...]:
    try:
        words = shlex.split(value) if isinstance(value, str) else value
    except ValueError as exc:
        raise SettingsError(f"{setting.name}: {exc}") from None
    if not isinstance(words, (list, tuple)) or not all(isinstance(word, str) and word for word in words):
        raise SettingsError(f"{setting.name} must be a list of words")
    return tuple(words)


def check(name: str, value: Any) -> Any:
    """The value as notostack uses it, from text or from JSON. Raises SettingsError with what is allowed."""
    setting = find(name)
    if setting.kind == NUMBER:
        return _number(setting, value)
    if setting.kind in (NAMES, COMMAND):
        return _words(setting, value)
    if setting.kind == SWITCH:
        text = {True: "on", False: "off"}.get(value, value) if isinstance(value, bool) else value
        if text not in ("on", "off", "yes", "no"):
            raise SettingsError(f"{name} must be on or off")
        return text in ("on", "yes")
    if not isinstance(value, str):
        raise SettingsError(f"{name} must be text")
    value = value.strip()
    if setting.kind == CHOICE and value not in dict(setting.choices):
        raise SettingsError(f"{name} must be one of: {', '.join(dict(setting.choices))}")
    if (value or setting.kind == ORDER) and not MODEL_NAME.fullmatch(value):
        raise SettingsError(f"{name} must be {'one of: ' + ', '.join(ORDERS) + ', or ' if setting.kind == ORDER else ''}"
                            "the name of a model")
    return value


def _stored(home: Path) -> dict[str, Any]:
    path = home / SETTINGS_FILENAME
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise SettingsError(f"cannot read {path}: {type(exc).__name__}") from None
    if not isinstance(data, dict):
        raise SettingsError(f"{path} must hold a JSON object")
    try:
        return {name: check(name, value) for name, value in data.items()}
    except SettingsError as exc:
        raise SettingsError(f"{path}: {exc}") from None


def stored_text(home: Path) -> str | None:
    """The file as it is, for ``restore``."""
    path = home / SETTINGS_FILENAME
    return path.read_text(encoding="utf-8-sig") if path.exists() else None


def restore(home: Path, before: str | None) -> None:
    """Undo what was saved since ``stored_text``."""
    if before is not None:
        atomic_write_text(home / SETTINGS_FILENAME, before)
    else:
        for name in (SETTINGS_FILENAME, LOCK_FILENAME):
            (home / name).unlink(missing_ok=True)


def read(home: Path) -> dict[str, Any]:
    """Every setting: what the user chose, else the default."""
    return {**DEFAULTS, **_stored(home)}


def save(home: Path, changes: Mapping[str, Any]) -> dict[str, Any]:
    """Check and store the changes; None puts a setting back to its default. Returns every setting as it is now."""
    checked = {name: None if value is None else check(name, value) for name, value in changes.items()}
    for name in checked:
        find(name)
    if all(read(home)[name] == (DEFAULTS[name] if value is None else value) for name, value in checked.items()):
        return read(home)
    with file_lock(home / LOCK_FILENAME):
        kept = {name: value for name, value in {**_stored(home), **checked}.items()
                if value is not None and value != DEFAULTS[name]}
        path = home / SETTINGS_FILENAME
        if kept:
            atomic_write_text(path, json.dumps(kept, indent=2, ensure_ascii=False) + "\n")
        else:
            path.unlink(missing_ok=True)
    return {**DEFAULTS, **kept}


def text(name: str, value: Any) -> str:
    """The value as the user types it."""
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, (list, tuple)):
        return shlex.join(value)
    return str(value)


def describe(home: Path) -> list[dict[str, Any]]:
    """The whole list with the present values, ready for JSON. ``runs_a_command``: a program that changes it can run
    anything as the user, so a web page should show it only."""
    values = read(home)
    return [{"name": s.name, "group": s.group, "type": s.kind, "label": s.label, "help": s.help, "value": values[s.name],
             "default": s.default, "choices": [{"value": value, "label": label} for value, label in s.choices],
             "minimum": s.minimum, "maximum": s.maximum, "advanced": s.is_advanced, "runs_a_command": s.kind == COMMAND}
            for s in SETTINGS]
