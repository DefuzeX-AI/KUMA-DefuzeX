"""Shared capture metadata. Importing these names never installs hooks."""

LANGCHAIN_SCOPE = "opentelemetry.instrumentation.genai.langchain"
LANGCHAIN_TOOL_STATUS = "kuma.langchain.tool.status"
AGENT_VERSION = "gen_ai.agent.version"
OPENAI_AGENTS_SCOPE = "opentelemetry.instrumentation.genai.openai_agents"
ADK_SCOPE = "gcp.vertex.agent"
ADK_VERSION = "2.17.1"
FUNCTION_STATUS = "kuma.function.status"
ORIGINAL_OPERATION = "kuma.original_operation"


def agent_label(value: object) -> str | None:
    """Only promote intact ATIF-sized strings, never privacy placeholders."""
    if not isinstance(value, str) or len(value) > 200 or not value.strip():
        return None
    if any(marker in value.lower() for marker in ("[redacted", "[omitted", "[masked")):
        return None
    return value
