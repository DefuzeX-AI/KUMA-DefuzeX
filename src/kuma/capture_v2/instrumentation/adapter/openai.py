# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0
# Installation method adapted from the pinned 1.3b0 distribution; see vendor notice.

"""KUMA-owned openai installation; reuse upstream parsers and cleanup unchanged."""

from opentelemetry.instrumentation.genai import openai as upstream

from ..base import InstrumentationAdapter
from ..handler import OwnedTelemetryHandler


class OwnedOpenAIInstrumentor(upstream.OpenAIInstrumentor):
    """Separate singleton whose installation uses the KUMA-owned body default."""

    _instance = None
    _is_instrumented_by_opentelemetry = False

    def _instrument(self, **kwargs):
        """Enable OpenAI instrumentation."""

        tracer_provider = kwargs.get("tracer_provider")
        logger_provider = kwargs.get("logger_provider")
        meter_provider = kwargs.get("meter_provider")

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
            "openai.resources.chat.completions",
            "Completions.create",
            self._active(upstream.chat_completions_create_v_new(handler)),
        )

        upstream.wrap_function_wrapper(
            "openai.resources.chat.completions",
            "AsyncCompletions.create",
            self._active(upstream.async_chat_completions_create_v_new(handler)),
        )

        # Add instrumentation for the embeddings API
        upstream.wrap_function_wrapper(
            "openai.resources.embeddings",
            "Embeddings.create",
            self._active(upstream.embeddings_create(handler)),
        )

        upstream.wrap_function_wrapper(
            "openai.resources.embeddings",
            "AsyncEmbeddings.create",
            self._active(upstream.async_embeddings_create(handler)),
        )

        # parse() wraps create() internally in the OpenAI SDK and returns a
        # ParsedChatCompletion. The telemetry-relevant fields (model, usage,
        # choices, finish_reason) are identical to ChatCompletion, so the
        # existing create() wrappers handle it correctly.
        self._parse_supported = upstream._is_parse_supported()
        if self._parse_supported:
            upstream.wrap_function_wrapper(
                "openai.resources.chat.completions",
                "Completions.parse",
                self._active(upstream.chat_completions_create_v_new(handler)),
            )

            upstream.wrap_function_wrapper(
                "openai.resources.chat.completions",
                "AsyncCompletions.parse",
                self._active(upstream.async_chat_completions_create_v_new(handler)),
            )

        responses_module = upstream._get_responses_module()
        if responses_module is not None:
            upstream.wrap_function_wrapper(
                "openai.resources.responses.responses",
                "Responses.create",
                self._active(upstream.responses_create(handler)),
            )
            upstream.wrap_function_wrapper(
                "openai.resources.responses.responses",
                "Responses.stream",
                self._active(upstream.responses_stream(handler)),
            )
            upstream.wrap_function_wrapper(
                "openai.resources.responses.responses",
                "AsyncResponses.create",
                self._active(upstream.async_responses_create(handler)),
            )
            upstream.wrap_function_wrapper(
                "openai.resources.responses.responses",
                "AsyncResponses.stream",
                self._active(upstream.async_responses_stream(handler)),
            )

            # retrieve() fetches a stored response by id. No inference happens
            # and no tokens are consumed, so it is traced as a fetch_response
            # operation rather than through the create wrappers.
            upstream.wrap_function_wrapper(
                "openai.resources.responses.responses",
                "Responses.retrieve",
                self._active(upstream.responses_retrieve(handler)),
            )
            upstream.wrap_function_wrapper(
                "openai.resources.responses.responses",
                "AsyncResponses.retrieve",
                self._active(upstream.async_responses_retrieve(handler)),
            )

            # parse() does not go through the instrumented create().
            self._responses_parse_supported = upstream._is_responses_parse_supported()
            if self._responses_parse_supported:
                upstream.wrap_function_wrapper(
                    "openai.resources.responses.responses",
                    "Responses.parse",
                    self._active(upstream.responses_create(handler)),
                )
                upstream.wrap_function_wrapper(
                    "openai.resources.responses.responses",
                    "AsyncResponses.parse",
                    self._active(upstream.async_responses_create(handler)),
                )


ADAPTER = InstrumentationAdapter(
    "openai", upstream, upstream.OpenAIInstrumentor, OwnedOpenAIInstrumentor
)
