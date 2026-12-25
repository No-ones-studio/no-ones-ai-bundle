"""Ponytail and Caveman for Claude Code and Hermes, and auto-handoff's `handoff` skill for Hermes.

All three are third party, pinned to one commit and never vendored. Claude Code gets them as plugins from a catalog
notostack copies to ``<home>/skills/catalog``; one it already has from elsewhere is only switched on. Hermes gets copies
in its own plugin and skill directories, fetched with git, which checks them against the commit. What was done is kept in
``<home>/skills/installed.json``, so uninstall undoes exactly that. A file or plugin of the user's is left alone.
"""

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from notostack.agents import CLAUDE_CODE, HERMES
from notostack.claude_hooks import SETTINGS_FILENAME
from notostack.consent import Ask, Clock, Write, grant_consent
from notostack.fileio import atomic_write_text, make_private_dir
from notostack.gateway import GatewayError, Run
from notostack.jsonkey import parse_object
from notostack.manifest import read_manifest, update_manifest
from notostack.registry import ToolSpec

DIRNAME = "skills"
STATE_FILENAME = "installed.json"
CATALOG_DIRNAME = "catalog"
MARKETPLACE = "notostack-skills"
SHIPPED = Path(__file__).with_name("data") / DIRNAME
GIT_TIMEOUT_SECONDS = 300
PLUGIN, ENABLED = "installed", "enabled"  # what was done in Claude Code

Fetch = Callable[[str, str, Path], None]


class SkillsError(Exception):
    pass


@dataclass(frozen=True)
class Skills:
    tool: str
    repo: str
    commit: str
    copies: tuple[tuple[str, str], ...]  # for Hermes: from the repository, to its home
    has_claude_plugin: bool = True
    hermes_plugin: str | None = None  # the plugin to switch on after copying


def _to(directory: str, *names: str) -> tuple[tuple[str, str], ...]:
    return tuple((f"skills/{name}", f"skills/{directory}/{name}") for name in names)


SETS = {
    "ponytail": Skills(
        "ponytail", "DietrichGebert/ponytail", "4b36f09c2754e7663f93afe1ee8b79b684e59356",
        tuple((name, f"plugins/ponytail/{name}") for name in ("plugin.yaml", "__init__.py", "skills", "LICENSE")),
        hermes_plugin="ponytail"),
    "caveman": Skills(
        "caveman", "JuliusBrussee/caveman", "35c0b3066f039a5e49f07faec2585270da15e37f",
        (*_to("productivity", "caveman", "ultracave", "megacave", "caveman-commit", "caveman-review", "caveman-help"),
         ("LICENSE", "skills/productivity/caveman/LICENSE"))),
    "handoff-skill": Skills(
        "auto-handoff", "obie/auto-handoff", "b69214c1fe7fbce6e75ff6845eb4033c9abece89",
        (*_to("software-development", "handoff"), ("LICENSE", "skills/software-development/handoff/LICENSE")),
        has_claude_plugin=False),
}


@dataclass(frozen=True)
class Plan:
    claude: str | None  # PLUGIN, ENABLED or None: nothing to do there
    claude_id: str | None
    copies: tuple[tuple[str, Path], ...]  # what Hermes does not have yet, or has from an older commit
    kept: tuple[Path, ...]  # there already, and not notostack's


def _state_path(home: Path) -> Path:
    return home / DIRNAME / STATE_FILENAME


def _state(home: Path) -> dict:
    path = _state_path(home)
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SkillsError(f"{path} is not valid; move it away and install again")
    return data


def _save(home: Path, state: dict) -> None:
    path = _state_path(home)
    if state:
        make_private_dir(home)
        make_private_dir(path.parent)
        atomic_write_text(path, json.dumps(state, indent=2) + "\n")
        return
    path.unlink(missing_ok=True)
    try:
        path.parent.rmdir()
    except OSError:
        pass


def fetch_commit(repo: str, commit: str, target: Path) -> None:
    """The files of one commit. Git refuses anything that does not match its hash. Runs nothing from it."""
    git = ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "core.autocrlf=false", "-C", str(target)]
    for args in (["init", "-q"], ["fetch", "-q", "--depth", "1", f"https://github.com/{repo}", commit],
                 ["checkout", "-q", commit]):
        try:
            done = subprocess.run([*git, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=GIT_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            raise SkillsError(f"cannot fetch {repo} with git: {type(exc).__name__}") from None
        if done.returncode:
            raise SkillsError(f"cannot fetch {repo}: {done.stderr.strip()[-300:]}")


def _plan_claude(skills: Skills, claude: Path) -> tuple[str | None, str | None]:
    path = claude / SETTINGS_FILENAME
    settings = parse_object(path.read_bytes().decode("utf-8")) if path.exists() else {}
    enabled = settings.get("enabledPlugins")
    known = {key: value for key, value in (enabled if isinstance(enabled, dict) else {}).items()
             if key.startswith(f"{skills.tool}@")}
    if any(known.values()):
        return None, None
    ours = f"{skills.tool}@{MARKETPLACE}"
    if known:
        return ENABLED, next(iter(known))
    return PLUGIN, ours


def plan(home: Path, item: str, roots: dict[str, Path]) -> Plan:
    """What ``item`` still needs for the agents in ``roots`` (their names, with their directories)."""
    skills = SETS[item]
    action, plugin_id = (None, None)
    if skills.has_claude_plugin and CLAUDE_CODE in roots:
        action, plugin_id = _plan_claude(skills, roots[CLAUDE_CODE])
    entry = _state(home).get(item, {})
    ours, is_current = set(entry.get("paths", ())), entry.get("commit") == skills.commit
    copies, kept = [], []
    for source, target in skills.copies if HERMES in roots else ():
        path = roots[HERMES] / target
        nested = any(path.is_relative_to(other) for other in kept)
        if nested or (path.exists() and str(path) not in ours):
            kept.append(path)
        elif not (path.exists() and is_current):
            copies.append((source, path))
    return Plan(action, plugin_id, tuple(copies), tuple(kept))


def describe(item: str, planned: Plan) -> list[str]:
    skills = SETS[item]
    lines = []
    if planned.claude == PLUGIN:
        lines.append(f"install the Claude Code plugin {skills.tool} with `claude plugin`")
    elif planned.claude == ENABLED:
        lines.append(f"switch on the Claude Code plugin {planned.claude_id}, which is installed but switched off")
    lines += [f"copy {source} to {path}" for source, path in planned.copies]
    if planned.copies and skills.hermes_plugin:
        lines.append(f"switch on the Hermes plugin {skills.hermes_plugin}")
    lines += [f"leave {path} as it is: it is not notostack's" for path in planned.kept]
    return lines


def _command(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise SkillsError(f"the {name} command is not on PATH")
    return found


def _set_up_claude(home: Path, planned: Plan, run: Run) -> None:
    claude = _command("claude")
    if planned.claude == ENABLED:
        run([claude, "plugin", "enable", planned.claude_id])
        return
    target = home / DIRNAME / CATALOG_DIRNAME
    make_private_dir(target.parent)
    shutil.copytree(SHIPPED, target, dirs_exist_ok=True)
    run([claude, "plugin", "marketplace", "add", str(target.resolve())])
    run([claude, "plugin", "install", planned.claude_id])


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _copy(skills: Skills, planned: Plan, fetch: Fetch) -> None:
    with tempfile.TemporaryDirectory(prefix="notostack-") as directory:
        source_root = Path(directory)
        fetch(skills.repo, skills.commit, source_root)
        missing = [source for source, _ in planned.copies if not (source_root / source).exists()]
        if missing:
            raise SkillsError(f"{skills.repo} has no {', '.join(missing)}")
        for source, path in planned.copies:
            _remove(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            if (source_root / source).is_dir():
                shutil.copytree(source_root / source, path)
            else:
                shutil.copyfile(source_root / source, path)


def install(
    home: Path, item: str, roots: dict[str, Path], spec: ToolSpec, *, accepted: frozenset[str], ask: Ask | None,
    write: Write, clock: Clock, run: Run, fetch: Fetch = fetch_commit,
) -> bool:
    """Consent, install, record. False when consent is declined."""
    skills, planned = SETS[item], plan(home, item, roots)
    with_consent, granted = grant_consent(read_manifest(home), spec, accepted=accepted, ask=ask, write=write, clock=clock)
    if not granted:
        return False
    update_manifest(home, lambda m: replace(m, tools=with_consent.tools))
    entry = _state(home).get(item, {})
    if planned.claude:
        _set_up_claude(home, planned, run)
        if entry.get("claude") != [PLUGIN, planned.claude_id]:  # else ours, switched off since: uninstall removes it
            entry = {**entry, "claude": [planned.claude, planned.claude_id]}
        _save(home, {**_state(home), item: entry})
    if planned.copies:
        # Recorded first: an install that stops halfway can then be repeated or undone.
        paths = [*entry.get("paths", ()), *(str(path) for _, path in planned.copies)]
        _save(home, {**_state(home), item: {**entry, "commit": None, "paths": list(dict.fromkeys(paths))}})
        _copy(skills, planned, fetch)
        if skills.hermes_plugin:
            run([_command("hermes"), "plugins", "enable", skills.hermes_plugin])
        state = _state(home)
        _save(home, {**state, item: {**state[item], "commit": skills.commit}})
    return True


def uninstall_lines(home: Path) -> list[str]:
    lines = []
    for item, entry in _state(home).items():
        action, plugin_id = entry.get("claude", (None, None))
        if action:
            lines.append(f"{'uninstall' if action == PLUGIN else 'switch off'} the Claude Code plugin {plugin_id}")
        lines += [f"remove {path}" for path in entry.get("paths", ())]
    return lines


def uninstall(home: Path, run: Run) -> list[str]:
    """Undo what the state file records. Returns warnings."""
    warnings, state = [], _state(home)

    def attempt(what: str, name: str, *args: str) -> None:
        try:
            run([_command(name), *args])
        except (SkillsError, GatewayError, OSError) as exc:
            warnings.append(f"{what} ({exc}); to finish, run: {name} {' '.join(args)}")

    for item, entry in state.items():
        action, plugin_id = entry.get("claude", (None, None))
        if action == ENABLED:
            attempt(f"{plugin_id} is still switched on", "claude", "plugin", "disable", plugin_id)
        skills = SETS.get(item)
        paths = [Path(path) for path in entry.get("paths", ())]
        if skills and skills.hermes_plugin and paths:
            attempt(f"Hermes may still list {skills.hermes_plugin}", "hermes", "plugins", "disable", skills.hermes_plugin)
        for path in paths:
            _remove(path)
        for parent in {path.parent for path in paths}:
            try:
                if skills and parent.name in (skills.hermes_plugin, "caveman", "handoff"):
                    shutil.rmtree(parent / "__pycache__", ignore_errors=True)
                    parent.rmdir()
            except OSError:
                pass  # gone, or it holds something that is not ours
    if any(entry.get("claude", (None,))[0] == PLUGIN for entry in state.values()):
        attempt("the plugins may still be installed", "claude", "plugin", "marketplace", "remove", MARKETPLACE)
    shutil.rmtree(home / DIRNAME / CATALOG_DIRNAME, ignore_errors=True)
    _save(home, {})
    if state:
        tools = {SETS[item].tool for item in state if item in SETS and SETS[item].has_claude_plugin}
        update_manifest(home, lambda m: replace(m, tools=tuple(t for t in m.tools if t.tool not in tools)))
    return warnings
