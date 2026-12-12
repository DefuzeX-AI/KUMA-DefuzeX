"""Backward-compatible v0.2 exception names.

New code should import the stable v4 hierarchy from :mod:`kuma.errors`.
"""

from __future__ import annotations

from typing import Any

from .errors import (
    AuthenticationError,
    KumaError,
    KumaTimeoutError,
    LimitExceededError,
    PermissionDeniedError,
    ServiceError,
)


class KumaAPIError(ServiceError):
    """The KUMA API returned an error response."""

    def __init__(
        self,
        status_code: int,
        message: str,
        body: Any = None,
        *,
        code: str | None = None,
        retryable: bool | None = None,
        request_id: str | None = None,
    ) -> None:
        """Retain legacy HTTP status and message for compatibility callers.

        When raised for a stable error, ``code``, ``retryable`` and
        ``request_id`` carry that error's values instead of the generic
        ``service_error`` / status-derived defaults.
        """
        self.status_code = status_code
        self.body = body
        super().__init__(
            f"KUMA API error {status_code}: {message}",
            code=code or "service_error",
            retryable=(
                status_code in {408, 429, 502, 503, 504}
                if retryable is None
                else retryable
            ),
            request_id=request_id,
        )

    @classmethod
    def wrapping(cls, status_code: int, error: KumaError) -> KumaAPIError:
        """Build the legacy class for a stable error without losing its fields."""
        return cls(
            status_code,
            str(error),
            code=error.code,
            retryable=error.retryable,
            request_id=error.request_id,
        )


class KumaAuthenticationError(KumaAPIError, AuthenticationError):
    """The API key is missing, invalid, expired, or revoked."""


class KumaPermissionError(KumaAPIError, PermissionDeniedError):
    """The API key or subscription does not permit the operation."""


class KumaRateLimitError(KumaAPIError, LimitExceededError):
    """The account is rate limited or has exhausted its current KUMA quota."""


__all__ = [
    "KumaAPIError",
    "KumaAuthenticationError",
    "KumaError",
    "KumaPermissionError",
    "KumaRateLimitError",
    "KumaTimeoutError",
]
