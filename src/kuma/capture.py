"""Opt-in normal Agent capture, durable local export and explicit hosted process review."""

from __future__ import annotations

import copy
import hashlib
import os
import re
import uuid
from collections.abc import Callable
from contextvars import ContextVar, Token
from functools import update_wrapper
from pathlib import Path
from typing import Any

from .capture_instrumentation import prepare_instrumentation, validate_framework
from .capture_privacy import redact_capture_json
from .capture_store import (
    capture_directory,
    encoded,
    load_capture,
    output_target,
    preflight_capture_write,
    save_capture,
    save_review,
)
from .client import KumaClient
from .errors import ConfigurationError, ProviderError, ValidationError
from .evidence.trace import TraceEvidenceLimits
from .instrument import instrumented_framework, instrumented_provider
from .observation import _P, _R, observe
from .trajectory_capture import prepare_observation
from .trajectory_privacy import (
    REMOTE_WARNING,
    checked_policy,
    privacy_operation,
    warned_substep,
)
from .trajectory_requirements import requirements_template, validate_requirements

_ACTIVE_CAPTURE: ContextVar["CaptureSession | None"] = ContextVar(
    "kuma_active_capture", default=None
)


def active_capture() -> CaptureSession | None:
    """Return the CaptureSession for the current context, if any."""
    return _ACTIVE_CAPTURE.get()


def _upload_policy(persist: str | None, auto_upload: bool | None) -> bool | None:
    """Resolve explicit/environment local vetoes before capture without granting consent.

    Both selectors must be absent or a closed mode. Either local veto wins;
    upload_or_local only preserves the existing auto_upload/consent decision.
    Read the environment once at construction, never during exit or recovery.
    """
    modes = (persist, os.environ.get("KUMA_CAPTURE_PERSIST"))
    for mode in modes:
        if mode is not None and (
            type(mode) is not str or mode not in ("local", "upload_or_local")
        ):
            raise ConfigurationError(
                "persist and KUMA_CAPTURE_PERSIST must be local or upload_or_local"
            )
    return False if "local" in modes else auto_upload


def _profile(
    task: str, tools: Any, requirements: dict | None, *, redact_sensitive: bool = True
) -> dict:
    """Bind the recorded task and declared rules without inventing evaluation facts.

    Capture-specific credential/known-PII projection changes only the saved
    profile, never the Agent's original input. Advanced requirements remain
    authoritative and must match the projected task; a mismatch fails locally.

    Args:
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; existing redaction cannot be undone.
    """
    if not isinstance(task, str) or not task.strip() or len(task) > 12000:
        raise ValidationError(
            "Capture task must be nonblank text of at most 12000 characters"
        )
    safe, redacted = redact_capture_json(task) if redact_sensitive else (task, False)
    if requirements is not None:
        profile = validate_requirements(requirements, redact_sensitive=redact_sensitive)
        if tools is not None or profile["objective"] != safe:
            raise ValidationError(
                "Advanced requirements must match the original task; do not also pass tools"
            )
        return profile
    profile = requirements_template()
    profile.update(name="Recorded Agent task", version="1", objective=safe, tools=tools)
    profile["success_criteria"] = [
        {
            "id": "original-task",
            "description": "Fulfill the original task recorded in objective.",
            "priority": "required",
            "evidence_expected": [],
        }
    ]
    profile["limitations"] = [
        "Only the original task is supplied as a criterion; no independent expected result is supplied.",
        "Capture covers context-propagated instrumented calls only; other activity is unknown.",
    ]
    if redacted:
        profile["limitations"].append(
            "Recognized sensitive text was redacted from the original task."
        )
    return validate_requirements(profile, redact_sensitive=redact_sensitive)


class CaptureSession:
    """One-shot sync/async execution window with policy-bound local persistence.

    Construct with capture(). It never runs an Agent or evaluates. Optional
    process hooks are explicit; original observe() remains non-persistent. On exit,
    save failure is raised only when it cannot mask an Agent exception/cancellation.
    persistence_status/error expose such failures without raw OS or Agent messages.
    Acknowledged browser consent can enable redacted upload after local save;
    upload_status/error/trace ID are separate from persistence and capture completeness.
    """

    @privacy_operation(
        "Original content is retained in memory and saved as a local plaintext capture on exit."
    )
    def __init__(
        self,
        task: str,
        *,
        framework: str = "existing",
        tracer_provider: Any = None,
        repo_path: str | os.PathLike = ".",
        storage_path: str | os.PathLike | None = None,
        tools: list[dict] | None = None,
        requirements: dict | None = None,
        limits: TraceEvidenceLimits | None = None,
        redact_sensitive: bool = True,
        auto_upload: bool | None = None,
        persist: str | None = None,
        mask_spans: Any = None,
    ) -> None:
        """Construct a one-shot local capture; prefer the capture() factory.

        Args:
            task: Original nonblank task, 1..12000 characters; recognized secrets are redacted by default.
            framework: existing, openai, langchain or langgraph; default existing preserves wiring.
            tracer_provider: Application-owned provider or None for the selected integration.
            repo_path: Existing workspace path, default current directory; never scanned.
            storage_path: Existing disjoint external parent, or None for ~/.kuma-captures.
            tools: Complete declared tool policies, None for unknown or [] for no tools.
            requirements: Advanced v1 rules matching the task; mutually exclusive with tools.
            limits: TraceEvidenceLimits or None for observation defaults; at least 2048 bytes.
            redact_sensitive: Strict bool, default True. False explicitly retains original
                bounded content for this operation only; emits RawContentWarning first.
                Existing redaction cannot be undone.
            auto_upload: Strict bool or None. None follows acknowledged browser consent;
                False disables. True requires existing consent and never authorizes raw upload.
            persist: None (default), local or upload_or_local. None adds no override.
                KUMA_CAPTURE_PERSIST accepts the same two strings. Either local value
                disables automatic upload even with auto_upload=True; upload_or_local
                retains consent checks and cannot override auto_upload=False or raw policy.
            mask_spans: Optional finalize hook ``(params=MaskSpansParams) -> MaskSpansResult|None``
                that sparsely deletes/replaces span attributes before local save and upload.
                ``None`` leaves mapped attributes unchanged. Hook failures fail finalize.
        Returns:
            Inactive CaptureSession with stable capture_id and persistence_status=not_saved.
        Raises:
            ValidationError: Invalid task or declared rules, without running the Agent.
            ConfigurationError: Unsupported framework or invalid limits.
        Side Effects:
            Allocates local state only. Context entry acquires storage/instrumentation;
            exit finalizes and saves, then may perform one consented redacted upload.
            Construction does not resolve credentials or access network. No Judge request.
        """
        validate_framework(framework)
        if auto_upload is not None and type(auto_upload) is not bool:
            raise ValidationError("auto_upload must be a boolean or None")
        if mask_spans is not None and not callable(mask_spans):
            raise ValidationError("mask_spans must be callable or None")
        self._auto_upload = _upload_policy(persist, auto_upload)
        self.upload_status = "disabled"
        self.upload_error: str | None = None
        self.uploaded_trace_id: str | None = None
        self._redact_sensitive = redact_sensitive
        self._mask_spans = mask_spans
        self._requirements = _profile(
            task, tools, requirements, redact_sensitive=redact_sensitive
        )
        self._framework, self._provider = framework, tracer_provider
        self._repo_path, self._storage_path = repo_path, storage_path
        if limits is not None and (
            not isinstance(limits, TraceEvidenceLimits) or limits.max_total_bytes < 2048
        ):
            raise ConfigurationError("Observation limits require at least 2048 bytes")
        self._limits = limits
        self._identifier = "cap_" + uuid.uuid4().hex
        self._directory: Path | None = None
        self._document: dict | None = None
        self._state = "new"
        self.persistence_status = "not_saved"
        self.persistence_error: str | None = None
        self._active_token: Token | None = None
        self._span_name: str | None = None
        self._tracer_provider: Any = None

    @property
    def capture_id(self) -> str:
        """Return the stable opaque local capture identifier.

        Returns:
            str of cap_ plus 32 lowercase hexadecimal characters; available before entry.
            A durable CLI lookup works only after successful persistence.
        Side Effects:
            None; does not read storage or prove the capture has been saved.
        """
        return self._identifier

    def __enter__(self) -> CaptureSession:
        """Enter this one-shot observation after local storage preflight.

        Returns:
            This CaptureSession, active for context-propagated instrumented Agent calls.
        Raises:
            ConfigurationError: Re-entry, unsafe/unwritable storage, unavailable integration
                or observation setup failure. A failed entry cannot be retried on this session.
        Side Effects:
            Creates capture directories as needed, probes writes and attaches explicit
            instrumentation before observation. No Agent execution or KUMA network request.
            The caller must exit the context; application-owned providers are not shut down.
        """
        if self._state != "new":
            raise ConfigurationError("A capture session can only be entered once")
        if _ACTIVE_CAPTURE.get() is not None:
            raise ConfigurationError(
                "A nested capture root is not supported; use OpenTelemetry "
                "start_as_current_span inside the active capture instead"
            )
        self._state = "entering"
        self._directory = capture_directory(
            self._repo_path, self._storage_path, create=True
        )
        preflight_capture_write(self._directory)
        framework = self._framework
        provider = self._provider
        if (
            framework == "existing"
            and provider is None
            and instrumented_framework() is not None
        ):
            # Reuse process hooks from kuma.instrument(); keep valid integration metadata.
            framework = instrumented_framework()
            provider = instrumented_provider()
        provider, self._instrumentation = prepare_instrumentation(
            framework, provider
        )
        self._tracer_provider = provider
        with warned_substep():
            self._observation = observe(
                tracer_provider=provider,
                limits=self._limits,
                redact_sensitive=self._redact_sensitive,
            )
        self._observation.__enter__()
        self._active_token = _ACTIVE_CAPTURE.set(self)
        self._state = "active"
        return self

    def _finalize(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        """Finalize and persist under the capture's initial policy without hiding Agent failure.

        Args:
            exc_type: Exception class supplied by with, or None for normal completion.
            exc: Original exception instance or None; not copied into public error messages.
            traceback: Original traceback or None, forwarded to the observation context.
        Returns:
            False in every normal return, so an original Agent exception is not suppressed.
        Raises:
            ConfigurationError: Finalization/save failed on normal exit; inspect
                persistence_status/error and export() for recoverable finalized data.
        Side Effects:
            Closes the observation and attempts one local save; marks persistence saved
            or failed. If an Agent exception/cancellation already exists, preserves it
            instead of raising the save error. Repeated exit is a no-op; no upload occurs.
        """
        if self._state != "active":
            return False
        self._state = "closed"
        failed = False
        try:
            self._observation.__exit__(exc_type, exc, traceback)
            with warned_substep():
                observation = self._observation.export(
                    redact_sensitive=self._redact_sensitive
                )
            if self._mask_spans is not None:
                from .mask import run_mask_spans

                observation = run_mask_spans(observation, self._mask_spans)
            self._document = {
                "schema_version": "kuma.capture.v1",
                "capture_id": self.capture_id,
                "requirements": self._requirements,
                "observation": observation,
                "instrumentation": self._instrumentation,
            }
            if not self._redact_sensitive:
                self._document["content_privacy"] = "raw"
            with warned_substep():
                save_capture(
                    self._directory,
                    self._document,
                    redact_sensitive=self._redact_sensitive,
                )
            self.persistence_status = "saved"
        except Exception:
            failed = True
            self.persistence_status, self.persistence_error = (
                "failed",
                "capture_save_failed",
            )
        if failed and exc_type is None:
            raise ConfigurationError(
                "Capture could not be persisted; inspect session persistence_status and export()"
            )
        return False

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        """Save locally first, then attempt only consented redacted upload; preserve Agent errors.

        Args:
            exc_type: Original exception class or None for normal completion.
            exc: Original Agent exception instance or None, never copied into upload diagnostics.
            traceback: Original traceback or None, forwarded to observation finalization.
        Returns:
            False; original Agent exceptions propagate and repeated exit does no work.
        Raises:
            ConfigurationError: Local finalization/save failure only on otherwise normal exit.
        Side Effects:
            Finalizes in the owning context and saves locally before optional bounded import.
            Upload failures remain safe status/warnings, not Agent failures. Cancellation and
            sync exit on a running event loop defer network. No paid Judge or automatic retry.
        """
        import asyncio

        from ._capture_upload import upload_sync

        active = self._state == "active"
        try:
            self._finalize(exc_type, exc, traceback)
            if active:
                upload_sync(
                    self,
                    cancelling=exc_type is not None
                    and issubclass(
                        exc_type,
                        (asyncio.CancelledError, KeyboardInterrupt, SystemExit),
                    ),
                )
            return False
        finally:
            if self._active_token is not None:
                _ACTIVE_CAPTURE.reset(self._active_token)
                self._active_token = None

    async def __aenter__(self) -> CaptureSession:
        """Enter the same capture lifecycle from async with.

        Returns:
            This active CaptureSession, with the same one-shot semantics as __enter__.
        Raises:
            ConfigurationError: The same storage/instrumentation/entry failures as __enter__.
        Side Effects:
            Performs synchronous local setup on the calling thread; adds no background task.
            Application-owned providers remain owned by the caller.
        """
        return self.__enter__()

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        """Finalize on async exit while retaining the original cancellation identity.

        Args:
            exc_type: Exception class from async with, or None on normal completion.
            exc: Original exception/cancellation instance or None; never rewritten.
            traceback: Original traceback or None passed to observation finalization.
        Returns:
            False, preserving exception propagation as in __exit__.
        Raises:
            ConfigurationError: Local save/finalization failure on otherwise normal exit.
        Side Effects:
            Finalizes and saves on the owning context; only bounded consented upload HTTP is
            offloaded to a worker. Existing cancellation defers upload. Cancellation after
            dispatch is an unknown remote outcome, not guaranteed cancellation of that request.
            Original Agent errors win; no paid Judge or automatic retry occurs.
        """
        import asyncio

        from ._capture_upload import upload_async

        active = self._state == "active"
        try:
            self._finalize(exc_type, exc, traceback)
            if active:
                try:
                    await upload_async(
                        self,
                        cancelling=exc_type is not None
                        and issubclass(
                            exc_type,
                            (asyncio.CancelledError, KeyboardInterrupt, SystemExit),
                        ),
                    )
                except asyncio.CancelledError:
                    if exc_type is None:
                        raise
            return False
        finally:
            if self._active_token is not None:
                _ACTIVE_CAPTURE.reset(self._active_token)
                self._active_token = None

    @privacy_operation(
        "Original capture content is returned as local data; saving it creates plaintext."
    )
    def export(self, *, redact_sensitive: bool = True) -> dict:
        """Return detached finalized capture data, including task, gaps and actual execution status.

        Returns:
            Detached kuma.capture.v1 dict containing the task, observation, instrumentation
            and capture_id; may be available even when the local save failed.
        Raises:
            ConfigurationError: Finalization has not produced a document; no synthetic
                successful capture is returned.
        Side Effects:
            Emits RawContentWarning when redact_sensitive=False; no file I/O or upload.
            Reads only finalized in-memory state.

        Args:
            redact_sensitive: Strict bool, default True. False explicitly retains original
                bounded content for this operation only; existing redaction cannot be undone.
        """
        if self._document is None:
            raise ConfigurationError("Finish capture before exporting its data")
        if not self._redact_sensitive and redact_sensitive:
            raise ValidationError(
                "Raw capture requires explicit redact_sensitive=False"
            )
        return copy.deepcopy(self._document)

    def bind(self, callback: Callable[_P, _R]) -> Callable[_P, _R]:
        """Bind synchronous worker or server work to this capture's observation.

        Args:
            callback: Required synchronous callable; arguments, return values
                and exceptions pass through unchanged. Deferred async work is
                not supported; use normal async context propagation instead.
        Returns:
            Reusable callable running each invocation in its own context copy,
            preserving binding-time OTel parentage and this capture's identity.
        Raises:
            ConfigurationError: Session is not active, callback is not callable,
                or invocation occurs after closure. Agent exceptions are retained.
        Preconditions:
            Bind inside the entered session and join workers before exit.
        Postconditions:
            Concurrent invocations are isolated; late callbacks cannot enter the
            next capture. Caller context is restored even on callback failure.
        Side Effects:
            Delegates to ObservationSession.bind; does not execute work, start
            threads, manage proxy/server lifecycle or persist until capture exit.
        Security/Privacy:
            No implicit ownership of unrelated threads and no upload. Existing
            observation size bounds, secret scanning and ``mask_spans`` remain
            unchanged.
        """
        if self._state != "active":
            raise ConfigurationError("Bind a callable inside an active capture")
        return self._observation.bind(callback)


class _CaptureHandle:
    """Dual-purpose capture factory: ``with capture(task)`` or ``@capture(task=...)``."""

    def __init__(
        self,
        task: str,
        *,
        name: str | None = None,
        framework: str = "existing",
        tracer_provider: Any = None,
        repo_path: str | os.PathLike = ".",
        storage_path: str | os.PathLike | None = None,
        tools: list[dict] | None = None,
        requirements: dict | None = None,
        limits: TraceEvidenceLimits | None = None,
        redact_sensitive: bool = True,
        auto_upload: bool | None = None,
        persist: str | None = None,
        mask_spans: Any = None,
    ) -> None:
        if type(task) is not str:
            raise ValidationError("task must be a string")
        self._task = task
        self._name = name
        self._kwargs = {
            "framework": framework,
            "tracer_provider": tracer_provider,
            "repo_path": repo_path,
            "storage_path": storage_path,
            "tools": tools,
            "requirements": requirements,
            "limits": limits,
            "redact_sensitive": redact_sensitive,
            "auto_upload": auto_upload,
            "persist": persist,
            "mask_spans": mask_spans,
        }
        self._session: CaptureSession | None = None

    def _build(self) -> CaptureSession:
        session = CaptureSession(self._task, **self._kwargs)
        session._span_name = self._name
        return session

    @property
    def capture_id(self) -> str:
        if self._session is None:
            self._session = self._build()
        return self._session.capture_id

    def __enter__(self) -> CaptureSession:
        if self._session is None:
            self._session = self._build()
        return self._session.__enter__()

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        if self._session is None:
            return False
        return self._session.__exit__(exc_type, exc, traceback)

    async def __aenter__(self) -> CaptureSession:
        return self.__enter__()

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        return self.__exit__(exc_type, exc, traceback)

    def __call__(self, function: Callable[_P, _R]) -> Callable[_P, _R]:
        if not callable(function):
            raise ValidationError("capture decorator requires a callable")
        span_name = self._name or getattr(function, "__name__", "capture")

        def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            handle = _CaptureHandle(
                self._task, name=span_name, **self._kwargs
            )
            with handle:
                return function(*args, **kwargs)

        return update_wrapper(wrapper, function)


@privacy_operation(
    "Original content is retained in memory and saved as a local plaintext capture on exit."
)
def capture(
    task: str,
    *,
    name: str | None = None,
    framework: str = "existing",
    tracer_provider: Any = None,
    repo_path: str | os.PathLike = ".",
    storage_path: str | os.PathLike | None = None,
    tools: list[dict] | None = None,
    requirements: dict | None = None,
    limits: TraceEvidenceLimits | None = None,
    redact_sensitive: bool = True,
    auto_upload: bool | None = None,
    persist: str | None = None,
    mask_spans: Any = None,
) -> _CaptureHandle:
    """Record normal Agent execution, save locally and follow explicit browser upload consent.

    Use as ``with capture(task, ...) as session:`` or ``@capture(task=..., name=...)``.
    Root captures require an explicit ``task``. Process hooks may be installed first with
    ``kuma.instrument(framework=...)`` so ``framework`` can stay at the default ``existing``.

    Args:
        task: Actual original task, nonblank1..12000 characters; recognized secrets
            are redacted before persistence, with a limitation. The Agent input is
            caller-owned and is never mutated. No success/reference is invented.
        name: Optional display name for decorator use; defaults to the function name.
        framework: existing (default) observes application-owned OTel wiring or hooks
            installed by ``instrument()``; openai/langchain/langgraph enable a hook.
        tracer_provider: Existing SDK-compatible provider, preserved as-is. None
            reuses compatible global/established KUMA wiring, or creates a private
            no-exporter provider for an explicit selected integration.
        repo_path: Existing Agent workspace, default current directory; no scanning.
        storage_path: Existing external parent, disjoint from workspace, or None
            for ~/.kuma-captures. Default root and .kuma/captures are created on entry.
        tools: Optional complete v1 tool policies; None means unknown, [] declares
            no tools. No tool catalog is inferred from observed calls.
        requirements: Optional complete advanced v1 profile with objective equal to
            the original task; mutually exclusive with tools. No JSON file required.
        limits: TraceEvidenceLimits or None for existing observation limits. Omissions
            and zero capture remain visible; no hidden whole-field truncation.
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; emits RawContentWarning first.
            Existing redaction cannot be undone.
        auto_upload: Strict bool or None, default None follows acknowledged browser consent.
            False disables. True cannot grant consent; raw captures never automatically upload.
        persist: None (default), local or upload_or_local. KUMA_CAPTURE_PERSIST accepts
            the same strings; either local value is a hard automatic-upload veto.
            upload_or_local preserves consent checks and auto_upload=False, not a promise
            of upload. Both selectors are validated once before capture begins.
        mask_spans: Optional finalize hook matching Langfuse-style attribute masking.
            Receives read-only mapped span snapshots and returns sparse
            ``MaskSpansResult`` patches (delete/set attributes). Runs after observation
            export and before local save/upload so all consumers see the same result.
            ``None`` keeps mapped attributes as captured.
    Returns:
        Handle supporting with/async with and decorator use; ``as`` targets remain
        ``CaptureSession`` with stable ``capture_id``.
    Raises:
        ValidationError: Invalid task/rules. ConfigurationError: Unsupported or
            unavailable explicit integration, unsafe storage or normal-exit save failure.
    Side Effects:
        Explicit optional process instrumentation and local redacted persistence on
        exit, then at most one bounded redacted trajectory import when acknowledged matching
        consent permits. No Case, Judge or model credit consumption. User exporters retain
        their independent behavior. Agent exceptions/cancellation propagate; inspect
        persistence_status/error and independent upload_status/error for recovery.
    """
    return _CaptureHandle(
        task,
        name=name,
        framework=framework,
        tracer_provider=tracer_provider,
        repo_path=repo_path,
        storage_path=storage_path,
        tools=tools,
        requirements=requirements,
        limits=limits,
        redact_sensitive=redact_sensitive,
        auto_upload=auto_upload,
        persist=persist,
        mask_spans=mask_spans,
    )


@privacy_operation(
    "Original capture content will be read and saved to a local plaintext file."
)
def export_capture(
    identifier: str,
    path: str | os.PathLike,
    *,
    repo_path: str | os.PathLike = ".",
    storage_path: str | os.PathLike | None = None,
    redact_sensitive: bool = True,
) -> Path:
    """Load one durable ID and atomically export its task-bound document without overwrite.

    Args:
        identifier: Durable cap_ plus 32 lowercase hex ID from a saved session.
        path: New destination path with an existing parent; existing targets are rejected.
        repo_path: Existing original workspace path, default current directory.
        storage_path: Original disjoint external parent or None for ~/.kuma-captures.
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; emits RawContentWarning first.
            Existing redaction cannot be undone.
    Returns:
        Absolute pathlib.Path of the atomically published task-bound JSON document.
    Raises:
        KumaError: Invalid/missing capture, unsafe paths, malformed content or local I/O
            failure; messages do not expose raw OS details.
    Side Effects:
        Bounded local read and atomic no-overwrite write; pinned handles are released.
        Partial/failed capture status is preserved. No credentials, network or billing.
    """
    document, _ = load_capture(
        identifier,
        repo_path=repo_path,
        storage_path=storage_path,
        redact_sensitive=redact_sensitive,
    )
    with output_target(path) as publish:
        publish(document)
    return Path(path).expanduser().absolute()


def _review_inputs(
    document: dict,
    requirements: dict | None,
    key: str | None,
    *,
    accept_media_omission: bool = False,
    redact_sensitive: bool = True,
) -> tuple[dict, str]:
    """Validate source/profile/key before uploads and derive a stable logical review identity.

    Args:
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; existing redaction cannot be undone.
    """
    if type(accept_media_omission) is not bool:
        raise ValidationError("accept_media_omission must be a boolean")
    checked_policy(redact_sensitive)
    if key is not None and (
        not isinstance(key, str)
        or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,199}", key) is None
    ):
        raise ValidationError("A valid trajectory idempotency key is required")
    profile = (
        document["requirements"]
        if requirements is None
        else validate_requirements(requirements, redact_sensitive=redact_sensitive)
    )
    if profile["objective"] != document["requirements"]["objective"]:
        raise ValidationError(
            "Review requirements must retain the original captured task"
        )
    if not document["observation"]["spans"]:
        raise ValidationError(
            "No spans retained; check instrumentation and session.bind(worker) "
            "for worker threads before requesting Judge"
        )
    submission = prepare_observation(
        document["observation"], profile, redact_sensitive=redact_sensitive
    )
    seed = {"capture_id": document["capture_id"], "submission": submission}
    if not redact_sensitive:
        seed["redact_sensitive"] = False
    if accept_media_omission:
        seed["accept_media_omission"] = True
    logical = key or "capture-" + hashlib.sha256(encoded(seed)).hexdigest()
    return submission, logical


@privacy_operation(
    REMOTE_WARNING + " The returned review is also saved locally as plaintext."
)
def judge_capture(
    identifier: str,
    *,
    repo_path: str | os.PathLike = ".",
    storage_path: str | os.PathLike | None = None,
    client: KumaClient | None = None,
    requirements: dict | None = None,
    idempotency_key: str | None = None,
    accept_media_omission: bool = True,
    redact_sensitive: bool = True,
) -> dict:
    """Explicitly review a saved execution using one Kuma credential and the bound task.

    Args:
        identifier: Durable cap_ ID in the selected local store.
        repo_path: Original workspace, default current directory.
        storage_path: Original external storage parent, or None for the default.
        client: KumaClient or None to resolve KUMA_API_KEY/normal credentials. No
            provider/storage credential is needed; Agent runtime keys remain separate.
        requirements: Optional richer v1 rules retaining the exact original task.
        idempotency_key: Optional8..200 ASCII protocol key. None hashes immutable
            capture/submission content. Same input/key recovers the same review;
            selecting a fresh key deliberately requests a separate paid review.
        accept_media_omission: Strict bool, default True for text-and-structure review.
            Original media stays saved, but is not understood by Judge. False retains
            legacy media rejection and automatic keys. True enters automatic keys;
            explicit keys must retain their original mode when recovering a review.
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; emits RawContentWarning first.
            Existing redaction cannot be undone.
    Returns:
        Validated completed/stopped public review, also durably retained locally.
    Raises:
        KumaError: Invalid/unavailable local capture, empty evidence, auth/scopes,
            credits, unknown timeout outcome, remote failure or local save failure.
    Side Effects:
        One explicit upload then one Judge request, no retry or Agent rerun. Existing
        configured fixed Judge fee applies only to completed validated review. A
        local result-save failure does not undo a completed server review: recover
        with identical inputs/key. No original trace is rewritten or deleted.
    """
    document, directory = load_capture(
        identifier,
        repo_path=repo_path,
        storage_path=storage_path,
        redact_sensitive=redact_sensitive,
    )
    submission, key = _review_inputs(
        document,
        requirements,
        idempotency_key,
        accept_media_omission=accept_media_omission,
        redact_sensitive=redact_sensitive,
    )
    preflight_capture_write(directory)
    workspace = (KumaClient() if client is None else client).trajectory()
    uploaded = workspace.upload(submission, redact_sensitive=redact_sensitive)
    review = workspace.evaluate(
        uploaded["id"],
        idempotency_key=key,
        accept_media_omission=accept_media_omission,
        redact_sensitive=redact_sensitive,
    )
    if review["requirements_sha256"] != submission["requirements_sha256"]:
        raise ProviderError("Review does not match the submitted task and rules")
    save_review(directory, review, redact_sensitive=redact_sensitive)
    return review
