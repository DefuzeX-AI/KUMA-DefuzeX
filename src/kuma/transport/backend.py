"""Authenticated, retry-safe transport for the deployed KUMA SDK API."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import socket
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from http.client import HTTPException
from typing import Any, NoReturn
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .._json_values import JsonStructureError, detach_json, is_finite_number
from .._version import __version__
from ..config import DEFAULT_CASE_MAX_STEPS, resolve_api_key, validate_max_retries
from ..errors import (
    AuthenticationError,
    CaseIntegrityError,
    ConfigurationError,
    KumaError,
    KumaTimeoutError,
    LimitExceededError,
    PermissionDeniedError,
    ProviderError,
    RepoStateMismatchError,
    SensitiveDataError,
    ServiceBusyError,
    ServiceError,
    ValidationError,
)
from ..evidence.runtime_contract import CASEGEN_EVIDENCE_CAPABILITY_ORDER
from ..runtime import is_running_in_docker
from ..updates import schedule_update_check
from ._judge_pricing import EXPECTED_CREDITS_HEADER, announce_prices, multipart_prices
from .error_details import (
    ADMISSION_RULES,
    field_error_message,
    validated_admission_details,
    validated_field_details,
)
from .http import (
    WireResponse,
    header_request_id,
    header_retry_after,
    header_support_code,
    request_timeout,
    retry_delay,
    safe_request_id,
    safe_retry_after,
    safe_support_code,
    validate_request,
    validated_response,
)

DEFAULT_BASE_URL = "https://defuzex.ai/api/agentdefuze"
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_MAX_MULTIPART_BYTES = 8 * 1024 * 1024
_CLIENT_REQUEST_ID_PATTERN = re.compile(r"kreq_[0-9a-f]{32}\Z")
_PUBLIC_ERROR_DETAIL_CODES = frozenset(
    {
        "invalid_request",
        "case_step_limit_exceeded",
        "unsupported_difficulty",
        "strategy_capability_mismatch",
        "model_invalid_response",
        "model_invalid_result",
        "payload_too_large",
    }
)
WireTransport = Callable[
    [str, str, Mapping[str, str], bytes | None, float],
    Mapping[str, Any],
]
_InternalWireTransport = Callable[
    [str, str, Mapping[str, str], bytes | None, float],
    Mapping[str, Any] | WireResponse,
]


class _RemoteError(Exception):
    """Hold a bounded remote failure until it is mapped to a public SDK error."""

    def __init__(
        self,
        status: int,
        payload: Mapping[str, Any] | None = None,
        *,
        request_id: str | None = None,
        support_code: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        """Retain an HTTP failure for later conversion to a public SDK error.

        Args:
            status: HTTP status code returned by the public Backend.
            payload: Parsed public JSON error object. ``None`` means no usable
                response object was available.
            request_id: Optional HTTP response correlation header. Invalid
                spellings are discarded; JSON-body IDs are not trusted.
            support_code: Optional closed opaque response header; never body text.
            retry_after: Optional bounded Retry-After seconds, never raw headers.

        Preconditions:
            ``status`` comes from the HTTP boundary; ``payload`` has already
            passed the bounded response reader when supplied.

        Postconditions:
            The payload is detached into a mutable private copy. The exception
            message contains only the status code and never response text.

        Side Effects:
            None beyond initializing the exception.

        Security/Privacy:
            Callers must map this internal exception through
            :func:`_mapped_remote_error` before exposing it to SDK users.
        """
        self.status = status
        self.request_id = safe_request_id(request_id)
        self.support_code = safe_support_code(support_code)
        self.retry_after = safe_retry_after(retry_after)
        self.payload = dict(payload or {})
        super().__init__(f"HTTP {status}")


def _decode(raw: bytes, status: int) -> Mapping[str, Any]:
    """Decode a bounded response as the required top-level JSON object.

    Args:
        raw: Complete response bytes already limited by :func:`_read_response`.
        status: HTTP status associated with those bytes.

    Returns:
        Parsed finite JSON mapping with at most 256 nested containers, counting
        the root object. Arrays, scalars, and ``null`` are rejected because every
        public Backend response must be an object.

    Raises:
        _RemoteError: UTF-8, JSON parsing/depth, finite values, or top-level shape fails. Its
            replacement payload uses only stable ``invalid_response`` fields.

    Preconditions:
        ``raw`` is no larger than ``_MAX_RESPONSE_BYTES``.

    Postconditions:
        Success returns the decoded mapping without changing it. Failure retains
        no raw response text in the public error envelope.

    Security/Privacy:
        Malformed server content is deliberately replaced rather than echoed.
    """
    try:
        value = detach_json(json.loads(raw.decode("utf-8")))
    except (
        UnicodeDecodeError,
        ValueError,
        RecursionError,
        JsonStructureError,
    ) as exc:
        raise _RemoteError(
            status,
            {"error": {"code": "invalid_response", "retryable": False}},
        ) from exc
    if not isinstance(value, Mapping):
        raise _RemoteError(
            status,
            {"error": {"code": "invalid_response", "retryable": False}},
        )
    return value


def _read_response(response: Any, status: int) -> Mapping[str, Any]:
    """Read and decode one HTTP response without permitting unbounded memory use.

    Args:
        response: File-like HTTP response exposing ``read(size)``.
        status: HTTP status used if JSON decoding must raise ``_RemoteError``.

    Returns:
        Parsed top-level JSON mapping from the bounded response body.

    Raises:
        ServiceError: The body exceeds the 8 MiB SDK response limit, or an HTTP
            protocol/read interruption occurs (retryable ``network_error``).
        _RemoteError: The bounded body is not a valid UTF-8 JSON object.

    Preconditions:
        The caller owns the response lifecycle and will close it.

    Postconditions:
        Reads at most ``_MAX_RESPONSE_BYTES + 1`` bytes, which is sufficient to
        distinguish an allowed body from an oversized one.

    Side Effects:
        Advances the response stream to the consumed position.

    Security/Privacy:
        Raw response bytes never appear in raised SDK messages.
        Decoding, size and interrupted-read failures retain only this response's
        safe header ID. Partial bytes and protocol exception text are discarded.
        User interrupts such as KeyboardInterrupt are not caught.
    """
    request_id = header_request_id(getattr(response, "headers", None))
    raw = None
    timed_out = False
    try:
        raw = response.read(_MAX_RESPONSE_BYTES + 1)
    except TimeoutError:
        timed_out = True
    except (HTTPException, OSError):
        # Connection resets and TLS failures while reading the body are network
        # failures too; urllib only wraps OSError as URLError while sending.
        pass
    if timed_out:
        raise KumaTimeoutError(
            "The KUMA request timed out.",
            code="network_timeout",
            retryable=True,
            request_id=request_id,
        )
    if raw is None:
        raise ServiceError(
            "The KUMA service could not be reached.",
            code="network_error",
            retryable=True,
            request_id=request_id,
        )
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise ServiceError(
            "The KUMA response exceeded the SDK size limit.",
            code="response_too_large",
            request_id=request_id,
        )
    try:
        return _decode(raw, status)
    except _RemoteError as exc:
        exc.request_id = request_id
        raise


class _RejectRedirects(HTTPRedirectHandler):
    """Prevent authenticated Backend requests from leaving their validated URL."""

    def http_error_302(
        self,
        req: Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Mapping[str, str],
    ) -> NoReturn:
        """Close a redirect response and fail before opening its target.

        Args:
            req: Original urllib request, potentially carrying authentication.
            fp: Original response stream, owned and closed by this handler.
            code: Redirect status (301, 302, 303, 307, or 308).
            msg: Untrusted HTTP reason phrase; deliberately ignored.
            headers: Untrusted response headers; Location is never followed.

        Raises:
            ServiceError: Always, with non-retryable ``http_redirect_rejected``.

        Postconditions:
            No redirect request is created, including same-origin redirects and
            HTTPS downgrades. Credentials, bodies, and Location are not echoed.
            BackendClient retains retry ownership; this failure is terminal for
            the current call. Configure the final API URL to proceed.
        """
        fp.close()
        raise ServiceError(
            "The KUMA API returned a redirect. Configure the final API base URL; "
            "authenticated requests do not follow redirects.",
            code="http_redirect_rejected",
            retryable=False,
        )

    http_error_301 = http_error_302
    http_error_303 = http_error_302
    http_error_307 = http_error_302
    http_error_308 = http_error_302


# Keep a private opener: process-global urllib handlers must not opt authentication
# into redirects. The callable remains the transport's injectable I/O boundary.
urlopen = build_opener(_RejectRedirects()).open


def _wire_transport(
    method: str,
    url: str,
    headers: Mapping[str, str],
    body: bytes | None,
    timeout: float,
) -> WireResponse:
    """Perform exactly one HTTP attempt against the validated public Backend URL.

    Args:
        method: Uppercase HTTP method already accepted by ``validate_request``.
        url: Final absolute Backend URL, including the validated SDK path.
        headers: Complete HTTP headers, including authentication and optional
            idempotency key. Values must already be header-safe.
        body: Exact serialized request bytes, or ``None`` for a bodyless request.
        timeout: Positive per-attempt timeout in seconds.

    Returns:
        ``WireResponse`` containing the status and parsed JSON object for a 2xx
        response. Status interpretation remains the caller's responsibility.

    Raises:
        _RemoteError: The server returns an HTTP error response.
        KumaTimeoutError: The socket or URL layer reaches ``timeout``.
        ServiceError: The service is unreachable, its response is oversized, or
            it redirects (``http_redirect_rejected``, never automatically retried).
            HTTP protocol failures are retryable ``network_error``; failures
            before response headers carry no request ID. User interrupts propagate.

    Preconditions:
        ``BackendClient`` has validated the base URL, method, SDK path, body
        size, timeout, API key, and idempotency key. This low-level function must
        not be called with an arbitrary user URL.

    Postconditions:
        Exactly one network attempt has occurred. Every opened response or
        ``HTTPError`` stream is closed before return or raise. No retry occurs
        here; retry ownership remains in ``BackendClient._send``.

    Side Effects:
        Sends one HTTPS request, or approved loopback/Docker-gateway HTTP request.
        A successful response schedules one cached, nonblocking anonymous GitHub
        Release check; KUMA_DISABLE_UPDATE_CHECK=1 disables that separate check.

    Security/Privacy:
        Response text, provider details, and tracebacks are never interpolated
        into user-visible messages. The Authorization header is not logged.
        All redirects are rejected before a follow-up request, even on the same
        origin. Configure the final Backend URL rather than a redirecting alias.
        HTTP error and decoded success responses carry only validated
        X-Request-ID and closed X-KUMA-Support-Code as separate metadata;
        error responses also retain bounded Retry-After seconds for auth outages.
        No other response headers are retained.
    """
    request = Request(url, data=body, headers=dict(headers), method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            result = WireResponse(
                status=response.status,
                payload=_read_response(response, response.status),
                request_id=header_request_id(getattr(response, "headers", None)),
                support_code=header_support_code(getattr(response, "headers", None)),
            )
        schedule_update_check()
        return result
    except HTTPError as exc:
        request_id = header_request_id(exc.headers)
        hint = header_retry_after(exc.headers) if exc.code in {429, 503} else None
        try:
            try:
                payload = _read_response(exc, exc.code)
            except _RemoteError as nested:
                payload = nested.payload
            except KumaError as failure:
                failure._retry_after_seconds = hint
                raise
        finally:
            exc.close()
        raise _RemoteError(
            exc.code,
            payload,
            request_id=request_id,
            support_code=header_support_code(exc.headers),
            retry_after=hint,
        ) from None
    except TimeoutError as exc:
        raise KumaTimeoutError(
            "The KUMA request timed out.",
            code="network_timeout",
            retryable=True,
        ) from exc
    except URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            raise KumaTimeoutError(
                "The KUMA request timed out.",
                code="network_timeout",
                retryable=True,
            ) from exc
        raise ServiceError(
            "The KUMA service could not be reached.",
            code="network_error",
            retryable=True,
        ) from exc
    except HTTPException:
        pass
    # Raise outside the handler so protocol exceptions cannot retain partial
    # response bytes or arbitrary remote text in the public exception chain.
    raise ServiceError(
        "The KUMA service could not be reached.",
        code="network_error",
        retryable=True,
    )


def new_idempotency_key(operation: str) -> str:
    """Create one unpredictable HTTP idempotency key for a logical operation.

    Args:
        operation: Short ASCII operation label such as ``"case"`` or
            ``"judge"``. Letters, digits, and hyphens are accepted.

    Returns:
        Header-safe key beginning with ``sdk-v4-<operation>-`` and containing a
        cryptographically random suffix.

    Raises:
        ConfigurationError: ``operation`` is empty, non-ASCII, or contains a
            character other than a letter, digit, or hyphen.

    Preconditions:
        Call once when creating a new logical operation, then persist/reuse the
        returned value for retries and resume.

    Postconditions:
        Produces a new opaque value; it contains no API key or request payload.

    Security/Privacy:
        The key is correlation metadata, not a credential, but applications
        should still avoid exposing it unnecessarily.
    """
    if (
        not operation
        or not operation.isascii()
        or not operation.replace("-", "").isalnum()
    ):
        raise ConfigurationError("operation must be a simple ASCII identifier")
    return f"sdk-v4-{operation}-{secrets.token_urlsafe(24)}"


def _validate_idempotency_key(value: str) -> str:
    """Validate a caller-stable idempotency key before header construction.

    Args:
        value: Candidate key supplied by the operation/resume layer.

    Returns:
        The unchanged key after validating 1-255 printable, non-space ASCII
        characters.

    Raises:
        ConfigurationError: The value is not text or is empty, oversized,
            non-ASCII, whitespace-containing, or control-character-containing.

    Preconditions:
        The caller intends to place this value in ``Idempotency-Key``.

    Postconditions:
        Success guarantees direct HTTP header representation without newline or
        delimiter injection.
    """
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 255
        or any(ord(character) < 33 or ord(character) > 126 for character in value)
    ):
        raise ConfigurationError(
            "idempotency_key must be 1-255 printable non-space ASCII characters"
        )
    return value


def validate_client_request_id(value: str) -> str:
    """Validate the public request-recovery identifier used by v2 endpoints.

    Args:
        value: Candidate identifier generated by KUMA or supplied to the public
            recovery lookup API.

    Returns:
        The unchanged identifier when it matches ``kreq_`` plus 128-bit lower-
        case hexadecimal entropy.

    Raises:
        ValidationError: If ``value`` is not the exact frozen wire shape.

    Security/Privacy:
        Validation occurs before headers or URLs are constructed, preventing
        control-character injection and accidental routing to another endpoint.
    """
    if (
        not isinstance(value, str)
        or _CLIENT_REQUEST_ID_PATTERN.fullmatch(value) is None
    ):
        raise ValidationError(
            "client_request_id is invalid", code="invalid_client_request_id"
        )
    return value


def _validate_base_url(value: str) -> str:
    """Validate the public Backend origin and normalize only its trailing slash.

    Args:
        value: Absolute public API base URL. Remote services require HTTPS;
            loopback HTTP is allowed for local integration, and the Docker host
            gateway is allowed only from a detected container.

    Returns:
        The same URL with trailing slashes removed. Path spelling and routing are
        otherwise preserved.

    Raises:
        ConfigurationError: The URL is non-text, lacks scheme/host, embeds
            credentials, query, or fragment, uses another scheme, or requests
            remote insecure HTTP.

    Preconditions:
        ``value`` identifies the public Website Backend, never MCP or a provider.

    Postconditions:
        Concatenating a validated ``/sdk/...`` path produces an HTTP(S) URL that
        satisfies the SDK transport policy.

    Security/Privacy:
        Embedded username/password data and arbitrary local-file schemes are
        rejected before any request occurs.
    """
    if not isinstance(value, str):
        raise ConfigurationError("base_url must be an HTTPS URL")
    parsed_url = urlsplit(value)
    if (
        parsed_url.scheme not in {"https", "http"}
        or not parsed_url.hostname
        or parsed_url.username is not None
        or parsed_url.password is not None
        or parsed_url.query
        or parsed_url.fragment
    ):
        raise ConfigurationError("base_url must be an HTTPS URL without credentials")
    loopback_hosts = {"localhost", "127.0.0.1", "::1"}
    docker_host_gateway = (
        parsed_url.hostname == "host.docker.internal" and is_running_in_docker()
    )
    if (
        parsed_url.scheme == "http"
        and parsed_url.hostname not in loopback_hosts
        and not docker_host_gateway
    ):
        raise ConfigurationError(
            "HTTP base_url is allowed only for loopback development or the "
            "Docker host gateway from inside a container"
        )
    return value.rstrip("/")


def _validate_timeout(value: float) -> float:
    """Normalize a per-request timeout without accepting booleans or infinity.

    Args:
        value: Integer or floating-point duration in seconds.

    Returns:
        Equivalent positive finite ``float``.

    Raises:
        ConfigurationError: The value is boolean, non-numeric, non-finite, zero,
            or negative.

    Postconditions:
        The result is safe to pass to the HTTP transport as a blocking timeout.
    """
    if not is_finite_number(value) or value <= 0:
        raise ConfigurationError("timeout must be greater than zero")
    return float(value)


def _error_envelope(
    error: _RemoteError,
) -> tuple[str, bool, str | None, Mapping[str, Any]]:
    """Project a remote failure onto the closed SDK-safe error envelope.

    Args:
        error: Internal HTTP failure containing a parsed response object.

    Returns:
        ``(code, retryable, message, details)`` where arbitrary details are
        discarded except for the per-code closed public detail schemas.

    Preconditions:
        ``error`` has not yet crossed the public SDK exception boundary.

    Postconditions:
        Only typed ``code``, ``retryable``, optional text ``message``, and the
        explicitly validated per-code static public details remain.
        Optional HTTP admission diagnostics use a separate closed validator;
        legacy omission and async operation detail contracts are unchanged.

    Security/Privacy:
        Backend/Core/provider diagnostics cannot flow through ``details``.
    """
    raw = error.payload.get("error")
    envelope = raw if isinstance(raw, Mapping) else {}
    raw_code = envelope.get("code")
    code = raw_code if isinstance(raw_code, str) and raw_code else "service_error"
    raw_retryable = envelope.get("retryable", False)
    retryable = raw_retryable if isinstance(raw_retryable, bool) else False
    raw_message = envelope.get("message")
    message = raw_message if isinstance(raw_message, str) else None
    if code in ADMISSION_RULES and "details" in envelope:
        return (
            code,
            retryable,
            message,
            validated_admission_details(code, envelope["details"]),
        )
    return code, retryable, message, _public_error_details(code, envelope)


def _public_error_details(code: str, envelope: Mapping[str, Any]) -> Mapping[str, Any]:
    """Detach only deployed per-code public details for HTTP and async failures.

    Args:
        code: Validated public error code; unrelated HTTP details are discarded.
        envelope: Error fields from a bounded response. Historical omission is
            accepted for input/model/difficulty/capability diagnostics, not the
            required Case limit. Exact empty dictionaries on the three input/model
            codes also mean historical absence, never a fabricated diagnosis.

    Returns:
        A fresh mapping: Case integer limit, unique D0-D4 difficulty list in
        server order, canonical ordered missing Evidence capabilities, static
        input-field constraints, a closed final Judge message budget, or one
        closed generated-result reason. The budget is informational, not a
        client-side fit guarantee or permission to truncate Evidence.

    Raises:
        ProviderError: Present supported-code details have extra keys, invalid
            types, duplicates, unknown values, or invalid bounds/order.

    Security/Privacy:
        No I/O or arbitrary strings survive. HTTP and async failed operations
        share the same optional final-message budget. Async parsing restricts allowed
        codes before calling this shared validator; pending state is not modified.
    """
    if code == "payload_too_large" and "details" in envelope:
        from .judge_limits import validate_judge_input_limit

        return validate_judge_input_limit(envelope["details"])
    if code == "case_step_limit_exceeded":
        return _case_step_limit_details(code, envelope)
    if code not in _PUBLIC_ERROR_DETAIL_CODES or "details" not in envelope:
        return {}
    if (
        code in {"invalid_request", "model_invalid_response", "model_invalid_result"}
        and type(envelope["details"]) is dict
        and not envelope["details"]
    ):
        return {}
    if code == "invalid_request":
        return validated_field_details(envelope["details"])
    if code in {"model_invalid_response", "model_invalid_result"}:
        details = envelope["details"]
        if (
            not isinstance(details, Mapping)
            or set(details) != {"reason"}
            or type(details["reason"]) is not str
            or details["reason"] not in _MODEL_RESULT_REASONS
        ):
            raise ProviderError(
                "The Backend returned invalid public error details",
                code="invalid_response",
            )
        return {"reason": details["reason"]}
    field, allowed = (
        ("supported_difficulties", ("D0", "D1", "D2", "D3", "D4"))
        if code == "unsupported_difficulty"
        else ("missing_capabilities", CASEGEN_EVIDENCE_CAPABILITY_ORDER)
    )
    details = envelope["details"]
    values = details.get(field) if isinstance(details, Mapping) else None
    if (
        not isinstance(details, Mapping)
        or set(details) != {field}
        or type(values) is not list
        or not 1 <= len(values) <= len(allowed)
        or any(type(value) is not str or value not in allowed for value in values)
        or len(set(values)) != len(values)
        or (
            code == "strategy_capability_mismatch"
            and values != [value for value in allowed if value in values]
        )
    ):
        raise ProviderError(
            "The Backend returned invalid public error details", code="invalid_response"
        )
    return {field: list(values)}


def _case_step_limit_details(
    code: str, envelope: Mapping[str, Any]
) -> Mapping[str, int]:
    """Validate the required closed Case service ceiling for the shared mapper.

    Arbitrary Backend details remain discarded for every other error code. The
    Case limit code fails closed when its required details object is absent,
    malformed, or contains an unknown field.

    Args:
        code: Stable public error code already reduced to a string.
        envelope: Parsed Backend error mapping at the HTTP boundary.

    Returns:
        Immutable-by-convention mapping containing only ``max_allowed_steps``,
        or an empty mapping for all unrelated codes.

    Raises:
        ProviderError: If the Case-limit details are absent, out of range,
            incorrectly typed, or contain any additional field.

    Security/Privacy:
        No arbitrary Backend/Core/provider diagnostic field crosses this helper.
    """
    if code != "case_step_limit_exceeded":
        return {}
    details = envelope.get("details")
    if not isinstance(details, Mapping) or set(details) != {"max_allowed_steps"}:
        raise ProviderError(
            "The Backend returned invalid Case step-limit details",
            code="invalid_response",
        )
    maximum = details["max_allowed_steps"]
    if (
        isinstance(maximum, bool)
        or not isinstance(maximum, int)
        or not 1 <= maximum <= DEFAULT_CASE_MAX_STEPS
    ):
        raise ProviderError(
            "The Backend returned invalid Case step-limit details",
            code="invalid_response",
        )
    return {"max_allowed_steps": maximum}


_ERROR_CLASSES: dict[str, type[KumaError]] = {
    "invalid_api_key": AuthenticationError,
    "forbidden": PermissionDeniedError,
    "strategy_group_forbidden": PermissionDeniedError,
    "service_busy": ServiceBusyError,
    "upstream_unavailable": ServiceError,
    "upload_not_configured": ServiceError,
    "model_timeout": KumaTimeoutError,
    "model_invalid_result": ServiceError,
    "model_invalid_response": ServiceError,
    "model_output_policy_conflict": ServiceError,
    "model_output_privacy_rejected": ServiceError,
    "capacity_exceeded": ServiceError,
    "workspace_storage_exceeded": ServiceError,
    "request_failed": ServiceError,
    "operation_failed": ServiceError,
    "request_in_progress": ServiceError,
    "api_key_service_unavailable": ServiceError,
    "strategy_catalog_unavailable": ServiceError,
    "repo_state_mismatch": RepoStateMismatchError,
    "invalid_case_integrity": CaseIntegrityError,
    "log_size_exceeded": LimitExceededError,
    "payload_too_large": LimitExceededError,
    "quota_exhausted": LimitExceededError,
    "rate_limited": LimitExceededError,
    "case_step_limit_exceeded": LimitExceededError,
    "sensitive_content_detected": SensitiveDataError,
    "sensitive_data_blocked": SensitiveDataError,
}
_VALIDATION_CODES = {
    "not_found",
    "resource_not_found",
    "operation_not_found",
    "invalid_client_request_id",
    "runtime_evidence_unsupported",
    "tool_capabilities_invalid",
    "strategy_catalog_changed",
    "case_not_found",
    "idempotency_conflict",
    "invalid_case_file",
    "invalid_case_id",
    "invalid_case_reference",
    "invalid_content_length",
    "invalid_batch",
    "invalid_idempotency_key",
    "invalid_log_count",
    "invalid_log_parts",
    "invalid_manifest",
    "invalid_metadata",
    "invalid_request",
    "duplicate_log_name",
    "evidence_integrity_error",
    "sensitive_content_detected",
    "unsupported_log_type",
    "unsupported_difficulty",
    "strategy_group_invalid",
    "strategy_capability_mismatch",
    "no_compatible_strategy_pair",
    "unobservable_injection",
}
_STATUS_CLASSES: dict[int, type[KumaError]] = {
    401: AuthenticationError,
    403: PermissionDeniedError,
    408: KumaTimeoutError,
    413: LimitExceededError,
    429: LimitExceededError,
    504: KumaTimeoutError,
}
_ERROR_MESSAGES = {
    AuthenticationError: "The KUMA API key is invalid, expired, or revoked.",
    PermissionDeniedError: "The KUMA API key lacks permission for this operation.",
    ServiceBusyError: "The KUMA service is busy; submit a new request later.",
    KumaTimeoutError: "The KUMA model request timed out.",
    RepoStateMismatchError: "The repository state does not match the Case.",
    CaseIntegrityError: "The Case integrity metadata does not match.",
    LimitExceededError: "A KUMA service limit was exceeded.",
    SensitiveDataError: "Sensitive data was rejected by the KUMA service.",
    ValidationError: "The KUMA request was rejected as invalid.",
    ServiceError: "The KUMA service request failed.",
}
_CODE_ERROR_MESSAGES = {
    "service_busy": "Service is busy. Please try again later.",
    "forbidden": "This API key does not have permission to use this feature.",
    "idempotency_conflict": "This request conflicts with a previously submitted request.",
    "invalid_api_key": "Invalid API key.",
    "invalid_request": "Invalid request. Please check the submitted data and try again.",
    "request_failed": "The service could not process the request. Contact support; this is not an input error.",
    "operation_failed": "The operation failed. No further reason is available in the historical record.",
    "model_invalid_result": "The generated result failed validation. Please try again later.",
    "model_invalid_response": "The generated result failed validation. Please try again later.",
    "model_output_policy_conflict": "The generated result does not satisfy the task requirements. Please try again later.",
    "model_output_privacy_rejected": "The generated result failed safety validation. Please try again later.",
    "capacity_exceeded": "Processing capacity is currently exhausted. Please try again later.",
    "workspace_storage_exceeded": "Workspace storage is full. Contact support before running Judge again.",
    "request_in_progress": "The request is still processing. Check the original request instead of resubmitting.",
    "upstream_unavailable": "The service is temporarily unavailable. Please try again later.",
    "upload_not_configured": "Evidence upload is not configured. Please contact support.",
    "unsupported_difficulty": "The selected difficulty is not supported. Choose a supported difficulty.",
    "strategy_group_invalid": "Invalid strategy group or version. Select an available entry from the catalog.",
    "strategy_capability_mismatch": "The Agent or runtime lacks required evidence capabilities. Add them before retrying.",
    "no_compatible_strategy_pair": "No compatible test combination satisfies the strategy constraints. Adjust your selection.",
    "unobservable_injection": "The selected behavior cannot be observed. Check evidence capabilities and strategy constraints.",
    "quota_exhausted": "Insufficient quota. Please check your account allowance.",
    "payload_too_large": "The request exceeds the size limit. Reduce its size and try again.",
    "log_size_exceeded": "The logs exceed the size limit. Reduce their size and try again.",
    "sensitive_content_detected": "The submitted content contains sensitive information. Redact it before retrying.",
    "invalid_client_request_id": "Invalid request. Please check the submitted data and try again.",
    "rate_limited": "Too many requests. Please wait before trying again.",
    "api_key_service_unavailable": "API key verification is temporarily unavailable. Please try again later.",
    "runtime_evidence_unsupported": "The requested evidence capabilities are not supported. Check your client configuration.",
    "sensitive_data_blocked": "The submitted content contains sensitive information. Redact it before retrying.",
    "invalid_manifest": "The evidence manifest or its associations are invalid. Regenerate the evidence.",
    "unsupported_log_type": "The evidence file type is not supported.",
    "repo_state_mismatch": "The repository state does not match the Case. Check the repository version.",
    "invalid_case_integrity": "Case integrity verification failed. Use the original Case.",
    "invalid_case_id": "Invalid Case ID. Use the ID returned by the service.",
    "invalid_case_reference": "Invalid Case reference. Check the referenced Case.",
    "invalid_case_file": "Invalid Case file. Submit a file in the supported public format.",
    "invalid_content_length": "Invalid content length. Rebuild the request.",
    "invalid_idempotency_key": "Invalid idempotency key. Use a valid, stable key.",
    "invalid_metadata": "Invalid request metadata. Check its format and resubmit.",
    "invalid_batch": "Invalid batch request. Check the item count and structure.",
    "invalid_log_parts": "Evidence attachments do not match the manifest. Regenerate the attachments.",
    "duplicate_log_name": "Duplicate evidence attachment names. Use unique names.",
    "invalid_log_count": "Invalid evidence attachment count. Check the manifest.",
    "tool_capabilities_invalid": "Invalid tool capabilities. Check the public fields and their types.",
    "model_timeout": "The model service timed out.",
    "strategy_group_forbidden": "This API key cannot use the requested Strategy Group.",
    "strategy_catalog_changed": "The Strategy Group catalog changed. Refresh it and try again.",
    "strategy_catalog_unavailable": "The Strategy Group catalog is temporarily unavailable.",
}
_NOT_FOUND_MESSAGE = "The requested resource does not exist or has been deleted."
_READ_ONLY_FORBIDDEN_MESSAGE = (
    "This API key is read-only and cannot generate Cases or run Judge."
)
# Historical wire input only; never return this text to the caller.
_LEGACY_READ_ONLY_MESSAGE = "此密钥为只读密钥，无法生成 Case 或运行 Judge。"  # noqa: RUF001
_MODEL_RESULT_REASONS = {
    "invalid_structure": "The generated result has an invalid structure. This is a service-side generation failure.",
    "invalid_type": "The generated result has an invalid type. This is a service-side generation failure.",
    "out_of_bounds": "The generated result exceeds length or count limits. This is a service-side generation failure.",
    "invalid_format": "The generated result cannot be parsed. This is a service-side generation failure.",
}


def _automatic_retry_blocked(error: KumaError) -> bool:
    """Preserve transport retry policy independently of user-facing classes.

    Args:
        error: Mapped HTTP/poll failure with its original stable code and
            retryable flag; no remote text is inspected.

    Returns:
        Whether HTTP and operation polling must return control without another
        automatic attempt. Every public category split from the former generic
        busy projection retains its stop behavior, including generated-result,
        processing/storage capacity, internal failure, in-progress and unsupported-strategy errors.
        Historical public aliases are retained. Network failures and unrelated
        codes still follow their existing retryable/budget policy.

    Side Effects:
        None. Callers remain responsible for retry budgets and pending identity;
        this predicate neither mutates metadata nor starts a new operation.
    """
    return isinstance(error, ServiceBusyError) or error.code in {
        "service_busy",
        "upstream_unavailable",
        "upload_not_configured",
        "capacity_exceeded",
        "workspace_storage_exceeded",
        "request_failed",
        "operation_failed",
        "model_invalid_result",
        "model_invalid_response",
        "model_output_policy_conflict",
        "model_output_privacy_rejected",
        "request_in_progress",
        "strategy_group_invalid",
        "invalid_request",
        "idempotency_conflict",
        "resource_not_found",
    }


def _public_error_message(
    code: str,
    error_type: type[KumaError],
    remote_message: str | None = None,
    details: Mapping[str, Any] | None = None,
    *,
    request_id: str | None = None,
    support_code: str | None = None,
) -> str:
    """Select a frozen user-facing message without trusting arbitrary server text.

    Args:
        code: Stable public error code used by program logic.
        error_type: SDK exception class selected for the code/status.
        remote_message: Optional Backend message from the closed error envelope.
        details: Closed safe details for codes that define them.
        request_id: Response-local X-Request-ID, revalidated before appending a
            labelled support reference to official service_busy wording only.
            Missing or invalid IDs add nothing; recovery IDs are never derived.
        support_code: Optional closed response support code; appended only for
            service_busy, never inferred from generic or historical failures.

    Returns:
        Canonical English SDK wording, including the read-only ``forbidden``
        specialization. The exact historical Chinese read-only wire message is
        recognized as input only and projected to its English equivalent.

    Preconditions:
        ``error_type`` exists in ``_ERROR_MESSAGES`` and ``code`` has already
        been reduced to a non-empty string.

    Postconditions:
        The returned message uses SDK allowlisted wording and, for service_busy,
        at most one validated support code and ID. Unrecognized remote wording cannot
        become user-visible. Code, retry policy and custom errors are unchanged.

    Security/Privacy:
        Prevents provider, database, path, traceback, or balance details from
        leaking through an otherwise valid error object.
    """

    if code == "payload_too_large" and details:
        return (
            "The final Judge message exceeds the service input limit of "
            f"{details['max_input_bytes']} UTF-8 bytes. Reduce the submitted "
            "Evidence; private service overhead also counts toward this limit."
        )
    if code == "case_step_limit_exceeded" and details:
        return (
            "max_steps exceeds the Case service limit; maximum allowed is "
            f"{details['max_allowed_steps']}."
        )
    if code in {"model_invalid_response", "model_invalid_result"} and details:
        return _MODEL_RESULT_REASONS[details["reason"]]
    if code == "invalid_request" and details:
        return field_error_message(details)
    if code in {"not_found", "resource_not_found"} or code.endswith("_not_found"):
        canonical = _NOT_FOUND_MESSAGE
    else:
        canonical = _CODE_ERROR_MESSAGES.get(code, _ERROR_MESSAGES[error_type])
    if code == "service_busy":
        support = safe_support_code(support_code)
        if support is not None:
            canonical += f" Support code: {support}."
        support_id = safe_request_id(request_id)
        if support_id is not None:
            return f"{canonical} Support ID: {support_id}"
    # Backend may send the same frozen public wording so async and synchronous
    # errors retain it exactly. Any other text falls back to the SDK mapping;
    # this prevents an upstream detail or traceback from becoming user-visible.
    if code == "forbidden" and remote_message in (
        _READ_ONLY_FORBIDDEN_MESSAGE,
        _LEGACY_READ_ONLY_MESSAGE,
    ):
        return _READ_ONLY_FORBIDDEN_MESSAGE
    return canonical


def _mapped_remote_error(error: _RemoteError) -> KumaError:
    """Convert one internal HTTP failure into the stable public exception model.

    Args:
        error: Internal response failure with status and parsed public envelope.

    Returns:
        Unraised ``KumaError`` subclass carrying safe message, stable code,
        retryability, sanitized response correlation ID, and a detached per-code
        safe details mapping. JSON-body request IDs are never used.

    Preconditions:
        The response has already passed size and top-level JSON validation.

    Postconditions:
        Authentication, permission, timeout, limit, validation, integrity,
        service-busy, and generic service failures use deterministic classes.

    Security/Privacy:
        Raw response content and unapproved remote messages are absent. Only
        service_busy retains the optional closed support header; other codes
        discard it and no cause is inferred from missing metadata.
    """
    try:
        code, retryable, message, details = _error_envelope(error)
    except KumaError as exc:
        exc.request_id = error.request_id
        raise
    error_type = _ERROR_CLASSES.get(code) or _STATUS_CLASSES.get(error.status)
    if error_type is None:
        # An undecodable or truncated body on a 2xx status is a service fault,
        # not evidence that the caller's request was invalid.
        error_type = (
            ValidationError
            if 400 <= error.status < 500 or code in _VALIDATION_CODES
            else ServiceError
        )
    return error_type(
        _public_error_message(
            code,
            error_type,
            message,
            details,
            request_id=error.request_id,
            support_code=error.support_code,
        ),
        code=code,
        retryable=retryable,
        details=details,
        request_id=error.request_id,
        support_code=error.support_code if code == "service_busy" else None,
    )


def _judge_error(error: KumaError) -> KumaError:
    """Project official Judge generation failures without changing retry policy.

    Args:
        error: Already sanitized HTTP, poll, or batch error in a known Judge
            context; never call this for Case generation or custom Providers.

    Returns:
        A fixed ``service_busy`` error for new/legacy internal Judge failures,
        retaining only retryable, request_id and the closed support_code, with
        validated support references in its display when available; otherwise
        the original object. This adapter never derives a support code.

    Postconditions:
        No response details or remote wording survive the busy projection.
        This pure presentation adapter neither retries nor changes stored state.
    """
    if error.code in {"model_invalid_result", "model_invalid_response", "service_busy"}:
        return ServiceBusyError(
            _public_error_message(
                "service_busy",
                ServiceBusyError,
                request_id=error.request_id,
                support_code=error.support_code,
            ),
            code="service_busy",
            retryable=error.retryable,
            request_id=error.request_id,
            support_code=safe_support_code(error.support_code),
        )
    return error


def mapped_error(
    code: str,
    *,
    retryable: bool = False,
    status: int = 400,
    message: str | None = None,
    details: Mapping[str, Any] | None = None,
    request_id: str | None = None,
    support_code: str | None = None,
) -> KumaError:
    """Map already separated public error fields through the HTTP error policy.

    Args:
        code: Stable public error code.
        retryable: Whether repeating the same logical operation may succeed.
        status: HTTP-equivalent status used for class fallback; defaults to 400.
        message: Optional frozen public wording. Arbitrary text is ignored by
            :func:`_public_error_message`.
        details: Optional per-code closed input constraints, generated-result
            reason, Case limit, supported difficulties or missing capabilities.
            Arbitrary remote diagnostics are not retained.
        request_id: Safe HTTP response header ID for the response carrying this
            failure. Never an operation ID, client ID, or JSON-body claim.
        support_code: Optional closed opaque response support header. Non-busy
            errors discard it; missing metadata never implies a specific cause.

    Returns:
        Unraised public ``KumaError`` suitable for a batch item or asynchronous
        failed-operation result.

    Preconditions:
        Callers have validated the closed error schema and field types.

    Postconditions:
        Produces the same class/message policy as a synchronous HTTP failure.

    Security/Privacy:
        Discards details outside the validated per-code public whitelist.
    """

    envelope: dict[str, Any] = {
        "code": code,
        "retryable": retryable,
    }
    if message is not None:
        envelope["message"] = message
    if details is not None:
        envelope["details"] = dict(details)
    return _mapped_remote_error(
        _RemoteError(
            status,
            {"error": envelope},
            request_id=request_id,
            support_code=support_code,
        )
    )


@dataclass(frozen=True, slots=True)
class UploadPart:
    """Describe one validated immutable multipart Evidence part.

    Attributes:
        name: Safe multipart form field name.
        filename: Safe display filename without CR/LF or quote injection.
        content_type: Declared MIME type used by the public Judge contract.
        data: Already bounded and privacy-checked bytes to serialize.

    Security/Privacy:
        Construction validates framing but does not itself authorize ``data``;
        callers must complete size and sensitive-data checks first.
    """

    name: str
    filename: str
    content_type: str
    data: bytes

    def __post_init__(self) -> None:
        """Validate one immutable multipart upload part before serialization.

        Raises:
            ValidationError: Name, filename, or content type is empty or permits
                header injection, or ``data`` is not bytes.

        Preconditions:
            The caller has already bounded and privacy-checked the part content.

        Postconditions:
            Success guarantees that ``encode_multipart`` can insert metadata into
            MIME headers without quote or CR/LF injection.

        Security/Privacy:
            This validates framing only; it does not authorize the bytes for
            upload or scan their content.
        """
        for label, value in (("name", self.name), ("filename", self.filename)):
            if not value or any(character in value for character in ('"', "\r", "\n")):
                raise ValidationError(f"multipart {label} is invalid")
        if not self.content_type or any(
            character in self.content_type for character in ("\r", "\n")
        ):
            raise ValidationError("multipart content_type is invalid")
        if not isinstance(self.data, bytes):
            raise ValidationError("multipart data must be bytes")


def encode_multipart(
    fields: Mapping[str, str], parts: Sequence[UploadPart]
) -> tuple[str, bytes]:
    """Serialize public fields and upload parts as one multipart/form-data body.

    Args:
        fields: Text form fields keyed by header-safe field names.
        parts: Ordered, validated ``UploadPart`` objects.

    Returns:
        ``(content_type, body)`` using a fresh random MIME boundary. Part order
        matches the input sequence.

    Raises:
        ValidationError: A field name is empty or permits quote/CR/LF injection.
            ``UploadPart`` metadata errors are rejected at construction time.
        LimitExceededError: The complete encoded body, including MIME framing,
            exceeds the SDK's 8 MiB official multipart ceiling.

    Preconditions:
        Field values and part bytes have already passed size, schema, and
        sensitive-data policy for the target public endpoint.

    Postconditions:
        Returns a complete closing-boundary-terminated body no larger than
        8 MiB; inputs are unchanged.

    Security/Privacy:
        Random boundaries prevent caller-controlled delimiter collisions. This
        function performs no network request and no content redaction.
    """
    boundary = "kuma-" + secrets.token_hex(18)
    chunks: list[bytes] = []
    for name, value in fields.items():
        if not name or any(character in name for character in ('"', "\r", "\n")):
            raise ValidationError("multipart field name is invalid")
        chunks.extend(
            (
                f"--{boundary}\r\n".encode("ascii"),
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(
                    "ascii"
                ),
                str(value).encode("utf-8"),
                b"\r\n",
            )
        )
    for part in parts:
        chunks.extend(
            (
                f"--{boundary}\r\n".encode("ascii"),
                (
                    f'Content-Disposition: form-data; name="{part.name}"; '
                    f'filename="{part.filename}"\r\n'
                ).encode("ascii"),
                f"Content-Type: {part.content_type}\r\n\r\n".encode("ascii"),
                part.data,
                b"\r\n",
            )
        )
    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    body = b"".join(chunks)
    if len(body) > _MAX_MULTIPART_BYTES:
        raise LimitExceededError(
            "The multipart request exceeds the SDK upload limit.",
            code="evidence_upload_too_large",
            details={"max_utf8_bytes": _MAX_MULTIPART_BYTES},
        )
    return f"multipart/form-data; boundary={boundary}", body


class BackendClient:
    """Authenticated transport restricted to the public Website Backend API.

    It accepts only ``/sdk/`` GET/POST paths plus exact observation DELETE paths.
    Only observation listing permits its closed bounded pagination query.
    Retry attempts reuse the exact
    serialized request body and idempotency key, and remote details are mapped
    to stable public errors without propagating internal context.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 300.0,
        transport: WireTransport | None = None,
        max_retries: int = 2,
    ) -> None:
        """Create a validated, authenticated client for public SDK endpoints.

        Args:
            api_key: Per-client ``dfx_`` credential. ``None`` resolves
                ``KUMA_API_KEY`` and then the user credential file.
            base_url: Public Backend API base URL; remote addresses require HTTPS.
            timeout: Positive finite timeout in seconds for each HTTP attempt.
            transport: Optional controlled/test transport. ``None`` uses the
                standard-library HTTP implementation.
            max_retries: Additional retries for eligible transient failures,
                from 0 through the configured SDK maximum.

        Raises:
            ConfigurationError: URL, timeout, retry count, or credential format
                is invalid.
            AuthenticationError: No credential can be resolved.

        Preconditions:
            ``base_url`` points to the public Website Backend, never private MCP.

        Postconditions:
            The client stores only validated configuration and performs no
            network request until ``json`` or ``multipart`` is called.

        Side Effects:
            May read the environment or user credential file.

        Security/Privacy:
            The API key remains private client state and is omitted from repr and
            public exceptions.
        """
        self.base_url = _validate_base_url(base_url)
        self.timeout = _validate_timeout(timeout)
        self.max_retries = validate_max_retries(max_retries)
        self._api_key = resolve_api_key(api_key, base_url=self.base_url)
        self._transport: _InternalWireTransport = transport or _wire_transport

    def __repr__(self) -> str:
        """Return a diagnostic representation containing no credential value.

        Returns:
            Text containing only the validated base URL and authenticated flag.

        Postconditions:
            The API key, request bodies, and idempotency keys are absent.
        """
        return f"BackendClient(base_url={self.base_url!r}, authenticated=True)"

    @property
    def credential_identity(self) -> str:
        """Return a one-way identity for binding local recovery state to this key.

        Returns:
            SHA-256 of the validated API key. The digest can distinguish a key
            rotation without exposing the credential itself.

        Security/Privacy:
            This property performs no I/O and never returns the raw key. The
            digest is used only in owner-readable local request records.
        """
        return hashlib.sha256(self._api_key.encode("ascii")).hexdigest()

    def _headers(
        self,
        *,
        content_type: str,
        idempotency_key: str | None,
        client_request_id: str | None,
    ) -> dict[str, str]:
        """Build the complete header set for one public SDK request.

        Args:
            content_type: MIME type matching the already serialized body.
            idempotency_key: Stable logical-operation key, or ``None`` for a read
                or other request that does not require replay protection.
            client_request_id: Optional public recovery identity for v2 Case or
                Judge start requests.

        Returns:
            New header dictionary containing Accept, Authorization, Content-Type,
            User-Agent, and the optional Idempotency-Key and
            X-Kuma-Client-Request-Id.

        Raises:
            ConfigurationError: The idempotency key is not header-safe.

        Preconditions:
            The client contains a validated API key and ``content_type`` is owned
            by the JSON or multipart serializer.

        Postconditions:
            Each call returns a fresh mapping; modifying it cannot mutate client
            configuration.

        Security/Privacy:
            The returned mapping contains a live Bearer credential and must not
            be logged or persisted.
        """
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": content_type,
            "User-Agent": f"kuma-python/{__version__}",
        }
        if idempotency_key is not None:
            headers["Idempotency-Key"] = _validate_idempotency_key(idempotency_key)
        if client_request_id is not None:
            headers["X-Kuma-Client-Request-Id"] = validate_client_request_id(
                client_request_id
            )
        return headers

    def _send(
        self,
        method: str,
        path: str,
        *,
        content_type: str,
        body: bytes | None,
        idempotency_key: str | None,
        client_request_id: str | None = None,
        deadline: float | None = None,
        expected_status: int | None = None,
        judge_expected_credits: str | None = None,
    ) -> Mapping[str, Any]:
        """Execute a bounded public request under the SDK retry/deadline policy.

        Args:
            method: HTTP method accepted by the public transport validator.
            path: Relative ``/sdk/...`` endpoint; absolute or private paths fail.
            content_type: MIME type corresponding to ``body``.
            body: Exact serialized bytes, or ``None``.
            idempotency_key: Stable key reused byte-for-byte across every retry.
            client_request_id: Optional stable recovery identity reused across
                every retry of the same accepted v2 start request.
            deadline: Optional monotonic absolute deadline shared by operation
                polling; ``None`` uses only the per-attempt timeout.
            expected_status: Optional exact successful status required by the
                asynchronous operation contract.
            judge_expected_credits: Internal numeric official-Judge estimate;
                excluded from request bodies, keys and recovery hashes.

        Returns:
            Validated public JSON mapping from the first successful attempt.

        Raises:
            KumaError: Validation, authentication, permission, timeout, limit,
                service, malformed-response, or deadline handling fails.

        Preconditions:
            Body serialization and privacy checks are complete. Mutating requests
            carry the same idempotency key for the same logical operation.

        Postconditions:
            At most ``max_retries + 1`` attempts occur. Every retry uses identical
            method, URL, headers, body, and idempotency key. ``ServiceBusyError``
            is returned immediately to avoid amplifying server load.
            Retryable HTTP 429 and 503 responses honor one valid Retry-After
            delay (1..60 seconds), clipped to the original deadline.
            Exhausted attempts retain only that numeric hint for GET polling;
            unrelated failures keep their existing retry policy.

        Side Effects:
            Performs network I/O and sleeps for bounded transient backoff.

        Security/Privacy:
            Sends only to the validated public base URL plus validated SDK path;
            mapped exceptions never include the credential or raw response.
            Judge POST generation failures use fixed busy wording without
            changing Case generation errors or automatic retry eligibility.
        """
        method = validate_request(method, path, idempotency_key)
        if client_request_id is not None and (
            method != "POST"
            or path not in {"/sdk/v2/cases/generate/", "/sdk/v2/judge/"}
        ):
            raise ConfigurationError(
                "client_request_id is only valid for v2 Case or Judge start requests"
            )
        headers = self._headers(
            content_type=content_type,
            idempotency_key=idempotency_key,
            client_request_id=client_request_id,
        )
        if judge_expected_credits is not None:
            headers[EXPECTED_CREDITS_HEADER] = judge_expected_credits
        if method == "GET" and path == "/sdk/judge/config/":
            # Reuse the deployed negotiation; only advertised redaction is sent.
            headers["X-Kuma-Evidence-Redaction"] = "1"
        attempts = 0
        while True:
            current_timeout = request_timeout(self.timeout, deadline)
            retry_after = None
            try:
                wire_response = self._transport(
                    method,
                    self.base_url + path,
                    headers,
                    body,
                    current_timeout,
                )
                return validated_response(wire_response, expected_status)
            except _RemoteError as exc:
                error = _mapped_remote_error(exc)
                if exc.status in {429, 503} and error.retryable:
                    # Honor the server's bounded hint for any retryable rate
                    # limit or unavailability, not only the auth service.
                    retry_after = exc.retry_after
            except KumaError as exc:
                error = exc
                retry_after = getattr(exc, "_retry_after_seconds", None)
            if method == "POST" and path in {
                "/sdk/judge/",
                "/sdk/v2/judge/",
                "/sdk/judge/batch/",
            }:
                error = _judge_error(error)
            error._retry_after_seconds = retry_after
            if (
                error.retryable
                and not _automatic_retry_blocked(error)
                and attempts < self.max_retries
            ):
                delay = retry_delay(attempts, deadline, retry_after)
                attempts += 1
                time.sleep(delay)
                continue
            raise error from None

    def json(
        self,
        method: str,
        path: str,
        payload: Mapping[str, Any] | None = None,
        *,
        idempotency_key: str | None = None,
        client_request_id: str | None = None,
        _deadline: float | None = None,
        _expected_status: int | None = None,
    ) -> Mapping[str, Any]:
        """Serialize and send one deterministic public JSON request.

        Args:
            method: Public HTTP method; normalized to uppercase.
            path: Relative ``/sdk/...`` endpoint.
            payload: JSON-compatible mapping, or ``None`` for no body.
            idempotency_key: Stable replay key for a mutating logical operation.
            client_request_id: Optional v2 request-recovery identity.
            _deadline: Internal monotonic operation deadline propagated to
                transport retries.
            _expected_status: Internal exact-success status constraint.

        Returns:
            Validated public JSON response mapping.

        Raises:
            ValidationError: ``payload`` is not finite JSON serializable.
            KumaError: Request validation, transport, status, or response fails.

        Preconditions:
            Payload fields satisfy the endpoint's public schema and privacy rules.

        Postconditions:
            A non-``None`` payload is encoded as compact UTF-8 JSON with stable
            insertion order and no NaN/Infinity. Retries reuse those exact bytes.

        Side Effects:
            Delegates network I/O and bounded retries to :meth:`_send`.
        """
        try:
            body = (
                None
                if payload is None
                else json.dumps(
                    payload,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode("utf-8")
            )
        except (TypeError, ValueError) as exc:
            raise ValidationError("Backend JSON payload must be serializable") from exc
        return self._send(
            method.upper(),
            path,
            content_type="application/json",
            body=body,
            idempotency_key=idempotency_key,
            client_request_id=client_request_id,
            deadline=_deadline,
            expected_status=_expected_status,
        )

    def multipart(
        self,
        path: str,
        fields: Mapping[str, str],
        parts: Sequence[UploadPart],
        *,
        idempotency_key: str,
        client_request_id: str | None = None,
        _deadline: float | None = None,
        _expected_status: int | None = None,
    ) -> Mapping[str, Any]:
        """Serialize and upload bounded public Evidence as multipart form data.

        Args:
            path: Relative public Judge endpoint.
            fields: Validated text form fields.
            parts: Ordered, bounded Evidence parts approved for upload.
            idempotency_key: Required stable key for the logical Judge request.
            client_request_id: Optional v2 request-recovery identity.
            _deadline: Internal monotonic operation deadline.
            _expected_status: Internal exact-success status constraint.

        Returns:
            Validated public JSON response mapping.

        Raises:
            ValidationError: Multipart metadata cannot be serialized safely.
            LimitExceededError: The complete body exceeds the 8 MiB SDK ceiling.
            KumaError: Request validation, transport, status, or response fails.

        Preconditions:
            Evidence projection has enforced the dynamic file/byte limits,
            association contract, and sensitive-data policy.

        Postconditions:
            The multipart body is generated once; every retry reuses the exact
            body, boundary, and idempotency key.

        Side Effects:
            For official Judge only, prints numeric Evidence byte/Credit estimates
            and total to stderr before upload, then sends the checked expectation
            header. Polling does not quote a new task; replay retains its original
            charge. Performs bounded public Backend upload through :meth:`_send`.

        Security/Privacy:
            This boundary never contacts Core directly and must receive only the
            already allowlisted public Evidence representation.
        """
        content_type, body = encode_multipart(fields, parts)
        prices = multipart_prices(path, fields, parts)
        expected_credits = announce_prices(prices)
        return self._send(
            "POST",
            path,
            content_type=content_type,
            body=body,
            idempotency_key=idempotency_key,
            client_request_id=client_request_id,
            deadline=_deadline,
            expected_status=_expected_status,
            judge_expected_credits=expected_credits,
        )


__all__ = [
    "DEFAULT_BASE_URL",
    "BackendClient",
    "UploadPart",
    "WireTransport",
    "encode_multipart",
    "mapped_error",
    "new_idempotency_key",
    "validate_client_request_id",
]
