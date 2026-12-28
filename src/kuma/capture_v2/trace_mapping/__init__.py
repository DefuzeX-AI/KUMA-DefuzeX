"""Read-only interpretation of finalized KUMA captures. No instrumentors are loaded."""

from .agent_identity import root_agent_identity
from .base import ToolOutcome, TraceMapping
from .normalize import normalize_trace
from .registry import MappingRegistry

__all__ = [
    "MappingRegistry",
    "ToolOutcome",
    "TraceMapping",
    "normalize_trace",
    "root_agent_identity",
]
