"""Dispatch completion supplied by the OpenAI Agents processor."""

from ... import OPENAI_AGENTS_SCOPE
from ..base import Span, SpanFacts
from ..registry import MappingRegistry
from . import function_facts


def tool_facts(span: Span, framework: str) -> SpanFacts:
    return function_facts(span) if framework == "openai_agents" else SpanFacts()


def register(registry: MappingRegistry) -> None:
    registry.register(OPENAI_AGENTS_SCOPE, "1.3b0", "execute_tool", tool_facts)
