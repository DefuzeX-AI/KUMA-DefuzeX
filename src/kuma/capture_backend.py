"""Optional instrumentation backend policy, without imports or environment mutation."""

from __future__ import annotations

import inspect
import os
import sys
from typing import Any

from .errors import ConfigurationError


def check_anthropic_client() -> None:
    """Reject unsupported or native-tracing clients before owned hooks are installed.

    The supported range is >=0.51.0,<1. Constructor capability checks also reject
    future native tracing backports. Never change application clients or environment;
    application-owned native wiring remains available through existing mode.
    """
    from importlib.metadata import version

    import anthropic
    from packaging.version import Version

    installed = Version(version("anthropic"))
    if not Version("0.51.0") <= installed < Version("1"):
        raise ValueError("unsupported Anthropic client")
    for client in (anthropic.Anthropic, anthropic.AsyncAnthropic):
        if "open_telemetry" in inspect.signature(client).parameters:
            raise ValueError("native Anthropic tracing conflicts with owned hooks")


def validate_backend(backend: str | None, framework: str | None = None) -> None:
    """Reject unsupported selectors before capture persistence or hook installation."""
    if backend is not None and (
        type(backend) is not str or backend not in {"openinference", "genai"}
    ):
        raise ConfigurationError(
            "Choose openinference or genai instrumentation_backend"
        )
    if backend is not None and framework == "existing":
        raise ConfigurationError(
            "Existing wiring does not select an instrumentation backend"
        )


def module_name(backend: str, family: str) -> str:
    """Return the supported optional module without importing either distribution."""
    prefix = (
        "openinference.instrumentation"
        if backend == "openinference"
        else "opentelemetry.instrumentation.genai"
    )
    return f"{prefix}.{family}"


def check_other_backend(backend: str, family: str, class_name: str) -> None:
    """Refuse double wrapping by an already imported active supported instrumentor.

    An installed hook necessarily imported its owning module. Do not import an
    unused backend merely to probe it; arbitrary third-party hooks are not inferred.
    The caller holds the common ownership lock throughout this check and setup.
    """
    other = "genai" if backend == "openinference" else "openinference"
    module = sys.modules.get(module_name(other, family))
    if (
        module is not None
        and getattr(module, class_name)().is_instrumented_by_opentelemetry
    ):
        raise ValueError("another supported backend is active")


def check_genai_configuration(module: Any) -> None:
    """Validate the pinned owned integration and content mode without echoing values.

    Absent content mode uses the owned handler's span-only default. Explicit
    modes remain user choices, read only at setup; an empty value is invalid.
    No logging collector, completion hook, exporter or upload configuration is set.
    External hooks are not reconfigured or subjected to this owned-setup check.
    """
    if getattr(module, "__version__", None) != "1.3b0":
        raise ValueError("unsupported GenAI version")
    from importlib.metadata import version

    if version("opentelemetry-util-genai") != "1.3b0":
        raise ValueError("unsupported GenAI utility version")
    if (
        getattr(module, "__name__", None)
        == "opentelemetry.instrumentation.genai.anthropic"
    ):
        check_anthropic_client()
    value = os.environ.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT")
    if value is None:
        return
    mode = value.strip().upper()
    if mode not in {"NO_CONTENT", "SPAN_ONLY", "EVENT_ONLY", "SPAN_AND_EVENT"}:
        raise ValueError("invalid GenAI content mode")
