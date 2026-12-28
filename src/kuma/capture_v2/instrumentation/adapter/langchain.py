# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0
# Installation method adapted from the pinned 1.3b0 distribution; see vendor notice.

"""KUMA-owned langchain installation; reuse upstream parsers and cleanup unchanged."""

from typing import Any

from langchain_core.messages import ToolMessage
from opentelemetry.instrumentation.genai import langchain as upstream
from opentelemetry.instrumentation.genai.langchain import callback_handler
from opentelemetry.trace import StatusCode
from opentelemetry.util.genai.invocation import LocalAgentInvocation, ToolInvocation

from ....evidence.trace_tool_content import execution_id
from ... import AGENT_VERSION, LANGCHAIN_TOOL_STATUS, agent_label
from ..base import InstrumentationAdapter
from ..handler import OwnedTelemetryHandler


class OwnedCallbackHandler(upstream.OpenTelemetryLangChainCallbackHandler):
    """Retain explicit observed tool completion and identity before vendor finalization."""

    def on_chain_start(
        self, serialized, inputs, *, run_id, parent_run_id=None, **kwargs
    ):
        result = super().on_chain_start(
            serialized, inputs, run_id=run_id, parent_run_id=parent_run_id, **kwargs
        )
        metadata = kwargs.get("metadata")
        if parent_run_id is None and isinstance(metadata, dict):
            invocation = self._invocation_manager.get_invocation(run_id)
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

    def on_chat_model_start(
        self,
        serialized,
        messages,
        *,
        run_id,
        parent_run_id=None,
        metadata=None,
        **kwargs,
    ):
        """Retain actual chat callbacks when optional request-model identity is absent."""
        super().on_chat_model_start(
            serialized,
            messages,
            run_id=run_id,
            parent_run_id=parent_run_id,
            metadata=metadata,
            **kwargs,
        )
        if (
            not self._enabled
            or self._invocation_manager.get_invocation(run_id) is not None
        ):
            return
        inputs = (
            callback_handler.to_input_messages(
                [message for group in messages for message in group]
            )
            if self._telemetry_handler.should_capture_content()
            else []
        )
        invocation = self._telemetry_handler.inference(
            callback_handler.normalize_provider(metadata) or "unknown",
            context=self._invocation_manager.get_parent_context(parent_run_id),
            _attach_to_context=False,
        )
        invocation.input_messages = inputs
        self._invocation_manager.add_invocation_state(run_id, parent_run_id, invocation)

    def _identity(self, run_id):
        """Read the actual in-flight tool invocation and return its dispatch ID."""
        invocation = self._invocation_manager.get_invocation(run_id)
        if not isinstance(invocation, ToolInvocation):
            return None, None
        context = invocation.span.get_span_context()
        identity = execution_id(f"{context.trace_id:032x}", f"{context.span_id:016x}")
        return invocation, identity

    def on_tool_end(self, output, *, run_id, **kwargs):
        """Successful callback is evidence of completion; explicit ToolMessage error wins."""
        invocation, identity = self._identity(run_id)
        if invocation is not None:
            result_id = getattr(output, "tool_call_id", None)
            existing = invocation.tool_call_id
            outcome = output.status if isinstance(output, ToolMessage) else "success"
            if not existing and not result_id:
                invocation.tool_call_id = identity
            if not (existing and result_id and existing != result_id):
                if isinstance(output, ToolMessage) and outcome in ("success", "error"):
                    invocation.attributes[LANGCHAIN_TOOL_STATUS] = outcome
                elif outcome == "success":
                    invocation.span.set_status(StatusCode.OK)
                elif outcome == "error":
                    invocation.span.set_status(StatusCode.ERROR)
        return super().on_tool_end(output, run_id=run_id, **kwargs)

    def on_tool_error(self, error, *, run_id, **kwargs):
        """Real failed tool completions keep the dispatch identity and error telemetry."""
        invocation, identity = self._identity(run_id)
        if invocation is not None and not invocation.tool_call_id:
            invocation.tool_call_id = identity
        return super().on_tool_error(error, run_id=run_id, **kwargs)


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
        handler = OwnedCallbackHandler(
            telemetry_handler=telemetry_handler,
            invocation_manager=invocation_manager,
        )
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
        self._instrument_agent_entry_points()


ADAPTER = InstrumentationAdapter(
    "langchain", upstream, upstream.LangChainInstrumentor, OwnedLangChainInstrumentor
)
