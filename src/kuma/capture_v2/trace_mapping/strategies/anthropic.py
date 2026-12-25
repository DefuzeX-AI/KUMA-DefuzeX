"""Anthropic Messages uses the same inspected terminal signal as OpenAI."""

from ..registry import MappingRegistry
from . import stream_facts


def register(registry: MappingRegistry) -> None:
    registry.register(
        "opentelemetry.instrumentation.genai.anthropic", "1.3b0", "chat", stream_facts
    )
