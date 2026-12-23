"""Backward-compatible public client backed by the v4 HTTP boundary."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from . import observation_contract as _observation

if TYPE_CHECKING:
    from .trajectory_client import TrajectoryClient
from .config import resolve_api_key
from .errors import (
    AuthenticationError,
    LimitExceededError,
    PermissionDeniedError,
)
from .exceptions import (
    KumaAuthenticationError,
    KumaPermissionError,
    KumaRateLimitError,
)
from .repository.strategy_groups import (
    StrategyGroupCatalog,
    validate_strategy_group_catalog,
)
from .trajectory_privacy import REMOTE_WARNING, privacy_operation
from .transport.backend import (
    DEFAULT_BASE_URL,
    BackendClient,
    WireTransport,
    _validate_base_url,
    _validate_timeout,
)
from .transport.catalog_cache import read_strategy_catalog
from .transport.judge_limits import validate_judge_input_limit

Transport = WireTransport


class KumaClient:
    """Read service configuration and explicitly manage cloud observations.

    Args:
        api_key: Optional opaque ``dfx_`` credential. ``None`` resolves
            ``KUMA_API_KEY`` and then the local credential file. Construction may
            remain unauthenticated, but read methods then raise an authentication
            error.
        base_url: Public Backend API base URL. Remote URLs require HTTPS;
            loopback HTTP is accepted for local integration testing.
        timeout: Positive finite timeout in seconds for each HTTP request.
        transport: Optional boundary callable used by deterministic integration
            tests. Ordinary users should leave it as ``None``.

    Raises:
        ConfigurationError: If URL, timeout, or a discovered credential is invalid.

    Preconditions:
        A remote ``base_url`` uses HTTPS. A supplied/discovered key satisfies the
        KUMA format; omitting a key is allowed only until an authenticated read.

    Postconditions:
        The reusable client holds validated URL, timeout, and credential state.
        Construction makes no request and does not prove server acceptance.

    Side Effects:
        May read ``KUMA_API_KEY`` or the user credential file. Public read
        methods each perform one Backend GET request without retry.

    Security/Privacy:
        ``repr`` exposes only URL and whether a key exists, never its value. This
        client does not contact MCP, model providers, or databases directly.
        Observation upload/delete occurs only through explicit method calls;
        local observation never uploads automatically. Cloud history is owned
        by the authenticated user, shared across that user's authorized keys.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 30.0,
        transport: Transport | None = None,
    ) -> None:
        """Validate configuration and prepare credential-optional public reads.

        Args:
            api_key: Optional explicit opaque credential; see the class contract.
            base_url: Public Backend base URL.
            timeout: Per-request deadline in seconds.
            transport: Optional HTTP boundary replacement for tests.

        Raises:
            ConfigurationError: If any configuration value is invalid.

        Postconditions:
            An authenticated internal Backend client exists only when a key was
            resolved. No HTTP request has occurred.
        """
        self.base_url = _validate_base_url(base_url)
        self.timeout = _validate_timeout(timeout)
        resolved_key = resolve_api_key(api_key, required=False, base_url=self.base_url)
        self._authenticated = resolved_key is not None
        self._backend = (
            None
            if resolved_key is None
            else BackendClient(
                resolved_key,
                base_url=self.base_url,
                timeout=self.timeout,
                transport=transport,
                max_retries=0,
            )
        )

    def trajectory(self, *, timeout: float = 180) -> TrajectoryClient:
        """Return the optional trajectory client using this client's existing KUMA credential.

        Args:
            timeout: Positive finite per-request seconds, default 180 for bounded process review.
                This does not change this KumaClient's timeout or enable automatic retries.
        Returns:
            kuma.trajectory_client.TrajectoryClient for explicit import, requirements, search,
            batch review, labels and comparison; no network request occurs on construction.
        Raises:
            ConfigurationError: Invalid timeout, before any I/O.
        Side Effects:
            None; no extra key, model/tracing dependency, upload or credit consumption.
        """
        from .trajectory_client import TrajectoryClient

        return TrajectoryClient(self, timeout=timeout)

    @privacy_operation(
        REMOTE_WARNING + " A capture review is also saved locally as plaintext."
    )
    def review(
        self,
        source: str,
        *,
        requirements: dict | None = None,
        idempotency_key: str | None = None,
        limits: Mapping[str, Any] | None = None,
        wait_timeout: float = 660,
        accept_media_omission: bool = True,
        redact_sensitive: bool = True,
        repo_path: str = ".",
        storage_path: str | None = None,
        expected_trace_id: str | None = None,
        retry: bool = False,
    ) -> dict[str, Any]:
        """Review one capture/trace or resume a known operation through native L1 v5.

        Args:
            source: Exactly a local cap_ ID, owned service traces document ID or
                native L1 public operation UUID, not a classic Case/Judge UUID.
                No paths, URLs, ATIF or Mapping coercion.
            requirements: Optional richer rules retaining the captured task, cap
                source only. None uses saved rules; other source kinds reject it.
            idempotency_key: Optional8..200 ASCII logical key, new requests only.
                None binds final trace/native engine/normalized limits/raw/media.
                Manual values stay verbatim. UUID recovery rejects non-None.
            limits: Optional L1 Mapping of strict integer fields, new requests only:
                decisions1..128(default64), seconds1..600(default600),
                source_bytes1024..4194304(default4194304),
                outbound_bytes1024..8388608(default8388608), concurrency1..4(default4).
                Omitted fields use these defaults; bools/floats are rejected.
                UUID recovery rejects even an empty Mapping.
            wait_timeout: Positive finite total local wait seconds, default660,
                including queue time. It does not change this client's configured
                per-HTTP timeout or guarantee completion before the wait expires.
            accept_media_omission: Strict bool, default True permits text/structure
                scope with explicit gaps, not media understanding. Reuse on recovery.
            redact_sensitive: Strict bool, default True retains remote protection.
                False explicitly permits originals for this operation, warns first,
                and never grants browser upload consent or restores lost content.
            repo_path: Original workspace, default '.', cap source only. A nondefault
                value with trace/UUID rejects before HTTP; no path is inferred.
            storage_path: Original external capture parent, default None, cap only.
                No store is selected or created for trace/UUID input.
            expected_trace_id: Optional original traces ID for UUID recovery only.
                None relies on server operation binding. New requests automatically
                bind the uploaded/given trace and reject this extra coordinate.
            retry: Strict bool, default False. True selects one separately
                billable retry. Repeat True to recover that same retry; by
                default an identical request returns that stored failure. Not
                allowed with an operation UUID or an explicit idempotency_key.
        Returns:
            Validated flattened completed/stopped v5 review. Completed is not Agent
            Pass; stopped/report-null is honest scope failure, not permission to retry.
        Raises:
            ValidationError: Invalid source/options/flags before any HTTP.
            KumaError: Local capture/save, scope, storage, credit or service failure.
            KumaTimeoutError: Known acceptance retains safe operation_id in details.
                Unknown upload/start acceptance never fabricates a recovery UUID.
            ProviderError: Wrong source/rules, malformed version/digest/remote result.
            BaseException: Cancellation propagates without remote cancellation.
        Preconditions:
            Start/status requires judge:run; capture upload also needs sdk:observe.
            Browser upload grants alone cannot authorize paid Judge. Caller owns source.
        Postconditions:
            UUID input performs only status reads, never start. Capture results are
            retained locally before return. Old helpers and their keys are unchanged.
        Side Effects:
            Explicit capture load/upload if selected, at most one start then bounded
            reads, no automatic retry/fallback/new paid key, Agent execution or sidecar.
            Same-input/key explicit re-entry uses existing durable server identity.
            Local save failure does not undo completed work; recover original intent.
        Security/Privacy:
            Uses existing owner/raw/media authorization and configured transport only.
            Originals may be stored privately and sent to the Judge model; logs and
            errors never expose them. No provider credential or server schema is added.
        """
        from ._review import notify_review, perform_review

        result = perform_review(
            self,
            source,
            requirements=requirements,
            idempotency_key=idempotency_key,
            limits=limits,
            wait_timeout=wait_timeout,
            accept_media_omission=accept_media_omission,
            redact_sensitive=redact_sensitive,
            repo_path=repo_path,
            storage_path=storage_path,
            expected_trace_id=expected_trace_id,
            retry=retry,
        )
        notify_review(result)
        return result

    def __repr__(self) -> str:
        """Return a credential-safe diagnostic representation.

        Returns:
            Text containing the public base URL and authentication-presence flag.

        Security/Privacy:
            The API key and credential path are never included.
        """
        return (
            f"KumaClient(base_url={self.base_url!r}, "
            f"authenticated={self._authenticated})"
        )

    def _read(self, path: str) -> Mapping[str, Any]:
        """Perform one public configuration GET and map legacy client errors.

        Args:
            path: Absolute SDK API route relative to ``base_url``.

        Returns:
            Decoded JSON object returned by the public Backend.

        Raises:
            KumaAuthenticationError: If no key is configured or authentication
                is rejected.
            KumaPermissionError: If the key lacks the required scope.
            KumaRateLimitError: If the account quota is exhausted.
            KumaError: For other validated public transport failures.

        Preconditions:
            ``path`` is a fixed SDK route chosen by a public method, not an
            arbitrary caller URL.

        Side Effects:
            Performs one authenticated HTTPS/allowed-loopback GET request.
            Strategy discovery refreshes the shared catalog cache before this
            entry point maps transport errors; Run waiters retain their own
            original SDK error classes rather than this client's legacy mapping.

        Security/Privacy:
            Stable public errors are exposed without returning raw remote bodies.
        """
        if self._backend is None:
            raise KumaAuthenticationError(
                401, "Set KUMA_API_KEY or pass api_key to KumaClient."
            )
        try:
            if path == "/sdk/strategies/":
                return read_strategy_catalog(
                    self._backend,
                    fetch=lambda: self._backend.json("GET", path),
                    refresh=True,
                )
            return self._backend.json("GET", path)
        # Legacy classes stay for compatibility, but keep the stable code,
        # retryability and request ID, and remain catchable as the stable class.
        except AuthenticationError as exc:
            raise KumaAuthenticationError.wrapping(401, exc) from None
        except PermissionDeniedError as exc:
            raise KumaPermissionError.wrapping(403, exc) from None
        except LimitExceededError as exc:
            raise KumaRateLimitError.wrapping(429, exc) from None

    def entitlements(self) -> Mapping[str, Any]:
        """Fetch public user, key-scope, subscription, and quota information.

        Returns:
            Validated JSON mapping from ``/sdk/entitlements/``. Callers should
            treat unknown forward-compatible fields as data.

        Raises:
            KumaAuthenticationError: No usable key or rejected authentication.
            KumaPermissionError: Key cannot read entitlements.
            KumaRateLimitError: Account quota prevents the read.

        Side Effects:
            Performs one public Backend GET request.
        """

        return self._read("/sdk/entitlements/")

    def _observation_request(
        self, method: str, path: str, payload: Mapping[str, Any] | None = None
    ) -> Mapping[str, Any]:
        """Perform one explicit storage HTTP call using existing auth/timeout rules.

        No retries, polling, billing workflow or local persistence are introduced.
        Standard KumaError classes retain stable server codes such as capacity,
        disabled service and conflict, rather than account-read legacy remapping.
        """
        if self._backend is None:
            raise AuthenticationError("Set KUMA_API_KEY or pass api_key to KumaClient.")
        return self._backend.json(
            method,
            path,
            payload,
            idempotency_key=payload["observation_id"] if method == "POST" else None,
            _expected_status=200,
        )

    def upload_observation(self, observation: Mapping[str, Any]) -> Mapping[str, Any]:
        """Explicitly store a completed local export, without evaluating the Agent.

        Args:
            observation: Closed ``kuma.observation.v1`` from session.export();
                finite, already sanitized, at most five MiB canonical JSON.
        Returns:
            Detached closed receipt binding the exact observation ID/hash/bytes.
        Raises:
            ValidationError: Invalid/sensitive/oversize or incomplete recorded evidence,
                before authentication or HTTP. Local checker findings are content-free.
            ProviderError: Malformed or mismatched server receipt.
            KumaError: Auth, sdk:observe scope, conflict, capacity or HTTP failure.
        Preconditions:
            Cloud observation is enabled; the key explicitly has sdk:observe.
        Postconditions:
            Same owner/ID/content retries reuse storage. Changed content conflicts;
            failure never modifies local capture, Agent outcome or evaluation.
        Side Effects:
            One authenticated POST. No Case/Judge/model, credit, local save or
            automatic retry. Users may explicitly retry the unchanged export.
        Security/Privacy:
            Upload is opt-in. No tenant/user selectors or credentials in the body;
            other authorized keys of the same user can read retained content.
        """
        from ._trace_check import require_upload_quality

        observation = require_upload_quality(observation)
        body = _observation.checked(_observation.export, observation)
        response = self._observation_request("POST", "/sdk/observations/", body)
        return _observation.checked(
            lambda v: _observation.receipt(v, body=body), response, remote=True
        )

    def list_observations(
        self, *, limit: int = 20, cursor: str | None = None
    ) -> Mapping[str, Any]:
        """Read one bounded metadata-only history page for the authenticated user.

        Args:
            limit: Strict integer 1-100; defaults to 20, no automatic pagination.
            cursor: Prior page's opaque obs_ ID, or None for the newest page.
        Returns:
            Detached kuma.observation_list.v1 items and nullable next_cursor;
            no span/tool/model bodies. Each item includes receipt and statuses.
        Raises:
            ValidationError: Invalid limit/cursor before HTTP.
            ProviderError: Malformed/private-shaped page.
            KumaError: Missing sdk:read, unavailable service or transport failure.
        Side Effects:
            One authenticated GET. No local writes or evaluation; history belongs
            to the user/tenant, not exclusively to this key.
        """
        count = _observation.checked(_observation.page_limit, limit)
        path = f"/sdk/observations/?limit={count}"
        if cursor is not None:
            path += "&cursor=" + _observation.checked(_observation.identifier, cursor)
        response = self._observation_request("GET", path)
        return _observation.checked(
            lambda v: _observation.page(v, count), response, remote=True
        )

    def get_observation(self, observation_id: str) -> Mapping[str, Any]:
        """Retrieve an owned capture body only on an explicit authenticated read.

        Args:
            observation_id: Exact obs_ plus 32 lowercase hex characters from a receipt.
        Returns:
            Detached closed detail containing receipt and sanitized full export.
        Raises:
            ValidationError: Invalid ID before HTTP.
            ProviderError: Invalid shape, privacy, hash or requested-ID binding.
            KumaError: Missing sdk:read, unknown/foreign ID or HTTP failure.
        Side Effects:
            One GET; no file saved. The returned body may include private Agent
            context after recognized-secret redaction; share/export deliberately.
        """
        identifier = _observation.checked(_observation.identifier, observation_id)
        response = self._observation_request("GET", f"/sdk/observations/{identifier}/")
        return _observation.checked(
            lambda v: _observation.detail(v, identifier), response, remote=True
        )

    def delete_observation(self, observation_id: str) -> Mapping[str, Any]:
        """Explicitly delete cloud storage for one observation; local copies stay.

        Args:
            observation_id: Exact obs_ plus 32 lowercase hex characters.
        Returns:
            Closed deletion acknowledgment, including already absent IDs. This
            does not disclose whether another user owns the requested ID.
        Raises:
            ValidationError: Invalid ID before HTTP.
            ProviderError: Invalid acknowledgment.
            KumaError: Missing explicit sdk:observe scope or HTTP failure.
        Side Effects:
            One DELETE, atomically reclaiming owned storage. No billing/evaluation.
            Re-upload after deletion creates a new stored record, not a replay.
        """
        identifier = _observation.checked(_observation.identifier, observation_id)
        response = self._observation_request(
            "DELETE", f"/sdk/observations/{identifier}/"
        )
        return _observation.checked(
            lambda v: _observation.deleted(v, identifier), response, remote=True
        )

    def strategies(self) -> Mapping[str, Any]:
        """Fetch the public active Case strategy catalog for explicit discovery.

        Returns:
            Backend-managed strategy mapping available to this credential.

        Raises:
            KumaAuthenticationError: No usable key or rejected authentication.
            KumaPermissionError: Key cannot read strategy configuration.
            KumaRateLimitError: Account quota prevents the read.

        Side Effects:
            Always refreshes through a public Backend GET, replacing the shared
            process-local discovery cache; failure invalidates the old entry.
            Run selection uses the cache but repeats selection/capability checks.
        """

        return self._read("/sdk/strategies/")

    def strategy_group_catalog(self) -> StrategyGroupCatalog:
        """Fetch and validate the versioned public Strategy Group catalog.

        Returns:
            Immutable catalog with exact group coordinates, capability
            capabilities, limits, availability, and semantic default.

        Raises:
            KumaAuthenticationError: No usable key or rejected authentication.
            KumaPermissionError: Key cannot read strategy configuration.
            KumaRateLimitError: Account quota prevents the read.
            ValidationError: The service returned a legacy or malformed catalog.

        Side Effects:
            Performs one public Backend GET. It does not generate a Case or run
            local scanner selection.
        """
        return validate_strategy_group_catalog(self.strategies())

    def judge_config(self) -> Mapping[str, Any]:
        """Fetch current public Judge upload limits and Evidence types.

        Returns:
            Backend configuration mapping used to bound official Evidence upload.
            Optional judge_input_limit describes final system plus serialized
            user-message UTF-8 bytes, not upload bytes or tokens. Hidden service
            overhead means it cannot guarantee a particular upload fits.

        Raises:
            KumaAuthenticationError: No usable key or rejected authentication.
            KumaPermissionError: Key cannot read Judge configuration.
            KumaRateLimitError: Account quota prevents the read.

            ProviderError: A present judge_input_limit is malformed.

        Side Effects:
            Performs one public Backend GET request.
        """

        response = self._read("/sdk/judge/config/")
        if "judge_input_limit" in response:
            return {
                **response,
                "judge_input_limit": validate_judge_input_limit(
                    response["judge_input_limit"]
                ),
            }
        return response


__all__ = ["DEFAULT_BASE_URL", "KumaClient", "Transport"]
