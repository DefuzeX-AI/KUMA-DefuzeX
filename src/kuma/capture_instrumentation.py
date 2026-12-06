"""Explicit optional OI/GenAI wiring; never replace or remove user instrumentation."""

from __future__ import annotations

import importlib
import threading
from typing import Any

from .capture_backend import (
    check_genai_configuration,
    check_other_backend,
    module_name,
    validate_backend,
)
from .errors import ConfigurationError

_LOCK = threading.RLock()
_OWNED: dict[str, tuple[Any, Any]] = {}
_SELECTION: tuple[str, Any, str | None] | None = None
_SUPPORTED = {"existing", "openai", "langchain", "langgraph", "anthropic"}


def select_instrumentation(
    framework: str | None,
    provider: Any = None,
    instrumentation_backend: str | None = None,
) -> dict[str, str]:
    """Publish a future capture default only after successful owned hook setup.

    None clears selection, not installed hooks. The existing reentrant ownership
    lock serializes setup and publication; failure preserves the previous tuple.
    No archive, collector, global provider replacement or upload is created.
    """
    global _SELECTION
    validate_backend(instrumentation_backend, framework)
    with _LOCK:
        if framework is None:
            _SELECTION = None
            return {"framework": "none", "status": "cleared"}
        if instrumentation_backend is None and _SELECTION is not None:
            instrumentation_backend = _SELECTION[2]
        chosen, status = prepare_instrumentation(
            framework, provider, instrumentation_backend
        )
        _SELECTION = (framework, chosen, instrumentation_backend)
        return dict(status)


def capture_instrumentation(
    framework: str | None, provider: Any, instrumentation_backend: str | None = None
) -> tuple[Any, dict[str, str]]:
    """Resolve an explicit scope first, otherwise snapshot the selected hook atomically."""
    with _LOCK:
        validate_backend(instrumentation_backend, framework)
        if (
            framework not in {None, "existing"}
            and instrumentation_backend is None
            and _SELECTION is not None
        ):
            instrumentation_backend = _SELECTION[2]
        if framework is None and provider is None and _SELECTION is not None:
            framework, provider, selected_backend = _SELECTION
            if instrumentation_backend is None:
                instrumentation_backend = selected_backend
        if framework is None and instrumentation_backend is not None:
            raise ConfigurationError("Choose a framework for instrumentation_backend")
        return prepare_instrumentation(
            "existing" if framework is None else framework,
            provider,
            instrumentation_backend,
        )


def _prepare_owned_source(key: str, instrumentor: Any) -> None:
    """Attach or retry provenance only for an installed KUMA-owned LangChain hook.

    The caller caches ownership before this fallible boundary. Attachment is
    idempotent; failure propagates to the stable configuration error and never
    converts the owned hook to external success. Other integrations are untouched.
    """
    if key == "langchain":
        from .capture_source import attach_langchain_source

        attach_langchain_source(instrumentor)


def validate_framework(framework: str) -> None:
    """Reject unsupported integration names before storage or instrumentation side effects."""
    if not isinstance(framework, str) or framework not in _SUPPORTED:
        raise ConfigurationError(
            "Choose existing, openai, langchain, langgraph or anthropic capture"
        )


def prepare_instrumentation(
    framework: str, provider: Any, instrumentation_backend: str | None = None
) -> tuple[Any, dict[str, str]]:
    """Wire one selected optional integration at most once per process.

    Args:
        framework: existing preserves all application wiring; openai selects its
            provider hook, langchain/langgraph share one framework hook. Anthropic
            requires explicit genai and a supported non-native-tracing client.
        provider: Caller provider to preserve, or None to reuse a compatible global
            provider. With no such provider, selected integration gets a private SDK
            provider with default sampling and no exporter; it is never made global.
        instrumentation_backend: None or openinference preserves the legacy hook;
            genai explicitly selects pinned optional GenAI instrumentation.
    Returns:
        Provider for observe(), plus safe integration status. Existing external
        instrumentation is never rebound; its actual provider may require explicit
        existing mode. Zero resulting spans remain an observable capture failure.
    Raises:
        ConfigurationError: Missing optional dependencies, incompatible provider,
            a different provider requested for a KUMA-owned process hook, or wiring
            failure. Raw dependency errors and values are not echoed.
    Side Effects:
        Explicit selected modes install process-wide instrumentation once. Hooks
        remain installed for reuse; no uninstrument, provider shutdown, sampling
        override, global provider replacement, exporter, key or network operation.
    """
    validate_framework(framework)
    validate_backend(instrumentation_backend, framework)
    if framework == "existing":
        return provider, {"framework": framework, "status": "application_owned"}
    family = "langchain" if framework == "langgraph" else framework
    backend = instrumentation_backend or "openinference"
    if family == "anthropic" and backend != "genai":
        raise ConfigurationError(
            "Anthropic capture requires instrumentation_backend=genai"
        )
    key = family if backend == "openinference" else f"genai:{family}"
    try:
        with _LOCK:
            class_name = {
                "openai": "OpenAIInstrumentor",
                "langchain": "LangChainInstrumentor",
                "anthropic": "AnthropicInstrumentor",
            }[family]
            check_other_backend(backend, family, class_name)
            _check_owned_backend(backend, family)
            module = importlib.import_module(module_name(backend, family))
            instrumentor = getattr(module, class_name)()
            owned = _OWNED.get(key)
            if owned is not None and owned[1].is_instrumented_by_opentelemetry:
                instrumentor = owned[1]
            if (
                owned is not None
                and instrumentor is owned[1]
                and instrumentor.is_instrumented_by_opentelemetry
            ):
                if provider is not None and provider is not owned[0]:
                    raise ValueError("different provider")
                _prepare_owned_source(key, instrumentor)
                return owned[0], {"framework": framework, "status": "kuma_reused"}
            from opentelemetry.trace import get_tracer_provider

            chosen = provider if provider is not None else get_tracer_provider()
            if instrumentor.is_instrumented_by_opentelemetry:
                return chosen, {
                    "framework": framework,
                    "status": "external_binding_unverified",
                }
            if backend == "genai":
                check_genai_configuration(module)
                adapter = importlib.import_module(f"kuma._genai_{family}")
                instrumentor = getattr(adapter, f"Owned{class_name}")()
            chosen = _compatible_provider(chosen, explicit=provider is not None)
            _install(instrumentor, chosen, backend)
            if not instrumentor.is_instrumented_by_opentelemetry:
                raise ValueError("instrumentation not installed")
            # Own the installed hook even if source attachment fails. A retry
            # must repair/reject our hook, never relabel it as external success.
            _OWNED[key] = (chosen, instrumentor)
            _prepare_owned_source(key, instrumentor)
            return chosen, {"framework": framework, "status": "kuma_enabled"}
    except Exception:
        pass  # Translate outside the handler so native dependency errors are not chained.
    raise ConfigurationError(
        "Capture integration unavailable. Install its capture extra and use a compatible "
        "provider; reuse an existing hook/provider instead of rebinding it."
    )


def _compatible_provider(chosen: Any, *, explicit: bool) -> Any:
    """Keep a valid application provider or allocate a private exporter-free provider."""
    if callable(getattr(chosen, "add_span_processor", None)):
        return chosen
    if explicit:
        raise ValueError("incompatible provider")
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider

    return TracerProvider(resource=Resource({}), shutdown_on_exit=False)


def _check_owned_backend(backend: str, family: str) -> None:
    """Check the separate owned singleton under the common setup lock."""
    other_key = f"genai:{family}" if backend == "openinference" else family
    other_owned = _OWNED.get(other_key)
    if other_owned is not None and other_owned[1].is_instrumented_by_opentelemetry:
        raise ValueError("another owned backend is active")


def _install(instrumentor: Any, provider: Any, backend: str) -> None:
    """Rollback a partial owned GenAI setup before the caller publishes ownership."""
    if backend != "genai":
        instrumentor.instrument(tracer_provider=provider)
        return
    try:
        instrumentor.instrument(tracer_provider=provider)
    except BaseException:
        # BaseInstrumentor's public uninstrument skips incomplete installations.
        instrumentor._uninstrument()
        raise
