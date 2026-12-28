"""ADK schema v2 emits generate_content and an extra event for merged tool responses."""

from ... import ADK_SCOPE, ADK_VERSION
from ..base import Span, SpanFacts
from ..registry import MappingRegistry
from . import function_facts


def model_facts(span: Span, framework: str) -> SpanFacts:
    return SpanFacts(operation="chat") if framework == "google_adk" else SpanFacts()


def tool_facts(span: Span, framework: str) -> SpanFacts:
    if framework != "google_adk":
        return SpanFacts()
    attrs = span["attributes"]
    event_id = attrs.get("gcp.vertex.agent.event_id")
    if (
        event_id
        and attrs.get("gen_ai.tool.call.id") == event_id
        and attrs.get("gen_ai.tool.name") == "(merged tools)"
        and attrs.get("gen_ai.tool.description") == "(merged tools)"
        and not any(
            key in attrs
            for key in (
                "gen_ai.tool.type",
                "gen_ai.tool.call.arguments",
                "gen_ai.tool.call.result",
            )
        )
    ):
        return SpanFacts(operation="kuma.adk.merged_tools")
    if attrs.get("gen_ai.tool.type") == "FunctionTool":
        return function_facts(span)
    return SpanFacts()


def register(registry: MappingRegistry) -> None:
    registry.project_operations("google_adk", ADK_SCOPE, ADK_VERSION)
    registry.register(ADK_SCOPE, ADK_VERSION, "generate_content", model_facts)
    registry.register(ADK_SCOPE, ADK_VERSION, "execute_tool", tool_facts)
