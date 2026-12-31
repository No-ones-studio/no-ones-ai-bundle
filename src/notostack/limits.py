"""How much of the Claude plan's 5-hour and weekly limits is used, as Claude Code itself reports it.

Claude Code tells it in two places: to the command of the status line, and in the output of ``claude -p``. notostack asks
nobody for it. It keeps the last numbers it was told in ``<home>/claude-limits.json``, with the time.
"""

import argparse
import json
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from notostack.fileio import atomic_write_text

FILENAME = "claude-limits.json"
WINDOWS = {"five_hour": 5 * 3600, "seven_day": 7 * 86400}  # by the names that Claude Code uses
KEEP_SECONDS = 60  # the status line runs many times a minute; the same numbers are written again only after this
STATUS_TIMEOUT_SECONDS = 30
SHORT = {"five_hour": "5h", "seven_day": "7d"}


@dataclass(frozen=True)
class Window:
    used_percent: float
    resets_at: float
    seen_at: float


def _window(percent: Any, resets_at: Any, now: float) -> Window | None:
    numbers = (percent, resets_at)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in numbers):
        return None
    return Window(float(percent), float(resets_at), now) if percent >= 0 and resets_at > now else None


def _windows(source: Any, read: Callable[[Mapping[str, Any]], tuple[Any, Any]], now: float) -> dict[str, Window]:
    if not isinstance(source, dict):
        return {}
    found = {name: _window(*read(source[name]), now) for name in WINDOWS if isinstance(source.get(name), dict)}
    return {name: window for name, window in found.items() if window}


def from_status(data: Any, now: float) -> dict[str, Window]:
    """What the status line's command gets on its input."""
    source = data.get("rate_limits") if isinstance(data, dict) else None
    return _windows(source, lambda item: (item.get("used_percentage"), item.get("resets_at")), now)


def from_output(output: str, now: float) -> dict[str, Window]:
    """What ``claude -p --output-format stream-json`` says: the last such line that can be read."""
    def percent(item: Mapping[str, Any]) -> tuple[Any, Any]:
        share = item.get("utilization")
        is_number = isinstance(share, (int, float)) and not isinstance(share, bool)
        return round(share * 100, 1) if is_number else None, item.get("resetsAt")

    for line in reversed(output.split("\n")):
        if '"rate_limit_event"' not in line:
            continue
        try:
            found = _windows(json.loads(line)["rate_limit_info"]["unifiedWindows"], percent, now)
        except (ValueError, TypeError, LookupError):
            continue
        if found:
            return found
    return {}


def load(home: Path, now: float) -> dict[str, Window]:
    """The windows that have not been reset since they were seen."""
    try:
        data = json.loads((home / FILENAME).read_text(encoding="utf-8"))
        return {name: Window(**{key: float(value) for key, value in data[name].items()})
                for name in WINDOWS if name in data and data[name]["resets_at"] > now}
    except (OSError, ValueError, TypeError, LookupError, AttributeError):
        return {}


def save(home: Path, found: Mapping[str, Window], now: float) -> None:
    """Never a reason to fail for what the numbers came with."""
    before = load(home, now)
    is_known = all(name in before and before[name].used_percent == window.used_percent
                   and now - before[name].seen_at < KEEP_SECONDS for name, window in found.items())
    if is_known or not home.is_dir():
        return
    try:
        atomic_write_text(home / FILENAME, json.dumps({name: asdict(window) for name, window in {**before, **found}.items()}))
    except OSError:
        pass


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    parser = subcommands.add_parser(
        "statusline", help="for Claude Code's status line: remember how much of the 5-hour and weekly limits is used",
        description="Set it as the status line's command in Claude Code. It passes its input on to COMMAND, if there is "
                    "one, and prints what that prints; else it prints the used share of both limits.")
    parser.add_argument("status_command", nargs=argparse.REMAINDER, metavar="COMMAND", help="your present status line command")


def _short(windows: Iterable[tuple[str, Window]]) -> str:
    return ", ".join(f"{SHORT[name]} {window.used_percent:.0f}%" for name, window in windows)


def run(args: argparse.Namespace, home: Path, now: float) -> int:
    text = sys.stdin.read()
    try:
        found = from_status(json.loads(text), now)
    except ValueError:
        found = {}
    save(home, found, now)
    command = args.status_command[1:] if args.status_command[:1] == ["--"] else args.status_command
    if not command:
        print(_short(found.items()))
        return 0
    try:
        return subprocess.run(command, input=text, text=True, encoding="utf-8", timeout=STATUS_TIMEOUT_SECONDS).returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"error: {command[0]}: {type(exc).__name__}", file=sys.stderr)
        return 1
