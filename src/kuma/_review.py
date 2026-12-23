"""One native trajectory review workflow over existing capture and workspace primitives."""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

from ._json_values import FrozenMap
from .errors import KumaError, KumaTimeoutError, ProviderError, ValidationError
from .trajectory_async import _expected_trace, operation_id, wait_options
from .trajectory_privacy import checked_policy
from .trajectory_wire import export_digest


def _source_kind(source: str) -> str:
    """Accept only a capture coordinate, owned trace document coordinate or public UUID.

    No filesystem probing, Mapping/ATIF coercion, URL resolution or identity
    inference occurs; remote owner validation remains the server's responsibility.
    """
    if not isinstance(source, str):
        raise ValidationError(
            "Review source must be a capture ID, trace ID or operation UUID"
        )
    if re.fullmatch(r"cap_[0-9a-f]{32}", source):
        return "capture"
    try:
        export_digest(source, "traces")
    except (ValueError, TypeError):
        operation_id(source)
        return "operation"
    return "trace"


def _key(
    trace_id: str,
    key: str | None,
    limits: dict,
    media: bool,
    privacy: bool,
    retry: bool = False,
) -> str:
    """Bind a new facade request to final trace/engine/budgets/modes, never an old helper key.

    Explicit manual keys retain their exact value. Recovery through older methods
    must keep their original key or UUID, not substitute this facade's auto key.
    ``retry=True`` selects one distinct, recoverable attempt. A lost
    start response must not create another paid operation on re-entry.
    """
    if key is not None:
        if (
            not isinstance(key, str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,199}", key) is None
        ):
            raise ValidationError("A valid trajectory idempotency key is required")
        return key
    from .capture_store import encoded

    seed = {
        "trace_id": trace_id,
        "review_engine": "kuma.l1.v1",
        "limits": limits,
        "accept_media_omission": media,
        "redact_sensitive": privacy,
    }
    if retry:
        seed["attempt"] = "retry-v1"
    return "review-" + hashlib.sha256(encoded(seed)).hexdigest()


def _options(kind: str, options: dict) -> tuple[dict | None, float]:
    """Validate all cross-source options before local capture I/O or authenticated HTTP.

    Existing helpers own finite wait, L1 budget, trace and privacy validation.
    A UUID cannot start work; caller-only capture parameters cannot alter a trace.
    """
    checked_policy(options["redact_sensitive"])
    if type(options["accept_media_omission"]) is not bool:
        raise ValidationError("accept_media_omission must be a boolean")
    _expected_trace(options["expected_trace_id"])
    if type(options["retry"]) is not bool:
        raise ValidationError("retry must be a boolean")
    if options["retry"] and (
        kind == "operation" or options["idempotency_key"] is not None
    ):
        raise ValidationError(
            "retry starts a new review; it cannot be combined with an "
            "operation UUID or an explicit idempotency key"
        )
    timeout, _ = wait_options(options["wait_timeout"], None)
    if kind != "capture" and (
        options["requirements"] is not None
        or options["repo_path"] != "."
        or options["storage_path"] is not None
    ):
        raise ValidationError(
            "requirements and local paths are only valid for capture IDs"
        )
    if kind == "operation":
        if options["idempotency_key"] is not None or options["limits"] is not None:
            raise ValidationError(
                "Operation recovery does not accept new-request key or limits"
            )
        return None, timeout
    if options["expected_trace_id"] is not None:
        raise ValidationError("expected_trace_id is only valid for operation recovery")
    from .capture import _judge_options

    limits, timeout = _judge_options("l1", options["limits"], timeout)
    # Check a manual key before even uploading a capture. This local coordinate
    # is never dispatched or used as the actual automatic identity.
    _key("", options["idempotency_key"], limits, True, True)
    return limits, timeout


def _capture_source(workspace: Any, source: str, options: dict) -> tuple[str, str, Any]:
    """Load/prepare/preflight/upload one immutable capture using the accepted primitives.

    The old helper key returned by _review_inputs is intentionally unused; the
    facade shares its key with direct trace review only after the actual upload ID.
    """
    from .capture import _require_capture_review_migration, _review_inputs
    from .capture_store import load_capture, preflight_capture_write

    document, directory = load_capture(
        source,
        repo_path=options["repo_path"],
        storage_path=options["storage_path"],
        redact_sensitive=options["redact_sensitive"],
    )
    _require_capture_review_migration(document, directory)
    submission, _ = _review_inputs(
        document,
        options["requirements"],
        options["idempotency_key"],
        accept_media_omission=options["accept_media_omission"],
        redact_sensitive=options["redact_sensitive"],
    )
    preflight_capture_write(directory)
    uploaded = workspace.upload(
        submission,
        redact_sensitive=options["redact_sensitive"],
        **({"run_name": document["run_name"]} if "run_name" in document else {}),
    )
    return uploaded["id"], submission["requirements_sha256"], directory


def _wait(
    workspace: Any, identity: str, trace_id: str | None, timeout: float, options: dict
) -> dict:
    """Use status-only recovery and retain the known UUID for either wait or HTTP timeout.

    Cancellation and other failures propagate without new starts, fallback,
    implicit retries or claims that server work was cancelled.
    """
    try:
        return workspace.wait_review(
            identity,
            expected_trace_id=trace_id,
            wait_timeout=timeout,
            accept_media_omission=options["accept_media_omission"],
            redact_sensitive=options["redact_sensitive"],
        )
    except KumaTimeoutError as error:
        error.details = FrozenMap({"operation_id": identity})
        raise


def perform_review(client: Any, source: str, **options: Any) -> dict:
    """Dispatch exactly one source-bound native workflow, without introducing transport/state.

    KumaClient.review owns the public signature and outer privacy warning. This
    coordinator preserves that client's per-HTTP timeout. Capture results are
    saved only after actual trace/rules matching; trace/UUID results stay server
    owned unless the caller explicitly exports them. Same-input/key re-entry is
    durable server recovery, not an automatic retry inside this call.
    """
    kind = _source_kind(source)
    limits, timeout = _options(kind, options)
    workspace = client.trajectory(timeout=client.timeout)
    if kind == "operation":
        return _wait(workspace, source, options["expected_trace_id"], timeout, options)
    rules = directory = None
    trace_id = source
    if kind == "capture":
        trace_id, rules, directory = _capture_source(workspace, source, options)
    identity = _key(
        trace_id,
        options["idempotency_key"],
        limits,
        options["accept_media_omission"],
        options["redact_sensitive"],
        options["retry"],
    )
    accepted = workspace.start_review(
        trace_id,
        idempotency_key=identity,
        limits=limits,
        accept_media_omission=options["accept_media_omission"],
        redact_sensitive=options["redact_sensitive"],
    )
    try:
        result = _wait(workspace, accepted["operation_id"], trace_id, timeout, options)
    except KumaError as error:
        if options["idempotency_key"] is None and getattr(
            error, "_operation_failed", False
        ):
            _explain_retry(error, options["retry"])
        raise
    if kind == "capture":
        from .capture_store import save_review

        if result["trace_id"] != trace_id or result["requirements_sha256"] != rules:
            raise ProviderError("Review does not match the submitted task and rules")
        save_review(directory, result, redact_sensitive=options["redact_sensitive"])
    return result


def _explain_retry(error: KumaError, retry: bool) -> None:
    """Tell the caller that re-running the same request returns this failure.

    The automatic key is derived from the request content, so an identical
    re-run recovers this stored failed operation instead of paying again.
    """
    hint = (
        "This retry also failed. Repeating --retry recovers this attempt. "
        "Only a new explicit idempotency key can start another separately billed review."
        if retry
        else "Re-running the same review returns this stored failure; pass "
        "--retry (retry=True) to start a new, separately billed review."
    )
    if error.args and isinstance(error.args[0], str):
        error.args = (f"{error.args[0]} {hint}", *error.args[1:])
    else:
        error.args = (hint,)
    error.details = FrozenMap({**error.details, "retry_available": not retry})


_STOP_GUIDANCE = {
    "review_call_limit": "The review reached its model call limit. Try a shorter trace.",
    "review_timeout": "The overall review deadline expired. Try a shorter trace.",
    "review_input_limit": "The review exceeded its input budget. Reduce the trace size.",
    "unsupported_inline_media": "Inline media blocked this review. Remove attachments or allow text-only review.",
    "no_reviewable_text": "No reviewable text remained. Include messages, tool results or captions.",
    "media_projection_limit": "The media structure exceeded processing limits. Reduce attachments or nesting.",
    "media_scan_limit": "The media scan exceeded its safety budget. Split the trace or remove embedded media.",
    "media_projection_unsafe": "Media could not be safely separated from text. Put captions in separate fields.",
    "model_unavailable": "The model could not provide a usable result. Try again later or contact support.",
    "model_timeout": "The review model did not respond in time. Consider a new review later.",
}


def notify_review(result):
    """Explain a validated terminal outcome without logging evidence or changing billing."""
    try:
        if result["review_status"] == "stopped":
            reason = result.get("reason")
            if reason not in _STOP_GUIDANCE:
                return
            message = (
                f"Review stopped [{reason}]. {_STOP_GUIDANCE[reason]} "
                "No report was generated and no review fee was charged. "
                "A new review may be billed separately."
            )
        elif media := result["coverage"].get("media_omission"):
            count = len(media["omissions"])
            message = (
                "Report ready. Only text and structure were reviewed. "
                f"Media regions omitted: {count}. See coverage.media_omission.omissions."
            )
        else:
            return
        logging.getLogger("kuma.review").warning("%s", message)
    except Exception:
        # A broken application log handler must never invalidate a paid result.
        return
