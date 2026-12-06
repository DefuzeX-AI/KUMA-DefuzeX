"""Optional OpenAI clients with an explicit, local KUMA capture scope.

Install kuma-defuzex[capture-openai]. Requests, streaming resources, exceptions,
retries and client ownership remain upstream OpenAI behavior. Import/constructor
does not install instrumentation; capture entry selects the existing optional
OpenInference hook. This module is not a replacement for the entire openai API.
"""

from __future__ import annotations

import os
from typing import Any

try:
    from openai import AsyncOpenAI as _AsyncOpenAI
    from openai import OpenAI as _OpenAI
except ImportError:
    raise ImportError(
        "KUMA OpenAI clients require the optional kuma-defuzex[capture-openai] extra"
    ) from None

from .capture import CaptureSession, capture
from .evidence.trace import TraceEvidenceLimits


class _CaptureClient:
    """Add only a local task boundary; never intercept provider requests or streams."""

    def capture(
        self,
        task: str,
        *,
        tracer_provider: Any = None,
        repo_path: str | os.PathLike = ".",
        storage_path: str | os.PathLike | None = None,
        tools: list[dict] | None = None,
        requirements: dict | None = None,
        limits: TraceEvidenceLimits | None = None,
        run_name: str | None = None,
        redact_sensitive: bool = True,
        auto_upload: bool | None = None,
        persist: str | None = None,
    ) -> CaptureSession:
        """Create one explicit Agent task scope using existing OpenAI capture wiring.

        Args:
            task: Required original nonblank task, 1..12000 characters. Passed to
                capture(), not to the provider; default redaction affects saved data only.
            tracer_provider: Existing compatible OTel provider or None to reuse KUMA
                wiring/global compatible provider. External hooks are never replaced.
            repo_path: Existing workspace path, default current directory; never scanned.
            storage_path: Existing disjoint local parent, or None for ~/.kuma-captures.
                Capture creates its managed subdirectory and saves on scope exit.
            tools: Complete declared tool policies or None (unknown); [] declares no
                tools. Provider tools parameters are proposals, not executed tool evidence.
            requirements: Advanced v1 rules matching task or None; excludes tools.
            limits: TraceEvidenceLimits or None for existing bounded observation defaults.
            run_name: Optional exact execution name saved with the capture and reused on upload.
            redact_sensitive: Strict bool, default True. False warns before local raw
                retention; cannot recover content redacted in an earlier capture.
            auto_upload: Strict bool or None, default None follows acknowledged browser consent.
                False disables; True does not grant consent. Raw captures never auto-upload.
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
            Install capture-openai and enter this scope in the context that owns one
            task. Finish or explicitly close streams and join bound workers before exit.
        Postconditions:
            The original client, provider request inputs and response objects are unchanged.
            A saved capture is not proof that every activity was instrumented or retained.
        Side Effects:
            Creation allocates local state and may emit RawContentWarning. Entry explicitly
            installs/reuses the existing process hook; exit saves locally before optional
            consented redacted upload through the ordinary capture lifecycle. No automatic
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
            tracer_provider=tracer_provider,
            repo_path=repo_path,
            storage_path=storage_path,
            tools=tools,
            requirements=requirements,
            limits=limits,
            run_name=run_name,
            redact_sensitive=redact_sensitive,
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
