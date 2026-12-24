# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0
# Installation method adapted from the pinned 1.3b0 distribution; see vendor notice.

"""KUMA-owned langchain installation; reuse upstream parsers and cleanup unchanged."""

from contextlib import contextmanager
from functools import wraps
from typing import Any

from langchain_core.messages import ToolMessage
from opentelemetry.instrumentation.genai import langchain as upstream
from opentelemetry.instrumentation.genai.langchain.callback_handler import (
    _conversation_id,
)
from opentelemetry.instrumentation.genai.langchain.utils import (
    normalize_provider,
    to_input_messages,
)
from opentelemetry.util.genai.invocation import LocalAgentInvocation, ToolInvocation

from ...._tool import _FRAMEWORK_CALL
from ....capture import active_capture
from ... import AGENT_VERSION, LANGCHAIN_TOOL_STATUS, agent_label
from ..base import InstrumentationAdapter
from ..handler import OwnedTelemetryHandler


def _capturing() -> bool:
    """The installed hook is process-wide. Limit additions to its own captures."""
    session = active_capture()
    return (
        session is not None
        and session._instrumentation["framework"] in {"langchain", "langgraph"}
        and session._instrumentation["status"] in {"kuma_enabled", "kuma_reused"}
    )


def _adapt_callbacks(handler, invocations, telemetry) -> None:
    """Extend only the installed 1.3b0 instance. Keep its parser and run lifecycle."""
    start_chain = handler.on_chain_start
    start_chat = handler.on_chat_model_start
    end_tool = handler.on_tool_end

    @wraps(start_chain)
    def chain(serialized, inputs, *, run_id, parent_run_id=None, **kwargs):
        result = start_chain(
            serialized, inputs, run_id=run_id, parent_run_id=parent_run_id, **kwargs
        )
        # The upstream handler decides whether this run is an agent or workflow.
        # Root metadata can propagate into subgraphs. Never assign it to children.
        metadata = kwargs.get("metadata")
        if parent_run_id is None and isinstance(metadata, dict) and _capturing():
            invocation = invocations.get_invocation(run_id)
            if isinstance(invocation, LocalAgentInvocation) and invocation.agent_name:
                version = agent_label(
                    metadata.get(AGENT_VERSION, metadata.get("agent_version"))
                )
                if (
                    version
                    and agent_label(metadata.get("agent_version", version)) == version
                ):
                    invocation.attributes.setdefault(AGENT_VERSION, version)
        return result

    @wraps(start_chat)
    def start(serialized, messages, *, run_id, parent_run_id=None, **kwargs):
        start_chat(
            serialized, messages, run_id=run_id, parent_run_id=parent_run_id, **kwargs
        )
        # The pinned callback returns without registering the run when the
        # request model is absent. GenAI inference itself accepts None.
        if (
            not handler._enabled
            or invocations.get_invocation(run_id) is not None
            or not _capturing()
        ):
            return
        metadata = kwargs.get("metadata")
        inputs = []
        if telemetry.should_capture_content():
            inputs = to_input_messages([msg for batch in messages for msg in batch])
        invocation = telemetry.inference(
            normalize_provider(metadata) or "unknown",
            request_model=None,
            conversation_id=_conversation_id(metadata),
            context=invocations.get_parent_context(parent_run_id),
            _attach_to_context=False,
        )
        invocation.input_messages = inputs
        invocations.add_invocation_state(run_id, parent_run_id, invocation)

    @wraps(end_tool)
    def end(output, *, run_id, **kwargs):
        # Record framework evidence separately from OTel StatusCode. Only the
        # original callback writes the result, stops the span and clears state.
        invocation = invocations.get_invocation(run_id)
        if (
            isinstance(output, ToolMessage)
            and isinstance(invocation, ToolInvocation)
            and output.status in ("success", "error")
            and (
                not invocation.tool_call_id
                or invocation.tool_call_id == output.tool_call_id
            )
            and _capturing()
        ):
            invocation.attributes[LANGCHAIN_TOOL_STATUS] = output.status
        end_tool(output, run_id=run_id, **kwargs)

    handler.on_chain_start = chain
    handler.on_chat_model_start = start
    handler.on_tool_end = end


def _bind_tool_dispatch(context, invocations) -> None:
    """Expose the exact LangChain dispatch to @kuma.tool, without a second handler.

    Use the pinned execution context's patch list so failed installs and
    uninstrumentation unwrap these boundaries along with the original ones.
    """

    @contextmanager
    def dispatch(function, manager):
        if not _capturing() or manager is None or function is None:
            yield
            return
        invocation = invocations.get_invocation(getattr(manager, "run_id", None))
        if (
            not isinstance(invocation, ToolInvocation)
            or not isinstance(invocation.tool_call_id, str)
            or not invocation.tool_call_id.strip()
        ):
            yield
            return
        token = _FRAMEWORK_CALL.set(
            (function, invocation.span.get_span_context(), invocation.tool_call_id)
        )
        try:
            yield
        finally:
            _FRAMEWORK_CALL.reset(token)

    def sync(wrapped, instance, args, kwargs):
        with dispatch(getattr(instance, "func", None), kwargs.get("run_manager")):
            return wrapped(*args, **kwargs)

    async def asynchronous(wrapped, instance, args, kwargs):
        with dispatch(getattr(instance, "coroutine", None), kwargs.get("run_manager")):
            return await wrapped(*args, **kwargs)

    for module, cls in (
        ("langchain_core.tools.structured", "StructuredTool"),
        ("langchain_core.tools.simple", "Tool"),
    ):
        context._patch(module, cls, "_run", lambda _: sync)
        context._patch(module, cls, "_arun", lambda _: asynchronous)


class OwnedLangChainInstrumentor(upstream.LangChainInstrumentor):
    """Separate singleton whose installation uses the KUMA-owned body default."""

    _instance = None
    _is_instrumented_by_opentelemetry = False

    def _instrument(self, **kwargs: Any):
        """
        Enable Langchain instrumentation.
        """
        tracer_provider = kwargs.get("tracer_provider")
        meter_provider = kwargs.get("meter_provider")
        logger_provider = kwargs.get("logger_provider")

        telemetry_handler = OwnedTelemetryHandler(
            tracer_provider=tracer_provider,
            meter_provider=meter_provider,
            logger_provider=logger_provider,
            completion_hook=kwargs.get("completion_hook")
            or upstream.load_completion_hook(),
            instrumentation_scope_name=upstream.__name__,
            instrumentation_scope_version=upstream.__version__,
        )
        invocation_manager = upstream._InvocationManager()
        handler = upstream.OpenTelemetryLangChainCallbackHandler(
            telemetry_handler=telemetry_handler,
            invocation_manager=invocation_manager,
        )
        _adapt_callbacks(handler, invocation_manager, telemetry_handler)
        self._callback_handler = handler

        callback_manager_wrapper = upstream._BaseCallbackManagerInitWrapper(handler)
        upstream.wrap_function_wrapper(
            "langchain_core.callbacks",
            "BaseCallbackManager.__init__",
            callback_manager_wrapper,
        )
        self._execution_context = upstream._ExecutionContext(
            invocation_manager,
            handler.on_tool_error,
            handler.on_retriever_error,
            callback_manager_wrapper.refresh_handlers,
        )
        self._execution_context.instrument()
        _bind_tool_dispatch(self._execution_context, invocation_manager)
        self._instrument_agent_entry_points()


ADAPTER = InstrumentationAdapter(
    "langchain", upstream, upstream.LangChainInstrumentor, OwnedLangChainInstrumentor
)
