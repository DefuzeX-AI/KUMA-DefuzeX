"""Opt-in normal Agent capture, durable local export and explicit hosted process review."""

from __future__ import annotations

import copy
import hashlib
import inspect
import os
import re
import uuid
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from typing import Any

from ._json_values import FrozenMap
from ._run_name import validate_run_name
from .capture_backend import ANTHROPIC_NATIVE_SCOPE, validate_backend
from .capture_block import CAPTURE_BLOCKED, require_capture_allowed
from .capture_instrumentation import capture_instrumentation, validate_framework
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
from .errors import ConfigurationError, KumaTimeoutError, ProviderError, ValidationError
from .evidence.trace import TraceEvidenceLimits
from .mask import MaskSpansHook, validate_hook
from .observation import _P, _R, observe
from .trajectory_privacy import (
    REMOTE_WARNING,
    capture_content_mode,
    capture_operation,
    checked_policy,
    privacy_operation,
    warned_substep,
)
from .trajectory_requirements import requirements_template, validate_requirements

_ACTIVE_CAPTURE: ContextVar[CaptureSession | None] = ContextVar(
    "kuma_active_capture", default=None
)


def active_capture() -> CaptureSession | None:
    """Return this context's active task session, or None outside it or within block.

    No lookup, storage or network occurs. Stale inherited contexts cannot regain
    a closed session. Ordinary threads need explicit bind; this is not global
    task inference or a way to control external exporters.

    Returns:
        Active CaptureSession or None; do not retain it as a cross-task global.
    Side Effects:
        None; only reads a context-local binding and current lifecycle state.
    """
    session = _ACTIVE_CAPTURE.get()
    return (
        session
        if not CAPTURE_BLOCKED.get()
        and session is not None
        and session._state == "active"
        else None
    )


def _capture_name(value: str | None) -> str | None:
    """Validate a transient display label without emitting it or changing source identities."""
    if value is None:
        return None
    valid = type(value) is str and bool(value.strip()) and len(value) <= 256
    if valid:
        try:
            value.encode("utf-8")
        except UnicodeError:
            valid = False
    if not valid:
        raise ValidationError(
            "Capture name must be nonblank UTF-8 text of at most 256 characters"
        )
    return value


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
    Acknowledged content-policy browser consent can enable upload after local save;
    upload_status/error/trace ID are separate from persistence and capture completeness.
    """

    @capture_operation(
        "Original content is retained in memory and saved as a local plaintext capture on exit.",
        collection=True,
    )
    def __init__(
        self,
        task: str,
        *,
        name: str | None = None,
        run_name: str | None = None,
        framework: str | None = None,
        instrumentation_backend: str | None = None,
        integration: str | os.PathLike | None = None,
        tracer_provider: Any = None,
        repo_path: str | os.PathLike = ".",
        storage_path: str | os.PathLike | None = None,
        tools: list[dict] | None = None,
        requirements: dict | None = None,
        limits: TraceEvidenceLimits | None = None,
        redact_sensitive: bool | None = None,
        mask_spans: MaskSpansHook | None = None,
        auto_upload: bool | None = None,
        persist: str | None = None,
    ) -> None:
        """Construct a one-shot local capture; prefer the capture() factory.

        Args:
            task: Original nonblank task, 1..12000 characters; caller-supplied and not masked.
            name: Transient display label, None or nonblank UTF-8 text up to256 characters.
                Decorators default to their function name; never archived or used as identity.
            run_name: Optional exact safe grouping label, 1..200 characters without
                surrounding whitespace. Saved and reused on upload; None omits it.
                Separate from transient name and recorded Agent identity.
            framework: existing, openai, langchain, langgraph, anthropic, openai_agents
                or google_adk selects wiring.
                Anthropic requires the genai backend and client >=0.51.0,<3.
                None (default) uses instrument's selection, otherwise existing wiring.
            instrumentation_backend: None inherits the selected backend or defaults to GenAI;
                openinference or genai explicitly selects it for a framework. Existing
                wiring rejects an explicit backend. Newly owned GenAI handlers default
                to SPAN_ONLY when the content environment setting is absent; explicit
                NO_CONTENT and valid event/span modes are respected. External hooks
                and process environment are not reconfigured.
            integration: Explicit local directory with manifest.json. Entry runs its trusted Python hooks.
            tracer_provider: Application-owned provider or None for the selected integration.
            repo_path: Existing workspace path, default current directory; never scanned.
            storage_path: Existing disjoint external parent, or None for ~/.kuma-captures.
            tools: Complete declared tool policies, None for unknown or [] for no tools.
            requirements: Advanced v1 rules matching the task; mutually exclusive with tools.
            limits: TraceEvidenceLimits or None for observation defaults; at least 2048 bytes.
            redact_sensitive: None (default) or False retains content under user rules.
                True is rejected before collection; built-in filtering is retired.
                Local preservation warns; it never grants upload or paid-Judge consent.
            mask_spans: Synchronous span-only finalizer or None; see kuma.mask.
                Runs once before local save. It does not filter task/requirements.
            auto_upload: Strict bool or None. None follows acknowledged browser consent;
                False disables. True still requires acknowledged user_rules_v1 upload consent.
            persist: None (default), local or upload_or_local. None adds no override.
                KUMA_CAPTURE_PERSIST accepts the same two strings. Either local value
                disables automatic upload even with auto_upload=True; upload_or_local
                retains consent checks and cannot override auto_upload=False or raw policy.
        Returns:
            Inactive CaptureSession with stable capture_id and persistence_status=not_saved.
        Raises:
            ValidationError: Invalid task or declared rules, without running the Agent.
            ConfigurationError: Unsupported framework or invalid limits.
        Side Effects:
            Allocates local state only. Context entry acquires storage/instrumentation;
            exit finalizes and saves, then may perform one content-policy-consented upload.
            Construction does not resolve credentials or access network. No Judge request.
        """
        require_capture_allowed()
        validate_framework("existing" if framework is None else framework)
        validate_backend(instrumentation_backend, framework)
        if auto_upload is not None and type(auto_upload) is not bool:
            raise ValidationError("auto_upload must be a boolean or None")
        self._persist = persist
        self._requested_auto_upload = auto_upload
        self._auto_upload = _upload_policy(persist, auto_upload)
        self.upload_status = "disabled"
        self.upload_error: str | None = None
        self._integration_path = integration
        self._registration = None
        self.tool_registry = None
        self.repair_prompt: str | None = None
        self.upload_findings: list[dict[str, str]] = []
        self.uploaded_trace_id: str | None = None
        self._redact_sensitive = capture_content_mode(redact_sensitive)
        validate_hook(mask_spans)
        self._mask_spans = mask_spans
        self._name = _capture_name(name)
        self._run_name = None if run_name is None else validate_run_name(run_name)
        self._active_token = None
        with warned_substep():
            self._requirements = _profile(
                task, tools, requirements, redact_sensitive=self._redact_sensitive
            )
        self._framework, self._provider = framework, tracer_provider
        self._instrumentation_backend = instrumentation_backend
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

    @property
    def name(self) -> str | None:
        """Return the transient caller display label.

        Returns:
            Optional string; not persisted, uploaded or asserted as recorded identity.
        Side Effects:
            None; does not read archives or modify source spans.
        """
        return self._name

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

    def __call__(self, function: Callable[_P, _R]) -> Callable[_P, _R]:
        """Decorate a function with a fresh capture for each invocation.

        Args:
            function: Required sync or coroutine function, not a generator.
        Returns:
            Same calling convention, arguments, result and exception semantics.
            No shared last-session state; use with/async with for direct status access.
            Nested calls share the outer capture. An inner local veto disables
            its upload. A distinct inner mask is rejected before execution.
        Raises:
            ConfigurationError: Reused template or unsupported callable. Invocation
                retains existing capture entry/save errors and original Agent priority.
        Side Effects:
            Decoration copies configuration only. Each invocation runs the existing
            local-first capture lifecycle and consent-checked upload. Async functions
            use async exit; no implicit Judge, provider call or new credentials.
        """
        if (
            self._state != "new"
            or not inspect.isfunction(function)
            or inspect.isgeneratorfunction(function)
            or inspect.isasyncgenfunction(function)
        ):
            raise ConfigurationError(
                "Decorate a synchronous or coroutine function with a new capture"
            )
        template = copy.copy(self)
        template._name = self._name or _capture_name(function.__name__)
        if inspect.iscoroutinefunction(function):

            @wraps(function)
            async def asynchronous(*args, **kwargs):
                """Capture the actual awaited call, preserving cancellation and async exit."""
                if CAPTURE_BLOCKED.get() or template._join_outer():
                    # Nested or recursive decorated calls join the outer capture.
                    return await function(*args, **kwargs)
                async with template._fresh(
                    redact_sensitive=False,
                ):
                    return await function(*args, **kwargs)

            return asynchronous

        @wraps(function)
        def synchronous(*args, **kwargs):
            """Run one original invocation through the canonical synchronous lifecycle."""
            if CAPTURE_BLOCKED.get() or template._join_outer():
                # Nested or recursive decorated calls join the outer capture.
                return function(*args, **kwargs)
            with template._fresh(
                redact_sensitive=False,
            ):
                return function(*args, **kwargs)

        return synchronous

    def _join_outer(self) -> bool:
        """Never silently discard an inner mask or upgrade local-only consent."""
        outer = active_capture()
        if outer is None:
            return False
        if (
            self._integration_path is not None
            and self._integration_path != outer._integration_path
        ):
            raise ConfigurationError(
                "Nested capture requires the same outer integration"
            )
        if self._mask_spans is not None and self._mask_spans is not outer._mask_spans:
            raise ConfigurationError(
                "Nested capture requires the same outer mask_spans"
            )
        if self._run_name is not None and self._run_name != outer._run_name:
            raise ConfigurationError("Nested capture requires the same outer run_name")
        if _upload_policy(self._persist, self._requested_auto_upload) is False:
            outer._auto_upload = False
        return True

    @capture_operation(
        "Captured content is retained locally and saved on exit.", collection=True
    )
    def _fresh(self, *, redact_sensitive: bool) -> CaptureSession:
        """Clone an unused template without re-filtering already projected task content.

        Policy arguments select the per-invocation warning; the immutable template
        owns effective policy and options. Every invocation gets independent IDs,
        storage state and a detached profile, not a shared last-session pointer.
        """
        require_capture_allowed()
        result = copy.copy(self)
        result._requirements = copy.deepcopy(self._requirements)
        result.upload_findings = []
        result._identifier = "cap_" + uuid.uuid4().hex
        # A decorator template is built at import time; re-read the
        # KUMA_CAPTURE_PERSIST veto for every invocation so a later local veto
        # (for example from a loaded .env file) is never ignored.
        result._auto_upload = _upload_policy(self._persist, self._requested_auto_upload)
        return result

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
        require_capture_allowed()
        if active_capture() is not None:
            raise ConfigurationError(
                "Nested capture task roots are not supported; use child spans"
            )
        if self._state != "new":
            raise ConfigurationError("A capture session can only be entered once")
        self._state = "entering"
        self._directory = capture_directory(
            self._repo_path, self._storage_path, create=True
        )
        preflight_capture_write(self._directory)
        if self._integration_path is not None:
            from .capture_v2.integration import IntegrationService

            self._registration = IntegrationService.register(self._integration_path)
            self.tool_registry = self._registration.tools
        provider, self._instrumentation = capture_instrumentation(
            self._framework, self._provider, self._instrumentation_backend
        )
        if self._registration:
            provider = self._registration.provider(
                provider, self._instrumentation["framework"]
            )
        with warned_substep():
            self._observation = observe(
                tracer_provider=provider,
                limits=self._limits,
                redact_sensitive=False,
                mask_spans=self._mask_spans,
            )
        if self._instrumentation.get("framework") == "anthropic" and (
            self._instrumentation.get("status") in {"kuma_enabled", "kuma_reused"}
        ):
            # anthropic>=2 also traces each call itself, as a child of the
            # owned hook's span; keep one span per model call.
            self._observation._duplicate_scopes = frozenset({ANTHROPIC_NATIVE_SCOPE})
        if self._instrumentation["status"] in {"kuma_enabled", "kuma_reused"}:
            from .capture_v2.trace_mapping.normalize import span_projector

            self._observation._project_span = span_projector(
                self._instrumentation["framework"]
            )
        self._observation.__enter__()
        if self._registration:
            try:
                self._registration.install(provider, self._observation)
            except BaseException as error:
                self._state = "closed"
                self._observation.__exit__(type(error), error, error.__traceback__)
                raise
        self._state = "active"
        self._active_token = _ACTIVE_CAPTURE.set(self)
        return self

    def _stop_integration(self):
        if self._state == "active" and self._registration:
            try:
                self._registration.uninstall()
            except Exception:
                # A broken hook must neither replace an agent failure nor permit upload.
                self._auto_upload = False
                self._registration.observer.loss()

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
        if self._state not in {"active", "finishing"}:
            return False
        self._state = "closed"
        failed = False
        try:
            self._observation.__exit__(exc_type, exc, traceback)
            with warned_substep():
                observation = self._observation.export(
                    redact_sensitive=self._redact_sensitive
                )
            self._document = {
                "schema_version": "kuma.capture.v1",
                "capture_id": self.capture_id,
                "requirements": self._requirements,
                "observation": observation,
                "instrumentation": self._instrumentation,
            }
            if self._run_name is not None:
                self._document["run_name"] = self._run_name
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

    def _exit(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        """Save locally first, then attempt only consented upload; preserve Agent errors.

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
        self._finalize(exc_type, exc, traceback)
        if active:
            upload_sync(
                self,
                cancelling=exc_type is not None
                and issubclass(
                    exc_type, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)
                ),
            )
        return False

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        """Restore the owning context after finalization, upload or original errors.

        Args:
            exc_type: Original exception type, or None on normal completion.
            exc: Original Agent exception instance, never serialized or replaced.
            traceback: Original context traceback, never included in diagnostics.
        Returns:
            False, preserving the Agent outcome; repeated exit is a no-op.
        Raises:
            ConfigurationError: Mask/save failure on an otherwise normal exit.
        Side Effects:
            Stops capture, applies its hook once, saves only validated results,
            then attempts consented upload. Always resets context; no paid Judge.
        """
        try:
            self._stop_integration()
            return self._exit(exc_type, exc, traceback)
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

    async def _async_exit(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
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
            Stops collection in the owning context and offloads a synchronous mask hook;
            publishes and saves only after its result returns without cancellation.
            Bounded consented upload HTTP is also offloaded. Existing cancellation
            defers upload. Cancellation after
            dispatch is an unknown remote outcome, not guaranteed cancellation of that request.
            Original Agent errors win; no paid Judge or automatic retry occurs.
        """
        import asyncio

        from ._capture_upload import upload_async

        active = self._state == "active"
        if active:
            self._state = "finishing"
            try:
                await self._observation.__aexit__(exc_type, exc, traceback)
            except asyncio.CancelledError:
                self._state = "closed"
                self.persistence_status, self.persistence_error = (
                    "failed",
                    "capture_save_failed",
                )
                raise
            except Exception:
                # The unavailable observation export makes the existing finalizer
                # fail closed; never fall back to a pre-mask buffer.
                pass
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

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        """Restore task context even when asynchronous masking/upload is cancelled.

        Args:
            exc_type: Original exception type, or None on normal completion.
            exc: Original exception/cancellation instance, retained unchanged.
            traceback: Original context traceback, never copied to capture output.
        Returns:
            False; original Agent errors remain authoritative.
        Raises:
            ConfigurationError: Mask/save failure on an otherwise normal exit.
            CancelledError: Cancellation during exit with no prior Agent exception.
        Side Effects:
            Stops in the owning context, offloads synchronous masking, then saves
            validated output and performs only consented upload. Cancelled masking
            cannot later publish a result; no new model call or background retry.
        """
        try:
            self._stop_integration()
            return await self._async_exit(exc_type, exc, traceback)
        finally:
            if self._active_token is not None:
                _ACTIVE_CAPTURE.reset(self._active_token)
                self._active_token = None

    @capture_operation(
        "Original capture content is returned as local data; saving it creates plaintext."
    )
    def export(self, *, redact_sensitive: bool | None = None) -> dict:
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
            redact_sensitive: None (default) or False retains content under user rules.
                Omission inherits the stored privacy marker; True rejects raw input.
                Local preservation warns; it never grants upload or paid-Judge consent.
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
            observation allowlists and redaction remain unchanged.
        """
        if self._state != "active":
            raise ConfigurationError("Bind a callable inside an active capture")
        return self._observation.bind(callback)


@capture_operation(
    "Original content is retained in memory and saved as a local plaintext capture on exit.",
    collection=True,
)
def capture(
    task: str,
    *,
    name: str | None = None,
    run_name: str | None = None,
    framework: str | None = None,
    instrumentation_backend: str | None = None,
    integration: str | os.PathLike | None = None,
    tracer_provider: Any = None,
    repo_path: str | os.PathLike = ".",
    storage_path: str | os.PathLike | None = None,
    tools: list[dict] | None = None,
    requirements: dict | None = None,
    limits: TraceEvidenceLimits | None = None,
    redact_sensitive: bool | None = None,
    mask_spans: MaskSpansHook | None = None,
    auto_upload: bool | None = None,
    persist: str | None = None,
) -> CaptureSession:
    """Record normal Agent execution, save locally and follow explicit browser upload consent.

    Args:
        task: Actual original task, nonblank1..12000 characters, retained as supplied.
            mask_spans does not filter tasks/rules. The Agent input is caller-owned
            and never mutated. No success/reference is invented.
        name: Optional nonblank UTF-8 transient session label, at most256 characters.
            Decorators default to the function name; contexts default to None.
            No synthetic span, archive field, task or Agent identity is created.
        run_name: Optional exact safe execution-group label, 1..200 characters
            without surrounding whitespace. None leaves the archive and upload
            unnamed. Persisted separately from name; never inferred from it.
        framework: None (default) uses instrument's selection or existing wiring;
            explicit existing observes application-owned OTel wiring and overrides selection;
            openai/langchain/langgraph enable the matching optional hook.
            openai_agents combines agent and OpenAI model hooks.
            google_adk uses ADK's global OTel SDK provider and native spans.
            anthropic requires genai and client >=0.51.0,<3.
        instrumentation_backend: None inherits the selected backend or defaults to GenAI;
            openinference or genai explicitly selects one optional framework hook.
            Explicit existing rejects this option. Newly owned GenAI handlers default
            to SPAN_ONLY when the content environment setting is absent; explicit
            NO_CONTENT and valid event/span modes are respected. External hooks and
            process environment are not reconfigured.
        integration: Explicit local directory with manifest.json. Entry runs its trusted Python hooks.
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
        redact_sensitive: None (default) or False retains content under user rules.
            True is rejected before collection; built-in filtering is retired.
            Local preservation warns; it never grants upload or paid-Judge consent.
        mask_spans: Synchronous hook(params=MaskSpansParams) returning sparse
            MaskSpansResult or None/no-op. Span-only, before any finalized sink;
            task/requirements, resource, topology and original provider are unchanged.
        auto_upload: Strict bool or None, default None follows acknowledged browser consent.
            False disables. True cannot grant missing user_rules_v1 upload consent.
        persist: None (default), local or upload_or_local. KUMA_CAPTURE_PERSIST accepts
            the same strings; either local value is a hard automatic-upload veto.
            upload_or_local preserves consent checks and auto_upload=False, not a promise
            of upload. Both selectors are validated once before capture begins.
    Returns:
        One-shot CaptureSession, supporting with/async with and stable capture_id.
    Raises:
        ValidationError: Invalid task/rules. ConfigurationError: Unsupported or
            unavailable explicit integration, unsafe storage or normal-exit save failure.
    Side Effects:
        Explicit optional process instrumentation and local plaintext persistence on
        exit after mask/block exclusions, then at most one bounded trajectory import
        when acknowledged matching consent permits. No Case, Judge or model credit
        consumption. User exporters retain their independent behavior.
        Agent exceptions/cancellation propagate; inspect
        persistence_status/error and independent upload_status/error for recovery.
    """
    return CaptureSession(
        task,
        name=name,
        run_name=run_name,
        framework=framework,
        instrumentation_backend=instrumentation_backend,
        integration=integration,
        tracer_provider=tracer_provider,
        repo_path=repo_path,
        storage_path=storage_path,
        tools=tools,
        requirements=requirements,
        limits=limits,
        redact_sensitive=redact_sensitive,
        mask_spans=mask_spans,
        auto_upload=auto_upload,
        persist=persist,
    )


@capture_operation(
    "Original capture content will be read and saved to a local plaintext file."
)
def export_capture(
    identifier: str,
    path: str | os.PathLike,
    *,
    repo_path: str | os.PathLike = ".",
    storage_path: str | os.PathLike | None = None,
    redact_sensitive: bool | None = None,
) -> Path:
    """Load one durable ID and atomically export its task-bound document without overwrite.

    Args:
        identifier: Durable cap_ plus 32 lowercase hex ID from a saved session.
        path: New destination path with an existing parent; existing targets are rejected.
        repo_path: Existing original workspace path, default current directory.
        storage_path: Original disjoint external parent or None for ~/.kuma-captures.
        redact_sensitive: None (default) or False retains content under user rules.
            Omission inherits the stored privacy marker; True rejects raw input.
            Local preservation warns; it never grants upload or paid-Judge consent.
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
    engine: str = "legacy",
    limits: dict | None = None,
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
    from ._trace_check import prepare_capture_upload

    submission = prepare_capture_upload(
        document, profile, redact_sensitive=redact_sensitive
    )
    seed = {"capture_id": document["capture_id"], "submission": submission}
    if "run_name" in document:
        seed["run_name"] = document["run_name"]
    if not redact_sensitive:
        seed["redact_sensitive"] = False
    if accept_media_omission:
        seed["accept_media_omission"] = True
    if engine == "l1":
        seed.update(review_engine="kuma.l1.v1", limits=limits)
    logical = key or "capture-" + hashlib.sha256(encoded(seed)).hexdigest()
    return submission, logical


def _require_capture_review_migration(document, directory):
    """Keep historical span imports and unknown paid attempts out of new cap reviews."""
    from ._experiment_files import ProgressFile
    from ._trace_check import reject_import

    version = document["observation"]["sdk_version"]
    try:
        recorded_version = tuple(int(part) for part in version.split("."))
    except ValueError:
        recorded_version = ()
    record = ProgressFile(directory / (document["capture_id"] + ".upload.json")).load()
    if (record is None and recorded_version < (0, 11, 8)) or (
        record is not None and record.get("trajectory_format") != "atif"
    ):
        reject_import(
            "capture_atif_required",
            "/observation/sdk_version",
            "For a historical capture, resume the known trace ID or operation UUID. To deliberately submit new evidence, export ATIF and upload it explicitly before requesting a new review.",
        )


def _judge_options(
    engine: str, limits: Mapping | None, wait_timeout: float | None
) -> tuple[dict | None, float | None]:
    """Validate the selected engine before I/O; normalize L1 identity without changing legacy keys.

    Reuse the existing workspace validator with a syntactically valid local-only
    trace coordinate because an uploaded ID does not exist yet. No coordinate
    is sent here. Explicit default L1 limits and omitted limits share one body/key.
    Legacy rejects new limits/wait options rather than silently ignoring them.
    """
    if engine == "legacy":
        if limits is not None or wait_timeout is not None:
            raise ValidationError("limits and wait_timeout require engine='l1'")
        return None, None
    if engine != "l1":
        raise ValidationError("engine must be legacy or l1")
    from .trajectory_async import wait_options
    from .trajectory_client import _review_input
    from .trajectory_l1_coverage import DEFAULT_LIMITS

    if limits is not None and not isinstance(limits, Mapping):
        raise ValidationError("Invalid trajectory review budgets")
    normalized = {**DEFAULT_LIMITS, **({} if limits is None else dict(limits))}
    _review_input(
        {"trace_id": "0" * 64 + ".traces." + "0" * 64, "limits": normalized},
        asynchronous=True,
    )
    timeout, _ = wait_options(660 if wait_timeout is None else wait_timeout, None)
    return normalized, timeout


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
    engine: str = "legacy",
    limits: Mapping[str, Any] | None = None,
    wait_timeout: float | None = None,
) -> dict:
    """Explicitly review a saved execution through legacy v4 or opt-in native L1 v5.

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
        engine: legacy (default) preserves the published synchronous v4 path and
            automatic keys. l1 explicitly uses existing asynchronous server review
            and waits synchronously for a genuine v5 completed/stopped result.
        limits: Optional Mapping of existing L1 budgets, only with engine=l1:
            decisions1..128(default64), seconds1..600(600), source_bytes1024..4194304
            (4194304), outbound_bytes1024..8388608(8388608), concurrency1..4(4).
            Omitted fields normalize to defaults and bind the automatic logical key.
            Non-None with legacy is rejected before upload.
        wait_timeout: Optional positive finite local wait seconds, L1 only. None
            uses the existing660-second wait including queue time, not a completion
            guarantee. Non-None with legacy is rejected. HTTP timeout remains on client.
    Returns:
        Validated completed/stopped public review, also durably retained locally.
    Raises:
        KumaError: Invalid/unavailable local capture, empty evidence, auth/scopes,
            credits, unknown timeout outcome, remote failure or local save failure.
    Side Effects:
        One explicit upload then one selected Judge start, no automatic retry,
        fallback, new key or Agent rerun. L1 uses status reads after acceptance;
        timeout details retain operation_id for existing wait/status recovery.
        Explicit re-entry with identical inputs/modes/key reuses durable server
        identity; no new sidecar is created. Stopping the wait does not cancel work.
        The configured fixed Judge fee applies only to completed validated review. A
        local result-save failure does not undo a completed server review: recover
        with identical inputs/key. No original trace is rewritten or deleted.
    """
    normalized_limits, timeout = _judge_options(engine, limits, wait_timeout)
    document, directory = load_capture(
        identifier,
        repo_path=repo_path,
        storage_path=storage_path,
        redact_sensitive=redact_sensitive,
    )
    _require_capture_review_migration(document, directory)
    submission, key = _review_inputs(
        document,
        requirements,
        idempotency_key,
        accept_media_omission=accept_media_omission,
        redact_sensitive=redact_sensitive,
        engine=engine,
        limits=normalized_limits,
    )
    preflight_capture_write(directory)
    workspace = (KumaClient() if client is None else client).trajectory()
    metadata = {"run_name": document["run_name"]} if "run_name" in document else {}
    uploaded = workspace.upload(
        submission, redact_sensitive=redact_sensitive, **metadata
    )
    if engine == "legacy":
        review = workspace.evaluate(
            uploaded["id"],
            idempotency_key=key,
            accept_media_omission=accept_media_omission,
            redact_sensitive=redact_sensitive,
        )
    else:
        accepted = workspace.start_review(
            uploaded["id"],
            idempotency_key=key,
            limits=normalized_limits,
            accept_media_omission=accept_media_omission,
            redact_sensitive=redact_sensitive,
        )
        try:
            review = workspace.wait_review(
                accepted["operation_id"],
                expected_trace_id=uploaded["id"],
                wait_timeout=timeout,
                poll_interval=accepted["poll_after_ms"] / 1000,
                accept_media_omission=accept_media_omission,
                redact_sensitive=redact_sensitive,
            )
        except KumaTimeoutError as error:
            # Also retain the known handle when a single HTTP status read timed out.
            error.details = FrozenMap({"operation_id": accepted["operation_id"]})
            raise
    if (
        review["trace_id"] != uploaded["id"]
        or review["requirements_sha256"] != submission["requirements_sha256"]
    ):
        raise ProviderError("Review does not match the submitted task and rules")
    save_review(directory, review, redact_sensitive=redact_sensitive)
    return review
