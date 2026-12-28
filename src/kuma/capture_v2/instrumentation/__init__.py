"""GenAI hook selection for Capture. Optional clients load on first use."""

from .base import InstrumentationAdapter, Instrumentor
from .factory import DEFAULT_FACTORY, InstrumentationFactory

__all__ = [
    "DEFAULT_FACTORY",
    "InstrumentationAdapter",
    "InstrumentationFactory",
    "Instrumentor",
]
