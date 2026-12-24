"""Evidence emitted by KUMA's owned LangChain/LangGraph callback."""

from ... import LANGCHAIN_SCOPE, LANGCHAIN_TOOL_STATUS
from ..base import Span, SpanFacts, ToolOutcome
from ..registry import MappingRegistry


def tool_facts(span: Span, framework: str) -> SpanFacts:
    """ToolMessage.status is independent of the original span status."""
    attrs = span["attributes"]
    if (
        framework not in ("langchain", "langgraph")
        or LANGCHAIN_TOOL_STATUS not in attrs
    ):
        return SpanFacts()
    value = attrs[LANGCHAIN_TOOL_STATUS]
    if value == "success":
        return SpanFacts(ToolOutcome.SUCCESS)
    if value == "error":
        return SpanFacts(ToolOutcome.ERROR)
    return SpanFacts(ToolOutcome.CONFLICT)


def register(registry: MappingRegistry) -> None:
    registry.register(LANGCHAIN_SCOPE, "1.3b0", "execute_tool", tool_facts)
