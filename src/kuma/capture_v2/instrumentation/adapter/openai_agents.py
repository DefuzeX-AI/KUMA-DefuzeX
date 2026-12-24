"""OpenAI Agents 0.29.0. Extend the pinned OTel processor once per process."""

from functools import wraps
from importlib.metadata import version

from agents.run_internal import tool_execution
from agents.tracing import add_trace_processor, get_current_span
from opentelemetry.instrumentation.genai import openai_agents as upstream
from opentelemetry.util.genai.invocation import ToolInvocation

from ....capture import active_capture
from ... import FUNCTION_STATUS, OPENAI_AGENTS_SCOPE
from ..base import InstrumentationAdapter
from ..handler import OwnedTelemetryHandler


class _Processor(upstream.GenAITracingProcessor):
    def on_function_tool_call_id(self, span, call_id):
        # The ID notification precedes approval. It identifies a request only.
        session = active_capture()
        if session is None or session._instrumentation["framework"] != "openai_agents":
            return
        invocation = self._invocations.get(span)
        if isinstance(invocation, ToolInvocation) and invocation.should_capture_content:
            invocation.tool_call_id = call_id


class OwnedAgentsInstrumentor(upstream.OpenAIAgentsInstrumentor):
    _instance = None
    _is_instrumented_by_opentelemetry = False
    _dispatch = None

    def _instrument(self, **kwargs):
        if version("openai-agents") != "0.29.0":
            raise ValueError("Unsupported OpenAI Agents dispatch")
        handler = OwnedTelemetryHandler(
            tracer_provider=kwargs["tracer_provider"],
            instrumentation_scope_name=OPENAI_AGENTS_SCOPE,
            instrumentation_scope_version=upstream.__version__,
            completion_hook=upstream.load_completion_hook(),
        )
        processor = _Processor(handler, "openai")
        original = tool_execution._invoke_function_tool_with_metadata

        @wraps(original)
        async def dispatch(*args, **kw):
            session = active_capture()
            if (
                session is None
                or session._instrumentation["framework"] != "openai_agents"
            ):
                return await original(*args, **kw)
            span = get_current_span()
            invocation = processor._invocations.get(span) if span is not None else None
            result = await original(*args, **kw)
            if (
                isinstance(invocation, ToolInvocation)
                and invocation.tool_call_id
                and invocation.tool_call_id == kw["context"].tool_call_id
            ):
                # Only a real return from dispatch counts. Refusals, manual
                # spans and unexecuted proposals do not pass this boundary.
                failed = result.is_sdk_generated_error or span.error is not None
                invocation.attributes[FUNCTION_STATUS] = (
                    "error" if failed else "success"
                )
            return result

        self._processor = processor
        add_trace_processor(processor)
        self._dispatch = dispatch
        tool_execution._invoke_function_tool_with_metadata = dispatch

    def _uninstrument(self, **kwargs):
        if (
            self._dispatch is not None
            and tool_execution._invoke_function_tool_with_metadata is self._dispatch
        ):
            tool_execution._invoke_function_tool_with_metadata = (
                self._dispatch.__wrapped__
            )
        self._dispatch = None
        super()._uninstrument(**kwargs)


ADAPTER = InstrumentationAdapter(
    "openai_agents",
    upstream,
    upstream.OpenAIAgentsInstrumentor,
    OwnedAgentsInstrumentor,
    model_framework="openai",
)
