"""Use ADK's native tracer and mark only observed FunctionTool returns."""

from functools import wraps
from importlib.metadata import version

from google.adk import telemetry
from google.adk.tools.function_tool import FunctionTool
from opentelemetry import trace

from ....errors import ConfigurationError
from ....evidence.observation_otel import ACTIVE_OBSERVATION
from ... import ADK_SCOPE, ADK_VERSION, FUNCTION_STATUS
from ..base import InstrumentationAdapter


def check_native(provider):
    if version("google-adk") != ADK_VERSION:
        raise ValueError("Unsupported ADK telemetry schema")
    if provider is not trace.get_tracer_provider() or not callable(
        getattr(provider, "add_span_processor", None)
    ):
        raise ConfigurationError(
            "Google ADK needs the application's global OTel SDK TracerProvider"
        )


class ADKInstrumentor:
    """Keep native SDK spans. No additional tracer, exporter or callback manager."""

    _dispatch = None

    @property
    def is_instrumented_by_opentelemetry(self):
        return (
            self._dispatch is not None
            and FunctionTool._invoke_callable is self._dispatch
        )

    def instrument(self, **kwargs):
        original = FunctionTool._invoke_callable

        @wraps(original)
        async def dispatch(tool, target, args_to_call):
            session = ACTIVE_OBSERVATION.get()
            if (
                target is not tool.func
                or session is None
                or session._owned_framework != "google_adk"
            ):
                return await original(tool, target, args_to_call)
            span = trace.get_current_span()
            result = await original(tool, target, args_to_call)
            scope = getattr(span, "instrumentation_scope", None)
            if (
                getattr(scope, "name", None) == ADK_SCOPE
                and scope.version == ADK_VERSION
                and getattr(span, "name", None) == f"execute_tool {tool.name}"
                and not (
                    isinstance(result, dict)
                    and ("error" in result or result.get("ok") is False)
                )
            ):
                span.set_attribute(FUNCTION_STATUS, "success")
            return result

        self._dispatch = dispatch
        FunctionTool._invoke_callable = dispatch

    def _uninstrument(self):
        if self.is_instrumented_by_opentelemetry:
            FunctionTool._invoke_callable = self._dispatch.__wrapped__
        self._dispatch = None

    uninstrument = _uninstrument


ADAPTER = InstrumentationAdapter(
    "google_adk",
    telemetry,
    ADKInstrumentor,
    ADKInstrumentor,
    check_native=check_native,
)
