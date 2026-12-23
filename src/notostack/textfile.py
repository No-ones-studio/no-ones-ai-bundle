import errno
import os
from collections.abc import Callable
from pathlib import Path

from notostack.fileio import atomic_write_text


def write_user_file(path: Path, text: str) -> None:
    """Replace a file the user owns, atomically: a reader or a crash never sees a half-written one.

    A symlink stays and its target is written. An existing file keeps its mode, owner
    and group; a new one is owner-only (0600).
    """
    target = path.resolve()
    if not target.exists():
        atomic_write_text(target, text)
        return
    if not os.access(target, os.W_OK):  # os.replace would overwrite a read-only file
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(target))
    atomic_write_text(target, text, like=target.stat())


def apply_to_file(path: Path, transform: Callable[[str], str], missing_text: str = "") -> bool:
    original = path.read_bytes().decode("utf-8") if path.exists() else missing_text
    updated = transform(original)
    if updated == original:
        return False
    write_user_file(path, updated)
    return True
