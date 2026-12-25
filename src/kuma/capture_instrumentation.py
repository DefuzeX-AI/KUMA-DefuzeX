"""Explicit optional OI/GenAI wiring; never replace or remove user instrumentation."""

from __future__ import annotations

import importlib
import threading
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from .capture_backend import (
    check_other_backend,
    module_name,
    validate_backend,
)
from .capture_v2.instrumentation import DEFAULT_FACTORY, InstrumentationAdapter
from .errors import ConfigurationError

_LOCK = threading.RLock()
_OWNED: dict[str, tuple[Any, Any]] = {}
_SELECTION: tuple[str, Any, str | None] | None = None
_LEGACY_HOOKS = {
    "openai": ("openai", "OpenAIInstrumentor"),
    "langchain": ("langchain", "LangChainInstrumentor"),
    "langgraph": ("langchain", "LangChainInstrumentor"),
}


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
    if key in {"langchain", "genai:langchain"}:
        from .capture_tool_bridge import attach_owned_tool_bridge

        attach_owned_tool_bridge()


def validate_framework(framework: str) -> None:
    """Reject unsupported integration names before storage or instrumentation side effects."""
    if not isinstance(framework, str) or (
        framework != "existing" and not DEFAULT_FACTORY.supports(framework)
    ):
        raise ConfigurationError(
            "Choose existing or a supported framework: "
            + ", ".join(DEFAULT_FACTORY.frameworks())
        )


def default_backend(framework):
    """Reuse an active owned hook; retain an OpenInference-only installation."""
    if framework not in _LEGACY_HOOKS:
        return "genai"
    family, _ = _LEGACY_HOOKS[framework]
    with _LOCK:
        for backend, key in (("genai", "genai:" + family), ("openinference", family)):
            owned = _OWNED.get(key)
            if owned and owned[1].is_instrumented_by_opentelemetry:
                return backend
    try:
        version("opentelemetry-instrumentation-genai-" + family)
    except PackageNotFoundError:
        try:
            version("openinference-instrumentation-" + family)
        except PackageNotFoundError:
            return "genai"
        return "openinference"
    return "genai"


def prepare_instrumentation(
    framework: str, provider: Any, instrumentation_backend: str | None = None
) -> tuple[Any, dict[str, str]]:
    """Wire one selected optional integration at most once per process.

    Args:
        framework: existing preserves all application wiring; openai selects its
            provider hook, langchain/langgraph share one framework hook. Anthropic
            requires GenAI and a supported client.
        provider: Caller provider to preserve, or None to reuse a compatible global
            provider. With no such provider, selected integration gets a private SDK
            provider with default sampling and no exporter; it is never made global.
        instrumentation_backend: Default to GenAI when no backend has been selected.
            Pass openinference to use the legacy integration.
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
    backend = instrumentation_backend or default_backend(framework)
    if backend == "openinference" and framework not in _LEGACY_HOOKS:
        raise ConfigurationError(
            f"{framework.capitalize()} capture requires instrumentation_backend=genai"
        )
    try:
        with _LOCK:
            adapter = DEFAULT_FACTORY.create(framework) if backend == "genai" else None
            family, instrumentor = _probe_hook(framework, adapter)
            key = family if adapter is None else f"genai:{family}"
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
            if adapter is not None:
                instrumentor, chosen = _prepare_adapter(adapter, provider, chosen)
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
    extra = "capture-genai" if backend == "genai" else "capture"
    raise ConfigurationError(
        f"Capture integration unavailable. Install kuma-defuzex[{extra}-{framework.replace('_', '-')}] "
        "and use a compatible provider. Reuse an existing hook/provider instead of "
        "rebinding it."
    )


def _prepare_adapter(adapter: InstrumentationAdapter, provider: Any, chosen: Any):
    """Resolve native binding or shared model instrumentation under the ownership lock."""
    if adapter.check_native is not None:
        adapter.check_native(chosen)
    instrumentor = adapter.create_instrumentor()
    if adapter.model_framework:
        chosen, status = prepare_instrumentation(
            adapter.model_framework, provider, "genai"
        )
        if status["status"] == "external_binding_unverified":
            raise ConfigurationError(
                "Existing model instrumentation must use existing mode"
            )
    return instrumentor, chosen


def _probe_hook(
    framework: str, adapter: InstrumentationAdapter | None
) -> tuple[str, Any]:
    """Check conflicting hooks before constructing a KUMA-owned instrumentor."""
    if adapter is not None:
        family = adapter.family
        check_other_backend("genai", family, adapter.external_type.__name__)
        _check_owned_backend("genai", family)
        return family, adapter.external_type()
    family, class_name = _LEGACY_HOOKS[framework]
    check_other_backend("openinference", family, class_name)
    _check_owned_backend("openinference", family)
    module = importlib.import_module(module_name("openinference", family))
    return family, getattr(module, class_name)()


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
