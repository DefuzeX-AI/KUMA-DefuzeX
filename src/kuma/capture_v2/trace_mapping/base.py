"""Internal semantics only. Never serialize these values into a source span."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

OP = "gen_ai.operation.name"


class ToolOutcome(Enum):
    SUCCESS = "ok"
    ERROR = "error"
    UNKNOWN = "unset"
    CONFLICT = "conflict"


@dataclass(frozen=True, slots=True)
class SpanFacts:
    """Only additional evidence contributed by a matching integration."""

    outcome: ToolOutcome = ToolOutcome.UNKNOWN
    completion_unconfirmed: bool = False
    operation: str | None = None


Span = Mapping[str, Any]
MappingStrategy = Callable[[Span, str], SpanFacts]


@dataclass(slots=True)
class TraceMapping:
    """Sparse interpretation keyed by physical spans, never by logical tool-call IDs."""

    outcomes: dict[tuple[str, str], ToolOutcome] = field(default_factory=dict)
    completion_unconfirmed: bool = False

    def outcome_for(self, span: Span) -> ToolOutcome | None:
        """None leaves the ordinary OTel or ATIF validation path in control."""
        if not self.outcomes:
            return None
        return self.outcomes.get((span.get("trace_id"), span.get("span_id")))
