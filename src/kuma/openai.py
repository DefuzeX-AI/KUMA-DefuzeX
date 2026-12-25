"""Optional OpenAI clients with an explicit, local KUMA capture scope.

Install kuma-defuzex[capture-genai-openai]. Requests, streaming resources, exceptions,
retries and client ownership remain upstream OpenAI behavior. Import/constructor
does not install instrumentation; capture entry uses GenAI by default or the
selected integration. This module is not a replacement for the entire openai API.
"""

from __future__ import annotations

import os
from typing import Any

try:
    from openai import AsyncOpenAI as _AsyncOpenAI
    from openai import OpenAI as _OpenAI
except ImportError:
    raise ImportError(
        "Install kuma-defuzex[capture-genai-openai] or kuma-defuzex[capture-openai] for OpenInference"
    ) from None

from .capture import CaptureSession, capture
from .evidence.trace import TraceEvidenceLimits
from .mask import MaskSpansHook


class _CaptureClient:
    """Add only a local task boundary; never intercept provider requests or streams."""

    def capture(
        self,
        task: str,
        *,
        tracer_provider: Any = None,
        instrumentation_backend: str | None = None,
        repo_path: str | os.PathLike = ".",
        storage_path: str | os.PathLike | None = None,
        tools: list[dict] | None = None,
        requirements: dict | None = None,
        limits: TraceEvidenceLimits | None = None,
        redact_sensitive: bool | None = None,
        name: str | None = None,
        run_name: str | None = None,
        mask_spans: MaskSpansHook | None = None,
        auto_upload: bool | None = None,
        persist: str | None = None,
    ) -> CaptureSession:
        """Create one explicit Agent task scope using existing OpenAI capture wiring.

        Args:
            task: Required original nonblank task, 1..12000 characters. Passed to
                capture(), not to the provider; retained unchanged by the span-only hook.
            tracer_provider: Existing compatible OTel provider or None to reuse KUMA
                wiring/global compatible provider. External hooks are never replaced.
            instrumentation_backend: None inherits the selected backend or defaults to GenAI;
                openinference or genai selects the optional OpenAI hook. Newly owned
                GenAI handlers default to SPAN_ONLY when the content environment
                setting is absent; explicit NO_CONTENT and valid event/span modes
                are respected. External hooks and process environment are unchanged;
                an already active other backend is not replaced.
            repo_path: Existing workspace path, default current directory; never scanned.
            storage_path: Existing disjoint local parent, or None for ~/.kuma-captures.
                Capture creates its managed subdirectory and saves on scope exit.
            tools: Complete declared tool policies or None (unknown); [] declares no
                tools. Provider tools parameters are proposals, not executed tool evidence.
            requirements: Advanced v1 rules matching task or None; excludes tools.
            limits: TraceEvidenceLimits or None for existing bounded observation defaults.
            redact_sensitive: None (default) or False retains content under user rules.
                True is rejected before collection; built-in filtering is retired.
                Local preservation warns; it never grants upload or paid-Judge consent.
            name: Optional transient capture display label; no recorded span is renamed.
            run_name: Optional exact safe persisted/uploaded grouping label,
                1..200 characters without surrounding whitespace; None omits it.
            mask_spans: Optional synchronous span-only finalizer, passed to capture.
                Task/rules and original provider requests are unchanged.
            auto_upload: Strict bool or None, default None follows acknowledged browser consent.
                False disables; True cannot grant missing user_rules_v1 upload consent.
            persist: None (default), local or upload_or_local. Either this parameter or
                KUMA_CAPTURE_PERSIST=local disables automatic upload, even with True.
                upload_or_local keeps ordinary consent/raw/auto_upload checks unchanged.
        Returns:
            Existing one-shot CaptureSession for with or async with. After exit, use
            export() and capture_to_atif() with explicit Agent name/version declarations.
        Raises:
            ValidationError: Invalid task/rules/policy. ConfigurationError: Invalid
                limits, or on entry missing integration/unsafe storage/provider conflict.
                Normal-exit persistence failure raises; original Agent failure wins.
        Preconditions:
            Install capture-genai-openai and enter this scope in the context that owns one
            task. Finish or explicitly close streams and join bound workers before exit.
        Postconditions:
            The original client, provider request inputs and response objects are unchanged.
            A saved capture is not proof that every activity was instrumented or retained.
        Side Effects:
            Creation allocates local state and may emit RawContentWarning. Entry explicitly
            installs/reuses the existing process hook; exit saves locally before optional
            consented retained-content upload through the ordinary capture lifecycle. No automatic
            Judge, provider request or client/stream close is performed here.
        Security/Privacy:
            A scope observes instrumented calls in its execution context, including ordinary
            OpenAI clients. It is not a per-client filter. Do not nest another capture for
            the same task. Consume/close streams inside the scope; unfinished streams and
            detached threads are not evidence of complete activity. Bind workers explicitly.
            Existing exporters keep their own independent policies; KUMA does not reconfigure
            them. Provider credentials are not copied from this client into the capture.
        """
        return capture(
            task,
            framework="openai",
            instrumentation_backend=instrumentation_backend,
            tracer_provider=tracer_provider,
            repo_path=repo_path,
            storage_path=storage_path,
            tools=tools,
            requirements=requirements,
            limits=limits,
            redact_sensitive=redact_sensitive,
            name=name,
            run_name=run_name,
            mask_spans=mask_spans,
            auto_upload=auto_upload,
            persist=persist,
        )


class OpenAI(_CaptureClient, _OpenAI):
    """Upstream synchronous OpenAI client plus capture(); constructor is unchanged.

    All upstream parameters, responses, errors, retry/timeout rules and close/context
    manager methods are inherited. No automatic capture occurs without an explicit scope.
    """


class AsyncOpenAI(_CaptureClient, _AsyncOpenAI):
    """Upstream asynchronous OpenAI client plus the same local capture() scope.

    Use async with client.capture(...). Await/stream/cancellation and resource close
    behavior stay upstream; closing the capture never closes the client or its streams.
    """


__all__ = ["AsyncOpenAI", "OpenAI"]
