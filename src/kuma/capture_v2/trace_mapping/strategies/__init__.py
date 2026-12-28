"""Built-in rules depend only on recorded data, never on optional framework SDKs."""

from ....evidence.trace_model_content import genai_completion_unconfirmed
from ..base import Span, SpanFacts
from ..registry import MappingRegistry


def stream_facts(span: Span, framework: str) -> SpanFacts:
    """Recheck recorded stream termination without altering the saved loss reasons."""
    return SpanFacts(
        completion_unconfirmed=genai_completion_unconfirmed(
            span["attributes"], span["scope"]
        )
    )


def function_facts(span: Span) -> SpanFacts:
    """Dispatch evidence is separate from OTel status and from the model's proposal."""
    from ... import FUNCTION_STATUS
    from ..base import ToolOutcome

    attrs = span["attributes"]
    marker = attrs.get(FUNCTION_STATUS)
    if marker is None:
        return SpanFacts()
    if marker == "error":
        return SpanFacts(ToolOutcome.ERROR)
    if marker != "success":
        return SpanFacts(ToolOutcome.CONFLICT)
    if "gen_ai.tool.call.result" not in attrs or attrs.get("gen_ai.tool.call.id") in (
        None,
        "",
        "<not specified>",
    ):
        return SpanFacts()
    return SpanFacts(ToolOutcome.SUCCESS)


def builtin_registry() -> MappingRegistry:
    from . import anthropic, google_adk, langchain, openai, openai_agents

    registry = MappingRegistry()
    for integration in (langchain, openai, anthropic, openai_agents, google_adk):
        integration.register(registry)
    return registry


DEFAULT_REGISTRY = builtin_registry()
