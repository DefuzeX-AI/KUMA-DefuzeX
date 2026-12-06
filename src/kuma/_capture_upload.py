"""One consent-bound, recoverable trajectory import after durable task capture."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
import warnings
from contextlib import suppress

from ._login_store import LoginStore, fingerprint
from ._login_wire import API_BASE, timestamp
from .errors import ConfigurationError, KumaError

_FIELDS = {
    "schema_version",
    "revision",
    "capture_id",
    "binding",
    "content_sha256",
    "request_key",
    "state",
    "trace_id",
    "error",
}
_STATES = {"prepared", "unknown", "uploaded", "failed", "blocked"}
_ERRORS = {
    None,
    "upload_failed",
    "upload_unknown",
    "upload_auth_required",
    "workspace_storage_exceeded",
    "upload_conflict",
}


def _digest(value: object) -> str:
    """Hash canonical finite JSON without logging or storing its private content."""
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode()
    ).hexdigest()


def _consent() -> tuple[dict, str] | None:
    """Require current resolved credential, approved origin and enabled acknowledgment."""
    from .config import resolve_api_key

    store = LoginStore()
    profile = store.load()
    if (
        profile is None
        or profile["state"] != "active"
        or not profile["enabled"]
        or not profile["auto_upload"]
    ):
        return None
    if timestamp(profile["expires_at"]) <= time.time():
        raise ConfigurationError(
            "Browser authorization expired", code="upload_auth_required"
        )
    key = resolve_api_key(required=False)
    if (
        key is None
        or fingerprint(key) != profile["credential_sha256"]
        or profile["api_base_url"] != API_BASE
    ):
        raise ConfigurationError(
            "Automatic upload credential binding changed", code="upload_conflict"
        )
    return profile, key


def _checked(value: dict, expected: dict) -> dict:
    """Reject forged/future or differently bound local recovery records before HTTP."""
    if (
        set(value) != _FIELDS
        or value["schema_version"] != "kuma.capture_upload.v1"
        or type(value["revision"]) is not int
        or value["revision"] < 0
    ):
        raise ConfigurationError(
            "Invalid upload recovery record", code="upload_conflict"
        )
    if value["state"] not in _STATES or value["error"] not in _ERRORS:
        raise ConfigurationError(
            "Invalid upload recovery state", code="upload_conflict"
        )
    for key in ("capture_id", "binding", "content_sha256", "request_key"):
        if value[key] != expected[key]:
            raise ConfigurationError(
                "Upload recovery binding changed", code="upload_conflict"
            )
    import re

    if value["state"] == "uploaded":
        if not isinstance(value["trace_id"], str) or not re.fullmatch(
            r"[0-9a-f]{64}\.traces\.[0-9a-f]{64}", value["trace_id"]
        ):
            raise ConfigurationError(
                "Invalid saved upload receipt", code="upload_conflict"
            )
    elif value["trace_id"] is not None:
        raise ConfigurationError(
            "Contradictory upload recovery state", code="upload_conflict"
        )
    return value


def _prepare(session):
    """Bind exact saved task/evidence and consent, then persist before any dispatch."""
    from ._experiment_files import ProgressFile
    from .trajectory_capture import prepare_observation

    if not session._redact_sensitive:
        session.upload_status = "blocked"
        session.upload_error = "raw_auto_upload_disabled"
        return None
    if not session._document["observation"]["spans"]:
        session.upload_status = "blocked"
        session.upload_error = "empty_capture"
        return None
    consent = _consent()
    if consent is None:
        session.upload_status = "disabled"
        if session._auto_upload is True:
            session.upload_error = "login_consent_required"
        return None
    profile, key = consent
    submission = prepare_observation(
        session._document["observation"], session._document["requirements"]
    )
    upload_args = {"submission": submission}
    if "run_name" in session._document:
        upload_args["run_name"] = session._document["run_name"]
    binding = _digest(
        {
            k: profile[k]
            for k in ("api_base_url", "account_id", "key_id", "credential_sha256")
        }
    )
    # Keep legacy sidecars replayable; named imports also bind their exact metadata.
    body_hash = _digest(upload_args if "run_name" in upload_args else submission)
    request_key = "capture-upload-" + _digest([session.capture_id, binding, body_hash])
    store = ProgressFile(session._directory / (session.capture_id + ".upload.json"))
    expected = {
        "schema_version": "kuma.capture_upload.v1",
        "revision": 0,
        "capture_id": session.capture_id,
        "binding": binding,
        "content_sha256": body_hash,
        "request_key": request_key,
        "state": "prepared",
        "trace_id": None,
        "error": None,
    }
    record = store.load()
    if record is None:
        store.save(expected, None)
        record = expected
    else:
        record = _checked(record, expected)
    # Even a saved receipt is verified by repeating the identical idempotent import;
    # a local arbitrary trace ID is never treated as server proof.
    attempt = dict(
        record,
        revision=record["revision"] + 1,
        state="unknown",
        trace_id=None,
        error=None,
    )
    store.save(attempt, record["revision"])
    session.upload_status = "unknown"
    return store, attempt, upload_args, key


def _send(prepared):
    """Perform one existing trajectory upload, rechecking global consent before dispatch."""
    from .client import KumaClient

    _, record, upload_args, key = prepared
    current = _consent()
    if (
        current is None
        or current[1] != key
        or _digest(
            {
                k: current[0][k]
                for k in ("api_base_url", "account_id", "key_id", "credential_sha256")
            }
        )
        != record["binding"]
    ):
        raise ConfigurationError(
            "Upload consent changed before dispatch", code="upload_conflict"
        )
    return (
        KumaClient(api_key=key, base_url=API_BASE, timeout=15)
        .trajectory(timeout=15)
        .upload(**upload_args, idempotency_key=record["request_key"])
    )


def _finish(session, prepared, response):
    """Publish validated remote identity only if no newer recovery writer has won."""
    store, record, _, _ = prepared
    result = dict(
        record,
        revision=record["revision"] + 1,
        state="uploaded",
        trace_id=response["id"],
        error=None,
    )
    store.save(result, record["revision"])
    session.upload_status, session.uploaded_trace_id = "uploaded", response["id"]
    session.upload_error = None


def _failure(session, exc: Exception, prepared=None) -> None:
    """Retain safe status without replacing Agent exceptions or leaking response/path data."""
    code = getattr(exc, "code", None)
    if not isinstance(code, str):
        code = None
    safe = code if code in _ERRORS and code is not None else "upload_failed"
    if code in {"unauthorized", "auth_invalid", "forbidden"}:
        safe = "upload_auth_required"
    state = "unknown" if prepared is not None else "blocked"
    if safe in {"upload_auth_required", "upload_conflict"}:
        state = "blocked"
    elif safe == "workspace_storage_exceeded":
        state = "failed"
    session.upload_status = state
    session.upload_error = safe
    if prepared is not None:
        store, record, _, _ = prepared
        with suppress(KumaError):
            store.save(
                dict(record, revision=record["revision"] + 1, error=safe, state=state),
                record["revision"],
            )
        # Original prepared identity remains if CAS fails; never overwrite a newer writer.
    with suppress(Exception):
        warnings.warn(
            "Capture saved locally; automatic upload did not complete. Resume explicitly.",
            RuntimeWarning,
            stacklevel=3,
        )
    # Warning filters must not replace the Agent result or original exception.


def upload_sync(session, *, cancelling: bool = False) -> None:
    """Run one bounded optional import; defer on an event loop or existing cancellation."""
    prepared = None
    if session.persistence_status != "saved" or session._auto_upload is False:
        return
    try:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            running = False
        else:
            running = True
        if cancelling or running:
            session.upload_status = "deferred"
            return
        prepared = _prepare(session)
        if prepared is not None:
            _finish(session, prepared, _send(prepared))
    except Exception as exc:
        _failure(session, exc, prepared)


async def upload_async(session, *, cancelling: bool = False) -> None:
    """Offload only the bounded blocking import; cancellation leaves an unknown outcome."""
    prepared = None
    if session.persistence_status != "saved" or session._auto_upload is False:
        return
    try:
        if cancelling:
            session.upload_status = "deferred"
            return
        prepared = _prepare(session)
        if prepared is not None:
            response = await asyncio.to_thread(_send, prepared)
            _finish(session, prepared, response)
    except asyncio.CancelledError:
        session.upload_status, session.upload_error = "unknown", "upload_unknown"
        raise
    except Exception as exc:
        _failure(session, exc, prepared)


def upload_capture(
    identifier: str,
    *,
    repo_path: str | os.PathLike = ".",
    storage_path: str | os.PathLike | None = None,
) -> dict:
    """Explicitly resume one saved redacted task capture using its original consent binding.

    Args:
        identifier: Existing cap_ ID, never a path or external URL.
        repo_path: Original local workspace path, default current directory.
        storage_path: Original external capture parent or None for the default store.
    Returns:
        Safe upload_status, upload_error and uploaded_trace_id; failures retain local data.
    Raises:
        KumaError: Invalid, raw or unreadable capture before dispatch.
    Side Effects:
        Reads the saved capture and consent, updates a nonsecret sidecar and attempts
        at most one identical trajectory import. No browser, paid Judge or new identity.
    """
    from types import SimpleNamespace

    from .capture_store import load_capture

    document, directory = load_capture(
        identifier, repo_path=repo_path, storage_path=storage_path
    )
    if (
        document.get("content_privacy") == "raw"
        or document["observation"].get("content_privacy") == "raw"
    ):
        raise ConfigurationError(
            "Raw captures cannot use automatic upload recovery",
            code="raw_auto_upload_disabled",
        )
    session = SimpleNamespace(
        _document=document,
        _directory=directory,
        capture_id=identifier,
        _auto_upload=True,
        _redact_sensitive=True,
        persistence_status="saved",
        upload_status="disabled",
        upload_error=None,
        uploaded_trace_id=None,
    )
    upload_sync(session)
    return {
        "upload_status": session.upload_status,
        "upload_error": session.upload_error,
        "uploaded_trace_id": session.uploaded_trace_id,
    }
