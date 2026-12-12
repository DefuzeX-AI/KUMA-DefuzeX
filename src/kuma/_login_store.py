"""Native-vault secrets and closed CAS profiles for explicit browser authorization."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from ._login_permissions import check_private
from ._login_wire import API_BASE, CONTENT_POLICY, SCOPES, grant_id, timestamp
from .errors import ConfigurationError, KumaError

SERVICE = "kuma.browser-login.v1"
PROFILE_V2 = "kuma.browser-login.v2"
_NATIVE = {
    "keyring.backends.Windows.WinVaultKeyring",
    "keyring.backends.macOS.Keyring",
    "keyring.backends.SecretService.Keyring",
}
FIELDS = {
    "schema_version",
    "revision",
    "state",
    "grant_id",
    "api_base_url",
    "account_id",
    "key_id",
    "credential_sha256",
    "expires_at",
    "delivery_expires_at",
    "auto_upload",
    "enabled",
    "scopes",
}


class MissingSecret(ConfigurationError):
    """The vault was readable and confirmed the exact entry was absent."""


def unavailable() -> ConfigurationError:
    """Hide OS paths, vault exceptions and secret material behind a fixed error."""
    return ConfigurationError(
        "Managed login storage unavailable; use explicit credentials or retry login",
        code="login_storage_unavailable",
    )


def fingerprint(value: str) -> str:
    """Bind an opaque high-entropy credential without persisting the credential itself."""
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def vault():
    """Load only a supported native vault; never accept plaintext or chained fallback."""
    try:
        import keyring

        selected = keyring.get_keyring()
        name = type(selected).__module__ + "." + type(selected).__name__
        if name not in _NATIVE:
            raise ValueError
        return selected
    except Exception:
        raise unavailable() from None


def _windows_private(path: Path) -> None:
    """Set current-user ownership and owner/System-only DACL on a new managed object.

    Elevated Windows tokens can create objects owned by their default group.
    Callers invoke this only after creation or atomic replacement, after checking
    any pre-existing object. Existing foreign ownership is never repaired on read.
    This never touches legacy credentials or ancestors outside the managed leaf.
    """
    if os.name != "nt":
        path.chmod(0o700 if path.is_dir() else 0o600)
        return
    import ctypes
    from ctypes import wintypes

    from ._login_permissions import _windows_security

    _, current, _ = _windows_security(path)

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    descriptor = ctypes.c_void_p()
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    ]
    convert.restype = wintypes.BOOL
    set_security = advapi.SetFileSecurityW
    set_security.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    set_security.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    if not convert(
        f"O:{current}D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)",
        1,
        ctypes.byref(descriptor),
        None,
    ):
        raise OSError
    try:
        if not set_security(str(path), 0x80000005, descriptor):
            raise OSError
    finally:
        kernel.LocalFree(descriptor)


def profile_path(*, create: bool = False) -> Path:
    """Select a distinct managed directory, preserving the legacy credential file.

    Reads do not create directories. Creation pins and checks existing ancestry
    before touching only the managed leaf; secret values never enter this directory.
    """
    from .config import credential_path
    from .repository._case_file_directory import pinned_case_directory

    path = credential_path().parent / "browser-login" / "profile.json"
    try:
        # Mirror the checkpoint's lexical local-path gate before any filesystem probe.
        raw = os.fspath(path)
        if (
            raw.startswith(("\\\\", "//", "\\??\\"))
            or ".." in path.parts
            or "\x00" in raw
            or any(":" in part for part in path.parts if part != path.anchor)
        ):
            raise ValueError
        path = Path(os.path.abspath(path))
        if os.fspath(path).startswith(("\\\\", "//", "\\??\\")):
            raise ValueError
        if not path.parent.exists() and not create:
            return path
        if create and not path.parent.exists():
            ancestor = path.parent
            while not ancestor.exists():
                ancestor = ancestor.parent
            with pinned_case_directory(Path(ancestor.anchor), ancestor):
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=False)
                _windows_private(path.parent)
        with pinned_case_directory(Path(path.anchor), path.parent):
            check_private(path.parent)
    except (OSError, ValueError, RuntimeError):
        raise unavailable() from None
    return path


def _identity(value: dict) -> None:
    """Check pending-null versus delivered identity fields without inferring account ownership."""
    if value["state"] == "pending":
        if any(
            value[k] is not None
            for k in (
                "account_id",
                "key_id",
                "credential_sha256",
                "expires_at",
                "delivery_expires_at",
            )
        ):
            raise ValueError
        return
    for name, pattern in (
        ("account_id", r"[1-9][0-9]{0,19}"),
        ("key_id", r"[A-Za-z0-9_-]{1,128}"),
        ("credential_sha256", r"[0-9a-f]{64}"),
    ):
        if not isinstance(value[name], str) or not re.fullmatch(pattern, value[name]):
            raise ValueError
    timestamp(value["expires_at"])
    timestamp(value["delivery_expires_at"])


def checked(value: object) -> dict:
    """Reject malformed/future local profiles before selecting a key or consent."""
    try:
        if not isinstance(value, dict):
            raise ValueError
        version = value.get("schema_version")
        expected = FIELDS | ({"content_policy"} if version == PROFILE_V2 else set())
        if set(value) != expected or (
            version == PROFILE_V2 and value["content_policy"] != CONTENT_POLICY
        ):
            raise ValueError
        if (
            version not in {SERVICE, PROFILE_V2}
            or type(value["revision"]) is not int
            or not 0 <= value["revision"] < 2**63
        ):
            raise ValueError
        if value["state"] not in {
            "pending",
            "delivered",
            "active",
            "disabled",
            "removed",
        }:
            raise ValueError
        grant_id(value["grant_id"])
        if value["api_base_url"] != API_BASE or value["scopes"] != SCOPES:
            raise ValueError
        if type(value["auto_upload"]) is not bool or type(value["enabled"]) is not bool:
            raise ValueError
        if value["enabled"] and (
            value["state"] != "active" or not value["auto_upload"]
        ):
            raise ValueError
        _identity(value)
        return value
    except (ValueError, TypeError, KumaError):
        raise unavailable() from None


class LoginStore:
    """Keep proof/key in a native vault and consent in a nonsecret CAS profile.

    Each grant uses its own vault entry; profile publication chooses the active
    entry. Failed file publication never makes an unbound key available to clients.
    """

    def __init__(self, *, create: bool = False, pending: bool = False):
        """Select managed storage without reading a key or contacting a service."""
        self.path = profile_path(create=create)
        if pending:
            self.path = self.path.with_name("pending.json")

    def load(self) -> dict | None:
        """Load the selected nonsecret state; missing profile is not authorization."""
        from ._experiment_files import ProgressFile

        if not self.path.parent.exists():
            return None
        try:
            check_private(self.path.parent)
            if self.path.exists():
                check_private(self.path)
            result = ProgressFile(self.path).load()
            return None if result is None else checked(result)
        except (KumaError, OSError):
            raise unavailable() from None

    def save(self, value: dict, previous: dict | None) -> dict:
        """Publish a closed revision with CAS, outside any HTTP or vault operation."""
        from ._experiment_files import ProgressFile

        result = dict(
            value, revision=0 if previous is None else previous["revision"] + 1
        )
        checked(result)
        try:
            check_private(self.path.parent)
            if self.path.exists():
                check_private(self.path)
            ProgressFile(self.path).save(
                result, None if previous is None else previous["revision"]
            )
            _windows_private(self.path)
            check_private(self.path)
        except (KumaError, OSError):
            raise unavailable() from None
        return result

    def secret(self, grant: str) -> dict:
        """Read one exact grant's proof/key, never scan or expose existing vault entries."""
        try:
            raw = vault().get_password(SERVICE, grant_id(grant))
            if raw is None:
                raise MissingSecret(
                    "Login key is missing", code="login_storage_unavailable"
                )
            if not isinstance(raw, str) or len(raw) > 4096:
                raise ValueError
            from .repository.case_artifact_io import _unique_object

            value = json.loads(raw, object_pairs_hook=_unique_object)
            if not isinstance(value, dict) or set(value) != {"verifier", "api_key"}:
                raise ValueError
            if value["verifier"] is not None and (
                not isinstance(value["verifier"], str)
                or not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", value["verifier"])
            ):
                raise ValueError
            if value["api_key"] is not None:
                from .config import validate_api_key

                validate_api_key(value["api_key"])
            return value
        except MissingSecret:
            raise
        except Exception:
            raise unavailable() from None

    def put_secret(self, grant: str, value: dict) -> None:
        """Write only one owned grant entry and read it back before profile/ack publication."""
        try:
            raw = json.dumps(value, separators=(",", ":"), allow_nan=False)
            vault().set_password(SERVICE, grant_id(grant), raw)
            if self.secret(grant) != value:
                raise ValueError
        except Exception:
            raise unavailable() from None

    def remove_secret(self, grant: str) -> None:
        """Delete only the selected owned vault entry, never unrelated credentials."""
        try:
            backend = vault()
            name = grant_id(grant)
            if backend.get_password(SERVICE, name) is not None:
                backend.delete_password(SERVICE, name)
        except Exception:
            raise unavailable() from None


def selected_key(*, base_url: str | None = None) -> str | None:
    """Resolve an explicitly selected browser credential; inactive/mismatched state fails closed."""
    import time

    store = LoginStore()
    profile = store.load()
    if profile is None or profile["state"] == "removed":
        return None
    if base_url is not None and base_url != profile["api_base_url"]:
        raise ConfigurationError(
            "Browser credential belongs to a different service",
            code="login_origin_conflict",
        )
    if (
        profile["state"] not in {"active", "disabled"}
        or timestamp(profile["expires_at"]) <= time.time()
    ):
        raise ConfigurationError(
            "Browser login must be completed or renewed explicitly",
            code="login_required",
        )
    key = store.secret(profile["grant_id"])["api_key"]
    if key is None or fingerprint(key) != profile["credential_sha256"]:
        raise unavailable()
    return key
