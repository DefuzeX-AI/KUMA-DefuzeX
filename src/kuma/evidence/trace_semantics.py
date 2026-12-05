"""Resolve GenAI operation identity from native span attributes.

OpenInference and other dialects are not projected. Capture expects official
GenAI instrumentors (or application spans) that already set ``gen_ai.*``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def observed_operation(attributes: Any) -> str | None:
    """Return native ``gen_ai.operation.name`` when it is a string.

    Args:
        attributes: Original ended-span attributes from OTel instrumentation.
    Returns:
        The explicit gen_ai operation, or ``None`` when missing/invalid.
        Span names and dialect kinds are never consulted.
    Security/Privacy:
        Accessor failures return unknown without exposing the object's repr.
    """
    if not isinstance(attributes, Mapping):
        return None
    try:
        if "gen_ai.operation.name" not in attributes:
            return None
        value = attributes["gen_ai.operation.name"]
        return value if type(value) is str else None
    except Exception:
        return None


def semantic_key(key: Any, operation: str | None) -> str | None:
    """No dialect aliases: keys are admitted under their observed names.

    Kept as a stable hook for the mapper loop. Always returns ``None`` so
    native ``gen_ai.*`` keys are not rewritten.
    """
    del key, operation
    return None
