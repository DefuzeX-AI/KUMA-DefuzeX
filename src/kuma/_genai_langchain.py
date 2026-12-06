# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0
# Installation method adapted from the pinned 1.3b0 distribution; see vendor notice.

"""KUMA-owned langchain installation; reuse upstream parsers and cleanup unchanged."""

from typing import Any

from opentelemetry.instrumentation.genai import langchain as upstream

from ._genai_handler import OwnedTelemetryHandler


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
