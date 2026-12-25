"""The providers with a free API that `notostack keys` sets up: links, limits and what they do with your data."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from notostack import gateway
from notostack.catalog import CatalogError, parse_models, read_data

PROVIDERS_FILENAME = "free_providers.json"
FIELDS = frozenset({"secret", "label", "key_url", "limits_note", "data_note", "model"})


@dataclass(frozen=True)
class FreeProvider:
    secret: str
    label: str
    key_url: str
    limits_note: str
    data_note: str
    model: dict[str, Any]


def load_free_providers(home: Path) -> tuple[FreeProvider, ...]:
    text, source = read_data(home, PROVIDERS_FILENAME)
    try:
        entries = json.loads(text)
        providers = tuple(FreeProvider(**{name: entry[name] for name in FIELDS}) for entry in entries)
    except (ValueError, KeyError, TypeError) as exc:
        raise CatalogError(f"{source}: not a list of free providers: {exc!r}") from None
    models = parse_models(json.dumps([provider.model for provider in providers]), source)
    for provider, model in zip(providers, models):
        if (model.tier, model.provider, model.secret) != ("free", gateway.TOOL, provider.secret):
            raise CatalogError(f"{source}: {model.id!r} must be a free model of the gateway that uses its own secret")
    return providers
