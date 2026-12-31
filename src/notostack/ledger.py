import json
import math
import re
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from notostack.catalog import Model
from notostack.fileio import atomic_write_text, file_lock

SCHEMA_VERSION = 2  # 2 adds cost_usd and last_model; version 1 is read and migrated in memory
READABLE_VERSIONS = (1, SCHEMA_VERSION)
LEDGER_FILENAME = "ledger.json"
LOCK_SUFFIX = ".lock"
LEDGER_INDENT = 2
HEADER_TTL_SECONDS = 60.0
COUNT_PATTERN = re.compile(r"[0-9]+")
NUMBER_PATTERN = re.compile(r"[0-9]+(?:\.[0-9]+)?")
DURATION_PATTERN = re.compile(r"(?:[0-9]+(?:\.[0-9]+)?(?:ms|h|m|s))+")
DURATION_PART_PATTERN = re.compile(r"([0-9]+(?:\.[0-9]+)?)(ms|h|m|s)")
DURATION_UNIT_SECONDS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}

Warn = Callable[[str], None]


def warn_stderr(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr)


class LedgerFormatError(ValueError):
    pass


class LedgerTooNew(Exception):
    """The ledger was written by a newer notostack. Never treated as corrupt: nothing is moved or written."""

    def __init__(self, version: int) -> None:
        super().__init__(
            f"the ledger has schema_version {version}, newer than this notostack understands ({SCHEMA_VERSION}); "
            "upgrade notostack. The file was not changed."
        )
        self.version = version


class UnknownModel(ValueError):
    def __init__(self, model_id: str) -> None:
        super().__init__(f"unknown model {model_id!r}")
        self.model_id = model_id


@dataclass(frozen=True)
class Usage:
    requests: int = 0
    tokens: int = 0
    window_start: float | None = None
    remaining_requests: int | None = None
    remaining_tokens: int | None = None
    reset_requests_at: float | None = None
    reset_tokens_at: float | None = None
    observed_at: float | None = None
    blocked_until: float | None = None
    updated_at: float | None = None
    cost_usd: float = 0.0  # list-price estimate (Claude tier), summed in the same window as requests
    last_model: str | None = None  # the model that actually ran on the latest call


@dataclass(frozen=True)
class Remaining:
    requests: int | None
    tokens: int | None

    @property
    def usable(self) -> bool:
        return all(value is None or value > 0 for value in (self.requests, self.tokens))


@dataclass(frozen=True)
class Ledger:
    models: Mapping[str, Usage]
    # What runs that have not ended may still use, by model (reservations.py). It is not part of the ledger's file.
    reserved: Mapping[str, Remaining] = field(default_factory=dict)


@dataclass(frozen=True)
class ParsedHeaders:
    remaining_requests: int | None = None
    remaining_tokens: int | None = None
    reset_requests_seconds: float | None = None
    reset_tokens_seconds: float | None = None
    retry_after_seconds: float | None = None
    retry_after_at: float | None = None


EMPTY_LEDGER = Ledger(models={})


def _parse_count(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return int(text) if COUNT_PATTERN.fullmatch(text) else None


def _parse_duration(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if NUMBER_PATTERN.fullmatch(text):
        return float(text)
    if not DURATION_PATTERN.fullmatch(text):
        return None
    return sum(float(amount) * DURATION_UNIT_SECONDS[unit] for amount, unit in DURATION_PART_PATTERN.findall(text))


def _parse_retry_after(value: Any) -> tuple[float | None, float | None]:
    seconds = _parse_duration(value) if isinstance(value, str) and NUMBER_PATTERN.fullmatch(value.strip()) else None
    if seconds is not None:
        return seconds, None
    if not isinstance(value, str):
        return None, None
    try:
        moment = parsedate_to_datetime(value.strip())
    except (TypeError, ValueError, IndexError):
        return None, None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return None, moment.timestamp()


def parse_headers(headers: Mapping[str, Any] | None) -> ParsedHeaders:
    if not isinstance(headers, Mapping):
        return ParsedHeaders()
    lowered = {key.strip().lower(): value for key, value in headers.items() if isinstance(key, str)}
    retry_seconds, retry_at = _parse_retry_after(lowered.get("retry-after"))
    return ParsedHeaders(
        remaining_requests=_parse_count(lowered.get("x-ratelimit-remaining-requests")),
        remaining_tokens=_parse_count(lowered.get("x-ratelimit-remaining-tokens")),
        reset_requests_seconds=_parse_duration(lowered.get("x-ratelimit-reset-requests")),
        reset_tokens_seconds=_parse_duration(lowered.get("x-ratelimit-reset-tokens")),
        retry_after_seconds=retry_seconds,
        retry_after_at=retry_at,
    )


def _plus(now: float, seconds: float | None) -> float | None:
    return None if seconds is None else now + seconds


def _apply_headers(usage: Usage, parsed: ParsedHeaders, now: float) -> Usage:
    has_budget = any(
        value is not None
        for value in (
            parsed.remaining_requests,
            parsed.remaining_tokens,
            parsed.reset_requests_seconds,
            parsed.reset_tokens_seconds,
        )
    )
    if has_budget:
        usage = replace(
            usage,
            remaining_requests=parsed.remaining_requests,
            remaining_tokens=parsed.remaining_tokens,
            reset_requests_at=_plus(now, parsed.reset_requests_seconds),
            reset_tokens_at=_plus(now, parsed.reset_tokens_seconds),
            observed_at=now,
        )
    blocked_until = _plus(now, parsed.retry_after_seconds)
    if blocked_until is None:
        blocked_until = parsed.retry_after_at
    if blocked_until is not None:
        usage = replace(usage, blocked_until=blocked_until)
    return usage


def _window_expired(usage: Usage, window_seconds: int | None, now: float) -> bool:
    start = usage.window_start
    if start is None or now < start:
        return True
    return window_seconds is not None and now >= start + window_seconds


def _check_count(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _check_cost(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError("cost_usd must be a non-negative finite number")
    return float(value)


def apply_record(
    ledger: Ledger,
    model_id: str,
    requests: int,
    tokens: int,
    now: float,
    headers: Mapping[str, Any] | None = None,
    window_seconds: int | None = None,
    *,
    cost_usd: float = 0.0,
    actual_model: str | None = None,
    rest_seconds: float | None = None,
) -> Ledger:
    """``rest_seconds`` keeps a failing model out of routing that long, unless its provider said when to come back."""
    requests = _check_count(requests, "requests")
    tokens = _check_count(tokens, "tokens")
    cost_usd = _check_cost(cost_usd)
    if actual_model is not None and (not isinstance(actual_model, str) or not actual_model):
        raise ValueError("actual_model must be a non-empty string")
    usage = ledger.models.get(model_id, Usage())
    if _window_expired(usage, window_seconds, now):
        usage = replace(usage, requests=0, tokens=0, cost_usd=0.0, window_start=now)
    usage = replace(
        usage, requests=usage.requests + requests, tokens=usage.tokens + tokens, cost_usd=usage.cost_usd + cost_usd,
        last_model=actual_model or usage.last_model, updated_at=now,
    )
    if headers:
        usage = _apply_headers(usage, parse_headers(headers), now)
    if rest_seconds is not None and (usage.blocked_until is None or usage.blocked_until <= now):
        usage = replace(usage, blocked_until=now + rest_seconds)
    return replace(ledger, models={**ledger.models, model_id: usage})


def _header_value(value: int | None, reset_at: float | None, observed_at: float | None, now: float) -> int | None:
    if value is None or observed_at is None:
        return None
    expiry = reset_at if reset_at is not None else observed_at + HEADER_TTL_SECONDS
    return value if now < expiry else None


def _dimension(header: int | None, limit: int | None, used: int) -> int | None:
    if header is not None:
        return header
    if limit is not None:
        return max(0, limit - used)
    return None


def remaining(ledger: Ledger, model: Model, now: float) -> Remaining:
    usage = ledger.models.get(model.id)
    limits = model.limits
    if usage is None:
        usage = Usage()
    if usage.blocked_until is not None and now < usage.blocked_until:
        return Remaining(requests=0, tokens=0)
    window = limits.window_seconds if limits else None
    expired = _window_expired(usage, window, now)
    used_requests = 0 if expired else usage.requests
    used_tokens = 0 if expired else usage.tokens
    header_requests = _header_value(usage.remaining_requests, usage.reset_requests_at, usage.observed_at, now)
    header_tokens = _header_value(usage.remaining_tokens, usage.reset_tokens_at, usage.observed_at, now)
    held = ledger.reserved.get(model.id, Remaining(0, 0))
    requests = _dimension(header_requests, limits.requests_per_window if limits else None, used_requests)
    tokens = _dimension(header_tokens, limits.tokens_per_window if limits else None, used_tokens)
    return Remaining(
        requests=None if requests is None else max(0, requests - held.requests),
        tokens=None if tokens is None else max(0, tokens - held.tokens),
    )


def dumps_ledger(ledger: Ledger) -> str:
    document = {
        "schema_version": SCHEMA_VERSION,
        "models": {model_id: asdict(usage) for model_id, usage in ledger.models.items()},
    }
    return json.dumps(document, indent=LEDGER_INDENT, ensure_ascii=False) + "\n"


def _field_value(name: str, value: Any, kind: type) -> Any:
    if name == "last_model":
        if value is None or (isinstance(value, str) and value):
            return value
        raise LedgerFormatError("last_model must be a non-empty string or null")
    if value is None and name not in ("requests", "tokens", "cost_usd"):
        return None
    if isinstance(value, bool):
        raise LedgerFormatError(f"{name} must be a number")
    if kind is int:
        if not isinstance(value, int) or value < 0:
            raise LedgerFormatError(f"{name} must be a non-negative integer")
        return value
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        raise LedgerFormatError(f"{name} must be a finite number")
    if name == "cost_usd" and value < 0:
        raise LedgerFormatError("cost_usd must not be negative")
    return float(value)


def _parse_usage(model_id: str, value: Any) -> Usage:
    names = {item.name for item in fields(Usage)}
    if not isinstance(value, dict) or value.keys() - names:
        raise LedgerFormatError(f"entry for {model_id!r} is malformed")
    integer_fields = {"requests", "tokens", "remaining_requests", "remaining_tokens"}
    parsed = {
        name: _field_value(name, raw, int if name in integer_fields else float) for name, raw in value.items()
    }
    return Usage(**parsed)


def loads_ledger(text: str) -> Ledger:
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LedgerFormatError(f"invalid JSON: {exc}") from exc
    version = document.get("schema_version") if isinstance(document, dict) else None
    if type(version) is int and version > SCHEMA_VERSION:
        raise LedgerTooNew(version)
    if type(version) is not int or version not in READABLE_VERSIONS:
        raise LedgerFormatError("unsupported or missing schema_version")
    models = document.get("models")
    if not isinstance(models, dict):
        raise LedgerFormatError("models must be an object")
    return Ledger(models={model_id: _parse_usage(model_id, usage) for model_id, usage in models.items()})


def _read_ledger(path: Path) -> Ledger | None:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError as exc:
        raise LedgerFormatError(f"not valid UTF-8: {exc}") from exc
    return loads_ledger(text)


def load_ledger(path: Path, warn: Warn = warn_stderr) -> Ledger:
    try:
        ledger = _read_ledger(path)
    except LedgerFormatError as exc:
        warn(f"ledger {path} is corrupt ({exc}); using an empty ledger without changing the file")
        return EMPTY_LEDGER
    return EMPTY_LEDGER if ledger is None else ledger


def _quarantine_path(path: Path, now: float) -> Path:
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate = path.with_name(f"{path.name}.bad-{stamp}")
    suffix = 0
    while candidate.exists():
        suffix += 1
        candidate = path.with_name(f"{path.name}.bad-{stamp}-{suffix}")
    return candidate


def _load_for_write(path: Path, now: float, warn: Warn) -> Ledger:
    try:
        ledger = _read_ledger(path)
    except LedgerFormatError as exc:
        copy = _quarantine_path(path, now)
        shutil.copy2(path, copy)
        warn(f"ledger {path} is corrupt ({exc}); copied to {copy} and starting a fresh ledger")
        return EMPTY_LEDGER
    return EMPTY_LEDGER if ledger is None else ledger


def record(
    path: Path,
    catalog: Sequence[Model],
    model_id: str,
    requests: int,
    tokens: int,
    now: float | Callable[[], float],
    headers: Mapping[str, Any] | None = None,
    warn: Warn = warn_stderr,
    *,
    cost_usd: float = 0.0,
    actual_model: str | None = None,
    rest_seconds: float | None = None,
) -> Ledger:
    """Add usage under the ledger lock. Pass a clock as ``now`` when other processes may record too: it is read
    under the lock, so a writer that waited cannot bring an older time and reset the window."""
    model = next((item for item in catalog if item.id == model_id), None)
    if model is None:
        raise UnknownModel(model_id)
    _check_count(requests, "requests")
    _check_count(tokens, "tokens")
    _check_cost(cost_usd)
    window_seconds = model.limits.window_seconds if model.limits else None
    try:
        _read_ledger(path)  # a newer ledger must be refused before the lock file is touched
    except LedgerFormatError:
        pass  # a corrupt ledger is handled under the lock
    except PermissionError:
        pass  # Windows: another process is replacing the file; the read under the lock decides
    with file_lock(path.with_name(path.name + LOCK_SUFFIX)):
        moment = now() if callable(now) else now
        current = _load_for_write(path, moment, warn)
        updated = apply_record(
            current, model_id, requests, tokens, moment, headers, window_seconds,
            cost_usd=cost_usd, actual_model=actual_model, rest_seconds=rest_seconds,
        )
        atomic_write_text(path, dumps_ledger(updated))
    return updated
