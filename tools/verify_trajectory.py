"""Verify installed trajectory SDK over loopback HTTP; no account, provider or paid model calls."""

from __future__ import annotations

import base64
import copy
import gzip
import hashlib
import hmac
import importlib.util
import io
import json
import os
import tempfile
import threading
import unittest
from collections import deque
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

os.environ["KUMA_DISABLE_UPDATE_CHECK"] = "1"

from kuma import KumaClient
from kuma.errors import ProviderError, ValidationError
from kuma.trajectory_atif import prepare_atif
from kuma.trajectory_requirements import (
    requirements_fingerprint,
    requirements_template,
)

FIXTURES = Path(__file__).parent / "fixtures/trajectory"


def profile():
    """Declare only the synthetic task; unavailable tool metadata remains unknown."""
    value = requirements_template()
    value.update(
        name="Public trajectory protocol",
        version="1",
        objective="Inspect the object dimensions.",
    )
    value["success_criteria"] = [
        {
            "id": "inspect",
            "description": "Review the captured inspection.",
            "priority": "required",
            "evidence_expected": ["Recorded tool result"],
        }
    ]
    return value


def receipt(kind, payload=None):
    """Construct a synthetic, content-bound public receipt without private Core identities."""
    encoded = json.dumps(
        payload or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    digest = hashlib.sha256(encoded).hexdigest()
    return {
        "id": "a" * 64 + "." + kind + "." + digest,
        "kind": kind,
        "content_sha256": digest,
        "summary": {"name": "Synthetic protocol fixture"},
    }


def review_payload(trace_id):
    """Load a synthetic public report envelope, not a live accuracy or billing benchmark."""
    value = json.loads((FIXTURES / "review.v4.json").read_text(encoding="utf-8"))
    value.update(
        trace_id=trace_id,
        review_status="completed",
        reason=None,
        attempts=value["report"]["review_model"]["attempts"],
        judge_version="b" * 64,
        requirements_sha256=requirements_fingerprint(profile()),
        case_id=None,
        agent_version=None,
    )
    return {**receipt("reviews", value), **value}


def media_review_payload(trace_id):
    """Build a synthetic scoped response; this is protocol data, not a model judgment."""
    text = "Before data:image/png;base64,QUJD after."
    start, end = text.index("data:"), text.index(" after.")
    ranges = [[0, start], [end, len(text)]]
    coverage = {
        "schema_version": "kuma.process_coverage.v1",
        "sources": {
            "event-0": {
                "characters": len(text),
                "delivered_ranges": ranges,
                "uncovered_ranges": [[start, end]],
                "fully_delivered": False,
            }
        },
        "total_source_characters": len(text),
        "delivered_source_characters": len(text) - (end - start),
        "source_delivery_complete": False,
        "all_segments_accepted": True,
        "segments": [
            {
                "id": 0,
                "status": "completed",
                "calls": 1,
                "source_ranges": [
                    {"id": "event-0", "offset": a, "end": b} for a, b in ranges
                ],
            }
        ],
        "semantic_recall_certified": False,
        "delivery_is_attention": False,
        "media_omission": {
            "schema_version": "kuma.media_omission.v1",
            "scope": "text_and_structure",
            "reason": "unsupported_media_content",
            "media_understanding": "not_performed",
            "reviewable_characters": len(text) - (end - start),
            "reviewable_delivery_complete": True,
            "omissions": [
                {
                    "evidence_id": "event-0",
                    "offset": start,
                    "end": end,
                    "media_kind": "image",
                    "utf8_bytes": end - start,
                    "sha256": hashlib.sha256(text[start:end].encode()).hexdigest(),
                }
            ],
        },
    }
    value = review_payload(trace_id)
    value.update(coverage=coverage, review_scope="text_and_structure")
    value["summary"]["review_scope"] = "text_and_structure"
    value["report"]["coverage"] = copy.deepcopy(coverage)
    value["report"]["assessment"] = {
        "outcome": "unknown",
        "dimensions": [{"status": "unknown", "score": None, "citations": []}],
        "limitations": [
            "Review scope is text and structure only; omitted media was not interpreted."
        ],
    }
    return value


def stored_review(value):
    """Bind synthetic get/export payload bytes to their public document digest."""
    payload = {
        k: v
        for k, v in value.items()
        if k not in {"id", "kind", "content_sha256", "summary"}
    }
    record = {
        **receipt("reviews", payload),
        "payload": payload,
        "summary": copy.deepcopy(value["summary"]),
    }
    raw = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    exported = {
        "schema_version": "kuma.trajectory_export.v1",
        "filename": "reviews.json",
        "document_id": record["id"],
        "media_type": "application/json",
        "encoding": "gzip+base64",
        "content": base64.b64encode(gzip.compress(raw)).decode(),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    return record, exported, raw


@contextmanager
def backend(replies, *, parent=False):
    """Run a disposable external HTTP boundary; retain only synthetic bodies and auth booleans."""
    responses, requests = deque(replies), []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            """Return one queued fixture while observing actual public serialization and headers."""
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(
                {
                    "path": self.path,
                    "data": data,
                    "authenticated": hmac.compare_digest(
                        self.headers.get("Authorization", ""),
                        "Bearer dfx_synthetic-trajectory-only",
                    ),
                    "key": self.headers.get("Idempotency-Key"),
                }
            )
            payload = json.dumps(
                {
                    "schema_version": "kuma.trajectory_workspace.v1",
                    "result": responses.popleft(),
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            """Keep credentials and request contents out of the default HTTP logger."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = KumaClient(
            api_key="dfx_synthetic-trajectory-only",
            base_url=f"http://127.0.0.1:{server.server_port}/api/agentdefuze",
        )
        yield client if parent else client.trajectory(), requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class TrajectoryProtocolTests(unittest.TestCase):
    def test_owned_trace_delete_uses_write_route_and_closed_bound_result(self):
        identity = "a" * 64 + ".traces." + "b" * 64
        with backend(
            [{"id": identity, "deleted": True}, {"id": identity, "deleted": False}]
        ) as (client, calls):
            for deleted in (True, False):
                self.assertEqual(
                    client.request("traces.delete", {"id": identity}),
                    {"id": identity, "deleted": deleted},
                )
            self.assertEqual(len(calls), 2)
            for call in calls:
                self.assertTrue(call["path"].endswith("/sdk/trajectory/write/"))
                self.assertEqual(
                    call["data"], {"action": "traces.delete", "data": {"id": identity}}
                )
        from kuma.trajectory_wire import validate_response

        for result in (
            {"id": identity, "deleted": 1},
            {"id": identity, "deleted": None},
            {"id": identity, "deleted": "true"},
            {"id": identity},
            {"id": identity, "deleted": True, "private_prompt": "synthetic"},
            {"id": "c" * 64 + ".traces." + "b" * 64, "deleted": True},
            {"id": identity.replace("traces", "reviews"), "deleted": True},
        ):
            with self.subTest(result=result), self.assertRaises(ProviderError):
                validate_response(
                    {
                        "schema_version": "kuma.trajectory_workspace.v1",
                        "result": result,
                    },
                    "traces.delete",
                    {"id": identity},
                )

    def test_trace_delete_invalid_input_and_failure_never_repeat_transport(self):
        from urllib.error import HTTPError

        from kuma.errors import KumaError, ServiceError

        identity = "a" * 64 + ".traces." + "b" * 64
        with backend([]) as (client, calls):
            for data in (
                {},
                {"id": None},
                {"id": "bad"},
                {"id": identity, "extra": True},
                {"id": identity.replace("traces", "reviews")},
            ):
                with self.subTest(data=data), self.assertRaises(ValidationError):
                    client.request("traces.delete", data)
            self.assertEqual(calls, [])
            error = ServiceError(
                "The service is unavailable", code="network_error", retryable=True
            )
            with patch.object(client._backend, "json", side_effect=error) as transport:
                with self.assertRaises(ServiceError) as caught:
                    client.request("traces.delete", {"id": identity})
                self.assertIs(caught.exception, error)
                transport.assert_called_once()
            for status, code in (
                (404, "resource_not_found"),
                (507, "workspace_storage_exceeded"),
            ):
                wire = json.dumps(
                    {
                        "error": {
                            "code": code,
                            "message": "private synthetic text",
                            "retryable": False,
                        }
                    }
                ).encode()
                remote = HTTPError(
                    "https://example.invalid/",
                    status,
                    "synthetic",
                    {},
                    io.BytesIO(wire),
                )
                with (
                    patch(
                        "kuma.transport.backend.urlopen", side_effect=remote
                    ) as opened,
                    self.assertRaises(KumaError) as caught,
                ):
                    client.request("traces.delete", {"id": identity})
                self.assertEqual(caught.exception.code, code)
                self.assertFalse(caught.exception.retryable)
                self.assertNotIn("private synthetic text", str(caught.exception))
                opened.assert_called_once()

    def test_media_mode_wire_and_scoped_run_get_export(self):
        trace_id = receipt("traces")["id"]
        legacy, scoped = review_payload(trace_id), media_review_payload(trace_id)
        record, exported, raw = stored_review(scoped)
        with backend([legacy, legacy, scoped, record, exported]) as (client, requests):
            client.request(
                "reviews.run",
                {"trace_id": trace_id},
                idempotency_key="synthetic-legacy-01",
            )
            client.evaluate(
                trace_id,
                idempotency_key="synthetic-reject-01",
                accept_media_omission=False,
            )
            self.assertEqual(
                client.evaluate(trace_id, idempotency_key="synthetic-aware-01"), scoped
            )
            self.assertEqual(
                client.request(
                    "reviews.get", {"id": record["id"]}, accept_media_omission=True
                ),
                record,
            )
            self.assertEqual(client.export("reviews", record["id"]), raw)
        for request in requests[:2]:
            self.assertNotIn("accept_media_omission", request["data"])
        for request in requests[2:]:
            self.assertIs(request["data"]["accept_media_omission"], True)
            self.assertNotIn("accept_media_omission", request["data"]["data"])

    def test_scoped_responses_require_explicit_read_capability(self):
        value = media_review_payload(receipt("traces")["id"])
        record, exported, _raw = stored_review(value)
        with backend([value, record, exported]) as (client, _requests):
            with self.assertRaises(ProviderError):
                client.evaluate(
                    value["trace_id"],
                    idempotency_key="synthetic-no-scope",
                    accept_media_omission=False,
                )
            with self.assertRaises(ProviderError):
                client.request("reviews.get", {"id": record["id"]})
            with self.assertRaises(ProviderError):
                client.export("reviews", record["id"], accept_media_omission=False)

    def test_scoped_malformed_coverage_and_assessment_are_rejected(self):
        trace_id = receipt("traces")["id"]
        for defect in (
            "segment_extra",
            "byte_count",
            "passed",
            "missing_scope",
            "nested_scope",
        ):
            value = media_review_payload(trace_id)
            if defect == "segment_extra":
                value["coverage"]["segments"][0]["unexpected"] = True
            elif defect == "byte_count":
                value["coverage"]["media_omission"]["omissions"][0]["utf8_bytes"] = (
                    999999
                )
            elif defect == "passed":
                value["report"]["assessment"]["outcome"] = "passed"
            elif defect == "missing_scope":
                del value["review_scope"]
            else:
                del value["report"]["coverage"]["media_omission"]
            if defect in {"segment_extra", "byte_count"}:
                value["report"]["coverage"] = copy.deepcopy(value["coverage"])
            record, exported, _raw = stored_review(value)
            with (
                self.subTest(defect=defect),
                backend([value, record, exported]) as (client, _requests),
            ):
                with self.assertRaises(ProviderError):
                    client.evaluate(trace_id, idempotency_key="synthetic-invalid-01")
                with self.assertRaises(ProviderError):
                    client.request(
                        "reviews.get", {"id": record["id"]}, accept_media_omission=True
                    )
                with self.assertRaises(ProviderError):
                    client.export("reviews", record["id"])

    def test_historical_common_versions_and_future_rejection(self):
        for minor in range(9):
            source = {
                "schema_version": f"ATIF-v1.{minor}",
                "session_id": "",
                "agent": {"name": "Synthetic", "version": "1"},
                "steps": [{"step_id": 17, "source": "user", "message": "Recorded."}],
            }
            before = copy.deepcopy(source)
            bundle = prepare_atif(profile()["objective"], source)
            self.assertEqual(source, before)
            self.assertEqual(
                bundle["events"][0]["record"]["schema_version"],
                source["schema_version"],
            )
            self.assertEqual(bundle["events"][0]["record"]["session_id"], "")
            self.assertEqual(
                bundle["events"][0]["trajectory_id_origin"], "source_pointer_sha256"
            )
            if minor < 7:
                source.pop("session_id")
                with self.assertRaises(ValidationError):
                    prepare_atif(profile()["objective"], source)
        source["schema_version"] = "ATIF-v1.9"
        with self.assertRaises(ValidationError):
            prepare_atif(profile()["objective"], source)

    def source(self):
        return json.loads((FIXTURES / "atif.json").read_text(encoding="utf-8"))

    def test_local_atif_preserves_original_coordinates_and_large_integers(self):
        original = self.source()
        before = copy.deepcopy(original)
        bundle = prepare_atif(profile()["objective"], original)
        self.assertEqual(original, before)
        self.assertEqual(
            bundle["events"][0]["record"]["extra"]["source_time_ns"],
            1789783050660927701,
        )
        self.assertEqual(bundle["events"][5]["trajectory_id"], "child-a")
        self.assertTrue(all("source_pointer" in event for event in bundle["events"]))

    def test_atif_common_versions_preserve_optional_identity_states(self):
        for version in ("ATIF-v1.7", "ATIF-v1.8"):
            for explicit_null in (False, True):
                original = self.source()
                original["schema_version"] = version
                for key in ("trajectory_id", "session_id"):
                    if explicit_null:
                        original[key] = None
                    else:
                        del original[key]
                before = copy.deepcopy(original)
                bundle = prepare_atif(profile()["objective"], original)
                self.assertEqual(original, before)
                self.assertEqual(bundle["events"][0]["source_format"], version)
                self.assertTrue(
                    all(
                        event["trajectory_id_origin"] == "source_pointer_sha256"
                        for event in bundle["events"]
                    )
                )
                record = bundle["events"][0]["record"]
                self.assertEqual("session_id" in record, explicit_null)
                if explicit_null:
                    self.assertIsNone(record["session_id"])

    def test_atif_empty_session_metadata_remains_recorded(self):
        for version in ("ATIF-v1.7", "ATIF-v1.8"):
            for session in ("", "   ", "\t\n", None):
                original = self.source()
                original.update(schema_version=version, session_id=session)
                before = copy.deepcopy(original)
                bundle = prepare_atif(profile()["objective"], original)
                self.assertEqual(original, before)
                self.assertEqual(bundle["events"][0]["record"]["session_id"], session)
                self.assertNotIn("trajectory_id_origin", bundle["events"][0])

    def test_one_key_covers_upload_and_explicit_same_key_review_requests(self):
        capture = receipt("traces")
        reviewed = review_payload(capture["id"])
        with backend([capture, reviewed, reviewed]) as (client, requests):
            saved = client.upload_atif(self.source(), profile())
            first = client.evaluate(saved["id"], idempotency_key="synthetic-review-01")
            repeated = client.evaluate(
                saved["id"], idempotency_key="synthetic-review-01"
            )
        self.assertEqual(first, repeated)
        self.assertEqual(len(requests), 3)
        self.assertTrue(all(request["authenticated"] for request in requests))
        self.assertTrue(requests[0]["path"].endswith("/sdk/trajectory/write/"))
        self.assertTrue(
            all(r["path"].endswith("/sdk/trajectory/review/") for r in requests[1:])
        )
        self.assertEqual([r["key"] for r in requests[1:]], ["synthetic-review-01"] * 2)
        self.assertTrue(first["coverage"]["source_delivery_complete"])
        self.assertEqual(
            first["report"]["segments"][0]["unconfirmed_model_output"]["status"],
            "unconfirmed",
        )

    def test_bad_keys_reject_before_any_transport(self):
        with backend([]) as (client, requests), self.assertRaises(ValidationError):
            client.evaluate(receipt("traces")["id"], idempotency_key="bad")
        self.assertEqual(requests, [])

    def test_exact_run_name_on_upload_and_list(self):
        from kuma.trajectory_capture import prepare_submission

        source, rules = self.source(), profile()
        submission = prepare_submission(prepare_atif(rules["objective"], source), rules)
        atif_submission = prepare_submission(
            prepare_atif(
                rules["objective"],
                source,
                sample=rules["name"],
                tools=rules["tools"],
                limitations=rules["limitations"],
            ),
            rules,
        )
        name = "Révision / 東京  A"
        max_name = "é" * 128
        trace = receipt("traces")
        page = {"items": [], "next_cursor": None}
        with backend([trace, trace, trace, page]) as (client, calls):
            client.upload(submission)
            client.upload(submission, run_name=name, idempotency_key="named-import")
            client.upload_atif(source, rules, run_name=max_name)
            client.request("traces.list", {"run_name": name, "limit": 1})
            legacy = {
                "submission": submission,
                "agent_version": None,
                "case_id": None,
                "tags": [],
            }
            self.assertEqual(
                [call["data"] for call in calls],
                [
                    {"action": "traces.import", "data": legacy},
                    {"action": "traces.import", "data": dict(legacy, run_name=name)},
                    {
                        "action": "traces.import",
                        "data": dict(
                            legacy, submission=atif_submission, run_name=max_name
                        ),
                    },
                    {"action": "traces.list", "data": {"run_name": name, "limit": 1}},
                ],
            )
            self.assertEqual(calls[1]["key"], "named-import")
            self.assertTrue(calls[3]["path"].endswith("/sdk/trajectory/read/"))
            for name in ("", " ", " padded", "padded\t", "x" * 129, 42):
                with self.subTest(name=name), self.assertRaises(ValidationError):
                    client.upload(submission, run_name=name)
                with self.subTest(name=name), self.assertRaises(ValidationError):
                    client.request("traces.list", {"run_name": name})
            with self.assertRaises(ValidationError):
                client.request("traces.list", {"run_name": None})
            self.assertEqual(len(calls), 4)

    def test_raw_audit_cannot_claim_to_be_confirmed(self):
        trace_id = receipt("traces")["id"]
        value = review_payload(trace_id)
        value["report"]["segments"][0]["unconfirmed_model_output"]["status"] = (
            "confirmed"
        )
        with backend([value]) as (client, _requests), self.assertRaises(ProviderError):
            client.evaluate(trace_id, idempotency_key="synthetic-review-02")

    def test_export_preserves_original_integer_bytes(self):
        data = b'{"source_time_ns":1789783050660927701}'
        trace_id = "a" * 64 + ".traces." + hashlib.sha256(data).hexdigest()
        import gzip

        export = {
            "schema_version": "kuma.trajectory_export.v1",
            "filename": "traces.json",
            "document_id": trace_id,
            "media_type": "application/json",
            "encoding": "gzip+base64",
            "content": base64.b64encode(gzip.compress(data)).decode(),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        with backend([export]) as (client, _requests):
            self.assertEqual(client.export("traces", trace_id), data)


class ExampleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "examples/review_trajectory.py"
        spec = importlib.util.spec_from_file_location("trajectory_example", path)
        assert spec is not None and spec.loader is not None
        cls.example = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.example)

    def arguments(self, requirements, output, *extra):
        return [
            "--trace",
            str(FIXTURES / "atif.json"),
            "--requirements",
            str(requirements),
            "--output",
            str(output),
            *extra,
        ]

    def test_local_output_and_override_errors_make_zero_http_requests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            requirements = root / "requirements.json"
            requirements.write_text(json.dumps(profile()), encoding="utf-8")
            occupied = root / "occupied.json"
            occupied.write_text("existing data", encoding="utf-8")
            blocked = root / "blocked.json"
            cases = [
                (root / "missing" / "report.json", ()),
                (occupied, ()),
                (root, ()),
                *[
                    (root / "report.json", ("--idempotency-key", key))
                    for key in ["bad", "", "invalid key", "x" * 201, "非ascii请求key"]
                ],
            ]
            with backend([], parent=True) as (parent, requests):
                for output, extra in cases:
                    with (
                        self.subTest(output=output.name, extra=extra),
                        patch.object(
                            self.example, "KumaClient", return_value=parent
                        ) as factory,
                        redirect_stderr(io.StringIO()),
                    ):
                        self.assertEqual(
                            self.example.main(
                                self.arguments(requirements, output, *extra)
                            ),
                            1,
                        )
                        factory.assert_not_called()
                original_open = Path.open

                def deny_target(path, *args, **kwargs):
                    if path == blocked:
                        raise PermissionError("Synthetic filesystem admission failure")
                    return original_open(path, *args, **kwargs)

                with (
                    patch.object(Path, "open", deny_target),
                    patch.object(
                        self.example, "KumaClient", return_value=parent
                    ) as factory,
                    redirect_stderr(io.StringIO()),
                ):
                    self.assertEqual(
                        self.example.main(self.arguments(requirements, blocked)), 1
                    )
                    factory.assert_not_called()
                self.assertEqual(requests, [])
            self.assertEqual(occupied.read_text(encoding="utf-8"), "existing data")
            self.assertFalse(blocked.exists())
            self.assertFalse((root / "report.json").exists())

    def test_failed_review_cleans_empty_reservation_and_same_path_can_recover(self):
        capture = receipt("traces")
        reviewed = review_payload(capture["id"])
        malformed = copy.deepcopy(reviewed)
        malformed["report"]["segments"][0]["unconfirmed_model_output"]["status"] = (
            "confirmed"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            requirements = root / "requirements.json"
            requirements.write_text(json.dumps(profile()), encoding="utf-8")
            output = root / "report.json"
            with (
                backend([capture, malformed, capture, reviewed], parent=True) as (
                    parent,
                    requests,
                ),
                patch.object(self.example, "KumaClient", return_value=parent),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                args = self.arguments(
                    requirements, output, "--idempotency-key", "synthetic-recover-01"
                )
                self.assertEqual(self.example.main(args), 1)
                self.assertFalse(output.exists())
                self.assertEqual(self.example.main(args), 0)
                self.assertEqual(requests[1]["key"], requests[3]["key"])
                self.assertEqual(requests[1]["key"], "synthetic-recover-01")
            self.assertEqual(json.loads(output.read_text(encoding="utf-8")), reviewed)

    def test_failure_retains_partial_or_replaced_output_and_handles_removed_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "report.json"
            with (
                self.assertRaisesRegex(ValueError, "interrupted"),
                self.example.new_report(output) as stream,
            ):
                stream.write("partial result")
                raise ValueError("interrupted")
            self.assertEqual(output.read_text(encoding="utf-8"), "partial result")
            output.unlink()
            replacement = root / "replacement.json"
            replacement.write_text("", encoding="utf-8")
            with (
                self.assertRaisesRegex(ValueError, "interrupted"),
                self.example.new_report(output) as stream,
            ):
                stream.close()
                os.replace(replacement, output)
                raise ValueError("interrupted")
            self.assertTrue(output.exists())
            self.assertEqual(output.read_bytes(), b"")
            output.unlink()
            with (
                self.assertRaisesRegex(ValueError, "interrupted"),
                self.example.new_report(output) as stream,
            ):
                stream.close()
                output.unlink()
                raise ValueError("interrupted")
            self.assertFalse(output.exists())

    def test_template_and_invalid_requirements_never_construct_a_network_client(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "requirements.json"
            with (
                patch.object(self.example, "KumaClient") as factory,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(
                    self.example.main(
                        ["--write-requirements-template", str(destination)]
                    ),
                    0,
                )
                self.assertEqual(
                    json.loads(destination.read_text(encoding="utf-8")),
                    requirements_template(),
                )
                with redirect_stderr(io.StringIO()):
                    result = self.example.main(
                        [
                            "--trace",
                            str(FIXTURES / "atif.json"),
                            "--requirements",
                            str(destination),
                            "--output",
                            str(Path(directory) / "review.json"),
                        ]
                    )
                self.assertEqual(result, 1)
                factory.assert_not_called()

    def test_runnable_example_uses_real_sdk_and_reuses_its_automatic_request_key(self):
        capture = receipt("traces")
        reviewed = review_payload(capture["id"])
        with tempfile.TemporaryDirectory() as directory:
            requirements = Path(directory) / "requirements.json"
            requirements.write_text(json.dumps(profile()), encoding="utf-8")
            with (
                backend([capture, reviewed, capture, reviewed], parent=True) as (
                    parent,
                    requests,
                ),
                patch.object(self.example, "KumaClient", return_value=parent),
                redirect_stdout(io.StringIO()),
            ):
                reports = []
                for index in range(2):
                    target = Path(directory) / f"review-{index}.json"
                    result = self.example.main(
                        [
                            "--trace",
                            str(FIXTURES / "atif.json"),
                            "--requirements",
                            str(requirements),
                            "--output",
                            str(target),
                        ]
                    )
                    self.assertEqual(result, 0)
                    reports.append(json.loads(target.read_text(encoding="utf-8")))
            self.assertEqual(reports[0], reports[1])
            self.assertEqual(requests[1]["key"], requests[3]["key"])
            self.assertTrue(all(request["authenticated"] for request in requests))


class BatchExperimentTests(unittest.TestCase):
    """Exercise serial batches through real SDK serialization and a synthetic transport."""

    def client(self, count, *, failures=(), cancel=None, reject_read=False):
        from kuma.transport.backend import _RemoteError

        traces = [receipt("traces", {"index": i})["id"] for i in range(count)]
        payload = {"name": "batch", "trace_ids": traces}
        dataset = {**receipt("datasets", payload), "payload": payload}
        calls, cache = [], {}

        def transport(method, url, headers, body, timeout):
            command = json.loads(body)
            calls.append((command, headers.get("Idempotency-Key")))
            action, data = command["action"], command["data"]
            if action == "datasets.get":
                if reject_read:
                    raise _RemoteError(400, {"code": "invalid_request"})
                result = dataset
            elif action == "reviews.run":
                index = traces.index(data["trace_id"])
                if index == cancel:
                    raise KeyboardInterrupt()
                if index in failures:
                    raise _RemoteError(503, {"code": "service_busy"})
                key = headers["Idempotency-Key"]
                encoded = json.dumps(command, sort_keys=True)
                if key in cache:
                    self.assertEqual(cache[key][0], encoded)
                else:
                    cache[key] = (encoded, review_payload(data["trace_id"]))
                result = cache[key][1]
            else:
                self.assertEqual(action, "experiments.create")
                result = receipt("experiments", data)
            return {"schema_version": "kuma.trajectory_workspace.v1", "result": result}

        client = KumaClient(
            api_key="dfx_synthetic-batch-only", transport=transport
        ).trajectory()
        return client, dataset["id"], traces, calls, cache

    def test_boundaries_and_exact_child_keys_replay(self):
        for count in (1, 50, 51, 100):
            with self.subTest(count=count):
                client, dataset, traces, calls, cache = self.client(count)
                first = client.run_experiment(
                    "batch", dataset, idempotency_key="batch-fixed-01"
                )
                review_calls = [c for c in calls if c[0]["action"] == "reviews.run"]
                self.assertEqual(
                    [c[0]["data"]["trace_id"] for c in review_calls], traces
                )
                self.assertEqual(len(review_calls), count)
                expected = []
                for trace in traces:
                    seed = {
                        "name": "batch",
                        "dataset_id": dataset,
                        "trace_id": trace,
                        "key": "batch-fixed-01",
                        "limits": None,
                        "accept_media_omission": True,
                    }
                    expected.append(
                        "experiment-"
                        + hashlib.sha256(
                            json.dumps(seed, sort_keys=True, ensure_ascii=True).encode()
                        ).hexdigest()
                    )
                self.assertEqual([c[1] for c in review_calls], expected)
                self.assertEqual(len(set(expected)), count)
                again = client.run_experiment(
                    "batch", dataset, idempotency_key="batch-fixed-01"
                )
                self.assertEqual(first, again)
                self.assertEqual(
                    len(cache), count
                )  # Synthetic logical executions, not fees.
                self.assertEqual(len(calls), 2 * (count + 2))

    def test_101_and_empty_start_zero_reviews(self):
        for count in (0, 101):
            client, dataset, _, calls, _ = self.client(count)
            with self.assertRaises(ProviderError):
                client.run_experiment(
                    "batch", dataset, idempotency_key="batch-fixed-01"
                )
            self.assertEqual([c[0]["action"] for c in calls], ["datasets.get"])

    def test_failure_retention_no_hidden_retry_and_all_failed_wrapper(self):
        for failures in ((0, 49, 99), tuple(range(100))):
            client, dataset, traces, calls, cache = self.client(100, failures=failures)
            result = client.run_experiment(
                "batch", dataset, idempotency_key="batch-fixed-01"
            )
            self.assertEqual(
                [e["trace_id"] for e in result["errors"]], [traces[i] for i in failures]
            )
            self.assertTrue(
                all(set(e) == {"trace_id", "code"} for e in result["errors"])
            )
            self.assertEqual(len(result["reviews"]), 100 - len(failures))
            self.assertEqual(len(cache), 100 - len(failures))
            self.assertEqual(
                len([c for c in calls if c[0]["action"] == "reviews.run"]), 100
            )
            if len(failures) == 100:
                self.assertIsNone(result["experiment"])
                self.assertEqual(len(calls), 101)
            else:
                self.assertEqual(
                    calls[-1][0]["data"]["review_ids"],
                    [r["id"] for r in result["reviews"]],
                )

    def test_cancellation_and_old_server_read_failure_propagate(self):
        from kuma.errors import KumaError

        client, dataset, _, calls, cache = self.client(100, cancel=3)
        with self.assertRaises(KeyboardInterrupt):
            client.run_experiment("batch", dataset, idempotency_key="batch-fixed-01")
        self.assertEqual(len(cache), 3)
        self.assertEqual(len(calls), 5)
        self.assertEqual(calls[-1][0]["action"], "reviews.run")
        client, dataset, _, calls, _ = self.client(100, reject_read=True)
        with self.assertRaises(KumaError):
            client.run_experiment("batch", dataset, idempotency_key="batch-fixed-01")
        self.assertEqual([c[0]["action"] for c in calls], ["datasets.get"])


class StorageProgressTests(unittest.TestCase):
    """Exercise optional recovery and closed storage metadata without instrumentation."""

    def test_durable_callback_failure_recovers_by_get_without_another_review(self):
        trace = receipt("traces")["id"]
        payload = {"name": "recovery", "trace_ids": [trace]}
        dataset = {**receipt("datasets", payload), "payload": payload}
        reviewed = review_payload(trace)
        stored, _, _ = stored_review(reviewed)
        with (
            tempfile.TemporaryDirectory() as directory,
            backend([dataset, reviewed, dataset, stored, receipt("experiments")]) as (
                client,
                calls,
            ),
        ):
            path = Path(directory).resolve() / "progress.json"

            def notify(value):
                if value["items"][0]["state"] == "completed":
                    raise RuntimeError("synthetic callback failure")

            with self.assertRaises(ProviderError) as raised:
                client.run_experiment(
                    "recovery",
                    dataset["id"],
                    idempotency_key="progress-public-one",
                    progress_path=path,
                    on_progress=notify,
                )
            self.assertEqual(
                raised.exception.code, "experiment_progress_callback_failed"
            )
            self.assertIsNone(raised.exception.__context__)
            state = json.loads(path.read_text())
            self.assertEqual(state["items"][0]["review_id"], reviewed["id"])
            self.assertNotIn("report", path.read_text())
            result = client.run_experiment(
                "recovery",
                dataset["id"],
                idempotency_key="progress-public-one",
                progress_path=path,
            )
            self.assertEqual(result["reviews"][0]["id"], reviewed["id"])
            self.assertEqual(
                [c["data"]["action"] for c in calls],
                [
                    "datasets.get",
                    "reviews.run",
                    "datasets.get",
                    "reviews.get",
                    "experiments.create",
                ],
            )

    def test_unknown_outcome_uses_original_key_and_refuses_attempt_rollover(self):
        trace = receipt("traces")["id"]
        body = {"name": "uncertain", "trace_ids": [trace]}
        dataset = {**receipt("datasets", body), "payload": body}
        keys = []

        def transport(method, url, headers, encoded, timeout):
            request = json.loads(encoded)
            action = request["action"]
            if action == "datasets.get":
                result = dataset
            elif action == "reviews.run":
                keys.append(headers["Idempotency-Key"])
                if len(keys) == 1:
                    raise KeyboardInterrupt()
                result = review_payload(trace)
            else:
                self.assertEqual(action, "experiments.create")
                result = receipt("experiments")
            return {"schema_version": "kuma.trajectory_workspace.v1", "result": result}

        client = KumaClient(
            api_key="dfx_synthetic-progress", transport=transport
        ).trajectory()
        with tempfile.TemporaryDirectory() as directory:
            options = {
                "idempotency_key": "public-recovery-01",
                "progress_path": Path(directory).resolve() / "progress.json",
            }
            with self.assertRaises(KeyboardInterrupt):
                client.run_experiment("uncertain", dataset["id"], **options)
            with self.assertRaises(ProviderError):
                client.run_experiment(
                    "uncertain",
                    dataset["id"],
                    retry_failed={trace: "new-attempt-01"},
                    **options,
                )
            client.run_experiment("uncertain", dataset["id"], **options)
            self.assertEqual(len(keys), 2)
            self.assertEqual(keys[0], keys[1])

    def test_owner_storage_read_write_routes_and_closed_acknowledgment(self):
        kinds = [
            "requirements",
            "traces",
            "reviews",
            "datasets",
            "feedback",
            "experiments",
            "reports",
        ]
        usage = {
            "schema_version": "kuma.workspace_usage.v1",
            "documents": 0,
            "bytes": 0,
            "limits": {"documents": 1000, "bytes": 16777216},
            "remaining": {"documents": 1000, "bytes": 16777216},
            "by_kind": [{"kind": kind, "documents": 0, "bytes": 0} for kind in kinds],
            "admission": "minimum_bound_not_reserved",
        }
        trace = receipt("traces")
        data = {"kind": "traces", "id": trace["id"]}
        preview = {
            **data,
            "schema_version": "kuma.artifact_delete_preview.v1",
            "exists": False,
            "content_sha256": None,
            "reclaimable_bytes": 0,
            "dependents": [{"kind": kind, "count": 0} for kind in kinds],
            "effects": ["cached_operation_results_retained"],
            "dependency_scan_complete": False,
        }
        ack = {**data, "deleted": False}
        with backend([usage, preview, ack, {**ack, "future": True}]) as (client, calls):
            self.assertEqual(client.request("workspace.usage", {}), usage)
            self.assertEqual(client.request("artifacts.delete_preview", data), preview)
            deletion = {**data, "expected_content_sha256": trace["content_sha256"]}
            self.assertEqual(client.request("artifacts.delete", deletion), ack)
            with self.assertRaises(ProviderError):
                client.request("artifacts.delete", deletion)
            with self.assertRaises(ValidationError):
                client.request("workspace.usage", {"owner": "untrusted"})
            self.assertEqual(len(calls), 4)
            self.assertEqual(
                [call["path"].rsplit("/", 2)[1] for call in calls],
                ["read", "read", "write", "write"],
            )

    def test_optional_identity_metadata_is_hash_bound_not_an_open_extension(self):
        trace = receipt("traces")
        reviewed = review_payload(trace["id"])
        reviewed["summary"]["agent_identity"] = {
            "schema_version": "kuma.review_agent_identity.v1",
            "status": "available",
            "source": "recorded_atif_root",
            "source_pointer": "/agent",
            "agent_declaration_sha256": "e" * 64,
            "trace_content_sha256": trace["content_sha256"],
            "review_content_sha256": reviewed["content_sha256"],
        }
        malformed = copy.deepcopy(reviewed)
        malformed["summary"]["agent_identity"]["future"] = True
        with backend([reviewed, malformed]) as (client, _):
            self.assertEqual(
                client.evaluate(trace["id"], idempotency_key="identity-public-01")[
                    "id"
                ],
                reviewed["id"],
            )
            with self.assertRaises(ProviderError):
                client.evaluate(trace["id"], idempotency_key="identity-public-02")


if __name__ == "__main__":
    unittest.main(verbosity=2)
