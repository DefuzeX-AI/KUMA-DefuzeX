"""Explicit convenience selection of existing optional process-wide hooks."""

from __future__ import annotations

import os
from typing import Any

from .capture_backend import validate_backend
from .capture_instrumentation import select_instrumentation, validate_framework
from .errors import ConfigurationError, ValidationError


def instrument(
    framework: str | bool | None = None,
    *,
    tracer_provider: Any = None,
    instrumentation_backend: str | None = None,
) -> dict[str, str]:
    """Select process hooks for future capture scopes without starting a capture.

    Args:
        framework: openai, langchain, langgraph, anthropic, openai_agents or google_adk installs/reuses that
            integration. Anthropic requires genai and client >=0.51.0,<3.
            True reads KUMA_CAPTURE_FRAMEWORK; None does so only
            when KUMA_INSTRUMENT is 1/true/TRUE/yes/YES. False clears the future
            KUMA default selection, without uninstalling existing hooks.
        tracer_provider: Optional existing provider for the selected integration.
            Ownership and conflict rules are identical to capture's explicit
            framework option; user exporters and global providers are unchanged.
        instrumentation_backend: None inherits the selected backend or defaults to GenAI.
            Select openinference explicitly for the legacy integration.
            GenAI requires its separate optional extra. A newly owned GenAI handler
            defaults to SPAN_ONLY when the content environment setting is absent;
            explicit NO_CONTENT and valid event/span modes are respected. Existing
            external hooks and process environment are never reconfigured.
    Returns:
        Detached safe framework/status dictionary from existing instrumentation,
        or framework=none/status=cleared for False. No capture completeness claim.
    Raises:
        ValidationError: Invalid selector or disabled environment default.
        ConfigurationError: Missing framework, unsupported/missing integration or
            conflicting provider. A failed setup preserves the previous selection.
    Side Effects:
        Explicitly installs optional process hooks once under the existing lock.
        No task, collector, local archive, browser, key, HTTP or Judge is created.
        False cannot remove hooks owned by KUMA or external instrumentation and
        does not alter active scopes. Explicit scope options override this default.
    """
    validate_backend(instrumentation_backend)
    if framework is False:
        return select_instrumentation(None)
    if framework is None or framework is True:
        enabled = os.environ.get("KUMA_INSTRUMENT", "").strip() in {
            "1",
            "true",
            "TRUE",
            "yes",
            "YES",
        }
        if framework is None and not enabled:
            raise ValidationError("Choose a framework or enable KUMA_INSTRUMENT")
        framework = os.environ.get("KUMA_CAPTURE_FRAMEWORK", "").strip()
        if not framework:
            raise ConfigurationError("Set KUMA_CAPTURE_FRAMEWORK for instrumentation")
    if type(framework) is not str:
        raise ValidationError("framework must be a string, True, False or None")
    validate_framework(framework)
    if framework == "existing":
        raise ConfigurationError(
            "Use capture framework=existing for application wiring"
        )
    return select_instrumentation(framework, tracer_provider, instrumentation_backend)
