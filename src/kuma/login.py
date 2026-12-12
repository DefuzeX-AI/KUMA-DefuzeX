"""Explicit system-browser authorization; no automatic browser or paid operation."""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import time
import warnings
import webbrowser

from . import _login_wire as wire
from ._login_store import (
    PROFILE_V2,
    LoginStore,
    MissingSecret,
    fingerprint,
    selected_key,
)
from .errors import AuthenticationError, ConfigurationError


def _fresh(pending: LoginStore, previous: dict | None, open_browser: bool) -> dict:
    """Create a bounded pending grant without replacing the active selected account."""
    verifier = secrets.token_urlsafe(32)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .decode()
        .rstrip("=")
    )
    status, response = wire.request(
        "start",
        {
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "content_policy": wire.CONTENT_POLICY,
        },
    )
    if status != 201:
        raise wire.invalid()
    response = wire.start_result(response, wire.CONTENT_POLICY)
    grant = response["grant_id"]
    pending.put_secret(grant, {"verifier": verifier, "api_key": None})
    value = {
        "schema_version": PROFILE_V2,
        "content_policy": wire.CONTENT_POLICY,
        "state": "pending",
        "grant_id": grant,
        "api_base_url": wire.API_BASE,
        "account_id": None,
        "key_id": None,
        "credential_sha256": None,
        "expires_at": None,
        "delivery_expires_at": None,
        "auto_upload": False,
        "enabled": False,
        "scopes": wire.SCOPES,
    }
    result = pending.save(value, previous)
    if (
        previous is not None
        and previous["grant_id"] != grant
        and previous["state"] == "pending"
    ):
        active = LoginStore().load()
        if active is None or active["grant_id"] != previous["grant_id"]:
            # A fresh explicit grant abandons only this feature's unissued pending proof.
            # Never enumerate the vault or remove a selected account's credential.
            pending.remove_secret(previous["grant_id"])
    # Only the public matching code is displayed, never proof or API credentials.
    print(
        "Authorize KUMA at "
        + wire.VERIFY_URL
        + " — matching code: "
        + response["user_code"]
    )
    if open_browser:
        try:
            webbrowser.open(
                wire.VERIFY_URL + "#user_code=" + response["user_code"], new=2
            )
        except Exception:
            warnings.warn(
                "Browser could not open; use the displayed authorization URL",
                RuntimeWarning,
                stacklevel=2,
            )
    return result


def _release_replaced_key(store: LoginStore, grant: str) -> None:
    """Keep the old credential recoverable until revocation is confirmed or unnecessary."""
    _revoke_selected_key(store, grant)
    store.remove_secret(grant)


def _revoke_selected_key(store: LoginStore, grant: str) -> bool:
    """Revoke the selected key remotely; return whether the service confirmed it.

    A key missing from the vault cannot be revoked remotely, and an expired or
    already revoked key is rejected with 401 (``unauthorized``). Neither leaves
    anything to revoke, so both return False and let local removal finish.
    Network and other service failures still raise so the user can retry.
    """
    try:
        api_key = store.secret(grant)["api_key"]
    except MissingSecret:
        return False
    if api_key is None:
        return False
    try:
        status, response = wire.request("logout", {}, api_key=api_key)
    except AuthenticationError as exc:
        if exc.code != "unauthorized":
            raise
        return False
    if status != 200 or response != {"status": "revoked"}:
        raise wire.invalid()
    return True


def _activate(pending: LoginStore, profile: dict) -> dict:
    """Ack only durable delivered state, then atomically select this approved account."""
    secret = pending.secret(profile["grant_id"])
    if (
        secret["api_key"] is None
        or fingerprint(secret["api_key"]) != profile["credential_sha256"]
    ):
        raise ConfigurationError(
            "Login delivery binding mismatch", code="login_storage_unavailable"
        )
    if profile["state"] != "active":
        status, response = wire.request(
            "ack",
            {
                "grant_id": profile["grant_id"],
                "code_verifier": secret["verifier"],
                **_policy_fields(profile),
            },
        )
        if status != 200 or response != {
            "status": "acknowledged",
            **_policy_fields(profile),
        }:
            raise wire.invalid()
        profile = pending.save(
            dict(profile, state="active", enabled=profile["auto_upload"]), profile
        )
    active = LoginStore(create=True)
    previous = active.load()
    if (
        previous is not None
        and previous["grant_id"] == profile["grant_id"]
        and previous["state"] == "removed"
    ):
        raise ConfigurationError(
            "Removed login cannot be reactivated; start a fresh authorization",
            code="login_required",
        )
    # A crash after ack is recoverable via the active pending record, not new issuance.
    if previous is None or previous["grant_id"] != profile["grant_id"]:
        if previous is not None and previous["state"] in {"active", "disabled"}:
            # CAS before touching the old grant. A transient failure leaves the
            # acknowledged replacement pending and the old profile disabled.
            previous = active.save(
                dict(previous, state="disabled", enabled=False), previous
            )
            _release_replaced_key(active, previous["grant_id"])
        active.save(profile, previous)
    pending.put_secret(
        profile["grant_id"], {"verifier": None, "api_key": secret["api_key"]}
    )
    pending.save(dict(profile, state="removed", enabled=False), profile)
    return _public_status(profile, secret["api_key"])


def _policy_fields(profile: dict) -> dict:
    """Echo negotiated scope only for v2; never upgrade an old acknowledged grant."""
    return (
        {"content_policy": profile["content_policy"]}
        if profile["schema_version"] == PROFILE_V2
        else {}
    )


def _public_status(profile: dict, key: str) -> dict:
    """Return account/approved-consent metadata without exposing a stored credential."""
    shadowed = bool(
        os.environ.get("KUMA_API_KEY") and os.environ["KUMA_API_KEY"] != key
    )
    if shadowed:
        warnings.warn(
            "KUMA_API_KEY overrides the browser account; automatic upload requires a matching credential",
            RuntimeWarning,
            stacklevel=2,
        )
    return {
        "account_id": profile["account_id"],
        "api_base_url": wire.API_BASE,
        "auto_upload": profile["auto_upload"],
        **_policy_fields(profile),
        "expires_at": profile["expires_at"],
        "shadowed": shadowed,
    }


def login(
    *, open_browser: bool = True, timeout: float = 600, resume: bool = True
) -> dict:
    """Authorize a dedicated SDK key in the system browser and reuse it until expiry.

    Args:
        open_browser: Strict bool, default True. False prints the trusted URL/code only.
        timeout: Seconds in (0, 600], bounding polling; cancellation preserves pending recovery.
        resume: Strict bool, default True. Resume an existing pending delivery; False starts
            a fresh explicit authorization, without removing the current active account.
            Active local reuse does not validate server revocation/reset; use False to reauthorize.
    Returns:
        Safe account ID, service URL, approved auto-upload preference, expiry and shadowed flag.
        No key, verifier, browser cookie or JWT is returned.
    Raises:
        KumaError: Invalid input, native vault unavailable, denial/expiry or network/storage failure.
    Preconditions:
        Install the login extra and unlock a supported native credential vault.
    Postconditions:
        A successfully acknowledged key is durably selected; existing manual credentials remain.
    Side Effects:
        Explicit bounded authorization HTTP, optional browser opening, public code display,
        native vault and nonsecret profile writes. No upload, model, Judge or silent renewal.
    Security/Privacy:
        Consent is confirmed on the trusted website. Read/observe includes write/delete;
        no paid scopes are granted. This synchronous API should be offloaded by async callers.
    """
    if (
        type(open_browser) is not bool
        or type(resume) is not bool
        or type(timeout) not in (int, float)
        or not 0 < timeout <= 600
    ):
        raise ConfigurationError("Invalid login options", code="login_invalid")
    pending = LoginStore(create=True, pending=True)
    previous = pending.load()
    active = LoginStore().load()
    if (
        resume
        and (previous is None or previous["state"] == "removed")
        and active is not None
        and active["state"] in {"active", "disabled"}
    ):
        return _public_status(active, selected_key())
    if (
        not resume
        and previous is not None
        and previous["state"] in {"active", "delivered"}
    ):
        raise ConfigurationError(
            "Finish the pending login before starting another", code="login_pending"
        )
    recoverable = previous is not None and previous["state"] in {
        "pending",
        "delivered",
        "active",
    }
    profile = (
        previous if resume and recoverable else _fresh(pending, previous, open_browser)
    )
    if profile["state"] in {"delivered", "active"}:
        return _activate(pending, profile)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        secret = pending.secret(profile["grant_id"])
        status, response = wire.request(
            "exchange",
            {
                "grant_id": profile["grant_id"],
                "code_verifier": secret["verifier"],
                **_policy_fields(profile),
            },
            timeout=min(15, max(0.001, deadline - time.monotonic())),
        )
        if status == 202:
            if (
                response
                != {"status": "pending", "interval": 5, **_policy_fields(profile)}
                or type(response["interval"]) is not int
            ):
                raise wire.invalid()
            time.sleep(min(5, max(0, deadline - time.monotonic())))
            continue
        if status != 200:
            raise wire.invalid()
        # An acknowledgment without locally retained delivery must never issue another key.
        issued = wire.issued_result(
            response, profile["grant_id"], profile.get("content_policy")
        )
        if wire.timestamp(issued["delivery_expires_at"]) <= time.time():
            raise ConfigurationError(
                "Login delivery expired; authorize again explicitly",
                code="login_required",
            )
        pending.put_secret(
            profile["grant_id"],
            {"verifier": secret["verifier"], "api_key": issued["api_key"]},
        )
        fields = {
            k: issued[k]
            for k in (
                "account_id",
                "key_id",
                "expires_at",
                "delivery_expires_at",
                "auto_upload",
            )
        }
        profile = pending.save(
            dict(
                profile,
                **fields,
                state="delivered",
                credential_sha256=fingerprint(issued["api_key"]),
            ),
            profile,
        )
        return _activate(pending, profile)
    raise ConfigurationError(
        "Browser authorization timed out; resume login explicitly", code="login_pending"
    )


def set_auto_upload(enabled: bool) -> None:
    """Locally disable or re-enable the profile's previously approved upload consent.

    Args:
        enabled: Strict bool; True cannot grant consent previously denied in the browser.
    Returns:
        None.
    Raises:
        ConfigurationError: No acknowledged matching profile, unavailable vault or missing consent.
    Side Effects:
        One local CAS update; no network. Already dispatched requests cannot be recalled.
    """
    if type(enabled) is not bool:
        raise ConfigurationError("Upload preference must be a boolean")
    store = LoginStore()
    profile = store.load()
    if (
        profile is None
        or profile["state"] not in {"active", "disabled"}
        or (enabled and not profile["auto_upload"])
    ):
        raise ConfigurationError(
            "Browser upload consent is unavailable", code="login_consent_required"
        )
    if enabled:
        selected_key()
    store.save(
        dict(profile, enabled=enabled, state="active" if enabled else "disabled"),
        profile,
    )


def logout(*, revoke: bool = True) -> dict:
    """Disable this managed profile and optionally revoke only its grant-derived key.

    Args:
        revoke: Strict bool, default True. False performs local-only removal, not server revocation.
    Returns:
        Fixed local status and server_revoked bool, never a secret. server_revoked
        is True only when the service confirmed revocation; a key that was missing
        from the vault, or already expired/revoked (401), is removed locally with
        server_revoked False.
    Raises:
        KumaError: Storage or remote revocation failure; local consent is already disabled.
    Side Effects:
        Disables consent before HTTP; removes only the selected vault key. Legacy manual
        keys and saved/remote captures remain. No account-wide revocation or data deletion.
    """
    if type(revoke) is not bool:
        raise ConfigurationError("revoke must be a boolean")
    store = LoginStore()
    profile = store.load()
    if profile is None or profile["state"] == "removed":
        return {"status": "not_logged_in", "server_revoked": False}
    profile = store.save(dict(profile, state="disabled", enabled=False), profile)
    server_revoked = revoke and _revoke_selected_key(store, profile["grant_id"])
    # Delete the vault entry before marking the profile removed: if deletion
    # fails the profile stays "disabled" and a retried logout can finish it.
    store.remove_secret(profile["grant_id"])
    store.save(dict(profile, state="removed"), profile)
    pending = LoginStore(pending=True)
    waiting = pending.load()
    if (
        waiting is not None
        and waiting["grant_id"] == profile["grant_id"]
        and waiting["state"] != "removed"
    ):
        pending.save(dict(waiting, state="removed", enabled=False), waiting)
    return {"status": "removed", "server_revoked": server_revoked}
