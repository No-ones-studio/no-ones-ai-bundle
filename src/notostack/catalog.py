import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from importlib.resources import files
from pathlib import Path
from typing import Any

from notostack.settings import BY_TASK, SettingsError, read

TIERS = ("local", "free", "haiku", "sonnet", "opus")
TASK_TYPES = ("trivial", "explain", "edit", "debug", "review", "refactor", "design")
CLAUDE_TIERS = ("haiku", "sonnet", "opus")
LOCAL_TIER = "local"
# Local: a cold load plus 4,000 tokens of output took about 66 s on a 12 GB GPU; a stuck model must not hold `run`
# for minutes. Too short would turn a free answer into a paid one (DECISIONS gc).
LOCAL_TIMEOUT_SECONDS = 120
TIMEOUT_SECONDS = 300
RULES_SECTIONS = frozenset({"rules", "subagents"})
# Catch-all key that rules.json files before v0.9.7 had to have. Accepted and ignored: an unnamed type is not routed.
OTHER_SUBAGENTS = "*"
MODELS_FILENAME = "models.json"
FOUND_FILENAME = "found_models.json"  # what `notostack models --check` found (free_models.py)
RULES_FILENAME = "rules.json"
MODEL_FIELDS = frozenset({"id", "tier", "provider", "context_tokens", "limits", "upstream", "secret", "timeout_seconds", "effort", "server"})
SERVER = re.compile(r"(ollama|openai):(\d{1,5})")
EFFORTS = ("none", "low", "medium", "high")
MODEL_REQUIRED = frozenset({"id", "tier", "provider"})
LIMIT_FIELDS = frozenset({"requests_per_window", "tokens_per_window", "window_seconds"})
RULE_FIELDS = frozenset({"id", "task_type", "max_size_tokens", "min_tier"})
RULE_REQUIRED = frozenset({"id", "task_type", "min_tier"})

Warn = Callable[[str], None]


class CatalogError(ValueError):
    pass


@dataclass(frozen=True)
class Limits:
    requests_per_window: int | None
    tokens_per_window: int | None
    window_seconds: int | None


@dataclass(frozen=True)
class Model:
    id: str
    tier: str
    provider: str
    context_tokens: int | None
    limits: Limits | None
    # Gateway only: the model name upstream (LiteLLM form for free APIs) and the secret holding its API key.
    upstream: str | None = None
    secret: str | None = None
    timeout_seconds: int | None = None
    effort: str | None = None  # gateway only: how long it thinks before it answers; None leaves that to the provider
    server: str | None = None  # gateway only: the local program that has it, "ollama:PORT" or "openai:PORT"; None: the one of the settings

    @property
    def local_port(self) -> int | None:
        return int(self.server.partition(":")[2]) if self.server else None

    @property
    def timeout(self) -> int:
        """Seconds to wait for an answer."""
        if self.timeout_seconds is not None:
            return self.timeout_seconds
        return LOCAL_TIMEOUT_SECONDS if self.tier == LOCAL_TIER else TIMEOUT_SECONDS


@dataclass(frozen=True)
class Rule:
    id: str
    task_type: str
    max_size_tokens: int | None
    min_tier: str


def _int(value: Any, where: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise CatalogError(f"{where} must be an integer >= {minimum}")
    return value


def _optional_int(entry: dict[str, Any], key: str, where: str, minimum: int) -> int | None:
    if key not in entry:
        return None
    return _int(entry[key], f"{where}.{key}", minimum)


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(f"{where} must be a non-empty string")
    return value


def _check_fields(entry: Any, allowed: frozenset[str], required: frozenset[str], where: str) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise CatalogError(f"{where} must be an object")
    missing = required - entry.keys()
    unknown = entry.keys() - allowed
    if missing:
        raise CatalogError(f"{where} is missing fields: {sorted(missing)}")
    if unknown:
        raise CatalogError(f"{where} has unknown fields: {sorted(unknown)}")
    return entry


def _parse_limits(value: Any, where: str) -> Limits:
    entry = _check_fields(value, LIMIT_FIELDS, frozenset(), where)
    limits = Limits(
        requests_per_window=_optional_int(entry, "requests_per_window", where, 1),
        tokens_per_window=_optional_int(entry, "tokens_per_window", where, 1),
        window_seconds=_optional_int(entry, "window_seconds", where, 1),
    )
    counted = limits.requests_per_window is not None or limits.tokens_per_window is not None
    if counted and limits.window_seconds is None:
        raise CatalogError(f"{where} needs window_seconds when a per-window limit is set")
    return limits


def _parse_model(value: Any, index: int) -> Model:
    where = f"model {index}"
    entry = _check_fields(value, MODEL_FIELDS, MODEL_REQUIRED, where)
    tier = _text(entry["tier"], f"{where}.tier")
    if tier not in TIERS:
        raise CatalogError(f"{where}.tier must be one of {list(TIERS)}, got {tier!r}")
    if entry.get("effort", "low") not in EFFORTS:
        raise CatalogError(f"{where}.effort must be one of {list(EFFORTS)}")
    if "server" in entry and (tier != LOCAL_TIER or not SERVER.fullmatch(_text(entry["server"], f"{where}.server"))):
        raise CatalogError(f"{where}.server must be ollama:PORT or openai:PORT, for a local model")
    limits = _parse_limits(entry["limits"], f"{where}.limits") if "limits" in entry else None
    return Model(
        id=_text(entry["id"], f"{where}.id"),
        tier=tier,
        provider=_text(entry["provider"], f"{where}.provider"),
        context_tokens=_optional_int(entry, "context_tokens", where, 1),
        limits=limits,
        upstream=_text(entry["upstream"], f"{where}.upstream") if "upstream" in entry else None,
        secret=_text(entry["secret"], f"{where}.secret") if "secret" in entry else None,
        timeout_seconds=_optional_int(entry, "timeout_seconds", where, 1),
        effort=entry.get("effort"),
        server=entry.get("server"),
    )


def _parse_rule(value: Any, index: int) -> Rule:
    where = f"rule {index}"
    entry = _check_fields(value, RULE_FIELDS, RULE_REQUIRED, where)
    task_type = _text(entry["task_type"], f"{where}.task_type")
    if task_type not in TASK_TYPES:
        raise CatalogError(f"{where}.task_type must be one of {list(TASK_TYPES)}, got {task_type!r}")
    min_tier = _text(entry["min_tier"], f"{where}.min_tier")
    if min_tier not in TIERS:
        raise CatalogError(f"{where}.min_tier must be one of {list(TIERS)}, got {min_tier!r}")
    return Rule(
        id=_text(entry["id"], f"{where}.id"),
        task_type=task_type,
        max_size_tokens=_optional_int(entry, "max_size_tokens", where, 0),
        min_tier=min_tier,
    )


def _load_json(text: str, source: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise CatalogError(f"{source}: invalid JSON: {exc}") from exc


def _parse_list(text: str, source: str) -> list[Any]:
    data = _load_json(text, source)
    if not isinstance(data, list):
        raise CatalogError(f"{source}: top level must be a list")
    return data


def _reject_duplicate_ids(ids: list[str], source: str) -> None:
    seen: set[str] = set()
    for item in ids:
        if item in seen:
            raise CatalogError(f"{source}: duplicate id {item!r}")
        seen.add(item)


def parse_models(text: str, source: str = MODELS_FILENAME) -> tuple[Model, ...]:
    entries = _parse_list(text, source)
    if not entries:
        raise CatalogError(f"{source}: catalog must not be empty")
    try:
        models = tuple(_parse_model(entry, index) for index, entry in enumerate(entries))
    except CatalogError as exc:
        raise CatalogError(f"{source}: {exc}") from exc
    _reject_duplicate_ids([model.id for model in models], source)
    return models


def _rules_sections(text: str, source: str) -> tuple[list[Any], Any]:
    """rules.json is {"rules": [...], "subagents": {...}}. Without ``subagents``, or as a bare list
    (v0.1 to v0.4), it is rules only."""
    data = _load_json(text, source)
    if isinstance(data, list):
        return data, None
    if not isinstance(data, dict) or "rules" not in data or data.keys() - RULES_SECTIONS:
        raise CatalogError(f"{source}: top level must be a list of rules or an object with rules and maybe subagents")
    if not isinstance(data["rules"], list):
        raise CatalogError(f"{source}: rules must be a list")
    if "subagents" not in data:
        return data["rules"], None
    if not isinstance(data["subagents"], dict):
        raise CatalogError(f"{source}: subagents must be an object")
    return data["rules"], data["subagents"]


def parse_subagents(text: str, source: str = RULES_FILENAME) -> dict[str, str] | None:
    """The subagent type to task type table, or None when the file has none."""
    table = _rules_sections(text, source)[1]
    if table is None:
        return None
    for name, task_type in table.items():
        if task_type not in TASK_TYPES:
            raise CatalogError(f"{source}: subagents.{name} must be one of {list(TASK_TYPES)}, got {task_type!r}")
    return {name: task_type for name, task_type in table.items() if name != OTHER_SUBAGENTS}


def parse_rules(text: str, warn: Warn, source: str = RULES_FILENAME) -> tuple[Rule, ...]:
    entries = _rules_sections(text, source)[0]
    try:
        rules = tuple(_parse_rule(entry, index) for index, entry in enumerate(entries))
    except CatalogError as exc:
        raise CatalogError(f"{source}: {exc}") from exc
    _reject_duplicate_ids([rule.id for rule in rules], source)
    unbounded = {rule.task_type for rule in rules if rule.max_size_tokens is None}
    for task_type in TASK_TYPES:
        if task_type not in unbounded:
            warn(f"{source}: task type {task_type!r} has no rule without max_size_tokens; large sizes will not route")
    return rules


def read_data(home: Path, filename: str) -> tuple[str, str]:
    override = home / filename
    try:
        if override.exists():
            return override.read_text(encoding="utf-8-sig"), str(override)
        shipped = files("notostack").joinpath("data", filename)
        return shipped.read_text(encoding="utf-8"), f"shipped {filename}"
    except (OSError, UnicodeDecodeError) as exc:
        raise CatalogError(f"cannot read {filename}: {exc}") from exc


def load_models(home: Path) -> tuple[Model, ...]:
    """The user's models, after them the local one of the settings and the free ones that the last check found usable,
    without the ones the user wants to skip."""
    text, source = read_data(home, MODELS_FILENAME)
    models = parse_models(text, source)
    try:
        settings = read(home)
    except SettingsError as exc:
        raise CatalogError(str(exc)) from None
    ids, upstreams = {model.id for model in models}, {model.upstream or model.id for model in models}
    more = (*_local_model(settings), *_found_models(home, settings["thinking"]))
    return tuple(m for m in (*models, *(m for m in more if m.id not in ids and m.upstream not in upstreams))
                 if m.id not in settings["skip-models"])


def _local_model(settings: Mapping[str, Any]) -> tuple[Model, ...]:
    name = settings["local-model"]
    return (Model(id=name, tier=LOCAL_TIER, provider="litellm", context_tokens=settings["local-context"], limits=None,
                  upstream=name),) if name else ()


def billions(name: str) -> float | None:
    """How many billion parameters the model has, if its name says so (`70b`; the largest of several)."""
    sizes = [float(size) for size in re.findall(r"(?<![\w.])e?(\d+(?:\.\d+)?)b(?![a-z0-9])", name.lower())]
    return max(sizes, default=None)


def is_light(name: str) -> bool:
    """The quick edition of a larger model, as its maker names it. In our trials such models lost the thread as leaders."""
    return re.search(r"(?<![a-z])(flash|mini|nano|lite|small|tiny)(?![a-z])", name.lower()) is not None


def is_small(name: str) -> bool:
    """Under 8 billion parameters, as far as the name says so. Such a model can pass a short test and still not lead."""
    size = billions(name)
    return size is not None and size < 8


def _found_models(home: Path, thinking: str) -> tuple[Model, ...]:
    """``thinking`` is the setting of that name; it counts for the models that the check found to know such a field."""
    usable = [entry["model"] for entry in read_found(home).get("models", ()) if entry["is_usable"]]
    try:
        models = parse_models(json.dumps(usable), FOUND_FILENAME) if usable else ()
        effort = "low" if thinking == BY_TASK else thinking if thinking in EFFORTS else None  # by task: unless the request says more
        return tuple(replace(m, effort=effort) if m.effort else m for m in models)
    except CatalogError:  # notostack's own file; the next check writes it again
        return ()


def read_found(home: Path) -> dict[str, Any]:
    """The last check: {"checked_at": time, "providers": [...], "models": [{"model", "is_usable", "tools", "score", "seconds", "status"}]};
    a local model has its real "name" too;
    empty without one."""
    try:
        data = json.loads((home / FOUND_FILENAME).read_text(encoding="utf-8"))
        is_whole = all(entry["model"].keys() >= MODEL_REQUIRED and "is_usable" in entry for entry in data["models"])
        is_whole = is_whole and isinstance(data["checked_at"], (int, float)) and isinstance(data["providers"], list)
        return data if is_whole else {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def load_rules(home: Path, warn: Warn) -> tuple[Rule, ...]:
    text, source = read_data(home, RULES_FILENAME)
    return parse_rules(text, warn, source)


def load_subagents(home: Path) -> dict[str, str]:
    """From <home>/rules.json, or the shipped table when that file has none."""
    text, source = read_data(home, RULES_FILENAME)
    table = parse_subagents(text, source)
    if table is None:
        table = parse_subagents(files("notostack").joinpath("data", RULES_FILENAME).read_text(encoding="utf-8"))
    return table
