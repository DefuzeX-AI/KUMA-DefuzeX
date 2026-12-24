# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0
# Installation method adapted from the pinned 1.3b0 distribution; see vendor notice.

"""KUMA-owned Anthropic installation; reuse upstream parsing and cleanup unchanged."""

from typing import Any

from opentelemetry.instrumentation.genai import anthropic as upstream

from ..base import InstrumentationAdapter
from ..handler import OwnedTelemetryHandler


class OwnedAnthropicInstrumentor(upstream.AnthropicInstrumentor):
    """Separate singleton whose installation uses the KUMA-owned body default."""

    _instance = None
    _is_instrumented_by_opentelemetry = False

    def _instrument(self, **kwargs: Any) -> None:
        """Enable Anthropic instrumentation.

        Args:
            **kwargs: Optional arguments
                - tracer_provider: TracerProvider instance
                - meter_provider: MeterProvider instance
                - logger_provider: LoggerProvider instance
        """
        # Get providers from kwargs
        tracer_provider = kwargs.get("tracer_provider")
        meter_provider = kwargs.get("meter_provider")
        logger_provider = kwargs.get("logger_provider")

        self._parse_supported = upstream._is_parse_supported()
        self._beta_messages_supported = upstream._is_beta_messages_supported()
        self._beta_parse_supported = upstream._is_beta_parse_supported()

        handler = OwnedTelemetryHandler(
            tracer_provider=tracer_provider,
            meter_provider=meter_provider,
            logger_provider=logger_provider,
            completion_hook=kwargs.get("completion_hook")
            or upstream.load_completion_hook(),
            instrumentation_scope_name=upstream.__name__,
            instrumentation_scope_version=upstream.__version__,
        )

        upstream.wrap_function_wrapper(
            "anthropic.resources.messages",
            "Messages.create",
            upstream.messages_create(handler),
        )
        upstream.wrap_function_wrapper(
            "anthropic.resources.messages",
            "AsyncMessages.create",
            upstream.async_messages_create(handler),
        )
        upstream.wrap_function_wrapper(
            "anthropic.resources.messages",
            "Messages.stream",
            upstream.messages_stream(handler),
        )
        upstream.wrap_function_wrapper(
            "anthropic.resources.messages",
            "AsyncMessages.stream",
            upstream.async_messages_stream(handler),
        )
        upstream.wrap_function_wrapper(
            "anthropic._response",
            "ResponseContextManager.__exit__",
            upstream.response_context_manager_exit,
        )
        upstream.wrap_function_wrapper(
            "anthropic._response",
            "AsyncResponseContextManager.__aexit__",
            upstream.async_response_context_manager_exit,
        )

        if self._beta_messages_supported:
            upstream.wrap_function_wrapper(
                "anthropic.resources.beta.messages",
                "Messages.create",
                upstream.messages_create(handler),
            )
            upstream.wrap_function_wrapper(
                "anthropic.resources.beta.messages",
                "AsyncMessages.create",
                upstream.async_messages_create(handler),
            )
            upstream.wrap_function_wrapper(
                "anthropic.resources.beta.messages",
                "Messages.stream",
                upstream.messages_stream(handler),
            )
            upstream.wrap_function_wrapper(
                "anthropic.resources.beta.messages",
                "AsyncMessages.stream",
                upstream.async_messages_stream(handler),
            )
            if self._beta_parse_supported:
                upstream.wrap_function_wrapper(
                    "anthropic.resources.beta.messages",
                    "Messages.parse",
                    upstream.messages_create(handler),
                )
                upstream.wrap_function_wrapper(
                    "anthropic.resources.beta.messages",
                    "AsyncMessages.parse",
                    upstream.async_messages_create(handler),
                )

        # parse() wraps create() internally in the Anthropic SDK and returns a
        # parsed message whose telemetry-relevant fields match Message, so the
        # existing create() wrappers handle it correctly. It was added in a
        # newer SDK release, so only wrap it when present.
        if self._parse_supported:
            upstream.wrap_function_wrapper(
                "anthropic.resources.messages",
                "Messages.parse",
                upstream.messages_create(handler),
            )
            upstream.wrap_function_wrapper(
                "anthropic.resources.messages",
                "AsyncMessages.parse",
                upstream.async_messages_create(handler),
            )


ADAPTER = InstrumentationAdapter(
    "anthropic", upstream, upstream.AnthropicInstrumentor, OwnedAnthropicInstrumentor
)
