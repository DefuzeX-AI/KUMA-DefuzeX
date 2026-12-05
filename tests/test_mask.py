"""Unit tests for Langfuse-style ``mask_spans`` attribute patches."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from kuma import capture
from kuma.errors import ValidationError
from kuma.evidence.trace import TraceEvidenceLimits
from kuma.evidence.trace_mapping import _safe_attributes
from kuma.mask import (
    MaskSpansParams,
    MaskSpansResult,
    SpanPatch,
    apply_span_patches,
    run_mask_spans,
)


def _observation(*spans: dict) -> dict:
    return {
        "schema_version": "kuma.observation.v1",
        "spans": list(spans),
        "reasons": [],
        "dropped_count": 0,
        "truncated": False,
    }


def _span(
    span_id: str,
    *,
    attributes: dict | None = None,
    model_content: dict | None = None,
) -> dict:
    item = {
        "trace_id": "a" * 32,
        "span_id": span_id,
        "parent_span_id": None,
        "name": f"span-{span_id[:4]}",
        "kind": "internal",
        "status": "unset",
        "start_time_unix_nano": 1,
        "end_time_unix_nano": 2,
        "duration_nano": 1,
        "attributes": attributes or {},
        "resource": {"service.name": "demo"},
        "scope": {"name": "test", "version": "1"},
        "events": [],
        "links": [],
    }
    if model_content is not None:
        item["model_content"] = model_content
    return item


class ApplySpanPatchesTests(unittest.TestCase):
    def test_delete_and_set_attributes(self) -> None:
        observation = _observation(
            _span(
                "1" * 16,
                attributes={
                    "gen_ai.operation.name": "chat",
                    "gen_ai.input.messages": "secret-prompt",
                    "gen_ai.request.model": "demo-model",
                },
            )
        )

        def hook(*, params: MaskSpansParams) -> MaskSpansResult:
            span_id = next(iter(params.spans))
            snap = params.spans[span_id]
            self.assertEqual(snap.attributes["gen_ai.input.messages"], "secret-prompt")
            with self.assertRaises(TypeError):
                snap.attributes["gen_ai.input.messages"] = "mutated"  # type: ignore[index]
            return MaskSpansResult(
                span_patches={
                    span_id: SpanPatch(
                        delete_attributes=("gen_ai.input.messages",),
                        set_attributes={"custom.redacted": True},
                    )
                }
            )

        folded = run_mask_spans(observation, hook)
        attrs = folded["spans"][0]["attributes"]
        self.assertNotIn("gen_ai.input.messages", attrs)
        self.assertEqual(attrs["gen_ai.request.model"], "demo-model")
        self.assertTrue(attrs["custom.redacted"])
        self.assertIn("trace_mask_applied", folded["reasons"])

    def test_set_wins_over_delete_for_same_key(self) -> None:
        observation = _observation(
            _span("2" * 16, attributes={"gen_ai.input.messages": "before"})
        )
        result = MaskSpansResult(
            span_patches={
                "2"
                * 16: SpanPatch(
                    delete_attributes=("gen_ai.input.messages",),
                    set_attributes={"gen_ai.input.messages": "[redacted]"},
                )
            }
        )
        folded = apply_span_patches(observation, result)
        self.assertEqual(
            folded["spans"][0]["attributes"]["gen_ai.input.messages"], "[redacted]"
        )

    def test_unknown_span_id_raises(self) -> None:
        observation = _observation(_span("3" * 16, attributes={"a": "1"}))
        with self.assertRaises(ValidationError):
            apply_span_patches(
                observation,
                MaskSpansResult(
                    span_patches={"9" * 16: SpanPatch(delete_attributes=("a",))}
                ),
            )

    def test_none_result_is_noop(self) -> None:
        observation = _observation(_span("4" * 16, attributes={"a": "1"}))
        folded = apply_span_patches(observation, None)
        self.assertEqual(folded["spans"][0]["attributes"]["a"], "1")
        self.assertNotIn("trace_mask_applied", folded["reasons"])


class CaptureMaskSpansTests(unittest.TestCase):
    def test_mask_spans_runs_before_save(self) -> None:
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter,
        )

        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(InMemorySpanExporter()))
        tracer = provider.get_tracer("test.mask_spans")

        def hook(*, params: MaskSpansParams) -> MaskSpansResult | None:
            patches = {}
            for span_id, span in params.spans.items():
                if "gen_ai.input.messages" in span.attributes:
                    patches[span_id] = SpanPatch(
                        delete_attributes=("gen_ai.input.messages",),
                        set_attributes={"gen_ai.input.messages": "[redacted]"},
                    )
            return MaskSpansResult(span_patches=patches) if patches else None

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            store = Path(tmp) / "store"
            repo.mkdir()
            store.mkdir()
            with capture(
                "mask_spans demo",
                framework="existing",
                tracer_provider=provider,
                repo_path=repo,
                storage_path=store,
                auto_upload=False,
                persist="local",
                mask_spans=hook,
            ) as session:
                with tracer.start_as_current_span("chat") as span:
                    span.set_attribute("gen_ai.input.messages", "TOP-SECRET")
                    span.set_attribute("gen_ai.operation.name", "chat")
                    span.set_attribute("gen_ai.request.model", "demo-model")

            document = session.export()

        self.assertEqual(session.persistence_status, "saved")
        chat = next(s for s in document["observation"]["spans"] if s["name"] == "chat")
        self.assertEqual(chat["attributes"]["gen_ai.input.messages"], "[redacted]")
        self.assertEqual(chat["attributes"]["gen_ai.request.model"], "demo-model")
        self.assertIn("trace_mask_applied", document["observation"]["reasons"])
        self.assertEqual(
            chat["model_content"]["input"]["status"],
            "redacted",
        )


class RetainAttributesTests(unittest.TestCase):
    def test_span_mapper_retains_body_keys(self) -> None:
        attributes, dropped, _truncated, reasons = _safe_attributes(
            {
                "gen_ai.operation.name": "chat",
                "gen_ai.input.messages": "hello prompt",
                "gen_ai.prompt": "system text",
                "custom.marker": "keep-me",
            },
            TraceEvidenceLimits(),
        )
        self.assertEqual(dropped, 0)
        self.assertNotIn("trace_attribute_not_allowlisted", reasons)
        self.assertEqual(attributes["gen_ai.input.messages"], "hello prompt")
        self.assertEqual(attributes["gen_ai.prompt"], "system text")
        self.assertEqual(attributes["custom.marker"], "keep-me")


if __name__ == "__main__":
    unittest.main()
