"""Interpret bounded capture spans after collection, also when replaying a saved file."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from contextvars import ContextVar
from functools import partial

from .base import Span, ToolOutcome, TraceMapping
from .registry import MappingRegistry
from .strategies import DEFAULT_REGISTRY

_OUTCOMES = ContextVar("kuma_explicit_tool_outcomes", default=None)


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
    """Use built-ins only for owned hooks, plus any explicitly bound capture evidence."""
    result = TraceMapping()
    metadata = instrumentation if isinstance(instrumentation, Mapping) else {}
    framework = metadata.get("framework")
    owned = (
        metadata.get("status") in ("kuma_enabled", "kuma_reused")
        and isinstance(framework, str)
        and framework != "existing"
    )
    outcomes = _OUTCOMES.get()
    if not owned and not outcomes:
        return result
    for span in spans:
        op = span["attributes"].get("gen_ai.operation.name")
        if not isinstance(op, str):
            continue
        scope = span["scope"]
        strategy = (
            registry.resolve(scope["name"], scope["version"], op) if owned else None
        )
        reported = ToolOutcome.UNKNOWN
        if strategy is not None:
            facts = strategy(span, framework)
            result.completion_unconfirmed |= facts.completion_unconfirmed
            reported = facts.outcome
        if op != "execute_tool":
            continue
        if outcomes:
            pair = outcomes.get((span.get("trace_id"), span.get("span_id")))
            from ..._json_values import canonical_text

            if pair and canonical_text(pair[0], ascii=True) == canonical_text(
                span["attributes"], ascii=True
            ):
                reported = resolve_tool_outcome(reported.value, pair[1])
        if reported is not ToolOutcome.UNKNOWN:
            key = span["trace_id"], span["span_id"]
            result.outcomes[key] = resolve_tool_outcome(span["status"], reported)
    return result
