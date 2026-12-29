import os
import stat
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

LOCK_TIMEOUT_SECONDS = 10.0
LOCK_POLL_SECONDS = 0.02
REPLACE_RETRIES = 5
REPLACE_DELAY_SECONDS = 0.02
LOCK_FILE_MODE = 0o600
PRIVATE_DIR_MODE = 0o700
IS_WINDOWS = sys.platform == "win32"


class LockTimeout(OSError):
    pass


def make_private_dir(path: Path) -> None:
    """mkdir -p. A directory this creates is owner-only (0700, ignored on Windows); an existing one keeps its mode."""
    path.mkdir(mode=PRIVATE_DIR_MODE, parents=True, exist_ok=True)


def _try_lock(fd: int) -> bool:
    if IS_WINDOWS:
        import msvcrt

        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _unlock(fd: int) -> None:
    if IS_WINDOWS:
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def file_lock(
    path: Path,
    timeout: float = LOCK_TIMEOUT_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> Iterator[None]:
    make_private_dir(path.parent)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, LOCK_FILE_MODE)
    try:
        deadline = monotonic() + timeout
        while not _try_lock(fd):
            if monotonic() >= deadline:
                raise LockTimeout(f"timed out after {timeout:g}s waiting for lock {path}")
            sleep(LOCK_POLL_SECONDS)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


def hold_lock(path: Path) -> int | None:
    """Lock a file until `release_lock`, or until this process ends in whatever way. None when another one has it."""
    make_private_dir(path.parent)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, LOCK_FILE_MODE)
    if _try_lock(fd):
        return fd
    os.close(fd)
    return None


def release_lock(fd: int) -> None:
    try:
        _unlock(fd)
    finally:
        os.close(fd)


def is_locked(path: Path) -> bool | None:
    """Whether a process holds the lock now; None when there is no such file."""
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return None
    if not _try_lock(fd):
        os.close(fd)
        return True
    release_lock(fd)
    return False


def replace_with_retry(
    source: str,
    target: Path,
    replace: Callable[[str, Path], None] = os.replace,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    for attempt in range(REPLACE_RETRIES + 1):
        try:
            replace(source, target)
            return
        except PermissionError:
            if attempt == REPLACE_RETRIES:
                raise
            sleep(REPLACE_DELAY_SECONDS)


def atomic_write_text(
    path: Path,
    text: str,
    replace: Callable[[str, Path], None] = os.replace,
    sleep: Callable[[float], None] = time.sleep,
    like: os.stat_result | None = None,
) -> None:
    """Write through a temp file in the same directory. The result is owner-only (0600), or has the mode, owner
    and group of ``like``; when the system refuses those, nothing is replaced."""
    make_private_dir(path.parent)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if like is not None:
            if not IS_WINDOWS:
                os.chown(temp_name, like.st_uid, like.st_gid)
            os.chmod(temp_name, stat.S_IMODE(like.st_mode))
        replace_with_retry(temp_name, path, replace, sleep)
    except BaseException:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise
