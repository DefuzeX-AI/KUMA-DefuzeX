"""Closed metadata and bounded waiting for explicit workspace L1 operations.

This module never starts a review. Report validation remains at the workspace
boundary; wait receives already validated status records from that boundary.
"""

from __future__ import annotations

import copy
import math
import re
import time
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from .errors import KumaTimeoutError, ProviderError, ValidationError
from .trajectory_privacy import REMOTE_WARNING, privacy_operation
from .transport.backend import mapped_error
from .transport.http import response_request_id, response_support_code
from .transport.operations import _poll_response, _start_response


def operation_id(value: Any, *, remote: bool = False) -> str:
    """Require a canonical public UUID without interpreting private Core handles.

    Caller mistakes raise ValidationError; remote mistakes raise ProviderError.
    Errors do not echo the coordinate or underlying UUID parsing text.
    """
    valid = False
    if isinstance(value, str):
        try:
            valid = str(uuid.UUID(value)) == value
        except ValueError:
            valid = False
    if not valid:
        error = ProviderError if remote else ValidationError
        raise error(
            "Invalid trajectory operation ID",
            code="invalid_response" if remote else "validation_error",
        )
    return value


def start_record(value: dict[str, Any]) -> dict[str, Any]:
    """Validate exact accepted metadata, including 100..60000ms poll guidance.

    Replayed terminal starts are metadata only, not a fabricated terminal report.
    The caller must still read status to retrieve its immutable result/error.
    """
    if not isinstance(value, dict):
        raise ProviderError(
            "Invalid trajectory start response", code="invalid_response"
        )
    operation_id(value.get("operation_id"), remote=True)
    if not isinstance(value.get("status"), str):
        raise ProviderError(
            "Invalid trajectory start response", code="invalid_response"
        )
    _start_response(value)
    return value


def status_record(value: dict[str, Any], expected_id: str) -> dict[str, Any]:
    """Validate metadata/state/error shape and bind it to the requested public ID.

    A succeeded result is still untrusted report data: the workspace caller must
    validate its owner coordinate/digest/v5/raw/media fields before returning it.
    This function does not charge, retry, normalize or infer report completion.
    """
    if not isinstance(value, dict) or not isinstance(value.get("status"), str):
        raise ProviderError(
            "Invalid trajectory status response", code="invalid_response"
        )
    operation_id(value.get("operation_id"), remote=True)
    status, _, failure = _poll_response(value, expected_id)
    if status in {"queued", "running"} and set(value) != {"operation_id", "status"}:
        raise ProviderError(
            "Invalid trajectory status response", code="invalid_response"
        )
    if failure is not None:
        code, retryable, message, details = failure
        if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code) is None:
            raise ProviderError(
                "Invalid trajectory failure code", code="invalid_response"
            )
        safe = mapped_error(
            code, retryable=retryable, status=500, message=message, details=details
        )
        value = {
            **value,
            "error": {
                "code": safe.code,
                "retryable": safe.retryable,
                "message": str(safe),
            },
        }
        if safe.details:
            value["error"]["details"] = dict(safe.details)
    return value


def wait_options(timeout: float, interval: float | None) -> tuple[float, float]:
    """Validate finite local wait seconds before any status read or sleep.

    Timeout is a caller wait bound, including queue time, not server execution
    permission. Poll intervals range0.1..60seconds; None uses1second. No interval
    implies provider retry, remote cancellation or another review start.
    """
    chosen = 1.0 if interval is None else interval
    if type(timeout) not in {int, float} or type(chosen) not in {int, float}:
        raise ValidationError("Invalid trajectory wait budget")
    try:
        timeout, chosen = float(timeout), float(chosen)
    except OverflowError:
        raise ValidationError("Invalid trajectory wait budget") from None
    if (
        not math.isfinite(timeout)
        or timeout <= 0
        or not math.isfinite(chosen)
        or not 0.1 <= chosen <= 60
    ):
        raise ValidationError("Invalid trajectory wait budget")
    return float(timeout), float(chosen)


def _expected_trace(value: str | None) -> None:
    """Validate an optional caller recovery coordinate without fetching or granting ownership."""
    if value is None:
        return
    from .trajectory_wire import export_digest

    try:
        export_digest(value, "traces")
    except (ValueError, TypeError):
        raise ValidationError("Invalid expected trajectory trace ID") from None


def wait_for_review(
    read: Callable[[float], Mapping[str, Any]],
    identity: str,
    *,
    timeout: float,
    interval: float | None,
) -> dict[str, Any]:
    """Poll validated status only, never submit or retry a failed HTTP request.

    Args:
        read: Existing authenticated status reader receiving remaining seconds;
            it must bound HTTP to that remaining time and validate terminal data.
        identity: Canonical public operation UUID returned by explicit start.
        timeout: Positive finite caller wait seconds, including durable queue time.
        interval: Optional finite0.1..60second delay; None uses1second.
    Returns:
        The validated flattened terminal review, including an honest stopped one.
    Raises:
        KumaTimeoutError: Local deadline; safe details retain only operation_id.
        KumaError: Existing failed-operation/HTTP error; no automatic retry.
        BaseException: Caller cancellation propagates immediately and does not
            cancel server work or roll back a completed result/fee.
    Side Effects:
        Serial bounded status reads and sleeps, no start call, checkpoint or daemon.
    """
    identity = operation_id(identity)
    timeout, delay = wait_options(timeout, interval)
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise KumaTimeoutError(
                "Trajectory wait timed out; resume the same operation ID.",
                details={"operation_id": identity},
            )
        record = read(remaining)
        request_id = response_request_id(record)
        support_code = response_support_code(record)
        # read owns full validation; recheck operation/state locally to ensure
        # a caller implementation cannot accidentally advance another handle.
        state = status_record(dict(record), identity)
        if state["status"] == "succeeded":
            return dict(state["result"])
        if state["status"] == "failed":
            error = state["error"]
            failure = mapped_error(
                error["code"],
                retryable=error["retryable"],
                status=500,
                message=error.get("message"),
                details=error.get("details"),
                request_id=request_id,
                support_code=support_code,
            )
            # Mark a server-side terminal failure (as opposed to a transport
            # error) so the review facade can explain how to start over.
            failure._operation_failed = True
            raise failure
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(delay, remaining))


class _AsyncReviews:
    """Add explicit L1 methods to TrajectoryClient without a second transport or credential store."""

    @privacy_operation(REMOTE_WARNING)
    def start_review(
        self,
        trace_id: str,
        *,
        idempotency_key: str,
        limits: Mapping[str, Any] | None = None,
        accept_media_omission: bool = True,
        redact_sensitive: bool = True,
    ) -> dict[str, Any]:
        """Explicitly enqueue one owned L1 trajectory review; do not run the Agent.

        Args:
            trace_id: Owned trace document ID returned by upload or list.
            idempotency_key: Required unchanged8..200character ASCII logical key.
                After an unknown start outcome, explicitly reuse the same key,
                body and privacy/media modes; never guess a replacement key.
            limits: Optional strict integer L1 budgets: decisions1..128(default64),
                seconds1..600(600), source_bytes1024..4194304(4194304),
                outbound_bytes1024..8388608(8388608), concurrency1..4(4).
                Limits are aggregate per task, not independent stage allowances.
            accept_media_omission: Strict bool, default True. Permit the explicitly
                supported text/structure projection, not visual understanding.
                Preserve the same choice on status and saved-result recovery.
            redact_sensitive: Strict bool, default True. False authorizes original
                bounded content for this operation and warns before any egress;
                it is not all-account consent or a change to capture retention.
        Returns:
            Exact acceptance metadata with public operation_id UUID, status and
            poll_after_ms. Even a terminal replay requires status to read its result.
        Raises:
            ValidationError: Invalid identifier, key, limits or modes before HTTP.
            KumaError: Authentication, scope, capacity, credit, transport or service error.
            ProviderError: Malformed acceptance. Unexpected HTTP success status
                retains the existing ServiceError transport classification.
        Preconditions:
            The service supports reviews.start and the key has Judge permission.
        Postconditions:
            One logical submission; no synchronous legacy fallback or automatic retry.
        Side Effects:
            One authenticated POST expecting202. A newly completed review may charge
            the existing fixed Judge fee. Timeout does not prove no work was accepted.
        Security/Privacy:
            Uses existing owner/operation-scoped choices; no provider credentials,
            raw request checkpoint, implicit upload or local Agent execution is added.
        """
        if limits is not None and not isinstance(limits, Mapping):
            raise ValidationError("Invalid trajectory review budgets")
        data: dict[str, Any] = {"trace_id": trace_id}
        if limits is not None:
            data["limits"] = dict(limits)
        return self.request(
            "reviews.start",
            data,
            idempotency_key=idempotency_key,
            accept_media_omission=accept_media_omission,
            redact_sensitive=redact_sensitive,
        )

    @privacy_operation(REMOTE_WARNING)
    def review_status(
        self,
        operation_id: str,
        *,
        expected_trace_id: str | None = None,
        accept_media_omission: bool = True,
        redact_sensitive: bool = True,
    ) -> dict[str, Any]:
        """Read one owned L1 operation, without starting or retrying model work.

        Args:
            operation_id: Canonical public UUID returned by start_review, not a
                private Core handle, trace ID, request ID or idempotency key.
            expected_trace_id: Optional original owned trace coordinate. When given,
                bind a terminal review to it; None relies on server-owned operation
                binding and does not claim independent original-trace verification.
            accept_media_omission: Strict bool, default True; must match the original
                start. A handle alone cannot grant scoped-result read capability.
            redact_sensitive: Strict bool, default True; preserve the original
                choice. False warns and may return original owner-authorized data.
        Returns:
            operation_id/status and only the selected branch: pending metadata,
            succeeded.result containing a validated flattened completed/stopped
            review, or failed.error with safe existing public error fields.
        Raises:
            ValidationError: Invalid UUID/modes before transport.
            ProviderError: Unknown shape/version, wrong ID/digest or contradictory result.
            KumaError: Existing HTTP/auth/permission/service failures, without retries.
        Preconditions:
            The current credential owns the operation and its original content modes.
        Postconditions:
            Stopped review is not Pass; failed operation is not silently resubmitted.
        Side Effects:
            One read-route POST expecting200. Server may reconcile original once-only
            settlement/release; this request cannot create a second paid review.
        Security/Privacy:
            No arbitrary remote error wording, private handle or server context is exposed.
        """
        _expected_trace(expected_trace_id)
        result = self.request(
            "reviews.status",
            {"operation_id": operation_id},
            accept_media_omission=accept_media_omission,
            redact_sensitive=redact_sensitive,
        )
        if (
            expected_trace_id is not None
            and result["status"] == "succeeded"
            and result["result"]["trace_id"] != expected_trace_id
        ):
            raise ProviderError(
                "Trajectory operation trace mismatch",
                code="invalid_response",
                request_id=response_request_id(result),
            )
        return result

    @privacy_operation(REMOTE_WARNING)
    def wait_review(
        self,
        operation_id: str,
        *,
        expected_trace_id: str | None = None,
        wait_timeout: float = 660,
        poll_interval: float | None = None,
        accept_media_omission: bool = True,
        redact_sensitive: bool = True,
    ) -> dict[str, Any]:
        """Wait synchronously for asynchronous server work using status reads only.

        Args:
            operation_id: Existing public UUID; retain it for explicit later recovery.
            expected_trace_id: Optional original trace coordinate for every terminal
                read. Keep it with the operation ID for defensive recovery binding.
                None relies on the server's original-owner/request binding.
            wait_timeout: Positive finite local wait seconds, default660, including
                durable queue time. This does not extend the server600second execution
                budget or promise that a queued review completes before the wait ends.
            poll_interval: Optional finite delay0.1..60seconds; None uses1second.
                Reads are serial; each HTTP call is capped by the remaining wait budget.
            accept_media_omission: Strict bool, default True, matching original start.
            redact_sensitive: Strict bool, default True, matching original start.
                False warns once for this outer operation; no global permission changes.
        Returns:
            Validated flattened terminal review; review_status may honestly be stopped.
        Raises:
            KumaTimeoutError: Local wait expired; details retain only operation_id.
            KumaError: Safe failed-operation or HTTP error, returned without auto retry.
            ValidationError: Invalid wait/mode/UUID before any read.
            BaseException: Cancellation propagates without dispatching another start.
        Preconditions:
            Use an already accepted operation and its original privacy/media modes.
        Postconditions:
            No paid fallback, replacement key, inferred report or remote cancel is created.
        Side Effects:
            Bounded status reads/sleeps only. Stopping this Python wait does not stop
            server work, refund a fee or remove a completed result. Explicitly call
            wait_review/review_status later with the same ID to recover.
        Security/Privacy:
            No daemon/checkpoint or original source is persisted by this waiter.
        """
        if type(accept_media_omission) is not bool:
            raise ValidationError("accept_media_omission must be a boolean")
        _expected_trace(expected_trace_id)

        def read(remaining: float) -> dict[str, Any]:
            """Bound one cloned transport read without mutating a concurrently used client."""
            reader = copy.copy(self)
            reader._backend = copy.copy(self._backend)
            reader.timeout = min(self.timeout, remaining)
            reader._trajectory_deadline = time.monotonic() + remaining
            if reader._backend is not None:
                reader._backend.timeout = reader.timeout
            return reader.review_status(
                operation_id,
                expected_trace_id=expected_trace_id,
                accept_media_omission=accept_media_omission,
                redact_sensitive=redact_sensitive,
            )

        return wait_for_review(
            read, operation_id, timeout=wait_timeout, interval=poll_interval
        )
