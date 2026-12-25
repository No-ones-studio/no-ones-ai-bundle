from collections.abc import Sequence
from dataclasses import dataclass

from notostack.catalog import LOCAL_TIER, TASK_TYPES, TIERS, CatalogError, Model, Rule
from notostack.ledger import Ledger, Remaining, remaining

SKIP_NO_MODELS = "no models"
SKIP_NONE_FIT = "none fit size"
SKIP_NO_BUDGET = "no budget"
SKIP_NOT_ALLOWED = "not allowed for this project"
FREE_TIER = "free"
RANK_UNLIMITED = 3
RANK_FRACTION = 2
RANK_RAW_TOKENS = 1
RANK_RAW_REQUESTS = 0


class RouteError(ValueError):
    pass


@dataclass(frozen=True)
class Decision:
    tier: str
    model_id: str
    reason: str
    skipped: tuple[tuple[str, str], ...]


class NoRoute(Exception):
    def __init__(self, reason: str, skipped: tuple[tuple[str, str], ...]) -> None:
        super().__init__(reason)
        self.reason = reason
        self.skipped = skipped


def next_tier(tier: str) -> str | None:
    if tier not in TIERS:
        raise ValueError(f"unknown tier {tier!r}")
    position = TIERS.index(tier) + 1
    return TIERS[position] if position < len(TIERS) else None


def served_tier(min_tier: str, catalog: Sequence[Model]) -> str | None:
    """The tier route() starts from for a minimum: the first tier at or above it that has a model in the catalog.

    Size and budget are left out (route() checks them too), so this is the tier a router with budget would use.
    """
    served = {model.tier for model in catalog}
    return next((tier for tier in TIERS[TIERS.index(min_tier):] if tier in served), None)


def _match_rule(task_type: str, size_tokens: int, rules: Sequence[Rule]) -> Rule:
    for rule in rules:
        if rule.task_type == task_type and (rule.max_size_tokens is None or size_tokens <= rule.max_size_tokens):
            return rule
    raise CatalogError(f"no rule matches task type {task_type!r} at size {size_tokens}")


def _rank(model: Model, budget: Remaining) -> tuple[int, float]:
    limits = model.limits
    fractions = []
    if budget.requests is not None and limits and limits.requests_per_window:
        fractions.append(min(1.0, budget.requests / limits.requests_per_window))
    if budget.tokens is not None and limits and limits.tokens_per_window:
        fractions.append(min(1.0, budget.tokens / limits.tokens_per_window))
    if fractions:
        return (RANK_FRACTION, min(fractions))
    if budget.tokens is not None:
        return (RANK_RAW_TOKENS, float(budget.tokens))
    if budget.requests is not None:
        return (RANK_RAW_REQUESTS, float(budget.requests))
    return (RANK_UNLIMITED, 0.0)


def _last_used(ledger: Ledger, model: Model) -> float:
    usage = ledger.models.get(model.id)
    return usage.updated_at or 0.0 if usage else 0.0


def pick(models: Sequence[Model], size_tokens: int, ledger: Ledger, now: float) -> tuple[Model | None, str]:
    if not models:
        return None, SKIP_NO_MODELS
    fitting = [m for m in models if m.context_tokens is None or size_tokens <= m.context_tokens]
    if not fitting:
        return None, SKIP_NONE_FIT
    budgets = [(m, remaining(ledger, m, now)) for m in fitting]
    usable = [(m, budget) for m, budget in budgets if budget.usable]
    if not usable:
        return None, SKIP_NO_BUDGET
    # Free models with equal budgets take turns. Local ones do not: each switch would load another model into memory.
    best = max(usable, key=lambda pair: (
        _rank(*pair), -_last_used(ledger, pair[0]) if pair[0].tier == FREE_TIER else 0.0))
    return best[0], ""


def _describe(rule: Rule, skipped: Sequence[tuple[str, str]]) -> str:
    text = f"rule {rule.id}"
    if skipped:
        text += "; skipped " + ", ".join(f"{tier} ({why})" for tier, why in skipped)
    return text


def route(
    task_type: str,
    size_tokens: int,
    catalog: Sequence[Model],
    rules: Sequence[Rule],
    ledger: Ledger,
    now: float,
    min_tier: str | None = None,
    free_allowed: bool = True,
    prompt_tokens: int = 0,
) -> Decision:
    """``free_allowed`` is whether the caller may send this task to a free model (see free_tier.is_allowed).

    ``prompt_tokens`` is what the prompt itself may need. A local model must have room for it too, because a local
    server may cut a prompt that is too long without saying so."""
    if task_type not in TASK_TYPES:
        raise RouteError(f"unknown task type {task_type!r}; expected one of {list(TASK_TYPES)}")
    if isinstance(size_tokens, bool) or not isinstance(size_tokens, int) or size_tokens < 0:
        raise RouteError("size must be a non-negative integer")
    if min_tier is not None and min_tier not in TIERS:
        raise RouteError(f"unknown tier {min_tier!r}; expected one of {list(TIERS)}")
    rule = _match_rule(task_type, size_tokens, rules)
    floor = max(TIERS.index(rule.min_tier), TIERS.index(min_tier) if min_tier else 0)
    skipped: list[tuple[str, str]] = []
    for tier in TIERS[floor:]:
        models = [m for m in catalog if m.tier == tier]
        if tier == FREE_TIER and models and not free_allowed:
            skipped.append((tier, SKIP_NOT_ALLOWED))
            continue
        needed = max(size_tokens, prompt_tokens) if tier == LOCAL_TIER else size_tokens
        chosen, why = pick(models, needed, ledger, now)
        if chosen is not None:
            return Decision(tier, chosen.id, _describe(rule, skipped), tuple(skipped))
        skipped.append((tier, why))
    raise NoRoute(f"{_describe(rule, skipped)}; no tier has a usable model", tuple(skipped))
