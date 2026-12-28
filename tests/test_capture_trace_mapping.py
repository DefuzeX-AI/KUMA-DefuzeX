"""Capture-only semantics and isolation from the classic OTel collector."""

import copy
import unittest
from unittest.mock import patch

from kuma import observe
from kuma._trace_check import _known_outcome
from kuma.capture_v2 import LANGCHAIN_SCOPE, LANGCHAIN_TOOL_STATUS
from kuma.capture_v2.trace_mapping import MappingRegistry, ToolOutcome, normalize_trace
from kuma.mask import SpanPatch, _patch

OWNED = {"framework": "langgraph", "status": "kuma_enabled"}
OP = "gen_ai.operation.name"
CALL = "gen_ai.tool.call.id"


def tool(status="unset", outcome="success"):
    return {
        "trace_id": "a" * 32,
        "span_id": "b" * 16,
        "name": "arbitrary agent name",
        "scope": {"name": LANGCHAIN_SCOPE, "version": "1.3b0"},
        "status": status,
        "attributes": {
            OP: "execute_tool",
            CALL: "calc_1",
            "gen_ai.tool.name": "add",
            "gen_ai.tool.call.arguments": '{"a":2,"b":3}',
            "gen_ai.tool.call.result": "5",
            LANGCHAIN_TOOL_STATUS: outcome,
        },
    }


class MappingTests(unittest.TestCase):
    def test_registry_matches_exact_version_scope_and_operation(self):
        registry = MappingRegistry()
        key = ("custom", "1", "chat")

        def strategy(span, framework):
            raise AssertionError("resolution must not execute the strategy")

        registry.register(*key, strategy)
        self.assertIs(registry.resolve(*key), strategy)
        for other in (
            ("custom", "2", "chat"),
            ("custom", "1", "execute_tool"),
            ("other", "1", "chat"),
        ):
            self.assertIsNone(registry.resolve(*other))
        with self.assertRaises(ValueError):
            registry.register(*key, strategy)
        with self.assertRaises(ValueError):
            registry.register("", "1", "chat", strategy)

    def test_no_tool_identity_needed_without_a_reported_outcome(self):
        span = tool()
        del span["trace_id"], span["span_id"]
        del span["attributes"][LANGCHAIN_TOOL_STATUS]
        self.assertFalse(normalize_trace([span], OWNED).outcomes)
        span["scope"]["name"] = "unregistered"
        self.assertFalse(normalize_trace([span], OWNED).outcomes)

    def test_falsey_callable_is_still_a_registered_strategy(self):
        from kuma.capture_v2.trace_mapping.base import SpanFacts

        class Strategy:
            def __bool__(self):
                return False

            def __call__(self, span, framework):
                return SpanFacts(ToolOutcome.ERROR)

        registry = MappingRegistry()
        registry.register(LANGCHAIN_SCOPE, "1.3b0", "execute_tool", Strategy())
        span = tool()
        result = normalize_trace([span], OWNED, registry=registry)
        self.assertIs(result.outcome_for(span), ToolOutcome.ERROR)

    def test_status_matrix_preserves_source(self):
        for status, reported, expected in (
            ("ok", "success", ToolOutcome.SUCCESS),
            ("unset", "success", ToolOutcome.SUCCESS),
            ("error", "error", ToolOutcome.ERROR),
            ("unset", "error", ToolOutcome.ERROR),
            ("error", "success", ToolOutcome.CONFLICT),
            ("ok", "error", ToolOutcome.CONFLICT),
            ("ok", True, ToolOutcome.CONFLICT),
            ("unset", "unknown", ToolOutcome.CONFLICT),
        ):
            with self.subTest(status=status, reported=reported):
                span = tool(status, reported)
                before = copy.deepcopy(span)
                mapped = normalize_trace([span], OWNED)
                self.assertIs(mapped.outcome_for(span), expected)
                self.assertEqual(mapped, normalize_trace([span], OWNED))
                self.assertEqual(before, span)

    def test_no_guessing_or_cross_session_state(self):
        span = tool()
        for owner in (
            None,
            {},
            {"framework": "existing", "status": "application_owned"},
            {**OWNED, "status": "external_binding_unverified"},
            {**OWNED, "framework": "openai"},
        ):
            self.assertIsNone(normalize_trace([span], owner).outcome_for(span))
        for name, version, operation in (
            ("kuma.tool", "1.3b0", "execute_tool"),
            ("openinference.instrumentation.langchain", "1.3b0", "execute_tool"),
            (LANGCHAIN_SCOPE, "future", "execute_tool"),
            (LANGCHAIN_SCOPE, "1.3b0", "chat"),
            (LANGCHAIN_SCOPE, "1.3b0", "custom"),
        ):
            source = tool()
            source["scope"] = {"name": name, "version": version}
            source["attributes"][OP] = operation
            self.assertIsNone(normalize_trace([source], OWNED).outcome_for(source))
        del span["attributes"][LANGCHAIN_TOOL_STATUS]
        self.assertIsNone(normalize_trace([span], OWNED).outcome_for(span))

    def test_retries_and_different_traces_do_not_share_outcomes(self):
        first = tool(outcome="error")
        retry = {**tool(), "span_id": "c" * 16}
        separate = {**tool(), "trace_id": "d" * 32}
        spans = [first, retry, separate]
        mapping = normalize_trace(spans, {**OWNED, "status": "kuma_reused"})
        self.assertEqual(
            [mapping.outcome_for(s) for s in spans],
            [ToolOutcome.ERROR, ToolOutcome.SUCCESS, ToolOutcome.SUCCESS],
        )

    def test_atif_only_consumes_same_call_and_consistent_evidence(self):
        source = tool()
        mapped = normalize_trace([source], OWNED)
        result = {
            "source_call_id": "calc_1",
            "extra": {"kuma": {"source_span": source}},
        }
        self.assertIsNone(_known_outcome(result))
        self.assertIs(_known_outcome(result, mapped), True)
        self.assertIsNone(
            _known_outcome({**result, "source_call_id": "different"}, mapped)
        )
        result["extra"]["abb"] = {"tool_execution": {"ok": False}}
        self.assertIsNone(_known_outcome(result, mapped))
        del result["extra"]["abb"]
        source["attributes"]["gen_ai.tool.call.result"] = {"tool_call_id": "other"}
        self.assertIsNone(_known_outcome(result, mapped))

    def test_mask_cannot_forge_or_remove_outcome(self):
        for edit in (
            SpanPatch(set_attributes={LANGCHAIN_TOOL_STATUS: "success"}),
            SpanPatch(delete_attributes=(LANGCHAIN_TOOL_STATUS,)),
        ):
            span = tool(outcome="error")
            with self.assertRaises(ValueError):
                _patch(span, edit, None, set())
            self.assertEqual(span["attributes"][LANGCHAIN_TOOL_STATUS], "error")

    def test_stream_rules_selected_per_span(self):
        for family in ("openai", "anthropic"):
            span = tool()
            span["scope"]["name"] = "opentelemetry.instrumentation.genai." + family
            span["attributes"] = {OP: "chat", "gen_ai.request.stream": True}
            self.assertTrue(
                normalize_trace([tool(), span], OWNED).completion_unconfirmed
            )
            span["attributes"]["gen_ai.response.finish_reasons"] = ["stop"]
            self.assertFalse(normalize_trace([span], OWNED).completion_unconfirmed)

    def test_classic_run_and_observe_keep_original_status(self):
        try:
            from opentelemetry.sdk.trace import TracerProvider
        except ImportError:
            self.skipTest("requires optional OTel SDK")
        from kuma.otel import configure_trace_evidence

        provider = TracerProvider(shutdown_on_exit=False)
        self.addCleanup(provider.shutdown)
        tracer = provider.get_tracer(LANGCHAIN_SCOPE, "1.3b0")
        collector = configure_trace_evidence(provider)
        with patch("kuma._trace_check.normalize_trace") as mapper:
            collector.begin_step("run", "case", "step")
            with (
                observe(tracer_provider=provider) as session,
                tracer.start_as_current_span("add", attributes=tool()["attributes"]),
            ):
                pass
            prepared = collector.prepare_step("run", "case", "step")
            self.assertEqual(prepared.evidence["spans"][0]["status"], "unset")
            self.assertNotIn(
                LANGCHAIN_TOOL_STATUS, prepared.evidence["spans"][0]["attributes"]
            )
            self.assertEqual(session.export()["spans"][0]["status"], "unset")
            prepared.commit()
            collector.finish_run("run", "case")
            mapper.assert_not_called()
