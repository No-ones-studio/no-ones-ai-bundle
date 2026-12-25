"""Idle handoff: a note and a new session before an idle session's prompt cache expires.

Two Claude Code plugins, installed with `claude plugin` from a catalog notostack copies to
``<home>/handoff``: obie/auto-handoff (third party, pinned there to one commit, never vendored) and
notostack's own handoff-move. Also sets ``autoCompactWindow``. What the user already has is left alone.
"""

import shutil
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from notostack.claude_hooks import SETTINGS_FILENAME, missing_claude_message
from notostack.consent import Ask, Clock, Write, grant_consent
from notostack.fileio import make_private_dir
from notostack.gateway import GatewayError, Run
from notostack.jsonkey import parse_object, remove_json_key_in_file, set_json_key_in_file
from notostack.manifest import JsonKey, Manifest, ToolEntry, read_manifest, update_manifest
from notostack.registry import ToolSpec
from notostack.settings import DEFAULTS, read

TOOL = "auto-handoff"
MOVE_PLUGIN = "handoff-move"
PLUGINS = (TOOL, MOVE_PLUGIN)
MARKETPLACE = "notostack"
DIRNAME = "handoff"
SHIPPED = Path(__file__).with_name("data") / DIRNAME
WINDOW_KEY = "autoCompactWindow"
WINDOW_TOKENS: int = DEFAULTS["compact-at"]
WINDOW_SETTING = "compact-at"
LEFT_ALONE = "not changed: "
PLUGIN_SETTINGS = {"idle-minutes": (TOOL, "minutes"), "handoff-at": (MOVE_PLUGIN, "context_tokens")}


class HandoffError(Exception):
    pass


@dataclass(frozen=True)
class Plan:
    plugins: tuple[str, ...]  # the ones to install; one the user already has is left out
    sets_window: bool
    is_installed: bool  # by notostack, with the files this version ships


def _entry(manifest: Manifest) -> ToolEntry | None:
    return next((entry for entry in manifest.tools if entry.tool == TOOL), None)


def _settings(claude: Path) -> dict:
    path = claude / SETTINGS_FILENAME
    return parse_object(path.read_bytes().decode("utf-8")) if path.exists() else {}


def _is_elsewhere(name: str, settings: dict, claude: Path) -> bool:
    """True when the user runs this plugin from another source: a second copy would run twice."""
    enabled = settings.get("enabledPlugins")
    ids = [key for key, value in enabled.items() if value] if isinstance(enabled, dict) else []
    return any(key.startswith(f"{name}@") and key != f"{name}@{MARKETPLACE}" for key in ids) or (
        claude / "skills" / name).exists()


def _is_copied(target: Path) -> bool:
    shipped = [path for path in SHIPPED.rglob("*") if path.is_file()]
    return all(
        (copy := target / path.relative_to(SHIPPED)).is_file() and copy.read_bytes() == path.read_bytes()
        for path in shipped
    )


def plan(home: Path, claude: Path) -> Plan:
    if not claude.is_dir():
        raise HandoffError(missing_claude_message(claude))
    settings = _settings(claude)
    return Plan(
        plugins=tuple(name for name in PLUGINS if not _is_elsewhere(name, settings, claude)),
        sets_window=WINDOW_KEY not in settings,
        is_installed=_entry(read_manifest(home)) is not None and _is_copied(home / DIRNAME),
    )


def has_claude_command() -> bool:
    return shutil.which("claude") is not None


def _claude() -> str:
    found = shutil.which("claude")
    if found is None:
        raise HandoffError("the claude command is not on PATH; the handoff plugins are installed through it")
    return found


def _remove_plugins(claude_command: str, run: Run) -> None:
    run([claude_command, "plugin", "marketplace", "remove", MARKETPLACE])  # also uninstalls its plugins


def _options(name: str, settings: Mapping[str, Any], changed: Collection[str]) -> list[str]:
    """What `claude plugin install` is told about the settings that belong to this plugin."""
    return [part for setting, (plugin, option) in PLUGIN_SETTINGS.items() if plugin == name and setting in changed
            for part in ("--config", f"{option}={settings[setting]}")]


def _install_plugins(
    target: Path, plugins: Sequence[str], run: Run, is_refresh: bool, settings: Mapping[str, Any] = DEFAULTS,
) -> None:
    if not plugins:
        return
    command = _claude()
    make_private_dir(target.parent)
    # ponytail: a new auto-handoff commit in the catalog also needs `claude plugin update`; add it with the first bump.
    shutil.copytree(SHIPPED, target, dirs_exist_ok=True)
    try:
        run([command, "plugin", "marketplace", "add", str(target.resolve())])  # a relative a/b would be read as a GitHub repo
        for name in plugins:
            changed = [key for key in PLUGIN_SETTINGS if settings[key] != DEFAULTS[key]]
            run([command, "plugin", "install", f"{name}@{MARKETPLACE}", *_options(name, settings, changed)])
    except BaseException:
        if is_refresh:
            raise  # the plugins from the earlier install still work: leave them
        try:
            _remove_plugins(command, run)
        except (GatewayError, OSError):
            pass  # the first failure is the one to report
        shutil.rmtree(target, ignore_errors=True)
        try:
            target.parent.rmdir()  # only when empty: created here, or holding nothing of the user's
        except OSError:
            pass
        raise


def install(
    home: Path, claude: Path, spec: ToolSpec, *, accepted: frozenset[str], ask: Ask | None, write: Write,
    clock: Clock, run: Run,
) -> bool:
    """Consent, install, record in the manifest. False when consent is declined."""
    wanted = plan(home, claude)
    manifest = read_manifest(home)
    previous = _entry(manifest)
    with_consent, granted = grant_consent(manifest, spec, accepted=accepted, ask=ask, write=write, clock=clock)
    if not granted:
        return False
    target, settings, chosen = home / DIRNAME, claude / SETTINGS_FILENAME, read(home)
    had_plugins = previous is not None and str(target) in previous.files_touched
    _install_plugins(target, wanted.plugins, run, is_refresh=had_plugins, settings=chosen)
    owns_plugins = wanted.plugins or had_plugins
    owns_window = wanted.sets_window or bool(previous and previous.json_keys)
    if wanted.sets_window:
        set_json_key_in_file(settings, WINDOW_KEY, chosen[WINDOW_SETTING])
    entry = replace(
        next(e for e in with_consent.tools if (e.tool, e.pinned_version) == (spec.tool, spec.pinned_version)),
        files_touched=(*((str(target),) if owns_plugins else ()), *((str(settings),) if owns_window else ())),
        json_keys=(JsonKey(path=str(settings), key=WINDOW_KEY),) if owns_window else (),
    )
    update_manifest(home, lambda m: replace(m, tools=(*(e for e in m.tools if e.tool != TOOL), entry)))
    return True


def apply_settings(
    home: Path, claude: Path, before: Mapping[str, Any], after: Mapping[str, Any], run: Run,
) -> list[str]:
    """Bring a changed setting into an installed handoff. Returns what was done, and with LEFT_ALONE in front what was
    not: a window or a plugin that the user has set up without notostack."""
    entry, done = _entry(read_manifest(home)), []
    changed = [name for name in (WINDOW_SETTING, *PLUGIN_SETTINGS) if before[name] != after[name]]
    if entry is None:
        return [f"{LEFT_ALONE}{name} waits until you install the idle handoff: notostack install --only {DIRNAME}"
                for name in changed]
    if WINDOW_SETTING in changed:
        path = claude / SETTINGS_FILENAME
        if entry.json_keys and _settings(claude).get(WINDOW_KEY) == before[WINDOW_SETTING]:
            set_json_key_in_file(path, WINDOW_KEY, after[WINDOW_SETTING])
            done.append(f"{WINDOW_KEY} in {path}")
        else:
            done.append(f"{LEFT_ALONE}{WINDOW_KEY} in {path} is your own; change it there")
    for name in PLUGINS:
        options = _options(name, after, changed)
        if options and str(home / DIRNAME) in entry.files_touched and not _is_elsewhere(name, _settings(claude), claude):
            run([_claude(), "plugin", "install", f"{name}@{MARKETPLACE}", *options])
            done.append(f"the options of {name} (restart open Claude Code sessions)")
        elif options:
            done.append(f"{LEFT_ALONE}{name} is your own copy; change it there: /plugin configure {name}")
    return done


def uninstall(home: Path, run: Run) -> list[str]:
    """Remove the plugins, the setting (when it still has our value) and the copy. Returns warnings."""
    entry = _entry(read_manifest(home))
    if entry is None:
        return []
    warnings = []
    target = home / DIRNAME
    try:
        if str(target) in entry.files_touched:
            _remove_plugins(_claude(), run)
    except (HandoffError, GatewayError, OSError) as exc:
        warnings.append(f"the handoff plugins may still be installed ({exc}); to remove them, run: "
                        f"claude plugin marketplace remove {MARKETPLACE}")
    for owned in entry.json_keys:
        path = Path(owned.path)
        if path.exists() and parse_object(path.read_bytes().decode("utf-8")).get(owned.key) == read(home)[WINDOW_SETTING]:
            remove_json_key_in_file(path, owned.key)
    if target.exists():
        shutil.rmtree(target)
    update_manifest(home, lambda m: replace(m, tools=tuple(e for e in m.tools if e.tool != TOOL)))
    return warnings
