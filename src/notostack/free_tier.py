"""Which projects may use free-tier models. Free providers are remote and may log prompts, so nothing is sent to
one unless ``<home>/free_tier.json`` names the project: ``{"allowed_projects": ["/path/to/project"]}``.

The list is the user's own and lives outside every repository, so a cloned project cannot allow itself.
"""

import json
from pathlib import Path
from typing import Any

from notostack.fileio import atomic_write_text, make_private_dir
from notostack.ledger import Warn

FREE_TIER_FILENAME = "free_tier.json"
PROJECTS_FIELD = "allowed_projects"


def _projects(data: Any) -> tuple[Path, ...]:
    if not isinstance(data, dict) or set(data) != {PROJECTS_FIELD} or not isinstance(data[PROJECTS_FIELD], list):
        raise ValueError(f'it must be {{"{PROJECTS_FIELD}": ["/path/to/project"]}}')
    paths = []
    for entry in data[PROJECTS_FIELD]:
        path = Path(entry).expanduser() if isinstance(entry, str) else None
        if path is None or not path.is_absolute():
            raise ValueError(f"{entry!r} is not an absolute path")
        paths.append(path.resolve())
    return tuple(paths)


def is_allowed(home: Path, project: Path | None, warn: Warn) -> bool:
    """True when the project is a listed directory or inside one, after following symlinks. No list, a broken
    list or an unknown project means no."""
    path = home / FREE_TIER_FILENAME
    try:
        listed = _projects(json.loads(path.read_text(encoding="utf-8-sig")))
        return project is not None and any(project.resolve().is_relative_to(item) for item in listed)
    except FileNotFoundError:
        return False
    except (OSError, ValueError, RuntimeError) as exc:  # RuntimeError: no home for "~", or a symlink loop
        warn(f"{path} cannot be used, so the free tier is off: {exc}")
        return False


def current_project() -> Path | None:
    """The working directory, or None when it no longer exists."""
    try:
        return Path.cwd()
    except OSError:
        return None


def allow_project(home: Path, project: Path) -> None:
    """Add a project to the list, making the file when there is none. Raises ValueError for a broken one."""
    path = home / FREE_TIER_FILENAME
    data = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {PROJECTS_FIELD: []}
    _projects(data)
    make_private_dir(home)
    updated = {PROJECTS_FIELD: [*data[PROJECTS_FIELD], str(project.resolve())]}
    atomic_write_text(path.resolve(), json.dumps(updated, indent=2, ensure_ascii=False) + "\n")
