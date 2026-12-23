"""Offline installed-package review conformance using synthetic loopback HTTP.

The service is a protocol substitute, not a model-quality or accounting test.
No real account, grant, provider, or production endpoint is used.
"""

import copy
import hashlib
import importlib
import io
import json
import os
import socket
import tempfile
import threading
import unittest
import warnings
from contextlib import redirect_stderr, redirect_stdout, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

os.environ["KUMA_DISABLE_UPDATE_CHECK"] = "1"

from kuma import KumaClient, judge_capture
from kuma.capture import _judge_options, _review_inputs
from kuma.capture_cli import _limits, cmd_capture_judge
from kuma.capture_store import capture_directory, load_capture, save_capture
from kuma.cli import build_parser, main
from kuma.errors import KumaTimeoutError, ProviderError, ValidationError
from kuma.trajectory_l1 import review_payload
from kuma.trajectory_l1_coverage import DEFAULT_LIMITS

OPERATION = "01234567-89ab-cdef-0123-456789abcdef"
FIXTURES = Path(__file__).parent / "fixtures" / "trajectory"


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def payload():
    return fixture("review.v5.json")


def receipt(kind, value=None):
    raw = json.dumps(
        value or {},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    digest = hashlib.sha256(raw).hexdigest()
    return {
        "id": "a" * 64 + "." + kind + "." + digest,
        "kind": kind,
        "content_sha256": digest,
        "summary": {"name": "Synthetic protocol"},
    }


def flat(value, *, raw=False):
    value = copy.deepcopy(value)
    summary = {
        key: value[key] for key in ("execution_sha256", "trace_id", "review_status")
    }
    if raw:
        summary["content_privacy"] = value["content_privacy"] = "raw"
    return {**receipt("reviews", value), "summary": summary, **value}


def envelope(result):
    return {"schema_version": "kuma.trajectory_workspace.v1", "result": result}


class ReviewHandler(BaseHTTPRequestHandler):
    def send_json(self, status, result):
        body = json.dumps(result).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        with suppress(OSError):
            self.wfile.write(body)

    def start(self):
        case = self.server.case
        case.starts += 1
        if case.mode == "forbidden":
            self.send_json(
                403,
                {
                    "error": {
                        "code": "forbidden",
                        "message": "Permission denied",
                        "retryable": False,
                    }
                },
            )
            return None
        identity = self.headers["Idempotency-Key"]
        if identity not in case.executions:
            case.dispatches += 1
            case.executions[identity] = OPERATION
        if case.mode == "lost-start":
            self.connection.shutdown(2)
            self.connection.close()
            return None
        return {
            "operation_id": case.executions[identity],
            "status": "queued",
            "poll_after_ms": 100,
        }

    def status(self, raw):
        case = self.server.case
        case.statuses += 1
        if case.mode == "running":
            return {"operation_id": OPERATION, "status": "running"}
        value = payload()
        value.update(trace_id=case.last_trace, requirements_sha256=case.rules)
        value["report"]["trace_id"] = case.last_trace
        if case.mode == "wrong-trace":
            value["trace_id"] = value["report"]["trace_id"] = (
                "f" * 64 + ".traces." + "e" * 64
            )
        if case.mode == "wrong-rules":
            value["requirements_sha256"] = "f" * 64
        if case.mode == "stopped":
            value.update(
                review_status="stopped", report=None, reason="review_call_limit"
            )
        if raw:
            value["content_privacy"] = "raw"
        return {
            "operation_id": OPERATION,
            "status": "succeeded",
            "result": flat(value, raw=raw),
        }

    def do_POST(self):
        command = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        case = self.server.case
        case.requests.append((command, dict(self.headers)))
        action, data = command["action"], command["data"]
        if action == "traces.import":
            result = receipt("traces", data)
            case.last_trace = result["id"]
            case.rules = data["submission"]["requirements_sha256"]
        elif action == "reviews.start":
            result = self.start()
            if result is None:
                return
        elif action == "reviews.status":
            result = self.status(command.get("redact_sensitive") is False)
        else:
            case.assertEqual(action, "reviews.run")
            value = {
                "trace_id": case.last_trace,
                "requirements_sha256": case.rules,
                "review_status": "stopped",
                "reason": "model_timeout",
                "attempts": [],
                "report": None,
                "process_labels": None,
                "judge_version": "b" * 64,
                "case_id": None,
                "agent_version": None,
            }
            result = {**receipt("reviews", value), **value}
        self.send_json(202 if action == "reviews.start" else 200, envelope(result))

    def log_message(self, *args):
        pass


class CaptureReviewCompatibilityTests(unittest.TestCase):
    def setUp(self):
        connect = socket.socket.connect

        def loopback_only(sock, address):
            self.assertIsInstance(address, tuple)
            self.assertIn(address[0], ("127.0.0.1", "::1"))
            return connect(sock, address)

        guard = patch("socket.socket.connect", loopback_only)
        guard.start()
        self.addCleanup(guard.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo, self.storage = self.root / "repo", self.root / "saved"
        self.repo.mkdir()
        self.storage.mkdir()
        self.directory = capture_directory(self.repo, self.storage, create=True)
        self.document = fixture("capture.v1.json")
        # This is a newly captured synthetic review fixture, not a replay of
        # any historic paid capture. The archived source fixture stays intact.
        self.document["observation"]["sdk_version"] = "0.11.8"
        save_capture(self.directory, self.document)
        self.identifier = self.document["capture_id"]
        self.requests, self.executions = [], {}
        self.starts = self.statuses = self.dispatches = 0
        self.mode = "completed"
        self.last_trace = None
        self.warn = warnings.catch_warnings()
        self.warn.__enter__()
        warnings.simplefilter("ignore")
        self.addCleanup(self.warn.__exit__, None, None, None)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ReviewHandler)
        self.server.case = self
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.client = KumaClient(
            api_key="dfx_synthetic-key", base_url=self.base, timeout=2
        )

    def close_server(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def judge(self, **kwargs):
        return judge_capture(
            self.identifier,
            repo_path=self.repo,
            storage_path=self.storage,
            client=self.client,
            **kwargs,
        )

    def args(self, *extra):
        return build_parser().parse_args(
            [
                "captures",
                "judge",
                self.identifier,
                "--repo-path",
                str(self.repo),
                "--storage-path",
                str(self.storage),
                "--base-url",
                self.base,
                "--output",
                str(self.root / "review.json"),
                *extra,
            ]
        )

    def test_native_reentry_same_import_key_handle_and_one_simulated_execution(self):
        original = load_capture(
            self.identifier, repo_path=self.repo, storage_path=self.storage
        )[0]
        _, legacy = _review_inputs(original, None, None, accept_media_omission=True)
        first = self.judge(engine="l1")
        first_trace = self.last_trace
        first_key = self.requests[1][1]["Idempotency-Key"]
        second = self.judge(engine="l1", limits=dict(DEFAULT_LIMITS), wait_timeout=1)
        self.assertEqual(first, second)
        self.assertEqual(first_trace, self.last_trace)
        self.assertNotEqual(first_key, legacy)
        self.assertEqual(self.requests[4][1]["Idempotency-Key"], first_key)
        self.assertEqual(self.requests[0][0], self.requests[3][0])
        self.assertEqual((self.starts, self.statuses, self.dispatches), (2, 2, 1))
        self.assertEqual(
            first["report"]["schema_version"], "kuma.quality_agent_report.v5"
        )
        self.assertEqual(len(list(self.directory.glob("review_*.json"))), 1)

    def test_invalid_options_never_load_or_upload(self):
        cases = (
            [{"engine": value} for value in ("future", None, False, [], {})]
            + [
                {"limits": {}},
                {"wait_timeout": 1},
                {"engine": "l1", "limits": []},
                {"engine": "l1", "limits": {"tool_calls": 1}},
                {"engine": "l1", "limits": {"decisions": True}},
                {"engine": "l1", "limits": {"seconds": 601}},
            ]
            + [
                {"engine": "l1", "wait_timeout": value}
                for value in (0, -1, True, float("nan"), float("inf"), "1")
            ]
        )
        for values in cases:
            with (
                self.subTest(values=values),
                patch.object(
                    importlib.import_module("kuma.capture"), "load_capture"
                ) as load,
                self.assertRaises(ValidationError),
            ):
                self.judge(**values)
            load.assert_not_called()
        self.assertEqual(self.requests, [])
        normalized, timeout = _judge_options("l1", {}, None)
        self.assertEqual((normalized, timeout), (DEFAULT_LIMITS, 660))

    def test_timeout_retains_uuid_and_explicit_resume_never_switches_key(self):
        self.mode = "running"
        with self.assertRaises(KumaTimeoutError) as caught:
            self.judge(engine="l1", wait_timeout=0.02)
        self.assertEqual(dict(caught.exception.details), {"operation_id": OPERATION})
        self.assertEqual(self.starts, 1)
        key = self.requests[1][1]["Idempotency-Key"]
        self.mode = "completed"
        self.judge(engine="l1")
        self.assertEqual(self.dispatches, 1)
        self.assertEqual(list(self.executions), [key])

    def test_limits_file_is_bounded_unique_and_safe(self):
        self.assertIsNone(_limits(None))
        file = self.root / "limits.json"
        file.write_text('{"decisions": 2}', encoding="utf-8")
        self.assertEqual(_limits(str(file)), {"decisions": 2})
        for body in (b"x" * 4097, b"\xff", b"[]", b'{"seconds":1,"seconds":2}', b"{"):
            file.write_bytes(body)
            with (
                self.subTest(body=body[:10]),
                self.assertRaises(ValidationError) as caught,
            ):
                _limits(str(file))
            self.assertNotIn(str(file), str(caught.exception))
        with self.assertRaises(ValidationError):
            _limits(str(self.root / "missing"))

    def test_cli_completed_stopped_timeout_and_safe_uuid(self):
        with (
            patch.dict(
                "os.environ",
                {"KUMA_API_KEY": "dfx_synthetic-key", "KUMA_DISABLE_UPDATE_CHECK": "1"},
            ),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(cmd_capture_judge(self.args("--engine", "l1")), 0)
            (self.root / "review.json").unlink()
            self.mode = "stopped"
            self.assertEqual(cmd_capture_judge(self.args("--engine", "l1")), 2)
            (self.root / "review.json").unlink()
            self.mode = "running"
            output = io.StringIO()
            with redirect_stderr(output), self.assertRaises(KumaTimeoutError):
                cmd_capture_judge(self.args("--engine", "l1", "--wait-timeout", "0.02"))
            self.assertEqual(json.loads(output.getvalue()), {"operation_id": OPERATION})
        self.assertEqual(self.dispatches, 1)

    def test_cli_legacy_error_and_bad_uuid_never_echo_untrusted_details(self):
        failure = KumaTimeoutError(
            "Safe timeout", details={"operation_id": "secret not a UUID"}
        )
        output = io.StringIO()
        with (
            patch("kuma.capture_cli._judge", side_effect=failure),
            redirect_stderr(output),
            self.assertRaises(KumaTimeoutError),
        ):
            cmd_capture_judge(self.args())
        self.assertEqual(output.getvalue(), "")
        with (
            patch(
                "kuma.capture_cli._judge",
                side_effect=ValidationError("Safe input error"),
            ),
            redirect_stderr(output),
        ):
            self.assertEqual(
                main(
                    [
                        "captures",
                        "judge",
                        self.identifier,
                        "--output",
                        str(self.root / "other.json"),
                    ]
                ),
                1,
            )

    def test_defensive_trace_binding_and_http_timeout_coordinate(self):
        workspace = Mock()
        trace = receipt("traces")
        workspace.upload.return_value = trace
        workspace.evaluate.return_value = {
            "trace_id": "wrong",
            "requirements_sha256": "x",
        }
        with (
            patch.object(self.client, "trajectory", return_value=workspace),
            self.assertRaises(ProviderError),
        ):
            self.judge()
        workspace.start_review.return_value = {
            "operation_id": OPERATION,
            "poll_after_ms": 100,
        }
        failure = KumaTimeoutError("Safe status HTTP timeout")
        workspace.wait_review.side_effect = failure
        with (
            patch.object(self.client, "trajectory", return_value=workspace),
            self.assertRaises(KumaTimeoutError) as caught,
        ):
            self.judge(engine="l1")
        self.assertIs(caught.exception, failure)
        self.assertEqual(dict(failure.details), {"operation_id": OPERATION})

    def test_facade_cap_trace_and_uuid_share_recovery_without_new_execution(self):
        first = self.client.review(
            self.identifier, repo_path=self.repo, storage_path=self.storage
        )
        trace = self.last_trace
        self.assertEqual(self.client.review(trace), first)
        self.assertEqual(self.client.review(OPERATION, expected_trace_id=trace), first)
        self.assertEqual((self.starts, self.statuses, self.dispatches), (2, 3, 1))
        self.assertEqual(
            self.requests[1][1]["Idempotency-Key"],
            self.requests[3][1]["Idempotency-Key"],
        )
        output = self.root / "facade.json"
        with (
            patch.dict("os.environ", {"KUMA_API_KEY": "dfx_synthetic-key"}),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                main(
                    [
                        "review",
                        OPERATION,
                        "--base-url",
                        self.base,
                        "--output",
                        str(output),
                    ]
                ),
                0,
            )
        self.assertEqual(json.loads(output.read_text(encoding="utf-8")), first)
        self.assertEqual(self.starts, 2)

    def test_native_reader_is_closed_and_legacy_default_is_unchanged(self):
        review_payload(payload())
        for change in ({"review_engine": "future"}, {"private_extra": "not allowed"}):
            value = payload()
            value.update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                review_payload(value)
        value = payload()
        value["report"]["schema_version"] = "kuma.quality_agent_report.v6"
        with self.assertRaises(ValueError):
            review_payload(value)
        result = self.judge()
        self.assertEqual(result["review_status"], "stopped")
        self.assertEqual(self.starts, 0)
        self.assertEqual(
            [item[0]["action"] for item in self.requests],
            ["traces.import", "reviews.run"],
        )


if __name__ == "__main__":
    unittest.main()
