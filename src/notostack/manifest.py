import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from notostack.fileio import atomic_write_text, file_lock
from notostack.markers import is_valid_block_id
from notostack.paths import MANIFEST_FILENAME

SCHEMA_VERSION = 1
PINNED_VERSION_PATTERN = re.compile(r"[0-9][0-9A-Za-z.+!-]*")
MANIFEST_INDENT = 2
MANIFEST_FIELDS = frozenset({"schema_version", "tools"})
MANIFEST_OPTIONAL_FIELDS = frozenset({"secrets", "hooks", "blocks"})
SECRET_FIELDS = frozenset({"name", "backend"})
HOOK_FIELDS = frozenset({"path", "event", "group", "created"})
# What notostack created to hold a hook group, outermost first. Uninstall removes only these when empty.
HOOK_CREATED = ("file", "hooks_key", "event", "none")
BLOCK_FIELDS = frozenset({"path", "block_id", "created_file"})
LOCK_SUFFIX = ".lock"
TOOL_FIELDS = frozenset(
    {"tool", "pinned_version", "license", "consent", "files_touched", "marked_blocks", "json_keys"}
)


class ManifestError(ValueError):
    pass


@dataclass(frozen=True)
class Consent:
    accepted: bool
    timestamp: str | None


@dataclass(frozen=True)
class MarkedBlock:
    path: str
    block_id: str


@dataclass(frozen=True)
class JsonKey:
    path: str
    key: str


@dataclass(frozen=True)
class ToolEntry:
    tool: str
    pinned_version: str
    license: str
    consent: Consent
    files_touched: tuple[str, ...]
    marked_blocks: tuple[MarkedBlock, ...]
    json_keys: tuple[JsonKey, ...]


@dataclass(frozen=True)
class SecretEntry:
    """A secret notostack stored: its name and the keyring backend holding it. Never the value."""

    name: str
    backend: str


@dataclass(frozen=True)
class HookEntry:
    """A hook group notostack added to a Claude Code settings file. Removed by exact match."""

    path: str
    event: str
    group: dict[str, Any]
    created: str  # one of HOOK_CREATED


def hook_module(group: Mapping[str, Any]) -> str | None:
    """The part of notostack that the group runs: `python -I -m MODULE`. It tells two hooks for one event apart."""
    try:
        args = group["hooks"][0]["args"]
        return args[args.index("-m") + 1]
    except (LookupError, TypeError, ValueError, AttributeError):
        return None


@dataclass(frozen=True)
class OwnedBlock:
    """A marked block notostack itself owns (not a tool's), such as the CLAUDE.md routing advice."""

    path: str
    block_id: str
    created_file: bool


@dataclass(frozen=True)
class Manifest:
    schema_version: int
    tools: tuple[ToolEntry, ...]
    secrets: tuple[SecretEntry, ...] = ()
    hooks: tuple[HookEntry, ...] = ()
    blocks: tuple[OwnedBlock, ...] = ()


def empty_manifest() -> Manifest:
    return Manifest(schema_version=SCHEMA_VERSION, tools=())


def _mapping(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ManifestError(f"{where} must be an object")
    return value


def _check_fields(
    data: dict[str, Any], expected: frozenset[str], where: str, optional: frozenset[str] = frozenset()
) -> None:
    missing = expected - data.keys()
    unknown = data.keys() - expected - optional
    if missing:
        raise ManifestError(f"{where} is missing fields: {sorted(missing)}")
    if unknown:
        raise ManifestError(f"{where} has unknown fields: {sorted(unknown)}")


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"{where} must be a non-empty string")
    return value


def _unique_texts(value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ManifestError(f"{where} must be a list")
    items = tuple(_text(item, f"{where}[]") for item in value)
    if len(set(items)) != len(items):
        raise ManifestError(f"{where} contains duplicates")
    return items


def _list_of(value: Any, where: str, parse: Any) -> tuple[Any, ...]:
    if not isinstance(value, list):
        raise ManifestError(f"{where} must be a list")
    return tuple(parse(item) for item in value)


def _parse_consent(value: Any) -> Consent:
    data = _mapping(value, "consent")
    _check_fields(data, frozenset({"accepted", "timestamp"}), "consent")
    accepted, timestamp = data["accepted"], data["timestamp"]
    if not isinstance(accepted, bool):
        raise ManifestError("consent.accepted must be a boolean")
    if not accepted:
        if timestamp is not None:
            raise ManifestError("consent.timestamp must be null when not accepted")
        return Consent(accepted=False, timestamp=None)
    if not isinstance(timestamp, str):
        raise ManifestError("consent.timestamp must be a string when accepted")
    try:
        parsed = datetime.fromisoformat(timestamp)
    except ValueError as exc:
        raise ManifestError("consent.timestamp must be ISO 8601") from exc
    if parsed.tzinfo is None:
        raise ManifestError("consent.timestamp must include a UTC offset")
    return Consent(accepted=True, timestamp=timestamp)


def _parse_marked_block(value: Any) -> MarkedBlock:
    data = _mapping(value, "marked_blocks[]")
    _check_fields(data, frozenset({"path", "block_id"}), "marked_blocks[]")
    block_id = _text(data["block_id"], "marked_blocks[].block_id")
    if not is_valid_block_id(block_id):
        raise ManifestError(f"invalid block_id {block_id!r}")
    return MarkedBlock(path=_text(data["path"], "marked_blocks[].path"), block_id=block_id)


def _parse_json_key(value: Any) -> JsonKey:
    data = _mapping(value, "json_keys[]")
    _check_fields(data, frozenset({"path", "key"}), "json_keys[]")
    return JsonKey(path=_text(data["path"], "json_keys[].path"), key=_text(data["key"], "json_keys[].key"))


def _parse_tool(value: Any) -> ToolEntry:
    data = _mapping(value, "tools[]")
    _check_fields(data, TOOL_FIELDS, "tools[]")
    pinned_version = _text(data["pinned_version"], "tools[].pinned_version")
    if PINNED_VERSION_PATTERN.fullmatch(pinned_version) is None:
        raise ManifestError(f"pinned_version must be an exact version, got {pinned_version!r}")
    files = _unique_texts(data["files_touched"], "tools[].files_touched")
    marked_blocks = _list_of(data["marked_blocks"], "tools[].marked_blocks", _parse_marked_block)
    json_keys = _list_of(data["json_keys"], "tools[].json_keys", _parse_json_key)
    if len({(block.path, block.block_id) for block in marked_blocks}) != len(marked_blocks):
        raise ManifestError("marked_blocks contains duplicates")
    if len({(entry.path, entry.key) for entry in json_keys}) != len(json_keys):
        raise ManifestError("json_keys contains duplicates")
    referenced = {block.path for block in marked_blocks} | {entry.path for entry in json_keys}
    if not referenced <= set(files):
        raise ManifestError(f"paths used but not in files_touched: {sorted(referenced - set(files))}")
    return ToolEntry(
        tool=_text(data["tool"], "tools[].tool"),
        pinned_version=pinned_version,
        license=_text(data["license"], "tools[].license"),
        consent=_parse_consent(data["consent"]),
        files_touched=files,
        marked_blocks=marked_blocks,
        json_keys=json_keys,
    )


def _parse_secret(value: Any) -> SecretEntry:
    data = _mapping(value, "secrets[]")
    _check_fields(data, SECRET_FIELDS, "secrets[]")
    return SecretEntry(name=_text(data["name"], "secrets[].name"), backend=_text(data["backend"], "secrets[].backend"))


def _parse_hook(value: Any) -> HookEntry:
    data = _mapping(value, "hooks[]")
    _check_fields(data, HOOK_FIELDS, "hooks[]")
    if data["created"] not in HOOK_CREATED:
        raise ManifestError(f"hooks[].created must be one of {list(HOOK_CREATED)}")
    return HookEntry(
        path=_text(data["path"], "hooks[].path"),
        event=_text(data["event"], "hooks[].event"),
        group=_mapping(data["group"], "hooks[].group"),
        created=data["created"],
    )


def _parse_block(value: Any) -> OwnedBlock:
    data = _mapping(value, "blocks[]")
    _check_fields(data, BLOCK_FIELDS, "blocks[]")
    block_id = _text(data["block_id"], "blocks[].block_id")
    if not is_valid_block_id(block_id):
        raise ManifestError(f"invalid block_id {block_id!r}")
    if not isinstance(data["created_file"], bool):
        raise ManifestError("blocks[].created_file must be a boolean")
    return OwnedBlock(path=_text(data["path"], "blocks[].path"), block_id=block_id, created_file=data["created_file"])


def manifest_from_dict(data: Any) -> Manifest:
    top = _mapping(data, "manifest")
    _check_fields(top, MANIFEST_FIELDS, "manifest", MANIFEST_OPTIONAL_FIELDS)
    schema_version = top["schema_version"]
    if type(schema_version) is not int or schema_version != SCHEMA_VERSION:
        raise ManifestError(f"schema_version must be {SCHEMA_VERSION}, got {schema_version!r}")
    tools = _list_of(top["tools"], "tools", _parse_tool)
    if len({(entry.tool, entry.pinned_version) for entry in tools}) != len(tools):
        raise ManifestError("tools contains duplicate tool and version entries")
    secrets = _list_of(top.get("secrets", []), "secrets", _parse_secret)
    if len({entry.name for entry in secrets}) != len(secrets):
        raise ManifestError("secrets contains duplicate names")
    hooks = _list_of(top.get("hooks", []), "hooks", _parse_hook)
    if len({(entry.path, entry.event, hook_module(entry.group)) for entry in hooks}) != len(hooks):
        raise ManifestError("hooks contains two groups for one file, event and hook")
    blocks = _list_of(top.get("blocks", []), "blocks", _parse_block)
    if len({(entry.path, entry.block_id) for entry in blocks}) != len(blocks):
        raise ManifestError("blocks contains duplicates")
    return Manifest(schema_version=schema_version, tools=tools, secrets=secrets, hooks=hooks, blocks=blocks)


def manifest_to_dict(manifest: Manifest) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schema_version": manifest.schema_version,
        "tools": [_tool_to_dict(entry) for entry in manifest.tools],
    }
    if manifest.secrets:
        # Written only when present, so manifests without secrets keep the v0.1 shape.
        data["secrets"] = [{"name": entry.name, "backend": entry.backend} for entry in manifest.secrets]
    if manifest.hooks:
        data["hooks"] = [
            {"path": e.path, "event": e.event, "group": e.group, "created": e.created} for e in manifest.hooks
        ]
    if manifest.blocks:
        data["blocks"] = [
            {"path": b.path, "block_id": b.block_id, "created_file": b.created_file} for b in manifest.blocks
        ]
    return data


def _tool_to_dict(entry: ToolEntry) -> dict[str, Any]:
    return {
        "tool": entry.tool,
        "pinned_version": entry.pinned_version,
        "license": entry.license,
        "consent": {"accepted": entry.consent.accepted, "timestamp": entry.consent.timestamp},
        "files_touched": list(entry.files_touched),
        "marked_blocks": [{"path": b.path, "block_id": b.block_id} for b in entry.marked_blocks],
        "json_keys": [{"path": k.path, "key": k.key} for k in entry.json_keys],
    }


def load_manifest(text: str) -> Manifest:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ManifestError(f"manifest is not valid JSON: {exc}") from exc
    return manifest_from_dict(data)


def dump_manifest(manifest: Manifest) -> str:
    data = manifest_to_dict(manifest)
    manifest_from_dict(data)
    return json.dumps(data, indent=MANIFEST_INDENT, ensure_ascii=False) + "\n"


def read_manifest(home: Path) -> Manifest:
    """The manifest at <home>/manifest.json, or an empty one when the file does not exist."""
    try:
        text = (home / MANIFEST_FILENAME).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return empty_manifest()
    return load_manifest(text)


def update_manifest(home: Path, change: Callable[[Manifest], Manifest]) -> Manifest:
    """Read, change and atomically write the manifest under a cross-process lock."""
    path = home / MANIFEST_FILENAME
    with file_lock(path.with_name(path.name + LOCK_SUFFIX)):
        updated = change(read_manifest(home))
        atomic_write_text(path, dump_manifest(updated))
    return updated
