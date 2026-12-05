"""Process-level framework instrumentation for capture (hooks only, no task archive)."""

from __future__ import annotations

import os
from typing import Any

from .capture_instrumentation import prepare_instrumentation, validate_framework
from .errors import ConfigurationError, ValidationError

_STATE: dict[str, Any] = {
    "framework": None,
    "provider": None,
    "status": None,
}


def instrument_state() -> dict[str, Any]:
    """Return a shallow copy of the process instrumentation state."""
    return dict(_STATE)


def instrumented_provider() -> Any:
    """Return the TracerProvider installed by instrument(), or None."""
    return _STATE.get("provider")


def instrumented_framework() -> str | None:
    """Return the framework name last passed to instrument(), or None."""
    return _STATE.get("framework")


def instrument(
    framework: str | bool | None = None,
    *,
    tracer_provider: Any = None,
) -> dict[str, str]:
    """Install or clear process-wide capture instrumentation hooks.

    Does not create a capture archive, bind a task, or upload. Pair with
    ``capture(task=...)`` / ``@capture(task=...)`` to persist evidence.

    Args:
        framework: ``openai`` / ``langchain`` / ``langgraph``, or ``True``/``None``
            to read ``KUMA_CAPTURE_FRAMEWORK`` when ``KUMA_INSTRUMENT=1``.
            Pass ``False`` to clear KUMA's process instrument bookkeeping
            (OpenInference hooks are not uninstalled).
        tracer_provider: Optional provider preserved for the selected integration.
    Returns:
        Safe status dict with ``framework`` and ``status`` keys when enabling;
        ``{"framework": "none", "status": "cleared"}`` when disabling.
    Raises:
        ValidationError: Invalid argument types.
        ConfigurationError: Missing env framework or integration unavailable.
    """
    if framework is False:
        _STATE["framework"] = None
        _STATE["provider"] = None
        _STATE["status"] = None
        return {"framework": "none", "status": "cleared"}

    if framework is None or framework is True:
        env_on = os.environ.get("KUMA_INSTRUMENT", "").strip() in {
            "1",
            "true",
            "TRUE",
            "yes",
            "YES",
        }
        if framework is True or env_on:
            selected = (os.environ.get("KUMA_CAPTURE_FRAMEWORK") or "").strip()
            if not selected:
                raise ConfigurationError(
                    "Set KUMA_CAPTURE_FRAMEWORK to openai, langchain or langgraph "
                    "when enabling kuma.instrument from the environment"
                )
            framework = selected
        else:
            raise ValidationError(
                "instrument() requires a framework name, True to read the environment, "
                "or False to clear"
            )

    if type(framework) is not str:
        raise ValidationError("framework must be a string, True, False or None")
    if framework == "existing":
        raise ConfigurationError(
            "instrument() installs a concrete integration; use capture(framework="
            "'existing') with your own TracerProvider instead"
        )
    validate_framework(framework)
    provider, info = prepare_instrumentation(framework, tracer_provider)
    _STATE["framework"] = framework
    _STATE["provider"] = provider
    _STATE["status"] = info.get("status")
    return info
