"""One consent-bound, recoverable trajectory import after durable task capture."""

from __future__ import annotations

import asyncio
import os
import time
import warnings
from contextlib import nullcontext, suppress

from ._json_values import canonical_digest
from ._login_store import PROFILE_V2, LoginStore, fingerprint
from ._login_wire import API_BASE, CONTENT_POLICY, timestamp
from .errors import ConfigurationError, KumaError
from .trajectory_privacy import capture_operation, warned_substep

_STATES = {"prepared", "unknown", "uploaded", "failed", "blocked"}
_ERRORS = {
    None,
    "upload_failed",
    "upload_unknown",
    "upload_auth_required",
    "workspace_storage_exceeded",
    "upload_conflict",
    "upload_content_consent_required",
}


def _digest(value: object) -> str:
    """Hash canonical finite JSON without logging or storing its private content."""
    return canonical_digest(value, ascii=True)


def _consent(*, raw: bool = False) -> tuple[dict, str] | None:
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
    if raw and (
        profile["schema_version"] != PROFILE_V2
        or profile.get("content_policy") != CONTENT_POLICY
    ):
        raise ConfigurationError(
            "Run kuma login --new to approve user-rules content upload",
            code="upload_content_consent_required",
        )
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


def _binding(profile: dict, raw: bool) -> str:
    """Keep legacy binding bytes; bind new raw scope to its exact acknowledged grant."""
    value = {
        k: profile[k]
        for k in ("api_base_url", "account_id", "key_id", "credential_sha256")
    }
    if raw:
        value.update(
            content_policy=profile["content_policy"],
            grant_id=profile["grant_id"],
            redact_sensitive=False,
        )
    return _digest(value)


def _checked(value: dict, expected: dict) -> dict:
    """Reject forged/future or differently bound local recovery records before HTTP."""
    if (
        set(value) != set(expected)
        or value["schema_version"] != expected["schema_version"]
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
    if expected["schema_version"] == "kuma.capture_upload.v2" and (
        value["content_policy"] != expected["content_policy"]
        or value["grant_id"] != expected["grant_id"]
        or value["redact_sensitive"] is not False
    ):
        raise ConfigurationError(
            "Upload recovery scope changed", code="upload_conflict"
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
    from ._trace_check import prepare_capture_upload

    raw = not session._redact_sensitive
    store = ProgressFile(session._directory / (session.capture_id + ".upload.json"))
    record = store.load()
    if record is not None and record.get("trajectory_format") != "atif":
        return _legacy_recovery(session, store, record, raw)
    with warned_substep():
        submission = prepare_capture_upload(session._document, redact_sensitive=not raw)
    consent = _consent(raw=raw)
    if consent is None:
        session.upload_status = "blocked" if raw else "disabled"
        if raw or session._auto_upload is True:
            session.upload_error = (
                "upload_content_consent_required" if raw else "login_consent_required"
            )
        return None
    profile, key = consent
    binding = _binding(profile, raw)
    upload_args = {"submission": submission}
    if "run_name" in session._document:
        upload_args["run_name"] = session._document["run_name"]
    # Unnamed sidecars keep their original bytes; named imports bind the label.
    body_hash = _digest(upload_args if "run_name" in upload_args else submission)
    request_key = "capture-upload-" + _digest([session.capture_id, binding, body_hash])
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
        "trajectory_format": "atif",
    }
    if raw:
        expected.update(
            schema_version="kuma.capture_upload.v2",
            content_policy=CONTENT_POLICY,
            grant_id=profile["grant_id"],
            redact_sensitive=False,
        )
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


def _legacy_recovery(session, store, record, raw):
    """Never retransmit a historical span import; verify a saved receipt by read only."""
    from .trajectory_capture import prepare_observation

    consent = _consent(raw=raw)
    if consent is None:
        raise ConfigurationError(
            "Matching upload consent is required", code="upload_auth_required"
        )
    profile, key = consent
    binding = _binding(profile, raw)
    with warned_substep():
        submission = prepare_observation(
            session._document["observation"],
            session._document["requirements"],
            redact_sensitive=not raw,
        )
    args = {"submission": submission}
    if "run_name" in session._document:
        args["run_name"] = session._document["run_name"]
    digest = _digest(args if "run_name" in args else submission)
    expected = {
        "schema_version": "kuma.capture_upload.v1",
        "revision": 0,
        "capture_id": session.capture_id,
        "binding": binding,
        "content_sha256": digest,
        "request_key": "capture-upload-"
        + _digest([session.capture_id, binding, digest]),
        "state": "prepared",
        "trace_id": None,
        "error": None,
    }
    if raw:
        expected.update(
            schema_version="kuma.capture_upload.v2",
            content_policy=CONTENT_POLICY,
            grant_id=profile["grant_id"],
            redact_sensitive=False,
        )
    record = _checked(record, expected)
    if record["state"] != "uploaded":
        raise ConfigurationError(
            "Historical span upload outcome is not confirmed. Recover the existing trace ID from workspace history; no new import was sent.",
            code="upload_conflict",
        )
    payload = {"agent_version": None, "case_id": None, "tags": [], **args}
    if raw:
        payload["content_privacy"] = "raw"
    return store, record, {"legacy_payload": payload}, key


def _send(prepared):
    """Perform one existing trajectory upload, rechecking global consent before dispatch."""
    from .client import KumaClient

    _, record, upload_args, key = prepared
    raw = record.get("redact_sensitive") is False
    current = _consent(raw=raw)
    if (
        current is None
        or current[1] != key
        or _binding(current[0], raw) != record["binding"]
    ):
        raise ConfigurationError(
            "Upload consent changed before dispatch", code="upload_conflict"
        )
    with warned_substep():
        workspace = KumaClient(api_key=key, base_url=API_BASE, timeout=15).trajectory(
            timeout=15
        )
        if "legacy_payload" in upload_args:
            from ._json_values import canonical_text

            result = workspace.request(
                "traces.get",
                {"id": record["trace_id"]},
                redact_sensitive=not raw,
                accept_media_omission=True,
            )
            if result["id"] != record["trace_id"] or canonical_text(
                result["payload"], ascii=False
            ) != canonical_text(upload_args["legacy_payload"], ascii=False):
                raise ConfigurationError(
                    "Historical receipt did not match", code="upload_conflict"
                )
            return result
        return workspace.upload(
            **upload_args,
            idempotency_key=record["request_key"],
            redact_sensitive=not raw,
        )


def _finish(session, prepared, response):
    """Publish validated remote identity only if no newer recovery writer has won."""
    store, record, args, _ = prepared
    if "legacy_payload" in args:
        session.upload_status, session.uploaded_trace_id = (
            "uploaded",
            record["trace_id"],
        )
        session.upload_error = None
        return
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
    from ._trace_check import _TraceQualityError

    quality_failure = isinstance(exc, _TraceQualityError)
    safe = code if code in _ERRORS and code is not None else "upload_failed"
    if quality_failure and prepared is None:
        safe = code
        session.upload_findings = [dict(finding) for finding in exc.details["findings"]]
        with suppress(Exception):
            from .capture_v2.integration import IntegrationService

            session.repair_prompt = IntegrationService.initialize(
                session.upload_findings
            )
    if code in {"unauthorized", "auth_invalid", "forbidden"}:
        safe = "upload_auth_required"
    state = "unknown" if prepared is not None else "blocked"
    if safe in {"upload_auth_required", "upload_conflict"}:
        state = "blocked"
    elif safe == "workspace_storage_exceeded":
        state = "failed"
    session.upload_status = state
    session.upload_error = safe
    if prepared is not None and "legacy_payload" not in prepared[2]:
        store, record, _, _ = prepared
        with suppress(KumaError):
            store.save(
                dict(record, revision=record["revision"] + 1, error=safe, state=state),
                record["revision"],
            )
        # Original prepared identity remains if CAS fails; never overwrite a newer writer.
    with suppress(Exception):
        warnings.warn(
            (
                "Capture saved locally; upload blocked. "
                + str(exc)
                + (
                    " See repair_prompt for local integration instructions."
                    if getattr(session, "repair_prompt", None)
                    else ""
                )
                if quality_failure and prepared is None
                else "Capture saved locally; automatic upload did not complete. Resume explicitly."
            ),
            RuntimeWarning,
            stacklevel=3,
        )
    # Warning filters must not replace the Agent result or original exception.


def _validation_scope(session):
    from .capture_v2.trace_mapping.normalize import _OUTCOMES

    registration = getattr(session, "_registration", None)
    mapping = registration.mapping if registration else None
    if mapping is None and _OUTCOMES.get() is None:
        return nullcontext()
    from .capture_v2.trace_mapping.custom import validation_scope

    # A nested upload without a mapping must mask any inherited evidence.
    return validation_scope(mapping, session._document)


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
        with _validation_scope(session):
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
        with _validation_scope(session):
            prepared = _prepare(session)
            if prepared is not None:
                response = await asyncio.to_thread(_send, prepared)
                _finish(session, prepared, response)
    except asyncio.CancelledError:
        session.upload_status, session.upload_error = "unknown", "upload_unknown"
        raise
    except Exception as exc:
        _failure(session, exc, prepared)


@capture_operation(
    "Selected local capture content may be uploaded under acknowledged browser consent."
)
def upload_capture(
    identifier: str,
    *,
    repo_path: str | os.PathLike = ".",
    storage_path: str | os.PathLike | None = None,
    integration: str | os.PathLike | None = None,
) -> dict:
    """Explicitly upload or resume one selected saved capture under matching consent.

    Args:
        identifier: Existing cap_ ID, never a path or external URL.
        repo_path: Original local workspace path, default current directory.
        storage_path: Original external capture parent or None for the default store.
        integration: Optional explicit local directory for JSON-only mapping replay.
    Returns:
        Safe upload_status, upload_error and uploaded_trace_id; local quality
        rejections also include upload_findings (fixed code/location/fix).
        Failures retain local data.
    Raises:
        KumaError: Invalid or unreadable capture before dispatch. Missing new raw
            consent returns a blocked result; use login --new, never a local toggle.
    Side Effects:
        Reads the saved capture and consent, updates a nonsecret sidecar and attempts
        at most one identical trajectory import. No browser, paid Judge or new identity.
    """
    from types import SimpleNamespace

    from .capture_store import load_capture

    document, directory = load_capture(
        identifier, repo_path=repo_path, storage_path=storage_path
    )
    registration = None
    if integration is not None:
        from .capture_v2.integration import IntegrationService

        registration = IntegrationService.register(integration)
        document = IntegrationService.replay(document, registration)
    session = SimpleNamespace(
        _registration=registration,
        repair_prompt=None,
        _document=document,
        _directory=directory,
        capture_id=identifier,
        _auto_upload=True,
        _redact_sensitive=document.get("content_privacy") != "raw",
        persistence_status="saved",
        upload_status="disabled",
        upload_error=None,
        upload_findings=[],
        uploaded_trace_id=None,
    )
    upload_sync(session)
    return {
        "upload_status": session.upload_status,
        "upload_error": session.upload_error,
        "uploaded_trace_id": session.uploaded_trace_id,
        **({"repair_prompt": session.repair_prompt} if session.repair_prompt else {}),
        **(
            {"upload_findings": session.upload_findings}
            if session.upload_findings
            else {}
        ),
    }
