"""Authenticated trajectory workflows through KUMA; no separate storage or model credentials in clients."""

from __future__ import annotations

import base64
import copy
import gzip
import hashlib
import json
import os
import re
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from ._run_name import validate_run_name
from .errors import (
    AuthenticationError,
    KumaError,
    PermissionDeniedError,
    ProviderError,
    ValidationError,
)
from .evidence.trace_tool_content import normalize_tool_content
from .trajectory_async import _AsyncReviews, operation_id
from .trajectory_capture import prepare_submission
from .trajectory_l1 import LIMIT_BOUNDS
from .trajectory_privacy import REMOTE_WARNING, privacy_operation
from .trajectory_reports import check_input as check_report_input
from .trajectory_requirements import validate_requirements
from .trajectory_storage import check_storage_input
from .trajectory_wire import export_digest, validate_export_scope, validate_response
from .transport.backend import _validate_timeout
from .transport.http import _ResponsePayload, response_request_id, response_support_code

READ_ACTIONS = frozenset(
    {
        "workspace.usage",
        "reports.get",
        "reports.list",
        "reports.export",
        "artifacts.delete_preview",
        "requirements.get",
        "requirements.list",
        "traces.get",
        "traces.list",
        "reviews.get",
        "reviews.list",
        "reviews.status",
        "datasets.get",
        "datasets.list",
        "experiments.get",
        "experiments.list",
        "experiments.compare",
        "feedback.get",
        "feedback.list",
        "requirements.export",
        "traces.export",
        "reviews.export",
        "datasets.export",
        "experiments.export",
        "feedback.export",
    }
)
WRITE_ACTIONS = frozenset(
    {
        "artifacts.delete",
        "reports.create",
        "requirements.save",
        "traces.import",
        "traces.delete",
        "datasets.create",
        "experiments.create",
        "feedback.submit",
    }
)


def _safe(
    value: Any, *, remote: bool = False, redact_sensitive: bool = True
) -> dict[str, Any]:
    """Validate a detached request/response graph while keeping failure diagnostics safe.

    Args:
        value: Caller-owned JSON graph; must normalize to a bounded object.
        remote: False validates/redacts local request content. True delegates to
            the response validator, which rejects rather than rewrites content.
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; existing redaction cannot be undone.
    Returns:
        Detached dictionary, potentially containing original sensitive content when
        explicitly permitted. Safe exceptions do not imply that returned data is redacted.
    Raises:
        ValidationError: Local graph is invalid or cannot satisfy the privacy boundary.
        ProviderError: Remote graph fails the response boundary.
    """
    if remote:
        return _remote_safe(value, redact_sensitive=redact_sensitive)
    result, status = normalize_tool_content(
        value, redact=True, _redact_sensitive=redact_sensitive
    )
    if status != "present" or not isinstance(result, dict):
        raise ValidationError(
            "Trajectory data is invalid or requires privacy correction",
            code="trajectory_invalid",
        )
    return result


def _validate_submission(
    submission: Mapping[str, Any], *, redact_sensitive: bool = True
) -> dict[str, Any]:
    """Run the shared upload-local preflight without transport or metadata defaults.

    Preserve the existing bounded privacy check, exact envelope keys, canonical
    preparation and requirements/hash equality. No authentication, I/O or request
    occurs. The uploader separately validates its explicit transport metadata.
    """
    value = _safe(submission, redact_sensitive=redact_sensitive)
    if (
        set(value)
        != {
            "schema_version",
            "bundle",
            "requirements",
            "requirements_sha256",
            "observation_id",
            "inventory",
        }
        or value["schema_version"] != "kuma.trajectory_submission.v1"
    ):
        raise ValidationError("Invalid trajectory submission")
    safe = prepare_submission(
        value["bundle"],
        value["requirements"],
        observation_id=value["observation_id"],
        inventory=value["inventory"],
        redact_sensitive=redact_sensitive,
    )
    if safe != value:
        raise ValidationError("Trajectory requirements revision does not match content")
    return safe


def _validate_run_name(run_name: str | None) -> None:
    """Reuse the upload metadata boundary, including its protected privacy check."""
    if run_name is not None and (
        not isinstance(run_name, str)
        or not run_name.strip()
        or len(run_name) > 200
        or _safe({"run_name": run_name}) != {"run_name": run_name}
    ):
        raise ValidationError("Invalid trajectory run name")


def _remote_safe(value: Any, *, redact_sensitive: bool = True) -> dict[str, Any]:
    """Admit an eight-MiB finite response with existing depth/privacy primitives, without rewriting it.

    Args:
        value: Untrusted remote JSON object; copied and checked for finite values,
            depth, eight-MiB encoded size and the selected privacy policy.
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; existing redaction cannot be undone.
    Returns:
        Detached validated response without rewriting values; explicit raw mode can
        contain sensitive content and callers remain responsible for its handling.
    Raises:
        ProviderError: Invalid or disallowed content, with safe diagnostics that
            never echo the remote graph or the underlying exception.
    """
    from .repository.privacy import scan_sensitive_json
    from .repository.tool_capabilities import _plain_json

    failed, result = False, None
    try:
        result = _plain_json(dict(value) if isinstance(value, dict) else value)
        if (
            not isinstance(result, dict)
            or len(
                json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
            )
            > 8 * 1024 * 1024
            or (
                redact_sensitive
                and scan_sensitive_json(result, location="trajectory_response")
            )
        ):
            raise ValueError("Invalid trajectory response")
    except Exception:
        failed = True
    if failed:
        raise ProviderError(
            "Invalid trajectory workspace response", code="invalid_response"
        )
    return result


# Failures that apply to the account rather than one trace; the progress_path
# variant treats the same codes as terminal (see _experiment_progress).
_ACCOUNT_FAILURE_CODES = frozenset(
    {"invalid_api_key", "forbidden", "quota_exhausted", "workspace_storage_exceeded"}
)


def _is_account_failure(error: KumaError) -> bool:
    """Return whether a review failure applies to every trace, not just one."""
    return (
        isinstance(error, (AuthenticationError, PermissionDeniedError))
        or error.code in _ACCOUNT_FAILURE_CODES
    )


def _check_experiment_budget(trace_id: str, limits: Any) -> None:
    """Validate an experiment budget once, as the progress_path variant does.

    An invalid budget is the caller's error, not one failure per trace.
    """
    if limits is not None and not isinstance(limits, Mapping):
        raise ValidationError("Invalid trajectory review budget")
    _review_input(
        {
            "trace_id": trace_id,
            **({"limits": dict(limits)} if limits is not None else {}),
        }
    )


def _review_input(value: dict[str, Any], *, asynchronous: bool = False) -> None:
    """Validate owned review input before dispatch, retaining separate legacy/L1 budgets.

    The asynchronous selector is internal action dispatch, not a caller-supplied
    wire flag. New L1 limits count actual aggregate provider calls/bytes; they
    never widen legacy reviews.run or change its existing request identity.
    """
    bounds = {
        "decisions": (1, 12),
        "tool_calls": (1, 24),
        "evidence_characters": (1000, 120000),
        "seconds": (1, 900),
        "source_characters": (1000, 4194304),
        "chunk_characters": (1000, 350000),
    }
    if asynchronous:
        bounds = LIMIT_BOUNDS
    identity, limits = value.get("trace_id"), value.get("limits", {})
    if (
        set(value) - {"trace_id", "limits"}
        or not isinstance(identity, str)
        or re.fullmatch(r"[0-9a-f]{64}\.traces\.[0-9a-f]{64}", identity) is None
        or not isinstance(limits, dict)
        or set(limits) - set(bounds)
    ):
        raise ValidationError("Invalid trajectory review input")
    for key, number in limits.items():
        lower, upper = bounds[key]
        if type(number) is not int or not lower <= number <= upper:
            raise ValidationError("Invalid trajectory review budget")


def _experiment_key(name, dataset_id, trace_id, key, limits, media, privacy):
    """Derive the existing per-trace child key unchanged for both legacy and durable runs."""
    seed = _safe(
        {
            "name": name,
            "dataset_id": dataset_id,
            "trace_id": trace_id,
            "key": key,
            "limits": None if limits is None else dict(limits),
        },
        redact_sensitive=privacy,
    )
    if not privacy:
        seed["redact_sensitive"] = False
    if media:
        seed["accept_media_omission"] = True
    return (
        "experiment-"
        + hashlib.sha256(
            json.dumps(seed, sort_keys=True, ensure_ascii=True).encode()
        ).hexdigest()
    )


def _workspace_input(action: str, data: dict) -> None:
    """Check action-specific metadata before authentication or HTTP dispatch."""
    check_storage_input(action, data)
    check_report_input(action, data)
    if action == "traces.list" and "run_name" in data:
        validate_run_name(data["run_name"])
        if data.get("ungrouped") is True:
            raise ValidationError("run_name and ungrouped=True cannot be combined")
    if action == "traces.delete" and (
        set(data) != {"id"}
        or not isinstance(data.get("id"), str)
        or re.fullmatch(r"[0-9a-f]{64}\.traces\.[0-9a-f]{64}", data["id"]) is None
    ):
        raise ValidationError("Trace deletion requires one valid trace ID")
    if action in {"reviews.run", "reviews.start"}:
        _review_input(data, asynchronous=action == "reviews.start")
    if action == "reviews.status":
        if set(data) != {"operation_id"}:
            raise ValidationError("Invalid trajectory status input")
        operation_id(data["operation_id"])


def _upload_data(
    submission,
    *,
    agent_version=None,
    case_id=None,
    tags=None,
    redact_sensitive=True,
    run_name=None,
):
    """Build exactly the upload data after its shared content and metadata preflight."""
    safe = _validate_submission(submission, redact_sensitive=redact_sensitive)
    _validate_run_name(run_name)
    for text, size in ((agent_version, 80), (case_id, 128)):
        if text is not None and (
            not isinstance(text, str) or not text.strip() or len(text) > size
        ):
            raise ValidationError("Invalid trajectory metadata")
    labels = [] if tags is None else tags
    if (
        not isinstance(labels, list)
        or len(labels) > 32
        or any(not isinstance(t, str) or not t.strip() or len(t) > 120 for t in labels)
    ):
        raise ValidationError("Invalid trajectory tags")
    return {
        "submission": safe,
        "agent_version": agent_version,
        "case_id": case_id,
        "tags": labels,
        **({"run_name": run_name} if run_name is not None else {}),
    }


def _request_data(
    action,
    data,
    *,
    redact_sensitive=True,
    accept_media_omission=False,
    idempotency_key=None,
):
    """Apply the actual request-local gates through the point before authentication."""
    if not isinstance(action, str) or action not in READ_ACTIONS | WRITE_ACTIONS | {
        "reviews.run",
        "reviews.start",
    }:
        raise ValidationError("Unsupported trajectory workspace action")
    if type(accept_media_omission) is not bool:
        raise ValidationError("accept_media_omission must be a boolean")
    if action == "traces.import":
        if (
            not isinstance(data, Mapping)
            or set(data)
            - {"submission", "agent_version", "case_id", "tags", "run_name"}
            or "submission" not in data
        ):
            raise ValidationError("Invalid trace import data")
        _upload_data(
            data["submission"],
            agent_version=data.get("agent_version"),
            case_id=data.get("case_id"),
            tags=data.get("tags"),
            run_name=data.get("run_name"),
            redact_sensitive=redact_sensitive,
        )
    safe = _safe(data, redact_sensitive=redact_sensitive)
    if action == "traces.import":
        from ._json_values import canonical_text

        if canonical_text(safe, ascii=False) != canonical_text(data, ascii=False):
            raise ValidationError(
                "Trace import preflight would change supplied content"
            )
    _workspace_input(action, safe)
    if (action in {"reviews.run", "reviews.start"} or idempotency_key is not None) and (
        not isinstance(idempotency_key, str)
        or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,199}", idempotency_key) is None
    ):
        raise ValidationError("A valid trajectory idempotency key is required")
    return safe


class TrajectoryClient(_AsyncReviews):
    """Manage the complete trajectory workflow using an existing KumaClient credential.

    All writes/submissions are explicit. observe() and export preparation stay local. Model
    review requires judge:run; reads sdk:read; catalog/import/feedback changes sdk:observe.
    """

    def __init__(self, client: Any, *, timeout: float = 180):
        """Reuse existing KUMA configuration without reading a new key or changing parent timeouts.

        Args:
            client: Existing kuma.KumaClient, normally produced by client.trajectory().
            timeout: Positive finite per-request seconds, default 180 for bounded process reviews.
        Raises:
            ConfigurationError: Invalid timeout, before any HTTP request.
        Returns:
            TrajectoryClient sharing the existing credential through a copied transport.
        Side Effects:
            None; a shallow private transport copy disables automatic retries for this capability.
            No model client, tracing platform, credentials file, database or collector is added.
        """
        self._backend = copy.copy(client._backend)
        self.timeout = _validate_timeout(timeout)
        if self._backend is not None:
            self._backend.timeout = self.timeout
            self._backend.max_retries = 0

    @privacy_operation(REMOTE_WARNING)
    def request(
        self,
        action: str,
        data: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
        accept_media_omission: bool = False,
        redact_sensitive: bool = True,
    ) -> dict[str, Any]:
        """Execute one allowlisted workspace command using normal KUMA authentication.

        Args:
            action: Exact supported workspace action; see docs/trajectory-platform.md.
            data: Action-specific finite JSON fields; no owner, provider URL or credentials.
                traces.list accepts an exact safe run_name filter, 1..200 characters
                without surrounding whitespace; no prefix/case/substring matching.
                traces.delete accepts only id, an owned trace coordinate; no source body.
                workspace.usage accepts {}; artifacts.delete_preview requires kind/id;
                artifacts.delete also requires expected_content_sha256 matching the ID.
                See the guide for the seven kinds and closed response fields.
            idempotency_key: Required for reviews.run/start, 8..200 ASCII letters/digits/._:-.
                Reuse unchanged to recover the same logical paid review; never reuse with new input.
            accept_media_omission: Strict bool, default False for legacy raw requests.
                True permits text-and-structure review and scoped artifact reads; media
                is not understood. Changing this option with a manual key conflicts.
            redact_sensitive: Strict bool, default True. False explicitly retains original
                bounded content for this operation only; emits RawContentWarning first.
                Existing redaction cannot be undone.
        Returns:
            Detached user-owned result from kuma.trajectory_workspace.v1, with no automatic pagination.
        Raises:
            ValidationError: Unsupported action, invalid key or unsafe input before HTTP.
            ProviderError: Malformed/private/sensitive remote response. Only this
                response's validated HTTP Request ID is retained for correlation;
                no remote body or arbitrary diagnostic text is added to the error.
            KumaError: Auth/scope, credits, conflicts, feature, timeout or platform failure.
        Side Effects:
            One authenticated public Backend POST, no retries. reviews.run/start may consume the existing
            Judge fee only after completion; imports, storage, labels and reads never invoke Judge.
            traces.delete removes only the selected trace, not dependent snapshots or active work.
            artifacts.delete similarly removes only one workspace row; cached operation
            responses and audit/billing copies remain. Usage/preview are not reservations.
            A timeout is an unknown server outcome; retry explicitly with the same key, not a new key.
        """
        if action == "traces.import":
            from ._trace_check import reject_import, require_import_quality

            data = require_import_quality(data, redact_sensitive=redact_sensitive)
        try:
            safe = _request_data(
                action,
                data,
                redact_sensitive=redact_sensitive,
                accept_media_omission=accept_media_omission,
                idempotency_key=idempotency_key,
            )
        except ValidationError:
            if action == "traces.import":
                reject_import(
                    "request_rejected",
                    "/",
                    "Check import metadata, privacy mode, size, nesting and optional idempotency key.",
                )
            raise
        if self._backend is None:
            raise AuthenticationError("Set KUMA_API_KEY or pass api_key to KumaClient.")
        mode = (
            "read"
            if action in READ_ACTIONS
            else "write"
            if action in WRITE_ACTIONS
            else "review"
        )
        command = {"action": action, "data": safe}
        if not redact_sensitive:
            command["redact_sensitive"] = False
        if accept_media_omission:
            command["accept_media_omission"] = True
        response = self._backend.json(
            "POST",
            f"/sdk/trajectory/{mode}/",
            command,
            idempotency_key=idempotency_key or "trajectory-" + uuid.uuid4().hex,
            _expected_status=202 if action == "reviews.start" else 200,
            _deadline=getattr(self, "_trajectory_deadline", None),
        )
        request_id, support_code = (
            response_request_id(response),
            response_support_code(response),
        )
        try:
            response = _safe(response, remote=True, redact_sensitive=redact_sensitive)
            checked = validate_response(
                response,
                action,
                safe,
                accept_media_omission=accept_media_omission,
                redact_sensitive=redact_sensitive,
            )
            if (
                action == "traces.list"
                and "run_name" in safe
                and any(
                    item["summary"].get("run_name") != safe["run_name"]
                    for item in checked["items"]
                )
            ):
                raise ProviderError(
                    "Invalid trace run-name filter result", code="invalid_response"
                )
        except ProviderError as error:
            error.request_id = request_id
            raise
        if action == "reviews.status":
            return _ResponsePayload(checked, request_id, support_code)
        return checked

    @privacy_operation(REMOTE_WARNING)
    def save_requirements(
        self, requirements: Mapping[str, Any], *, redact_sensitive: bool = True
    ) -> dict[str, Any]:
        """Explicitly save one caller requirements revision.

        Args:
            requirements: Complete v1 requirements mapping; validated locally before transport.
            redact_sensitive: Strict bool, default True. False explicitly retains original
                bounded content for this operation only; emits RawContentWarning first.
                Existing redaction cannot be undone.
        Returns:
            Owned immutable requirements receipt with ID, hash and display summary.
        Raises:
            ValidationError: Invalid or sensitive profile before HTTP; request errors also apply.
        Side Effects:
            One authenticated write, without model calls or Judge charges. Content is immutable.
        """
        return self.request(
            "requirements.save",
            {
                "requirements": validate_requirements(
                    requirements, redact_sensitive=redact_sensitive
                )
            },
            redact_sensitive=redact_sensitive,
        )

    @privacy_operation(REMOTE_WARNING)
    def export(
        self,
        kind: str,
        identity: str,
        *,
        accept_media_omission: bool = True,
        redact_sensitive: bool = True,
    ) -> bytes:
        """Retrieve an exact canonical JSON artifact without changing large integers or source types.

        Args:
            kind: requirements, traces, reviews, datasets, experiments or feedback.
            identity: Owned document ID returned by the workspace.
            accept_media_omission: Strict bool, default True to read scoped artifacts.
                False retains legacy request semantics and rejects media-scoped reports.
            redact_sensitive: Strict bool, default True. False explicitly retains original
                bounded content for this operation only; emits RawContentWarning first.
                Existing redaction cannot be undone.
        Returns:
            UTF-8 JSON bytes bound to the requested ID digest, at most 6 MiB uncompressed.
            Response identity, category, declared digest and decoded-byte hash must agree.
            The caller owns saving the bytes.
        Raises:
            ValidationError: Unsupported category or malformed/category-mismatched ID;
                rejected before HTTP. Standard request errors also apply.
            ProviderError: Bad encoding, expansion limit or mismatched content hash.
        Side Effects:
            One read-only POST; no local file, model, credit or automatic retry.
        """
        if not isinstance(kind, str) or kind + ".export" not in READ_ACTIONS:
            raise ValidationError("Invalid trajectory export category")
        try:
            expected_digest = export_digest(identity, kind)
        except ValueError:
            raise ValidationError("Invalid trajectory export identity") from None
        result = self.request(
            kind + ".export",
            {"id": identity},
            accept_media_omission=accept_media_omission,
            redact_sensitive=redact_sensitive,
        )
        failed, raw = False, b""
        try:
            import io

            with gzip.GzipFile(
                fileobj=io.BytesIO(base64.b64decode(result["content"], validate=True))
            ) as stream:
                raw = stream.read(6 * 1024 * 1024 + 1)
            if (
                len(raw) > 6 * 1024 * 1024
                or result["sha256"] != expected_digest
                or hashlib.sha256(raw).hexdigest() != result["sha256"]
            ):
                raise ValueError("Invalid artifact size or hash")
        except (ValueError, TypeError, KeyError, OSError, EOFError):
            failed = True
        if failed:
            raise ProviderError("Invalid trajectory export", code="invalid_response")
        validate_export_scope(
            raw,
            kind,
            accept_media_omission=accept_media_omission,
            redact_sensitive=redact_sensitive,
            document_id=identity,
        )
        return raw

    @privacy_operation(REMOTE_WARNING)
    def upload(
        self,
        submission: Mapping[str, Any],
        *,
        agent_version: str | None = None,
        case_id: str | None = None,
        tags: list[str] | None = None,
        redact_sensitive: bool = True,
        idempotency_key: str | None = None,
        run_name: str | None = None,
    ) -> dict[str, Any]:
        """Explicitly import a prepared submission with declared version/case/tags; never evaluates it.

        Args:
            submission: v1 prepare_submission/prepare_observation output, revalidated before HTTP.
            agent_version: Optional caller build/model label up to 80 characters, not verified identity.
            case_id: Optional stable caller test-case ID up to 128 characters; required for version matching.
            tags: Optional list of up to 32 labels of 1..120 characters, default empty.
            redact_sensitive: Strict bool, default True. False explicitly retains original
                bounded content for this operation only; emits RawContentWarning first.
                Existing redaction cannot be undone.
            idempotency_key: Optional stable8..200 ASCII request key for unchanged import replay;
                None retains the existing generated-key behavior. Does not start Judge.
            run_name: Optional nonblank, safe grouping label, at most 200 characters.
                None omits the field and preserves legacy import identity. This is not
                recorded Agent identity or the transient capture session name.
        Returns:
            Owned trace document receipt; unchanged content reuses its content identity.
        Raises:
            ValidationError: Invalid/mismatched input before HTTP; standard request errors also apply.
        Side Effects:
            One explicit Backend write; no model, credits or file changes.
        """
        data = {
            "submission": submission,
            "agent_version": agent_version,
            "case_id": case_id,
            "tags": [] if tags is None else tags,
            **({"run_name": run_name} if run_name is not None else {}),
        }
        return self.request(
            "traces.import",
            data,
            redact_sensitive=redact_sensitive,
            idempotency_key=idempotency_key,
        )

    @privacy_operation(REMOTE_WARNING)
    def upload_atif(
        self,
        document: Mapping[str, Any],
        requirements: Mapping[str, Any],
        *,
        agent_version: str | None = None,
        case_id: str | None = None,
        tags: list[str] | None = None,
        redact_sensitive: bool = True,
        run_name: str | None = None,
    ) -> dict[str, Any]:
        """Upload existing ATIF without collecting or executing an Agent.

        Args:
            document: ATIF 1.0..1.8 source JSON; original recorded metadata is preserved.
                Every root/child declares nonblank agent.name and agent.version,
                each at most 200 characters; missing identity fails before HTTP.
                Versions before 1.7 require a recorded string session_id; references
                remain inert and are never upgraded or resolved.
                Optional root IDs and 1.7/1.8 sessions retain absence/null. Missing root IDs or
                cross-scope repeated IDs use explicitly marked derived coordinates.
            requirements: Actual reviewed v1 requirements; unknown tools stay null.
            agent_version: Optional caller build label, at most 80 characters.
            case_id: Optional stable task identity, at most 128 characters.
            tags: Optional list of at most 32 metadata labels, each 1..120 characters.
            redact_sensitive: Strict bool, default True. False explicitly retains original
                bounded content for this operation only; emits RawContentWarning first.
                Existing redaction cannot be undone.
            run_name: Optional nonblank, safe grouping label, at most 200 characters.
                None preserves legacy omission; no name is inferred from ATIF or capture.
        Returns:
            Owned trace receipt from upload(); no model review is automatically requested.
        Raises:
            ValidationError: Unsafe/invalid/oversized source or declarations before HTTP.
            KumaError: Existing authentication, scope, transport or storage errors.
        Side Effects:
            One explicit Backend write using the existing Kuma key. No file/URL resolution,
            model calls or Judge credit consumption; the caller's source object is unchanged.
        """
        from ._trace_check import require_upload_quality
        from .trajectory_atif import prepare_atif

        document = require_upload_quality(document, redact_sensitive=redact_sensitive)
        profile = validate_requirements(requirements, redact_sensitive=redact_sensitive)
        bundle = prepare_atif(
            profile["objective"],
            document,
            sample=profile["name"],
            tools=profile["tools"],
            limitations=profile["limitations"],
            redact_sensitive=redact_sensitive,
        )
        return self.upload(
            prepare_submission(bundle, profile, redact_sensitive=redact_sensitive),
            agent_version=agent_version,
            case_id=case_id,
            tags=tags,
            redact_sensitive=redact_sensitive,
            run_name=run_name,
        )

    @privacy_operation(REMOTE_WARNING)
    def evaluate(
        self,
        trace_id: str,
        *,
        idempotency_key: str,
        limits: Mapping[str, Any] | None = None,
        accept_media_omission: bool = True,
        redact_sensitive: bool = True,
    ) -> dict[str, Any]:
        """Request legacy v4 Judge on one owned stored trace, without running the Agent.

        Args:
            trace_id: Owned document ID returned by upload/list, not a model provider trace URL.
            idempotency_key: Required unchanged logical review identity; see request() for constraints.
            limits: Optional integer budgets: decisions 1..12 (default 6), tool_calls 1..24
                (12), evidence_characters 1000..120000 (40000), seconds 1..900 (120),
                source_characters 1000..4194304 (4194304), chunk_characters 1000..350000
                (240000). None leaves defaults to the service; deployment lease/timeout
                constraints may reduce accepted seconds. See docs/trajectory-platform.md.
            accept_media_omission: Strict bool, default True. Permit bounded text-and-structure
                review while preserving the original trace and marking unreviewed media.
                False keeps legacy media rejection. Reuse the original value on recovery.
            redact_sensitive: Strict bool, default True. False explicitly retains original
                bounded content for this operation only; emits RawContentWarning first.
                Existing redaction cannot be undone.
        Returns:
            Completed report with blank human labels, or an explicit stopped artifact with reason.
        Raises:
            ValidationError: Invalid trace ID, key, budget or sensitive input before HTTP.
            ProviderError: Malformed or unsafe remote response.
            KumaError: Missing authentication, scope, credit, timeout or service failure;
                a timeout is an unknown outcome, not evidence that no review occurred.
        Side Effects:
            One explicit billable request; completed review uses the configured Judge fixed fee.
            No hidden retries, gold-label generation or automatic score penalties for retries/gaps.
        """
        data: dict[str, Any] = {"trace_id": trace_id}
        if limits is not None:
            data["limits"] = dict(limits)
        return self.request(
            "reviews.run",
            data,
            idempotency_key=idempotency_key,
            accept_media_omission=accept_media_omission,
            redact_sensitive=redact_sensitive,
        )

    @privacy_operation(REMOTE_WARNING)
    def run_experiment(
        self,
        name: str,
        dataset_id: str,
        *,
        idempotency_key: str,
        limits: Mapping[str, Any] | None = None,
        accept_media_omission: bool = True,
        redact_sensitive: bool = True,
        progress_path: str | os.PathLike | None = None,
        on_progress: Callable[[dict], None] | None = None,
        retry_failed: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Review each frozen dataset trace sequentially and preserve failed/missing cases.

        Args:
            name: Nonblank experiment label up to 200 characters, frozen by the server.
            dataset_id: Owned dataset document with 1..100 ordered trace IDs.
            idempotency_key: Required run identity; deterministic child keys recover completed
                trace reviews on explicit rerun. Changing name, dataset or limits changes children.
            limits: Optional per-trace budgets, forwarded unchanged to evaluate.
            accept_media_omission: Strict bool, default True for text-and-structure review.
                False retains legacy child keys. True binds the mode into generated child
                keys; changing the mode requests separate reviews, not automatic recovery.
            redact_sensitive: Strict bool, default True. False explicitly retains original
                bounded content for this operation only; emits RawContentWarning first.
                Existing redaction cannot be undone.
            progress_path: Optional local JSON checkpoint path, default None (no files and
                legacy behavior). Its parent must exist. Records only bound IDs, keys,
                hashes and safe states, never review bodies; reusing it resumes saved work.
            on_progress: Optional synchronous callback receiving a detached metadata snapshot
                after each atomic write, outside locks. Requires progress_path. Callback
                failure stops new requests while retaining the last saved revision.
            retry_failed: Optional mapping from selected failed/stopped trace IDs to explicit
                8..128-character ASCII attempt tokens. Requires progress_path. Same token
                resumes its attempt; a different token cannot resubmit completed successes.
        Returns:
            Always a dict with exactly experiment, reviews and errors on normal return.
            experiment is a saved experiment receipt (dict), or None only when no review
            artifact was returned. reviews is an ordered list of validated completed/stopped
            review dicts. errors is an ordered list of {trace_id: str, code: str} for
            individual evaluate() KumaError failures; it contains no exception messages.
            If all evaluations raise KumaError, reviews is empty and experiment is None;
            the outer result is never None. A stopped artifact is retained in reviews,
            not errors, and does not establish successful Agent behavior or complete review.
        Raises:
            ValidationError: Invalid name/key before the dataset read, or unsafe child-key
                seed during iteration; these errors are not converted to per-trace errors.
            ProviderError: Invalid dataset response before evaluations begin.
            KumaError: Initial dataset read or final experiment save fails, with no returned
                wrapper. Only KumaError from individual evaluate() calls is accumulated.
            BaseException: Cancellation/KeyboardInterrupt propagates immediately; completed
                remote work is not rolled back. Unexpected non-KumaError also propagates.
            ProviderError: Invalid/conflicting/unavailable checkpoint or callback failure;
                safe progress errors never expose local paths or exception text.
        Preconditions:
            Use an owned frozen dataset and a credential authorized for its traces.
            Batches above 50 require a server supporting the 100-trace limit;
            older servers may reject them. This is not an aggregate-report limit.
            Explicit recovery must preserve name, dataset, limits and the run key.
        Postconditions:
            Normal return preserves each returned artifact or per-trace error in input
            order. A raised read/save/cancellation error does not roll back remote work.
        Security/Privacy:
            Uses the existing authenticated trajectory boundary; errors contain safe
            categories, not exception text. Returned reviews remain caller-owned data.
        Side Effects:
            One dataset read, up to 100 explicit review requests and, only if reviews exist,
            one experiment write. No experiment is saved when every evaluation raises.
            Each newly completed review can charge its configured Judge fee; storage is separate.
            Does not run evaluated Agents, synthesize missing traces or calculate an overall ranking.
            An opted-in checkpoint atomically persists keys before review POSTs. Recovery
            reads saved reviews with original privacy/media settings. File locks cover only
            local transactions; no lock is retained across network calls or callbacks.
        """
        if type(accept_media_omission) is not bool:
            raise ValidationError("accept_media_omission must be a boolean")
        if not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise ValidationError("Invalid experiment name")
        if (
            not isinstance(idempotency_key, str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,199}", idempotency_key)
            is None
        ):
            raise ValidationError("A valid experiment idempotency key is required")
        if progress_path is not None:
            from ._experiment_progress import run_progress

            return run_progress(
                self,
                name=name,
                dataset_id=dataset_id,
                run_key=idempotency_key,
                limits=limits,
                media=accept_media_omission,
                privacy=redact_sensitive,
                path=progress_path,
                callback=on_progress,
                retries=retry_failed,
                safe=_safe,
                child_key=_experiment_key,
                validate_review=_review_input,
            )
        if on_progress is not None or retry_failed is not None:
            raise ValidationError(
                "Progress options require progress_path",
                code="experiment_progress_invalid",
            )
        dataset = self.request(
            "datasets.get", {"id": dataset_id}, redact_sensitive=redact_sensitive
        )
        trace_ids = dataset.get("payload", {}).get("trace_ids")
        if (
            not isinstance(trace_ids, list)
            or not 1 <= len(trace_ids) <= 100
            or any(not isinstance(t, str) for t in trace_ids)
            or len(set(trace_ids)) != len(trace_ids)
        ):
            raise ProviderError(
                "Invalid trajectory dataset response", code="invalid_response"
            )
        _check_experiment_budget(trace_ids[0], limits)
        reviews, errors, blocked = self._experiment_reviews(
            trace_ids,
            name=name,
            dataset_id=dataset_id,
            idempotency_key=idempotency_key,
            limits=limits,
            accept_media_omission=accept_media_omission,
            redact_sensitive=redact_sensitive,
        )
        experiment = (
            self.request(
                "experiments.create",
                {
                    "name": name,
                    "dataset_id": dataset_id,
                    "review_ids": [r["id"] for r in reviews],
                },
                accept_media_omission=accept_media_omission,
                redact_sensitive=redact_sensitive,
            )
            if reviews and not blocked
            else None
        )
        return {"experiment": experiment, "reviews": reviews, "errors": errors}

    def _experiment_reviews(
        self,
        trace_ids: list[str],
        *,
        name: str,
        dataset_id: str,
        idempotency_key: str,
        limits: Any,
        accept_media_omission: bool,
        redact_sensitive: bool,
    ) -> tuple[list[Any], list[dict[str, Any]], bool]:
        """Review each dataset trace; stop sending after an account-wide failure."""
        reviews, errors = [], []
        account_failure: str | None = None
        for trace_id in trace_ids:
            if account_failure is not None:
                # The key, permission or quota failure applies to every
                # remaining trace; do not keep sending requests that must fail.
                errors.append({"trace_id": trace_id, "code": account_failure})
                continue
            child = _experiment_key(
                name,
                dataset_id,
                trace_id,
                idempotency_key,
                limits,
                accept_media_omission,
                redact_sensitive,
            )
            try:
                reviews.append(
                    self.evaluate(
                        trace_id,
                        idempotency_key=child,
                        limits=limits,
                        accept_media_omission=accept_media_omission,
                        redact_sensitive=redact_sensitive,
                    )
                )
            except KumaError as exc:
                errors.append({"trace_id": trace_id, "code": exc.code})
                if _is_account_failure(exc):
                    account_failure = exc.code or "account_unavailable"
        return reviews, errors, account_failure is not None
