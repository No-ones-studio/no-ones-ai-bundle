"""Install notostack's hook groups in Claude Code's settings; remove them exactly.

Hooks must live inside Claude Code's own ``hooks`` key, so the ``_notostack`` owned-key scheme
cannot hold them. Instead the manifest records the exact group added and what had to be created
for it (the file, the ``hooks`` key or the event array). Uninstall removes groups equal to the
recorded one, wherever they moved, and deletes a container only when notostack created it and it
is empty. The CLAUDE.md advice block belongs to ``shared_rules``.
"""

import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from notostack import handover
from notostack.hook_handler import (
    EVENT, HANDOVER_MODULE, HOME_FLAG, MODULE, PROMPT_EVENT, SORTING_MODULE, SORTING_TIMEOUT_SECONDS, VAULT_EVENTS,
    VAULT_MODULE, matcher,
)
from notostack.jsonkey import JsonKeyError, parse_object, serialize_like
from notostack.manifest import HOOK_CREATED, HookEntry, Manifest, hook_module, update_manifest
from notostack.textfile import write_user_file

CLAUDE_DIRNAME = ".claude"
SETTINGS_FILENAME = "settings.json"
HOOK_TIMEOUT_SECONDS = 10
NEW_SETTINGS_TEXT = "{\n}\n"  # a created settings.json gets two-space indent and a final newline
REMOVABLE_EVENT = frozenset(HOOK_CREATED[:3])  # file, hooks_key, event
REMOVABLE_HOOKS_KEY = frozenset(HOOK_CREATED[:2])  # file, hooks_key


# Each hook by its module: the event, the tools (none for an event without a matcher) and the time limit.
HOOKS = {
    MODULE: (EVENT, matcher(), HOOK_TIMEOUT_SECONDS),
    SORTING_MODULE: (PROMPT_EVENT, None, SORTING_TIMEOUT_SECONDS),
    HANDOVER_MODULE: (EVENT, "|".join((*handover.EDITS, *handover.SHELLS, *handover.AGENTS)), HOOK_TIMEOUT_SECONDS),
    VAULT_MODULE: (VAULT_EVENTS[0], None, HOOK_TIMEOUT_SECONDS),  # and the other event, which `install` is told
}


class HooksError(Exception):
    pass


def claude_dir() -> Path:
    return Path.home() / CLAUDE_DIRNAME


def missing_claude_message(claude: Path) -> str:
    return (f"{claude} not found: is Claude Code installed? If it is, start `claude` once to create the directory, "
            "then run `notostack install` again")


def hook_group(home: Path, python: str = sys.executable, module: str = MODULE) -> dict[str, Any]:
    _, tools, seconds = HOOKS[module]
    # Exec form (command plus args): no shell, so paths with spaces need no quoting on any OS.
    return {
        **({"matcher": tools} if tools else {}),
        "hooks": [{
            "type": "command",
            "command": python,
            # -I: Claude Code runs the hook in the project, and without it Python would import from there first.
            "args": ["-I", "-m", module, HOME_FLAG, str(home)],
            "timeout": seconds,
        }],
    }


def recorded(manifest: Manifest, settings: Path, module: str, event: str) -> HookEntry | None:
    """The group of this hook that an earlier install added to the file."""
    return next((h for h in manifest.hooks if (h.path, h.event, hook_module(h.group)) == (str(settings), event, module)), None)


def _event_groups(data: dict[str, Any], event: str) -> list[Any] | None:
    hooks = data.get("hooks")
    if hooks is None:
        return None
    if not isinstance(hooks, dict):
        raise HooksError("settings: \"hooks\" must be an object")
    groups = hooks.get(event)
    if groups is not None and not isinstance(groups, list):
        raise HooksError(f"settings: \"hooks.{event}\" must be a list")
    return groups


def add_group(data: dict[str, Any], event: str, group: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """New settings data with the group appended, and the outermost thing created to hold it."""
    groups = _event_groups(data, event)
    if "hooks" not in data:
        return {**data, "hooks": {event: [group]}}, "hooks_key"
    if groups is None:
        return {**data, "hooks": {**data["hooks"], event: [group]}}, "event"
    return {**data, "hooks": {**data["hooks"], event: [*groups, group]}}, "none"


def remove_group(data: dict[str, Any], entry: HookEntry) -> tuple[dict[str, Any], bool]:
    """New settings data without groups equal to the recorded one, and whether one was found."""
    groups = _event_groups(data, entry.event)
    if groups is None:
        return data, False
    kept = [group for group in groups if group != entry.group]
    hooks = {**data["hooks"], entry.event: kept}
    if not kept and entry.created in REMOVABLE_EVENT:
        hooks = {key: value for key, value in hooks.items() if key != entry.event}
    if not hooks and entry.created in REMOVABLE_HOOKS_KEY:
        return {key: value for key, value in data.items() if key != "hooks"}, len(kept) != len(groups)
    return {**data, "hooks": hooks}, len(kept) != len(groups)


def _read_settings(path: Path) -> tuple[str, dict[str, Any]]:
    text = path.read_bytes().decode("utf-8") if path.exists() else NEW_SETTINGS_TEXT
    try:
        return text, parse_object(text)
    except JsonKeyError as exc:
        raise HooksError(f"{path}: {exc}") from exc


def _write_if_changed(path: Path, original: str, updated: str, existed: bool) -> None:
    if updated != original or not existed:
        write_user_file(path, updated)


def plan_hook(
    path: Path, group: dict[str, Any], previous: HookEntry | None, event: str = EVENT,
) -> tuple[str, str, str]:
    """The settings text before and after installing the group, and what had to be created for it."""
    original, data = _read_settings(path)
    if previous is not None and previous.group == group and (_event_groups(data, event) or []).count(group) == 1:
        return original, original, previous.created  # up to date: adding it again would only move it to the end
    if previous is not None:
        data, _ = remove_group(data, previous)
    if previous is None and group in (_event_groups(data, event) or []):
        return original, original, "none"  # already there (manifest lost): adopt it, add nothing
    data, created = add_group(data, event, group)
    if not path.exists() or (previous is not None and previous.created == "file"):
        created = "file"
    return original, serialize_like(data, original), created


def _install_hook(path: Path, group: dict[str, Any], previous: HookEntry | None, event: str) -> HookEntry:
    existed = path.exists()
    original, updated, created = plan_hook(path, group, previous, event)
    _write_if_changed(path, original, updated, existed)
    return HookEntry(path=str(path), event=event, group=group, created=created)


def plan_removal(entry: HookEntry) -> tuple[str, str | None, bool]:
    """The settings text before and after uninstall (None: the file goes), and whether the group was found."""
    original, data = _read_settings(Path(entry.path))
    data, found = remove_group(data, entry)
    return original, None if entry.created == "file" and not data else serialize_like(data, original), found


def _uninstall_hook(entry: HookEntry) -> bool:
    path = Path(entry.path)
    if not path.exists():
        return False
    original, updated, found = plan_removal(entry)
    if updated is None:
        path.unlink()
    else:
        _write_if_changed(path, original, updated, existed=True)
    return found


def install(
    home: Path, claude: Path | None = None, python: str = sys.executable, module: str = MODULE, event: str | None = None,
) -> None:
    """Add (or refresh) the group of one hook in <claude>/settings.json. The CLAUDE.md block is shared_rules'."""
    claude = claude_dir() if claude is None else claude
    if not claude.is_dir():
        raise HooksError(missing_claude_message(claude))
    settings = claude / SETTINGS_FILENAME
    group, event = hook_group(home, python, module), event or HOOKS[module][0]

    def change(manifest: Manifest) -> Manifest:
        old = recorded(manifest, settings, module, event)
        hook = _install_hook(settings, group, old, event)
        # In its old place: uninstall goes backwards, so that the one that created the file is removed last.
        kept = tuple(hook if h is old else h for h in manifest.hooks)
        return replace(manifest, hooks=kept if old else (*kept, hook))

    update_manifest(home, change)


def uninstall(home: Path) -> list[str]:
    """Remove every recorded hook group. Returns warnings for groups no longer found."""
    warnings: list[str] = []

    def change(manifest: Manifest) -> Manifest:
        for entry in reversed(manifest.hooks):
            if not _uninstall_hook(entry):
                warnings.append(f"{entry.path}: notostack's {entry.event} hook group was not found (edited by hand?)")
        return replace(manifest, hooks=())

    update_manifest(home, change)
    return warnings
