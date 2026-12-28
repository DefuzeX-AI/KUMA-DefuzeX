"""OpenAI Chat and Responses share KUMA's existing stream completion check."""

from ..registry import MappingRegistry
from . import stream_facts


def register(registry: MappingRegistry) -> None:
    registry.register(
        "opentelemetry.instrumentation.genai.openai", "1.3b0", "chat", stream_facts
    )
