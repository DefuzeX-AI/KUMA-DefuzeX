"""Interpret bounded capture spans after collection, also when replaying a saved file."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from functools import partial

from .base import Span, ToolOutcome, TraceMapping
from .integrations import DEFAULT_REGISTRY
from .registry import MappingRegistry


class _ProjectedSpan:
    """Override only detached operation metadata. Leave the provider's span untouched."""

    def __init__(self, span, attributes):
        self._span = span
        self.attributes = attributes

    def __getattr__(self, name):
        return getattr(self._span, name)


def span_projector(framework: str):
    scopes = DEFAULT_REGISTRY.projection_scopes(framework)
    return (
        partial(_project_span, framework=framework, scopes=scopes) if scopes else None
    )


def _project_span(span, *, framework: str, scopes):
    """Apply registered operation aliases before KUMA selects model/tool body keys."""
    from .. import ORIGINAL_OPERATION

    scope = getattr(span, "instrumentation_scope", None)
    attrs = getattr(span, "attributes", None)
    if (
        not isinstance(attrs, Mapping)
        or scope is None
        or (scope.name, scope.version) not in scopes
    ):
        return span
    op = attrs.get("gen_ai.operation.name")
    if not isinstance(op, str):
        return span
    strategy = DEFAULT_REGISTRY.resolve(scope.name, scope.version, op)
    if strategy is None:
        return span
    operation = strategy(
        {"attributes": attrs, "scope": {"name": scope.name, "version": scope.version}},
        framework,
    ).operation
    if operation is None:
        return span
    return _ProjectedSpan(
        span, {**attrs, ORIGINAL_OPERATION: op, "gen_ai.operation.name": operation}
    )


def resolve_tool_outcome(status: str, reported: ToolOutcome) -> ToolOutcome:
    """An explicit disagreement is never resolved by preferring the positive signal."""
    native = ToolOutcome(status)
    if native is ToolOutcome.UNKNOWN:
        return reported
    if reported in (ToolOutcome.UNKNOWN, native):
        return native
    return ToolOutcome.CONFLICT


def normalize_trace(
    spans: Iterable[Span],
    instrumentation: Mapping[str, str] | None,
    *,
    registry: MappingRegistry = DEFAULT_REGISTRY,
) -> TraceMapping:
    """Read only validated, owned Capture sources. No edits to evidence or wire data."""
    result = TraceMapping()
    if not isinstance(instrumentation, Mapping) or instrumentation.get(
        "status"
    ) not in ("kuma_enabled", "kuma_reused"):
        return result
    framework = instrumentation.get("framework")
    if not isinstance(framework, str) or framework == "existing":
        return result
    for span in spans:
        op = span["attributes"].get("gen_ai.operation.name")
        if not isinstance(op, str):
            continue
        scope = span["scope"]
        strategy = registry.resolve(scope["name"], scope["version"], op)
        if strategy is None:
            continue
        facts = strategy(span, framework)
        result.completion_unconfirmed |= facts.completion_unconfirmed
        if op == "execute_tool" and facts.outcome is not ToolOutcome.UNKNOWN:
            key = span["trace_id"], span["span_id"]
            result.outcomes[key] = resolve_tool_outcome(span["status"], facts.outcome)
    return result
