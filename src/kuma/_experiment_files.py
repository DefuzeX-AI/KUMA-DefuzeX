"""Short, atomic local checkpoint transactions; never hold a file lock over HTTP."""

from __future__ import annotations

import json
import os
import stat
from contextlib import contextmanager
from pathlib import Path

from .errors import ConfigurationError, ProviderError
from .repository._case_file_directory import pinned_case_directory
from .repository.case_artifact_io import _unique_object
from .transport._request_files import (
    _PROCESS_LOCK,
    _lock,
    _open_lock,
    _unlock,
    atomic_write,
)

MAX_PROGRESS_BYTES = 256 * 1024


def _failure() -> ProviderError:
    """Construct a stable local-state failure without filesystem paths or OS diagnostics."""
    return ProviderError(
        "Experiment progress is unavailable; no further review was started",
        code="experiment_progress_unavailable",
    )


def progress_path(value: str | os.PathLike) -> Path:
    """Select an explicit local JSON target with an existing, link-free parent.

    No directories are created. UNC/device/network syntax and traversal are
    refused before probing; pinned directory checks also reject reparse points
    and crossed mounts. File operations later repeat this boundary under lock.
    """
    failed = False
    try:
        raw = os.fspath(value)
        if (
            not isinstance(raw, str)
            or not raw
            or raw.startswith(("\\\\", "//"))
            or ".." in Path(raw).parts
        ):
            raise ValueError
        path = Path(os.path.abspath(os.path.expanduser(raw)))
        if path.suffix != ".json" or ":" in path.name or len(path.name) > 160:
            raise ValueError
        with pinned_case_directory(Path(path.anchor), path.parent):
            _metadata(path)
    except (OSError, ValueError, TypeError, RuntimeError):
        failed = True
    if failed:
        raise ConfigurationError(
            "Progress path must be a safe local JSON file in an existing directory",
            code="experiment_progress_invalid",
        )
    return path


def _metadata(path: Path):
    """Accept an absent target or one private regular non-linked checkpoint file."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or getattr(info, "st_file_attributes", 0) & 0x400
        or info.st_dev != path.parent.stat().st_dev
        or (os.name != "nt" and info.st_mode & 0o077)
    ):
        raise OSError
    return info


def _read(path: Path) -> dict | None:
    """Read one bounded same-inode checkpoint; reject duplicate keys and nonfinite JSON.

    The caller owns the pinned parent and transaction lock. No untrusted content
    is exposed in parsing failures. The closed schema is validated by the batch
    state machine after this filesystem boundary returns.
    """
    before = _metadata(path)
    if before is None:
        return None
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        opened = os.fstat(descriptor)
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise OSError
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = None
            encoded = handle.read(MAX_PROGRESS_BYTES + 1)
        if len(encoded) > MAX_PROGRESS_BYTES:
            raise ValueError
        value = json.loads(encoded, object_pairs_hook=_unique_object)
        # Reserialization rejects NaN/Infinity while preserving exact integer values.
        json.dumps(value, allow_nan=False)
        if not isinstance(value, dict):
            raise ValueError
        return value
    finally:
        if descriptor is not None:
            os.close(descriptor)


@contextmanager
def _transaction(path: Path):
    """Pin the parent and hold a cross-process lock only for local read/write work.

    Reuse the SDK's platform lock implementation. The lock is a private regular
    sibling file retained for stable inode locking, not a server job or lease.
    All handles are released even after cancellation or a validation failure.
    """
    with _PROCESS_LOCK, pinned_case_directory(Path(path.anchor), path.parent):
        lock_path = path.with_name("." + path.name + ".lock")
        _metadata(lock_path)
        handle = _open_lock(path.parent, lock_path)
        try:
            _lock(handle)
            yield
        finally:
            try:
                _unlock(handle)
            finally:
                handle.close()


class ProgressFile:
    """Persist bounded checkpoint snapshots with revision compare-and-swap.

    The experiment coordinator owns closed-schema validation. This class only
    owns secure local I/O; no callback, credential, transport or model is invoked.
    Concurrent coordinators cannot overwrite a revision they did not observe.
    """

    def __init__(self, value: str | os.PathLike):
        """Validate the explicit destination without writing it or creating directories."""
        self.path = progress_path(value)

    def load(self) -> dict | None:
        """Read a snapshot under a short lock, with safe exception chains on I/O failure."""
        failed = False
        try:
            with _transaction(self.path):
                result = _read(self.path)
        except (OSError, ValueError, TypeError, RuntimeError, ProviderError):
            failed = True
        if failed:
            raise _failure()
        return result

    def save(self, value: dict, expected: int | None) -> None:
        """Atomically publish one already validated revision or reject a concurrent change.

        expected=None creates only if absent; otherwise the on-disk revision must
        equal expected. fsync and replace complete before returning. A failed
        write prevents subsequent HTTP; an earlier prepared identity survives a
        response-time write failure. Power-loss durability beyond filesystem
        guarantees and hostile local administrators are not promised.
        """
        failed = False
        try:
            encoded = json.dumps(
                value,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode()
            if len(encoded) > MAX_PROGRESS_BYTES:
                raise ValueError
            with _transaction(self.path):
                current = _read(self.path)
                if (current is None) != (expected is None) or (
                    current is not None and current.get("revision") != expected
                ):
                    raise ProviderError(
                        "Experiment progress changed concurrently; reload before continuing",
                        code="experiment_progress_conflict",
                    )
                atomic_write(
                    self.path.parent,
                    self.path,
                    encoded,
                    message="Experiment progress could not be saved",
                )
        except ProviderError as exc:
            if exc.code == "experiment_progress_conflict":
                raise
            failed = True
        except (OSError, ValueError, TypeError, RuntimeError):
            failed = True
        if failed:
            raise _failure()
