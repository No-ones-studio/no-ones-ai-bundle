"""List prices for the cost estimates of ``notostack report``. Bundled as data/prices.json, USD per million tokens.

A transcript model id matches a price entry by exact id, or by that id followed by a date (``-20261201``)
or a bracket suffix (``[1m]``). The longest matching entry wins, so ``claude-opus-5-5`` never falls back to
``claude-opus-5``. Unknown ids have no price, and the report shows them as unknown instead of guessing.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files
from typing import Any

PRICES_FILENAME = "prices.json"
MILLION = 1_000_000
RATE_FIELDS = frozenset({"input", "cache_write_5m", "cache_write_1h", "cache_read", "output"})
TIER_LIMIT_FIELD = "up_to_prompt_tokens"
PROMPT_TIERS_FIELD = "prompt_tiers"
DATE_SUFFIX = re.compile(r"-[0-9]{8}")
BRACKET_SEPARATOR = "["


class PriceError(ValueError):
    pass


@dataclass(frozen=True)
class TokenCounts:
    """Token counts of one API response. Missing fields are zero."""

    input: int = 0
    output: int = 0
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    cache_read: int = 0

    @property
    def prompt_tokens(self) -> int:
        """Tokens of the request side, which decides the Haiku prompt tier."""
        return self.input + self.cache_read + self.cache_write_5m + self.cache_write_1h


@dataclass(frozen=True)
class Rates:
    input: float
    cache_write_5m: float
    cache_write_1h: float
    cache_read: float
    output: float


@dataclass(frozen=True)
class PriceTier:
    up_to_prompt_tokens: int | None  # None: no upper bound
    rates: Rates


@dataclass(frozen=True)
class Price:
    id: str
    tiers: tuple[PriceTier, ...]

    def rates_for(self, prompt_tokens: int) -> Rates:
        return next(
            tier.rates
            for tier in self.tiers
            if tier.up_to_prompt_tokens is None or prompt_tokens <= tier.up_to_prompt_tokens
        )


@dataclass(frozen=True)
class PriceTable:
    source: str
    as_of: str
    aliases: Mapping[str, str]
    models: Mapping[str, Price]


def _rates(entry: Any, where: str) -> Rates:
    if not isinstance(entry, dict) or set(entry) != RATE_FIELDS:
        raise PriceError(f"{where} needs exactly the rate fields {sorted(RATE_FIELDS)}")
    for name in RATE_FIELDS:
        value = entry[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise PriceError(f"{where}.{name} must be a non-negative number")
    return Rates(**{name: float(entry[name]) for name in RATE_FIELDS})


def _tier(entry: Any, where: str) -> PriceTier:
    if not isinstance(entry, dict):
        raise PriceError(f"{where} must be an object")
    limit = entry.get(TIER_LIMIT_FIELD)
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
        raise PriceError(f"{where}.{TIER_LIMIT_FIELD} must be a positive integer or null")
    rates = _rates({key: value for key, value in entry.items() if key != TIER_LIMIT_FIELD}, where)
    return PriceTier(up_to_prompt_tokens=limit, rates=rates)


def _price(model_id: str, entry: Any) -> Price:
    if not isinstance(entry, dict):
        raise PriceError(f"{model_id} must be an object")
    if PROMPT_TIERS_FIELD not in entry:
        return Price(model_id, (PriceTier(None, _rates(entry, model_id)),))
    raw_tiers = entry[PROMPT_TIERS_FIELD]
    if not isinstance(raw_tiers, list) or not raw_tiers:
        raise PriceError(f"{model_id}.{PROMPT_TIERS_FIELD} must be a non-empty list")
    tiers = tuple(_tier(raw, f"{model_id}.{PROMPT_TIERS_FIELD}[{index}]") for index, raw in enumerate(raw_tiers))
    if tiers[-1].up_to_prompt_tokens is not None:
        raise PriceError(f"{model_id}: the last prompt tier must have no upper bound")
    return Price(model_id, tiers)


def _text(document: dict[str, Any], key: str) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value:
        raise PriceError(f"{key} must be a non-empty string")
    return value


def parse_prices(text: str) -> PriceTable:
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PriceError(f"invalid JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise PriceError("the prices file must be a JSON object")
    raw_models, raw_aliases = document.get("models"), document.get("aliases")
    if not isinstance(raw_models, dict) or not isinstance(raw_aliases, dict):
        raise PriceError("models and aliases must be objects")
    models = {model_id: _price(model_id, entry) for model_id, entry in raw_models.items()}
    aliases = dict(raw_aliases)
    if any(not isinstance(target, str) or target not in models for target in aliases.values()):
        raise PriceError("every alias must point at a priced model")
    return PriceTable(source=_text(document, "source"), as_of=_text(document, "as_of"), aliases=aliases,
                      models=models)


@lru_cache(maxsize=1)
def load_prices() -> PriceTable:
    return parse_prices(files("notostack").joinpath("data", PRICES_FILENAME).read_text(encoding="utf-8"))


def _names_model(name: str, base: str) -> bool:
    if base == name:
        return True
    return base.startswith(name) and DATE_SUFFIX.fullmatch(base[len(name):]) is not None


def resolve_model(table: PriceTable, model_id: str) -> Price | None:
    """The price entry for a model id or alias, or None when no entry matches."""
    target = table.aliases.get(model_id, model_id)
    base = target.split(BRACKET_SEPARATOR, 1)[0]
    matches = [name for name in table.models if _names_model(name, base)]
    return table.models[max(matches, key=len)] if matches else None


def response_cost(table: PriceTable, model_id: str, counts: TokenCounts, prompt_tokens: int | None = None) -> float | None:
    """List-price cost in USD of one response, or None when the model has no price.

    ``prompt_tokens``: the size of the whole prompt, when the counts are only a part of it: a long one can have its own price.

    No tokens cost nothing, whatever the model: Claude Code writes its own error messages as "<synthetic>"."""
    if counts == TokenCounts():
        return 0.0
    price = resolve_model(table, model_id)
    if price is None:
        return None
    rates = price.rates_for(counts.prompt_tokens if prompt_tokens is None else prompt_tokens)
    spent = (
        counts.input * rates.input
        + counts.cache_write_5m * rates.cache_write_5m
        + counts.cache_write_1h * rates.cache_write_1h
        + counts.cache_read * rates.cache_read
        + counts.output * rates.output
    )
    return spent / MILLION
