"""Bounded device authorization transport; no browser, credential resolution or retries."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .errors import AuthenticationError, ProviderError

API_BASE = "https://defuzex.ai/api/agentdefuze"
VERIFY_URL = "https://defuzex.ai/sdk/authorize"
SCOPES = ["sdk:read", "sdk:observe"]
CONTENT_POLICY = "user_rules_v1"
_ERRORS = {
    "authorization_conflict",
    "authorization_rate_limited",
    "invalid_authorization_input",
    "authorization_denied",
    "authorization_expired",
    "invalid_authorization_proof",
    "authorization_unavailable",
    "key_limit_reached",
    "invalid_request",
    "unauthorized",
    "forbidden",
    "rate_limited",
    "conflict",
}


def invalid() -> ProviderError:
    """Return a constant boundary error without exposing grant or response content."""
    return ProviderError(
        "Invalid browser authorization response", code="login_invalid_response"
    )


def timestamp(value: object) -> float:
    """Validate an explicit UTC ISO timestamp and return seconds since the Unix epoch."""
    try:
        if not isinstance(value, str) or len(value) > 40:
            raise ValueError
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(
            parsed
        ):
            raise ValueError
        return parsed.timestamp()
    except (ValueError, TypeError, OverflowError):
        raise invalid() from None


def grant_id(value: object) -> str:
    """Require a canonical UUID without normalization or alternative spelling."""
    try:
        if not isinstance(value, str) or str(uuid.UUID(value)) != value:
            raise ValueError
    except (ValueError, AttributeError):
        raise invalid() from None
    return value


def start_result(value: dict, content_policy: str | None = None) -> dict:
    """Check the frozen start shape and trusted browser destination before opening it."""
    fields = {
        "grant_id",
        "user_code",
        "verification_uri",
        "expires_in",
        "interval",
    }
    if content_policy is not None:
        if (
            content_policy != CONTENT_POLICY
            or value.get("content_policy") != content_policy
        ):
            raise invalid()
        fields.add("content_policy")
    if set(value) != fields:
        raise invalid()
    grant_id(value["grant_id"])
    if not isinstance(value["user_code"], str) or not re.fullmatch(
        r"[A-HJ-NP-Z2-9]{10}", value["user_code"]
    ):
        raise invalid()
    uri = value["verification_uri"]
    if not isinstance(uri, str):
        raise invalid()
    parts = urlsplit(uri)
    if uri != VERIFY_URL or parts.fragment:
        raise invalid()
    if type(value["expires_in"]) is not int or value["expires_in"] != 600:
        raise invalid()
    if type(value["interval"]) is not int or value["interval"] != 5:
        raise invalid()
    return value


def issued_result(
    value: dict, expected_grant: str, content_policy: str | None = None
) -> dict:
    """Check exact consent, credential and origin binding before durable secret storage."""
    from .config import validate_api_key

    fields = {
        "status",
        "grant_id",
        "api_key",
        "key_id",
        "account_id",
        "api_base_url",
        "expires_at",
        "scopes",
        "auto_upload",
        "delivery_expires_at",
    }
    if content_policy is not None:
        if (
            content_policy != CONTENT_POLICY
            or value.get("content_policy") != content_policy
        ):
            raise invalid()
        fields.add("content_policy")
    if (
        set(value) != fields
        or value["status"] != "issued"
        or value["grant_id"] != expected_grant
    ):
        raise invalid()
    if (
        value["api_base_url"] != API_BASE
        or value["scopes"] != SCOPES
        or type(value["auto_upload"]) is not bool
    ):
        raise invalid()
    if not isinstance(value["account_id"], str) or not re.fullmatch(
        r"[1-9][0-9]{0,19}", value["account_id"]
    ):
        raise invalid()
    if not isinstance(value["key_id"], str) or not re.fullmatch(
        r"[A-Za-z0-9_-]{1,128}", value["key_id"]
    ):
        raise invalid()
    try:
        validate_api_key(value["api_key"])
    except Exception:
        raise invalid() from None
    if timestamp(value["delivery_expires_at"]) > timestamp(value["expires_at"]):
        raise invalid()
    return value


class _NoRedirect(HTTPRedirectHandler):
    """Never forward device proof or keys through any redirect, including same-origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """Leave redirects to the fixed error boundary instead of following Location."""
        return None


def _read_response(response) -> tuple[int, dict]:
    """Read one bounded complete UTF-8 JSON object without accepting truncated prefixes."""
    from .repository.case_artifact_io import _unique_object

    with response:
        declared = response.headers.get("Content-Length")
        if declared is not None and (
            not declared.isascii() or not declared.isdecimal() or int(declared) > 4096
        ):
            raise ValueError
        raw = response.read(4097)
        status = response.code
        # Bounded read may return a valid JSON prefix without raising IncompleteRead.
        if declared is not None and len(raw) != int(declared):
            raise ValueError
    if len(raw) > 4096:
        raise ValueError
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    json.dumps(value, allow_nan=False)
    if not isinstance(value, dict):
        raise ValueError
    return status, value


def request(
    action: str, body: dict, *, api_key: str | None = None, timeout: float = 15
) -> tuple[int, dict]:
    """POST one closed login message to the fixed official service, with no retries.

    Args:
        action: start, exchange, ack or logout; browser JWT actions are not SDK calls.
        body: Protocol-owned JSON, bounded to 4096 UTF-8 bytes.
        api_key: Only the exact grant key for logout; never resolved from environment.
        timeout: Positive bounded seconds for this single transport attempt.
    Returns:
        HTTP status and a finite unique-key JSON object; response validators own fields.
    Raises:
        ProviderError: Unsafe shape, network failure, oversized or redirected response.
        AuthenticationError: Safe allowlisted remote authorization error only.
    Side Effects:
        One HTTPS request. No retries, logs, browser or credential persistence.
    """
    if action not in {"start", "exchange", "ack", "logout"} or not 0 < timeout <= 30:
        raise invalid()
    encoded = json.dumps(body, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > 4096:
        raise invalid()
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key is not None:
        headers["Authorization"] = "Bearer " + api_key
    req = Request(
        API_BASE + "/sdk/auth/" + action + "/",
        data=encoded,
        headers=headers,
        method="POST",
    )
    try:
        try:
            response = build_opener(_NoRedirect()).open(req, timeout=timeout)
        except HTTPError as exc:
            response = exc
        status, value = _read_response(response)
    except (OSError, URLError, HTTPException, ValueError, TypeError):
        raise ProviderError(
            "Browser authorization connection unavailable", code="login_unavailable"
        ) from None
    if status not in (200, 201, 202):
        error = value.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        if not isinstance(code, str) or code not in _ERRORS:
            code = "authorization_unavailable"
        raise AuthenticationError(
            "Browser authorization did not complete; retry explicitly", code=code
        )
    return status, value
