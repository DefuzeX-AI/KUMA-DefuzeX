"""One-byte platform file locks shared by the Run lock and the request ledger."""

from __future__ import annotations

import os
from typing import BinaryIO


def lock_file(handle: BinaryIO, *, blocking: bool) -> None:
    """Lock byte 0 of ``handle`` exclusively.

    ``blocking=False`` raises ``OSError`` at once when another process holds
    the lock (used so a second active Run fails fast); ``True`` waits.
    """
    handle.seek(0)
    if os.name == "nt":
        import msvcrt

        mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
        msvcrt.locking(handle.fileno(), mode, 1)
    else:
        import fcntl

        mode = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
        fcntl.flock(handle.fileno(), mode)


def unlock_file(handle: BinaryIO) -> None:
    """Release a lock taken with :func:`lock_file`."""
    handle.seek(0)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
