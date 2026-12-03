"""Current-OS-user ownership and write isolation for managed login metadata only."""

from __future__ import annotations

import os
import stat
import struct
from pathlib import Path


def _sid_text(advapi, kernel, sid) -> str:
    """Copy one OS-returned SID into text and free the Windows allocation."""
    import ctypes
    from ctypes import wintypes

    text = wintypes.LPWSTR()
    convert = advapi.ConvertSidToStringSidW
    convert.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    convert.restype = wintypes.BOOL
    if not sid or not convert(sid, ctypes.byref(text)):
        raise OSError
    try:
        return text.value
    finally:
        kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))


def _windows_security(path: Path) -> tuple[str, str, list[tuple[int, int, str]]]:
    """Read owner/DACL and current process identity; never inspect credentials or change ACLs."""
    import ctypes
    from ctypes import wintypes

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    token = wintypes.HANDLE()
    open_token = advapi.OpenProcessToken
    open_token.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    open_token.restype = wintypes.BOOL
    if not open_token(kernel.GetCurrentProcess(), 8, ctypes.byref(token)):
        raise OSError
    descriptor, owner, dacl = (ctypes.c_void_p() for _ in range(3))
    try:
        information = advapi.GetTokenInformation
        information.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        information.restype = wintypes.BOOL
        size = wintypes.DWORD()
        information(token, 1, None, 0, ctypes.byref(size))
        if not 0 < size.value <= 65536:
            raise OSError
        buffer = ctypes.create_string_buffer(size.value)
        if not information(token, 1, buffer, size, ctypes.byref(size)):
            raise OSError
        current = _sid_text(advapi, kernel, ctypes.c_void_p.from_buffer(buffer).value)
        get_security = advapi.GetNamedSecurityInfoW
        get_security.argtypes = [wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD] + [
            ctypes.POINTER(ctypes.c_void_p)
        ] * 5
        get_security.restype = wintypes.DWORD
        if (
            get_security(
                str(path),
                1,
                5,
                ctypes.byref(owner),
                None,
                ctypes.byref(dacl),
                None,
                ctypes.byref(descriptor),
            )
            or not dacl.value
        ):
            raise OSError
        actual_owner = _sid_text(advapi, kernel, owner)
        count = struct.unpack("<BBHHH", ctypes.string_at(dacl, 8))[3]
        get_ace = advapi.GetAce
        get_ace.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        get_ace.restype = wintypes.BOOL
        entries = []
        for index in range(count):
            ace = ctypes.c_void_p()
            if not get_ace(dacl, index, ctypes.byref(ace)):
                raise OSError
            kind, _, length, mask = struct.unpack("<BBHI", ctypes.string_at(ace, 8))
            if kind not in (0, 1) or length < 12:
                raise OSError
            entries.append((kind, mask, _sid_text(advapi, kernel, ace.value + 8)))
        return actual_owner, current, entries
    finally:
        if descriptor.value:
            kernel.LocalFree(descriptor)
        kernel.CloseHandle(token)


def check_private(path: Path) -> None:
    """Reject foreign-owned or other-user-writable managed leaves without repairing them.

    Parents outside the managed directory and legacy credentials are not changed.
    Existing link/reparse/mount pinning remains the storage layer's responsibility.
    """
    if os.name != "nt":
        info = path.stat(follow_symlinks=False)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o022:
            raise OSError
        return
    owner, current, entries = _windows_security(path)
    if owner != current:
        raise OSError
    # Includes file/child writes, delete, ownership/DACL and generic write/full rights.
    write_rights = 0x10000000 | 0x40000000 | 0xD0000 | 0x156
    for kind, mask, sid in entries:
        if (
            kind == 0
            and mask & write_rights
            and sid not in {current, "S-1-5-18", "S-1-3-4"}
        ):
            raise OSError
