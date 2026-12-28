"""Session-scoped callbacks for custom hooks. OTel is imported only on use."""

from __future__ import annotations

import os

from ..._json_values import canonical_text, detach_json
from ...capture_attributes import BODY_BYTES
from ...capture_block import CAPTURE_BLOCKED
from ...errors import ConfigurationError
from ...evidence.observation_otel import ACTIVE_OBSERVATION

_MISSING = object()


class InvocationContext:
    """Can be used as a context manager to propagate the parent to native SDKs."""

    def __init__(self, observer, operation, span, dispatch=None):
        self.observer = observer
        self.operation = operation
        self.span = span
        self.dispatch = dispatch
        self.closed = False
        self._chunks = []
        self._size = 0
        self._binding = None
        self._dispatch_token = None

    def __enter__(self):
        from opentelemetry.trace import use_span

        if self.closed or self._binding is not None:
            raise ConfigurationError("Invocation already entered or closed")
        if self.span is not None:
            self._binding = use_span(
                self.span,
                end_on_exit=False,
                record_exception=False,
                set_status_on_exception=False,
            )
            self._binding.__enter__()
            if self.dispatch:
                from ...capture_tool_bridge import _DIRECT

                function, _ = self.dispatch
                ctx = self.span.get_span_context()
                self._dispatch_token = _DIRECT.set(
                    (self.observer._session, function, (ctx.trace_id, ctx.span_id))
                )
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if not self.closed:
                self._finish("ERROR" if exc_type else "UNSET")
        finally:
            if self._dispatch_token is not None:
                from ...capture_tool_bridge import _DIRECT

                _DIRECT.reset(self._dispatch_token)
            if self._binding is not None:
                self._binding.__exit__(exc_type, exc, tb)

    def body(self, key, value):
        if (
            self.span is None
            or not self.observer.content
            or value is _MISSING
            or not self.observer.active
        ):
            return
        try:
            text = canonical_text(detach_json(value), ascii=True)
            if len(text) <= BODY_BYTES:
                self.span.set_attribute(key, text)
                return
        except (TypeError, ValueError, RecursionError, OverflowError):
            pass
        self.observer.loss()

    def _finish(self, status):
        from opentelemetry.trace import StatusCode

        if self.closed:
            raise ConfigurationError("Invocation already closed")
        self.closed = True
        if self.span is not None:
            if status != "UNSET":
                self.span.set_status(StatusCode[status])
            self.span.end()
        self._chunks.clear()


class CaptureObserver:
    """Record explicit calls. Each start returns a handle for exactly one execution."""

    def __init__(self, provider, session, capabilities, tools):
        self._session = session
        self._tracer = provider.get_tracer("kuma.capture.observer", "1")
        self.capabilities = capabilities
        self.tools = tools
        self.content = os.getenv(
            "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "SPAN_ONLY"
        ).strip().upper() in {"SPAN_ONLY", "SPAN_AND_EVENT"}

    @property
    def active(self):
        return (
            self._session._state == "active"
            and ACTIVE_OBSERVATION.get() is self._session
            and not CAPTURE_BLOCKED.get()
        )

    def loss(self):
        with self._session._lock:
            if self._session._state == "active":
                self._session._buffer.loss("trace_capture_failed")

    def _start(self, capability, operation, parent, attributes, dispatch=None):
        from opentelemetry.trace import set_span_in_context

        if not getattr(self.capabilities, capability):
            raise ConfigurationError("Observer operation outside declared capabilities")
        if not self.active:
            if CAPTURE_BLOCKED.get() and ACTIVE_OBSERVATION.get() is self._session:
                self._session._block()
            return InvocationContext(self, operation, None)
        context = None
        if parent is not None:
            if parent.observer is not self or parent.closed or parent.span is None:
                raise ConfigurationError("Expected an open parent in this capture")
            context = set_span_in_context(parent.span)
        attrs = {key: value for key, value in attributes.items() if value is not None}
        attrs["gen_ai.operation.name"] = operation
        span = self._tracer.start_span(operation, context=context, attributes=attrs)
        return InvocationContext(self, operation, span, dispatch)

    def _check(self, call, operation):
        if call.observer is not self or call.operation != operation or call.closed:
            raise ConfigurationError("Mismatched or closed invocation")

    def workflow_start(self, name, *, parent=None):
        return self._start(
            "workflow", "invoke_workflow", parent, {"gen_ai.workflow.name": name}
        )

    def agent_start(self, name, *, version=None, agent_id=None, parent=None):
        return self._start(
            "agent",
            "invoke_agent",
            parent,
            {
                "gen_ai.agent.name": name,
                "gen_ai.agent.version": version,
                "gen_ai.agent.id": agent_id,
            },
        )

    def model_start(
        self, input_messages, *, model_name=None, provider=None, parent=None
    ):
        call = self._start(
            "model",
            "chat",
            parent,
            {"gen_ai.request.model": model_name, "gen_ai.provider.name": provider},
        )
        call.body("gen_ai.input.messages", input_messages)
        return call

    def model_chunk(self, call, text):
        self._check(call, "chat")
        if not self.capabilities.streaming or not isinstance(text, str):
            raise ConfigurationError("Expected a streaming text delta")
        if call.span is None or not self.content or not self.active:
            return
        call._size += len(text.encode("utf-8"))
        if call._size > BODY_BYTES:
            call._chunks.clear()
            self.loss()
        elif text:
            call._chunks.append(text)

    def model_end(self, call, output_messages=_MISSING, *, finish_reason=None):
        self._check(call, "chat")
        if output_messages is _MISSING and call._chunks:
            output_messages = "".join(call._chunks)
        if isinstance(output_messages, str):
            output_messages = [{"role": "assistant", "content": output_messages}]
        call.body("gen_ai.output.messages", output_messages)
        if call.span is not None and finish_reason:
            call.span.set_attribute("gen_ai.response.finish_reasons", [finish_reason])
        call._finish("OK")

    def model_cancel(self, call):
        self._check(call, "chat")
        call._finish("UNSET")

    def tool_start(
        self,
        name,
        call_id,
        arguments,
        *,
        parent=None,
        function=None,
        agent_scope=None,
        namespace=None,
    ):
        definition = self.tools.resolve(
            name, agent_scope=agent_scope, namespace=namespace
        )
        call = self._start(
            "tool",
            "execute_tool",
            parent,
            {
                "gen_ai.tool.name": name,
                "gen_ai.tool.call.id": call_id,
                "gen_ai.tool.type": definition.type if definition else None,
            },
            (function, call_id) if function is not None and call_id else None,
        )
        call.body("gen_ai.tool.call.arguments", arguments)
        return call

    def tool_end(self, call, result):
        self._check(call, "execute_tool")
        call.body("gen_ai.tool.call.result", result)
        call._finish("OK")

    def tool_register(self, definition):
        from ..integration.contracts.tools import ToolDefinition

        if self.active:
            self.tools.register(ToolDefinition.parse(detach_json(definition)))

    def agent_end(self, call):
        self._check(call, "invoke_agent")
        call._finish("OK")

    def workflow_end(self, call):
        self._check(call, "invoke_workflow")
        call._finish("OK")

    def error(self, call):
        """Signal actual execution failure without recording exception text."""
        self._check(call, call.operation)
        call._finish("ERROR")
