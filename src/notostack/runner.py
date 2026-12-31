"""Run one task: route it, call the model through its provider adapter, record usage in the ledger.

On a failed call the tier floor moves up one step (``next_tier``) and the task is routed again,
for at most ``max_attempts`` tiers. The free tier is left only when each of its models was tried once: a free
model that is down rests for ``FREE_REST_SECONDS`` and is then tried again.
"""

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from notostack.adapters import Adapter, AdapterError, Completion, check_window
from notostack.catalog import LOCAL_TIER, Model, load_models, load_rules
from notostack.free_tier import ANSWER_HINT, FREE_TIER_FILENAME, current_project, is_allowed, is_unanswered
from notostack.ledger import LEDGER_FILENAME, Ledger, LedgerTooNew, Warn, record, warn_stderr
from notostack.reservations import ANSWER_TOKENS, hold
from notostack.router import FREE_TIER, SKIP_NONE_FIT, SKIP_NOT_ALLOWED, Decision, NoRoute, next_tier, route

DEFAULT_MAX_ATTEMPTS = 3
FREE_REST_SECONDS = 1800.0
# ponytail: 4 characters per token is a rough estimate; callers that know the size pass it.
CHARS_PER_TOKEN = 4
BYTES_PER_TOKEN = 2  # for text that is not ASCII; 3 was too low for Persian and emoji
# Base64, hex, hashes: a long run with a digit and a letter in it. Close to one token per character.
LONG_RUN = re.compile(r"[A-Za-z0-9+/_=-]{24,}")
WORDS = re.compile(r"[A-Za-z]+")
SINGLES = re.compile(r"[!-@\[-`{-~\n]")  # ASCII digits, symbols and line ends


class TaskFailed(Exception):
    def __init__(self, reason: str, attempts: tuple["Attempt", ...]) -> None:
        super().__init__(reason)
        self.reason = reason
        self.attempts = attempts


@dataclass(frozen=True)
class Attempt:
    tier: str
    model_id: str
    error: str | None


@dataclass(frozen=True)
class RunResult:
    text: str
    tier: str
    model_id: str
    actual_model: str
    tokens: int
    cost_usd: float
    attempts: tuple[Attempt, ...]


def estimate_tokens(prompt: str) -> int:
    """The task size for the routing rules."""
    return math.ceil(len(prompt) / CHARS_PER_TOKEN)


def _looks_encoded(run: str) -> bool:
    return any(char.isdigit() for char in run) and any(char.isalpha() for char in run)


def estimate_prompt_tokens(prompt: str) -> int:
    """What the prompt may need in a context window. ``estimate_tokens`` is far too low for digits, code and other
    scripts: there a digit or a symbol is a token of its own.

    ponytail: still an estimate (0.94 to 3 times the real count on 16 kinds of text, 0.5 for indented blank lines on
    one tokenizer; DECISIONS gg). Too low is caught after the call, see ``check_window``; an exact count needs each
    model's tokenizer."""
    encoded = [run for run in LONG_RUN.findall(prompt) if _looks_encoded(run)]
    text = LONG_RUN.sub(lambda match: " " if _looks_encoded(match.group()) else match.group(), prompt)
    words = sum(math.ceil(len(word) / CHARS_PER_TOKEN) for word in WORDS.findall(text))
    other = sum(len(char.encode("utf-8", "replace")) for char in text if not char.isascii())
    return sum(map(len, encoded)) + words + len(SINGLES.findall(text)) + math.ceil(other / BYTES_PER_TOKEN)


def _record_usage(
    path: Path,
    catalog: Sequence[Model],
    model_id: str,
    completion: Completion | None,
    headers: Mapping[str, Any] | None,
    clock: Callable[[], float],
    warn: Warn,
    requests: int = 1,
    rest_seconds: float | None = None,
) -> None:
    """Count one call. An answered call is already paid for, so a ledger that cannot be written only warns."""
    tokens = completion.tokens if completion else 0
    try:
        record(
            path, catalog, model_id, requests, tokens, clock, headers, warn,
            cost_usd=completion.cost_usd if completion else 0.0, actual_model=completion.model if completion else None,
            rest_seconds=rest_seconds,
        )
    except (OSError, LedgerTooNew) as exc:
        warn(f"{model_id}: usage was not recorded: {requests} request, {tokens} tokens ({exc})")


def run_task(
    prompt: str,
    task_type: str,
    *,
    home: Path,
    adapters: Mapping[str, Adapter],
    clock: Callable[[], float],
    size_tokens: int | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    warn: Warn = warn_stderr,
    project: Path | None = None,
) -> RunResult:
    """Route and run one task. Raises NoRoute (nothing routable at first), TaskFailed, CatalogError.

    ``project`` decides whether free models may be used; by default it is the working directory."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    size = estimate_tokens(prompt) if size_tokens is None else size_tokens
    catalog = load_models(home)
    rules = load_rules(home, warn)
    by_id = {model.id: model for model in catalog}
    ledger_path = home / LEDGER_FILENAME
    has_free = any(model.tier == FREE_TIER for model in catalog)
    here = project or current_project()
    free_allowed = has_free and is_allowed(home, here, warn)
    free_reason = f"free tier not used: this project is not allowed in {home / FREE_TIER_FILENAME}"
    if not free_allowed and is_unanswered(home, here):
        free_reason += f"; {ANSWER_HINT}"
    prompt_tokens = estimate_prompt_tokens(prompt)
    told: set[str] = set()

    def tell_skipped(skipped: Sequence[tuple[str, str]]) -> None:
        reasons = {
            (FREE_TIER, SKIP_NOT_ALLOWED): free_reason,
            (LOCAL_TIER, SKIP_NONE_FIT): (
                f"local tier not used: the task needs about {max(size, prompt_tokens)} tokens, "
                "more than the context window of every local model"
            ),
        }
        for pair, text in reasons.items():
            if pair in skipped and text not in told:
                told.add(text)
                warn(text)

    attempts: list[Attempt] = []
    floor: str | None = None
    failed_free: set[str] = set()

    def choose(ledger: Ledger) -> tuple[Decision, Model]:
        found = route(task_type, size, [m for m in catalog if m.id not in failed_free], rules, ledger, clock(), floor,
                      free_allowed, prompt_tokens)
        return found, by_id[found.model_id]

    while True:
        try:
            decision, release = hold(home, choose, max(size, prompt_tokens) + ANSWER_TOKENS, clock, warn)
        except NoRoute as exc:
            tell_skipped(exc.skipped)
            if not attempts:
                raise
            raise TaskFailed(f"no higher tier to escalate to: {exc.reason}", tuple(attempts)) from exc
        try:
            tried_tiers = {attempt.tier for attempt in attempts}
            if decision.tier not in tried_tiers and len(tried_tiers) >= max_attempts:
                break
            tell_skipped(decision.skipped)
            if attempts:
                warn(f"trying {decision.model_id} ({decision.tier}) instead")
            model = by_id[decision.model_id]
            adapter = adapters.get(model.provider)
            try:
                if adapter is None:
                    raise AdapterError(f"no adapter for provider {model.provider!r}")
                completion = adapter(model.id, prompt)
                if model.tier == LOCAL_TIER and model.context_tokens is not None:
                    check_window(completion, model.context_tokens)
            except AdapterError as exc:
                answered = exc.completion
                is_answered = exc.headers is not None or answered is not None
                is_free = decision.tier == FREE_TIER
                is_resting = is_free and exc.is_model_down
                if is_answered or is_resting:
                    # The provider answered, so the request counts and its rate-limit headers apply. Usage that
                    # came back with the failure (tokens, cost, the model that ran) is counted too.
                    _record_usage(
                        ledger_path, catalog, model.id, answered, exc.headers, clock, warn, int(is_answered),
                        FREE_REST_SECONDS if is_resting else None,
                    )
                attempts.append(Attempt(decision.tier, model.id, str(exc)))
                warn(f"{model.id} ({decision.tier}) failed: {exc}")
                if is_free and (is_answered or exc.is_model_down):
                    failed_free.add(model.id)
                    floor = FREE_TIER
                    continue
                floor = next_tier(decision.tier)  # also when nothing answered: the other free models share the gateway
                if floor is None:
                    break
                continue
            _record_usage(ledger_path, catalog, model.id, completion, completion.headers, clock, warn)
            attempts.append(Attempt(decision.tier, model.id, None))
            return RunResult(
                completion.text, decision.tier, model.id, completion.model, completion.tokens, completion.cost_usd,
                tuple(attempts),
            )
        finally:
            release()
    raise TaskFailed(f"all {len(attempts)} attempts failed", tuple(attempts))
