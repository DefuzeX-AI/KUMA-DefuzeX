"""Deterministic selector, source precedence and completion boundaries."""

import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kuma import capture_instrumentation as wiring
from kuma.capture_backend import (
    check_genai_configuration,
    check_other_backend,
    validate_backend,
)
from kuma.errors import ConfigurationError
from kuma.evidence.trace_model_content import (
    genai_completion_unconfirmed,
    map_model_content,
)


class GenAIBoundaryTests(unittest.TestCase):
    def test_active_owned_other_backend_is_rejected(self):
        with (
            patch.object(
                wiring,
                "_OWNED",
                {
                    "openai": (
                        object(),
                        SimpleNamespace(is_instrumented_by_opentelemetry=True),
                    )
                },
            ),
            self.assertRaises(ValueError),
        ):
            wiring._check_owned_backend("genai", "openai")

    def test_native_body_presence_does_not_resurrect_oi(self):
        for value in (None, "", [], {"parts": []}, float("nan")):
            content, _, _ = map_model_content(
                {
                    "gen_ai.input.messages": value,
                    "input.value": "oi-original-sentinel",
                    "llm.input_messages.0.message.content": "indexed-original",
                },
                redact_sensitive=False,
            )
            self.assertNotIn("original", str(content))
            if value is None:
                self.assertEqual(content["input"], {"status": "present", "value": None})
        content, _, _ = map_model_content(
            {"input.value": "oi-fallback"}, redact_sensitive=False
        )
        self.assertEqual(content["input"]["value"], "oi-fallback")

    def test_definition_and_native_proposal_coordinates(self):
        from kuma._capture_atif_content import render_output
        from kuma.mask import SpanPatch, _canonical_patch, _check_definition_patch

        original = '[{"type":"function","name":"recorded","description":"before"}]'
        _check_definition_patch(
            original, '[{"type":"function","name":"recorded","description":"after"}]'
        )
        _check_definition_patch(original, "removed")
        with self.assertRaises(ValueError):
            _check_definition_patch(original, '[{"type":"function","name":"forged"}]')
        with self.assertRaises(ValueError):
            _check_definition_patch("unknown", [{"name": "forged"}])
        result = render_output(
            [
                {
                    "role": "assistant",
                    "parts": [
                        {
                            "type": "tool_call",
                            "id": "call1",
                            "name": "actual",
                            "arguments": {"x": 1},
                        }
                    ],
                }
            ]
        )
        self.assertEqual(
            result[2],
            [
                {
                    "tool_call_id": "call1",
                    "function_name": "actual",
                    "arguments": {"x": 1},
                }
            ],
        )
        self.assertEqual(
            _canonical_patch(
                SpanPatch(
                    delete_attributes=("gen_ai.input.messages",),
                    set_attributes={"gen_ai.output.messages": "replacement"},
                ),
                {"model_content": {}},
            ),
            ({"input.value"}, {"output.value": "replacement"}),
        )

    def test_selector_and_explicit_provider_precedence(self):
        for value in (True, 1, "", "other"):
            with self.assertRaises(ConfigurationError):
                validate_backend(value)
        with self.assertRaises(ConfigurationError):
            validate_backend("genai", "existing")
        selected, explicit = object(), object()
        with patch.object(wiring, "_SELECTION", ("openai", selected, "genai")):
            self.assertEqual(
                wiring.capture_instrumentation(None, explicit),
                (explicit, {"framework": "existing", "status": "application_owned"}),
            )
            with patch.object(
                wiring, "prepare_instrumentation", return_value=(selected, {})
            ) as prepare:
                wiring.capture_instrumentation(None, None)
                prepare.assert_called_once_with("openai", selected, "genai")
                wiring.capture_instrumentation("langchain", explicit)
                prepare.assert_called_with("langchain", explicit, "genai")
                wiring.capture_instrumentation(None, None, "openinference")
                prepare.assert_called_with("openai", selected, "openinference")
        with self.assertRaises(ConfigurationError):
            wiring.capture_instrumentation(None, None, "genai")

    def test_owned_content_configuration_closed_and_safe(self):
        module = SimpleNamespace(__version__="1.3b0")
        key = "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"
        with patch.dict(os.environ):
            os.environ.pop(key, None)
            check_genai_configuration(module)
            for mode in ("NO_CONTENT", "span_only", " EVENT_ONLY ", "SPAN_AND_EVENT"):
                os.environ[key] = mode
                check_genai_configuration(module)
            for mode in ("", " ", "private-invalid-sentinel"):
                os.environ[key] = mode
                with self.assertRaises(ValueError) as error:
                    check_genai_configuration(module)
                self.assertNotIn("private-invalid-sentinel", str(error.exception))
        with self.assertRaises(ValueError):
            check_genai_configuration(SimpleNamespace(__version__="future"))
        with (
            patch("importlib.metadata.version", return_value="future"),
            self.assertRaises(ValueError),
        ):
            check_genai_configuration(module)

    def test_supported_external_conflict_and_provider_boundaries(self):
        import sys
        from unittest.mock import Mock

        external = SimpleNamespace(
            OpenAIInstrumentor=lambda: SimpleNamespace(
                is_instrumented_by_opentelemetry=True
            )
        )
        with (
            patch.dict(sys.modules, {"openinference.instrumentation.openai": external}),
            self.assertRaises(ValueError),
        ):
            check_other_backend("genai", "openai", "OpenAIInstrumentor")
        with self.assertRaises(ValueError):
            wiring._compatible_provider(object(), explicit=True)
        private = wiring._compatible_provider(object(), explicit=False)
        self.addCleanup(private.shutdown)
        self.assertTrue(callable(private.add_span_processor))
        instrumentor = Mock()
        wiring._install(instrumentor, private, "openinference")
        instrumentor.instrument.assert_called_once_with(tracer_provider=private)
        with patch.object(
            wiring,
            "_OWNED",
            {
                "openai": (
                    private,
                    SimpleNamespace(is_instrumented_by_opentelemetry=False),
                )
            },
        ):
            wiring._check_owned_backend("genai", "openai")

    def test_native_completion_exact_source_and_finished_reasons(self):
        attrs = {"gen_ai.operation.name": "chat", "gen_ai.request.stream": True}
        scope = {
            "name": "opentelemetry.instrumentation.genai.openai",
            "version": "1.3b0",
        }
        self.assertTrue(genai_completion_unconfirmed(attrs, scope))
        for finish in (
            [],
            (),
            None,
            "stop",
            [None],
            [True],
            [""],
            [" "],
            ["error"],
            ["stop", "error"],
        ):
            self.assertTrue(
                genai_completion_unconfirmed(
                    {**attrs, "gen_ai.response.finish_reasons": finish}, scope
                )
            )
        for finish in (["stop"], ("length",), ["tool_calls", "stop"]):
            self.assertFalse(
                genai_completion_unconfirmed(
                    {**attrs, "gen_ai.response.finish_reasons": finish}, scope
                )
            )
        for key, value in (
            ("gen_ai.operation.name", "execute_tool"),
            ("gen_ai.request.stream", 1),
            ("gen_ai.request.stream", False),
        ):
            self.assertFalse(genai_completion_unconfirmed({**attrs, key: value}, scope))
        for other in (
            {},
            {**scope, "name": "arbitrary"},
            {**scope, "version": "future"},
        ):
            self.assertFalse(genai_completion_unconfirmed(attrs, other))
