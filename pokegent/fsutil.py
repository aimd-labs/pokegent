"""File locks and directory syncs that work on every platform the client side runs on.

The game runtime is POSIX (mGBA ships no Windows binding), but the bridge client, the MCP server
and the objective tools are plain Python and must also import and run on Windows.
"""

from __future__ import annotations

import contextlib
import os
import time
from pathlib import Path
from typing import IO

try:
    import fcntl
except ModuleNotFoundError:  # Windows
    fcntl = None  # type: ignore[assignment]
    import msvcrt

_RETRY_S = 0.05


def _fd(handle: int | IO) -> int:
    return handle if isinstance(handle, int) else handle.fileno()


def lock_file(handle: int | IO, *, blocking: bool = True) -> None:
    """Take the exclusive advisory lock; ``BlockingIOError`` when it is held and not blocking."""
    fd = _fd(handle)
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        return
    while True:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return
        except OSError as exc:
            if not blocking:
                raise BlockingIOError("lock is held") from exc
        time.sleep(_RETRY_S)


def unlock_file(handle: int | IO) -> None:
    fd = _fd(handle)
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return
    os.lseek(fd, 0, os.SEEK_SET)
    with contextlib.suppress(OSError):  # already released
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


def pread(fd: int, size: int, offset: int) -> bytes:
    """``os.pread``, also on Windows. The descriptor's position is not to be relied on after it."""
    if hasattr(os, "pread"):
        return os.pread(fd, size, offset)
    os.lseek(fd, offset, os.SEEK_SET)
    return os.read(fd, size)


def fsync_dir(path: str | os.PathLike[str]) -> None:
    """Persist a directory entry after a rename or unlink. Windows cannot open directories."""
    if os.name == "nt":
        return
    fd = os.open(Path(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
