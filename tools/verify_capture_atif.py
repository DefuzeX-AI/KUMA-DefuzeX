"""Pure-local installed ATIF export conformance; no Harbor or instrumentation needed."""

import copy
import json
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

from kuma import RawContentWarning, capture_to_atif
from kuma.errors import ValidationError
from kuma.trajectory_atif import prepare_atif


class CaptureAtifConformance(unittest.TestCase):
    def test_tool_only_and_mixed_model_outputs_are_not_serialized_messages(self):
        from kuma._trace_admission import partition_source
        from kuma._trace_check import _analyze, prepare_capture_upload
        from kuma.trajectory_client import TrajectoryClient

        fixture = json.loads(
            (Path(__file__).parent / "fixtures/trajectory/capture.v1.json").read_text(
                encoding="utf-8"
            )
        )
        call = {
            "type": "tool_call",
            "id": "call-7",
            "name": "quote",
            "arguments": {"product": "Maple"},
        }
        text = {"type": "text", "content": "Checking."}
        cases = (
            ([{"role": "assistant", "parts": [call]}], ""),
            (
                [{"role": "assistant", "parts": [text, call, text]}],
                "Checking.Checking.",
            ),
            (
                [
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call-7",
                                "type": "function",
                                "function": {
                                    "name": "quote",
                                    "arguments": '{"product":"Maple"}',
                                },
                            }
                        ],
                    }
                ],
                "",
            ),
        )
        for body, expected in cases:
            with self.subTest(expected=expected):
                source = copy.deepcopy(fixture)
                first = source["observation"]["spans"][0]
                result = copy.deepcopy(first)
                final = copy.deepcopy(first)
                for number, span in enumerate((first, result, final), 1):
                    span.update(
                        span_id=f"{number:016x}",
                        parent_span_id=None,
                        start_time_unix_nano=number * 100,
                        end_time_unix_nano=number * 100 + 1,
                        duration_nano=1,
                    )
                first["model_content"]["output"] = {"status": "present", "value": body}
                result.pop("model_content")
                result.pop("operation_source", None)
                result.update(
                    status="ok",
                    attributes={
                        "gen_ai.operation.name": "execute_tool",
                        "gen_ai.tool.name": "quote",
                        "gen_ai.tool.call.id": "call-7",
                        "gen_ai.tool.call.arguments": {"product": "Maple"},
                        "gen_ai.tool.call.result": "USD 12",
                    },
                    tool_content_status={"arguments": "present", "result": "present"},
                )
                final["model_content"]["output"] = {
                    "status": "present",
                    "value": '{"price":12}',
                }
                source["observation"]["spans"] = [first, result, final]
                source["observation"]["capture_summary"].update(
                    observed_spans=3, retained_spans=3
                )
                original = copy.deepcopy(source)
                atif = capture_to_atif(source, redact_sensitive=True)
                step = atif["steps"][1]
                self.assertEqual(step["message"], expected)
                self.assertEqual(len(step["tool_calls"]), 1)
                self.assertEqual(len(step["observation"]["results"]), 1)
                self.assertEqual(
                    step["observation"]["results"][0]["source_call_id"],
                    step["tool_calls"][0]["tool_call_id"],
                )
                self.assertEqual(step["extra"]["kuma"]["source_span"], first)
                self.assertEqual(
                    step["observation"]["results"][0]["extra"]["kuma"]["source_span"],
                    result,
                )
                self.assertEqual(atif["steps"][-1]["message"], '{"price":12}')
                self.assertEqual(_analyze(source)["exit_code"], 0)
                prepared = prepare_capture_upload(source)
                self.assertEqual(partition_source(prepared["bundle"]["events"]), atif)
                client = TrajectoryClient.__new__(TrajectoryClient)
                with patch.object(client, "_backend", create=True) as backend:

                    class Sent(Exception):
                        pass

                    backend.json.side_effect = Sent
                    with self.assertRaises(Sent):
                        client.upload(prepared)
                    backend.reset_mock()
                    duplicate = copy.deepcopy(atif)
                    duplicate["steps"][1]["message"] = json.dumps(body)
                    with self.assertRaises(ValidationError):
                        client.upload_atif(duplicate, source["requirements"])
                    backend.json.assert_not_called()
                self.assertEqual(source, original)

    def setUp(self):
        self.source = json.loads(
            (
                Path(__file__).parent / "fixtures/trajectory/capture_atif_071.json"
            ).read_text(encoding="utf-8")
        )
        self.network = patch(
            "socket.socket.connect", side_effect=AssertionError("No network")
        )
        self.network.start()
        self.addCleanup(self.network.stop)

    def convert(self, **kwargs):
        return capture_to_atif(
            self.source, agent_name="Declared Agent", agent_version="1", **kwargs
        )

    def test_calls_association_source_fidelity_and_partial(self):
        original = copy.deepcopy(self.source)
        result = self.convert()
        self.assertEqual(result, self.convert())
        self.assertEqual(result["schema_version"], "ATIF-v1.8")
        self.assertEqual(len(result["steps"]), 3)
        self.assertEqual(result["steps"][0]["source"], "user")
        self.assertEqual(
            result["steps"][0]["message"], self.source["requirements"]["objective"]
        )
        self.assertEqual(
            result["steps"][1]["tool_calls"][0],
            {
                "tool_call_id": "call-0",
                "function_name": "calculate",
                "arguments": {"number": 0},
            },
        )
        recovered = []
        for step in result["steps"][1:]:
            recovered.append(step["extra"]["kuma"]["source_span"])
            for item in step.get("observation", {}).get("results", []):
                recovered.append(item["extra"]["kuma"]["source_span"])
                self.assertEqual(item["source_call_id"], "call-0")
        metadata = result["extra"]["kuma_capture"]
        recovered.extend(item["source_span"] for item in metadata["unmapped_spans"])
        self.assertEqual(
            sorted(recovered, key=lambda s: s["span_id"]),
            sorted(original["observation"]["spans"], key=lambda s: s["span_id"]),
        )
        self.assertEqual(metadata["observation_metadata"]["capture_status"], "partial")
        self.assertEqual(
            result["agent"]["extra"]["identity_source"], "caller_declaration"
        )
        self.assertNotIn("session_id", result)
        prepare_atif(self.source["requirements"]["objective"], result)
        self.assertEqual(self.source, original)

    def test_genai_parts_and_task_provenance(self):
        value = [
            {
                "role": "assistant",
                "name": None,
                "finish_reason": "stop",
                "parts": [
                    {"type": "text", "content": "I added "},
                    {"type": "text", "content": "numbers. Done."},
                ],
            }
        ]
        model = next(
            s for s in self.source["observation"]["spans"] if "model_content" in s
        )
        model["model_content"]["output"] = {"status": "present", "value": value}
        result = self.convert()
        self.assertEqual(result["steps"][1]["message"], "I added numbers. Done.")
        self.assertEqual(
            result["steps"][0]["extra"]["kuma"]["source_sha256"],
            result["extra"]["kuma_capture"]["source_sha256"],
        )
        self.assertEqual(
            result["steps"][1]["extra"]["kuma"]["source_span"]["model_content"][
                "output"
            ]["value"],
            value,
        )

    def test_missing_tool_id_is_not_guessed(self):
        for span in self.source["observation"]["spans"]:
            if span["attributes"].get("gen_ai.operation.name") == "execute_tool":
                span["attributes"].pop("gen_ai.tool.call.id", None)
                result = span["attributes"].get("gen_ai.tool.call.result", {})
                result.get("data", result).pop("tool_call_id", None)
        result = self.convert()
        self.assertFalse(any(step.get("observation") for step in result["steps"]))
        self.assertIn(
            "tool_association_unavailable",
            [
                item["reason"]
                for item in result["extra"]["kuma_capture"]["unmapped_spans"]
            ],
        )

    def test_role_only_does_not_create_steps(self):
        for span in self.source["observation"]["spans"]:
            if "model_content" in span:
                span["model_content"]["output"] = {
                    "status": "present",
                    "value": {"role": "assistant"},
                }
        with self.assertRaises(ValidationError):
            self.convert()

    def test_privacy_and_explicit_raw_warning(self):
        secret = "Bearer " + "synthetic-private-token-1234567890"
        model = next(
            s for s in self.source["observation"]["spans"] if "model_content" in s
        )
        model["model_content"]["output"] = {"status": "present", "value": secret}
        protected = self.convert()
        self.assertNotIn(secret, json.dumps(protected))
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            raw = self.convert(redact_sensitive=False)
        self.assertIn(secret, json.dumps(raw))
        self.assertTrue(any(issubclass(w.category, RawContentWarning) for w in caught))
        self.assertTrue(all(secret not in str(w.message) for w in caught))
        self.assertEqual(model["model_content"]["output"]["value"], secret)


if __name__ == "__main__":
    unittest.main()
