"""What runs that have started, and not ended, may still use of a model's limit.

One file for each in ``<home>/reserved``, with a lock beside it that its process holds. The system frees that lock when
the process ends in any way, so nothing stays reserved after a crash. All of it happens under the ledger's lock: of two
starts at once, the second sees what the first has taken.
"""

import json
import secrets
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import TypeVar

from notostack.catalog import Model
from notostack.fileio import atomic_write_text, file_lock, hold_lock, is_locked, release_lock
from notostack.ledger import LEDGER_FILENAME, LOCK_SUFFIX, Ledger, Remaining, Warn, load_ledger, remaining, warn_stderr

DIRNAME = "reserved"
# ponytail: no adapter sets a limit for the answer, so its length is a guess; a run may pass a token limit by its own answer
ANSWER_TOKENS = 4000

Choice = TypeVar("Choice")
Release = Callable[[], None]


def _entries(home: Path) -> dict[Path, tuple[str, int, int]]:
    found = {}
    for path in (home / DIRNAME).glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            found[path] = (str(data["model"]), int(data["requests"]), int(data["tokens"]))
        except (OSError, ValueError, TypeError, LookupError):
            found[path] = ("", 0, 0)
    return found


def reserved(home: Path) -> Mapping[str, Remaining]:
    totals: dict[str, Remaining] = {}
    for path, (model, requests, tokens) in _entries(home).items():
        if is_locked(path.with_suffix(LOCK_SUFFIX)):
            before = totals.get(model, Remaining(0, 0))
            totals[model] = Remaining(before.requests + requests, before.tokens + tokens)
    return totals


def load(home: Path, warn: Warn = warn_stderr) -> Ledger:
    """The ledger, with what is reserved now."""
    return replace(load_ledger(home / LEDGER_FILENAME, warn), reserved=reserved(home))


def _nothing() -> None:
    pass


def hold(
    home: Path, choose: Callable[[Ledger], tuple[Choice, Model | None]], tokens: int, clock: Callable[[], float],
    warn: Warn = warn_stderr, *, takes_all: bool = False,
) -> tuple[Choice, Release]:
    """Choose a model from the ledger as it is, and reserve one request and ``tokens`` of its limit in the same moment.

    ``takes_all`` reserves everything that is left: for an agent, which asks nobody knows how often. A model without a
    known limit needs no reservation. Record the use first, and release after that: so it is never counted too low."""
    load_ledger(home / LEDGER_FILENAME, lambda message: None)  # a newer ledger must be refused before anything is touched
    try:
        with file_lock(home / (LEDGER_FILENAME + LOCK_SUFFIX)):
            for path in _entries(home):
                if not is_locked(path.with_suffix(LOCK_SUFFIX)):  # its process is gone
                    path.unlink(missing_ok=True)
                    path.with_suffix(LOCK_SUFFIX).unlink(missing_ok=True)
            ledger = load(home, warn)
            choice, model = choose(ledger)
            left = remaining(ledger, model, clock()) if model else Remaining(None, None)
            if left == Remaining(None, None):
                return choice, _nothing
            return choice, _write(home, model.id, (left.requests or 0) if takes_all else 1,
                                  (left.tokens or 0) if takes_all else tokens)
    except OSError as exc:
        warn(f"nothing could be reserved ({exc}), so runs that start at the same moment may pass a limit together")
        return choose(load(home, warn))[0], _nothing


def _write(home: Path, model_id: str, requests: int, tokens: int) -> Release:
    path = home / DIRNAME / f"{secrets.token_hex(8)}.json"
    lock = path.with_suffix(LOCK_SUFFIX)
    held = hold_lock(lock)
    if held is None:
        raise OSError(f"{lock} is locked")
    try:
        atomic_write_text(path, json.dumps({"model": model_id, "requests": requests, "tokens": tokens}))
    except OSError:
        release_lock(held)
        raise

    is_held = iter((True,))

    def release() -> None:
        if not next(is_held, False):  # a second time would close a file that got the same number since
            return
        try:
            path.unlink(missing_ok=True)
            release_lock(held)
            lock.unlink(missing_ok=True)
        except OSError:
            pass  # the lock ends with this process, and the next run clears up

    return release
