"""Which projects may use free-tier models. Free providers are remote and may log prompts, so nothing is sent to
one unless ``<home>/free_tier.json`` names the project: ``{"allowed_projects": ["/path/to/project"]}``. The projects
for which the user said no are in ``denied_projects``, so that notostack asks only once (free_cli.py).

The list is the user's own and lives outside every repository, so a cloned project cannot allow itself.
"""

import json
from pathlib import Path
from typing import Any

from notostack.fileio import atomic_write_text, make_private_dir
from notostack.ledger import Warn

FREE_TIER_FILENAME = "free_tier.json"
PROJECTS_FIELD = "allowed_projects"
DENIED_FIELD = "denied_projects"
ANSWER_HINT = "only the user can answer, with `notostack free yes` or `notostack free no` in a terminal, in that folder"


def _paths(entries: Any) -> tuple[Path, ...]:
    paths = []
    for entry in entries:
        path = Path(entry).expanduser() if isinstance(entry, str) else None
        if path is None or not path.is_absolute():
            raise ValueError(f"{entry!r} is not an absolute path")
        paths.append(path.resolve())
    return tuple(paths)


def _read(home: Path) -> dict[str, list[str]]:
    """The file's two lists; both are empty without a file. Raises ValueError for a broken one."""
    path = home / FREE_TIER_FILENAME
    data = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {PROJECTS_FIELD: []}
    if (not isinstance(data, dict) or PROJECTS_FIELD not in data or set(data) - {PROJECTS_FIELD, DENIED_FIELD}
            or not all(isinstance(value, list) for value in data.values())):
        raise ValueError(f'it must be {{"{PROJECTS_FIELD}": ["/path/to/project"]}}')
    lists = {PROJECTS_FIELD: data[PROJECTS_FIELD], DENIED_FIELD: data.get(DENIED_FIELD, [])}
    for entries in lists.values():
        _paths(entries)
    return lists


def is_allowed(home: Path, project: Path | None, warn: Warn) -> bool:
    """True when the project is a listed directory or inside one, after following symlinks. A denied directory
    inside a listed one is not. No list, a broken list or an unknown project means no."""
    try:
        lists = _read(home)
        if project is None:
            return False
        above = (project.resolve(), *project.resolve().parents)
        allowed, denied = set(_paths(lists[PROJECTS_FIELD])), set(_paths(lists[DENIED_FIELD]))
        nearest = next((path for path in above if path in allowed or path in denied), None)
        return nearest in allowed and nearest not in denied
    except (OSError, ValueError, RuntimeError) as exc:  # RuntimeError: no home for "~", or a symlink loop
        warn(f"{home / FREE_TIER_FILENAME} cannot be used, so the free tier is off: {exc}")
        return False


def current_project() -> Path | None:
    """The working directory, or None when it no longer exists."""
    try:
        return Path.cwd()
    except OSError:
        return None


def is_too_wide(path: Path) -> bool:
    """The user's home and what is above it hold far more than one project."""
    return Path.home().resolve().is_relative_to(path)


def project_root(project: Path) -> Path:
    """The git repository around the directory, else the directory itself."""
    here = project.resolve()
    found = next((path for path in (here, *here.parents) if (path / ".git").exists()), here)
    return here if is_too_wide(found) else found


def main_repository(folder: Path) -> Path:
    """Like ``project_root``, but a git worktree counts for the repository that it belongs to."""
    root = project_root(folder)
    try:
        link = Path((root / ".git").read_text(encoding="utf-8").removeprefix("gitdir:").strip()) if (root / ".git").is_file() else root
        main = next((path.parent for path in link.parents if path.name == ".git"), root) if link.parent.name == "worktrees" else root
        return main.resolve() if main.is_dir() else root
    except (OSError, ValueError):
        return root


def is_unanswered(home: Path, project: Path | None) -> bool:
    """True when the user has said neither yes nor no for this project. Never for the home directory, which is no."""
    try:
        if project is None or is_too_wide(project_root(project)) or is_allowed(home, project, lambda _: None):
            return False
        return project_root(project) not in _paths(_read(home)[DENIED_FIELD])
    except (OSError, ValueError, RuntimeError):
        return False


def answers(home: Path) -> dict[Path, bool]:
    """Every directory the user answered for. Raises ValueError for a broken file."""
    lists = _read(home)
    return {**dict.fromkeys(_paths(lists[PROJECTS_FIELD]), True), **dict.fromkeys(_paths(lists[DENIED_FIELD]), False)}


def answer(home: Path, project: Path, is_yes: bool) -> None:
    """Remember the answer for a directory, making the file when there is none. Raises ValueError for a broken one."""
    lists, target = _read(home), project.resolve()
    kept = {name: [entry for entry in entries if _paths([entry]) != (target,)] for name, entries in lists.items()}
    kept[PROJECTS_FIELD if is_yes else DENIED_FIELD].append(str(target))
    if not kept[DENIED_FIELD]:
        del kept[DENIED_FIELD]
    make_private_dir(home)
    atomic_write_text((home / FREE_TIER_FILENAME).resolve(), json.dumps(kept, indent=2, ensure_ascii=False) + "\n")


def forget(home: Path, project: Path) -> None:
    """Drop the answer for this directory, so that the user is asked again. Raises ValueError for a broken file."""
    if not (home / FREE_TIER_FILENAME).exists():
        return
    target = project.resolve()
    kept = {name: [entry for entry in entries if _paths([entry]) != (target,)] for name, entries in _read(home).items()}
    if not kept[DENIED_FIELD]:
        del kept[DENIED_FIELD]
    atomic_write_text((home / FREE_TIER_FILENAME).resolve(), json.dumps(kept, indent=2, ensure_ascii=False) + "\n")


def allow_project(home: Path, project: Path) -> None:
    answer(home, project, True)
