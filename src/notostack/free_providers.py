"""The providers with a free API that `notostack keys` sets up: links, limits and what they do with your data."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from notostack import gateway
from notostack.catalog import CatalogError, parse_models, read_data

PROVIDERS_FILENAME = "free_providers.json"
FIELDS = frozenset({"secret", "label", "key_url", "limits_note", "data_note"})


@dataclass(frozen=True)
class FreeProvider:
    secret: str
    label: str
    key_url: str
    limits_note: str
    data_note: str
    models: tuple[dict[str, Any], ...]
    # How free_models.py finds more: list_url, chat_url, prefix (LiteLLM's name for the provider) and free: "all",
    # "priced" (the list has prices) or the names of the free models; "effort", where models take a field for how long they
    # think. None: this provider is not checked.
    check: dict[str, Any] | None = None
    is_scarce: bool = False  # few requests a day: an agent uses them up in one task, so the others come first


def load_free_providers(home: Path) -> tuple[FreeProvider, ...]:
    text, source = read_data(home, PROVIDERS_FILENAME)
    try:
        entries = json.loads(text)
        providers = tuple(
            FreeProvider(**{name: entry[name] for name in FIELDS}, models=tuple(entry.get("models") or [entry["model"]]),
                         check=entry.get("check"), is_scarce=entry.get("is_scarce", False))
            for entry in entries)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise CatalogError(f"{source}: not a list of free providers: {exc!r}") from None
    owners = [provider.secret for provider in providers for _ in provider.models]
    models = parse_models(json.dumps([model for provider in providers for model in provider.models]), source)
    for secret, model in zip(owners, models):
        if (model.tier, model.provider, model.secret) != ("free", gateway.TOOL, secret):
            raise CatalogError(f"{source}: {model.id!r} must be a free model of the gateway that uses its own secret")
    return providers
