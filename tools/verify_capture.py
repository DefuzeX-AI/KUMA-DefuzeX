"""Installed capture/CLI conformance; optional real framework calls, synthetic external boundaries."""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import warnings
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

os.environ["KUMA_DISABLE_UPDATE_CHECK"] = "1"

from kuma import capture, export_capture, judge_capture, list_captures
from kuma.capture_store import load_capture
from kuma.errors import ConfigurationError, ValidationError
from kuma.trajectory_requirements import requirements_fingerprint

CAPTURE_MODULE = importlib.import_module("kuma.capture")
ROOT = Path(__file__).resolve().parents[1]


def module_file(name, path):
    """Load explicit source-side test/example assets; kuma itself must come from installation."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def cli(*arguments):
    """Execute the installed module in a separate process with a synthetic Kuma credential."""
    environment = dict(
        os.environ,
        KUMA_API_KEY="dfx_synthetic-trajectory-only",
        KUMA_DISABLE_UPDATE_CHECK="1",
    )
    return subprocess.run(
        [sys.executable, "-m", "kuma", "captures", *map(str, arguments)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )


@contextmanager
def workspace_tree():
    """Create sibling workspace/artifact directories without accessing user files."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        repo, store = root / "workspace", root / "storage"
        repo.mkdir()
        store.mkdir()
        yield root, repo, store


def standard_capture(repo, store, *, record_reply=True):
    """Record a real local tool and optionally its synthetic model reply."""
    from opentelemetry.sdk.trace import TracerProvider

    from kuma import tool

    @tool
    def add(a, b):
        """Return the actual local result."""
        return a + b

    provider = TracerProvider(shutdown_on_exit=False)
    try:
        with capture(
            "Add 2 and 3.",
            tracer_provider=provider,
            repo_path=repo,
            storage_path=store,
            auto_upload=False,
        ) as recording:
            total = add(2, 3)
            if record_reply:
                with provider.get_tracer("offline.standard").start_as_current_span(
                    "synthetic model"
                ) as span:
                    span.set_attribute("gen_ai.operation.name", "chat")
                    span.set_attribute("input.value", "Report the recorded sum.")
                    span.set_attribute("output.value", f"The sum is {total}.")
        return recording.capture_id, recording.export()
    finally:
        provider.shutdown()


@contextmanager
def judge_boundary(requirements, *, uncertain=False, stopped=False):
    """Run actual HTTP with recorded synthetic v4 payload; no semantic scoring claim.

    One simulated Judge callback is cached by logical request identity, including
    a first503 uncertain outcome. This checks client recovery identity, not real
    provider billing, whose service contract was accepted separately.
    """
    protocol = module_file(
        "capture_protocol_fixture", ROOT / "tools/verify_trajectory.py"
    )
    trace = protocol.receipt("traces")
    report = protocol.review_payload(trace["id"])
    report["requirements_sha256"] = requirements_fingerprint(requirements)
    if stopped:
        # The accepted stopped envelope retains coverage, with no completed report.
        report.update(review_status="stopped", reason="budget_exhausted", report=None)
    state = {"requests": [], "keys": set(), "callbacks": 0, "uncertain": uncertain}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            """Observe serialized public input and answer only workspace commands."""
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            status = 200
            with lock:
                state["requests"].append(
                    {
                        "body": data,
                        "authenticated": self.headers.get("Authorization")
                        == "Bearer dfx_synthetic-trajectory-only",
                        "key": self.headers.get("Idempotency-Key"),
                    }
                )
                if data["action"] == "traces.import":
                    result = trace
                elif data["action"] == "reviews.run":
                    key = self.headers["Idempotency-Key"]
                    if key not in state["keys"]:
                        state["keys"].add(key)
                        state["callbacks"] += 1
                    result = copy.deepcopy(report)
                    if state["uncertain"]:
                        state["uncertain"], status = False, 503
                else:
                    result, status = {}, 400
            payload = json.dumps(
                {"schema_version": "kuma.trajectory_workspace.v1", "result": result}
            ).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            """Suppress the standard logger; never print credentials or request bodies."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/api/agentdefuze", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class DurableCaptureTests(unittest.TestCase):
    def test_optional_dependencies_absent_remain_local_and_honest(self):
        script = """
import importlib.abc, sys
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'openai','openinference','langchain_core','langgraph','opentelemetry'}:
            raise ModuleNotFoundError('Optional package intentionally absent')
sys.meta_path.insert(0, Block())
from kuma import capture
from kuma.errors import ConfigurationError
try:
    with capture('Inspect.', framework='openai', repo_path=sys.argv[1], storage_path=sys.argv[2]):
        raise AssertionError('unavailable integration entered')
except ConfigurationError:
    pass
with capture('Inspect.', repo_path=sys.argv[1], storage_path=sys.argv[2]) as session:
    pass
assert session.export()['observation']['capture_status']=='failed'
assert session.export()['observation']['spans']==[]
assert session.persistence_status=='saved'
"""
        with workspace_tree() as (_, repo, store):
            result = subprocess.run(
                [sys.executable, "-c", script, str(repo), str(store)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_zero_capture_is_saved_exportable_and_not_judged(self):
        with workspace_tree() as (root, repo, store):
            with capture(
                "Inspect the object.",
                tracer_provider=object(),
                repo_path=repo,
                storage_path=store,
            ) as recorded:
                pass
            self.assertEqual(recorded.persistence_status, "saved")
            document = recorded.export()
            self.assertEqual(document["observation"]["capture_status"], "failed")
            self.assertEqual(document["observation"]["spans"], [])
            self.assertIsNone(document["requirements"]["tools"])
            self.assertFalse((repo / ".kuma").exists())
            result = cli(
                "export",
                recorded.capture_id,
                "--repo-path",
                repo,
                "--storage-path",
                store,
                "--output",
                root / "export.json",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads((root / "export.json").read_text()), document)
            rows = list_captures(repo_path=repo, storage_path=store)
            self.assertEqual(rows[0]["operation_counts"], {})
            with (
                self.assertRaises(ValidationError),
                patch.object(CAPTURE_MODULE, "KumaClient") as factory,
            ):
                judge_capture(recorded.capture_id, repo_path=repo, storage_path=store)
            factory.assert_not_called()

    def test_original_task_redaction_and_exclusive_output(self):
        with workspace_tree() as (root, repo, store):
            secret = "sk-" + "a" * 48
            with capture(
                "Inspect configuration api_key=" + secret,
                tracer_provider=object(),
                repo_path=repo,
                storage_path=store,
            ) as recorded:
                pass
            self.assertIn(secret, json.dumps(recorded.export()))
            self.assertEqual(recorded.export()["content_privacy"], "raw")
            with self.assertRaises(ValidationError):
                recorded.export(redact_sensitive=True)
            output = root / "export.json"
            output.write_text("user data")
            with self.assertRaises(ConfigurationError):
                export_capture(
                    recorded.capture_id, output, repo_path=repo, storage_path=store
                )
            self.assertEqual(output.read_text(), "user data")
            with self.assertRaises(ConfigurationError):
                export_capture(
                    recorded.capture_id,
                    root / "missing" / "out.json",
                    repo_path=repo,
                    storage_path=store,
                )

    def test_original_agent_failure_and_save_failure_remain_distinct(self):
        with workspace_tree() as (_, repo, store):
            failure = RuntimeError("original Agent failure")
            recorded = capture(
                "Inspect the object.",
                tracer_provider=object(),
                repo_path=repo,
                storage_path=store,
            )
            with (
                self.assertRaises(RuntimeError) as raised,
                patch.object(
                    CAPTURE_MODULE,
                    "save_capture",
                    side_effect=OSError("private OS detail"),
                ),
                recorded,
            ):
                raise failure
            self.assertIs(raised.exception, failure)
            self.assertEqual(recorded.persistence_error, "capture_save_failed")
            self.assertEqual(
                recorded.export()["observation"]["execution_status"], "failed"
            )
            with (
                self.assertRaises(ConfigurationError) as error,
                patch.object(
                    CAPTURE_MODULE,
                    "save_capture",
                    side_effect=OSError("private OS detail"),
                ),
                capture(
                    "Inspect.",
                    tracer_provider=object(),
                    repo_path=repo,
                    storage_path=store,
                ),
            ):
                pass
            self.assertNotIn("private OS detail", str(error.exception))
            self.assertIsNone(error.exception.__context__)


@unittest.skipUnless(
    os.environ.get("KUMA_RUN_INSTRUMENTATION_TESTS") == "1",
    "Install and opt in to the exact optional framework matrix",
)
class RealIntegrationTests(unittest.TestCase):
    def test_existing_provider_sampler_exporter_and_instrumentor_are_preserved(self):
        script = """
import importlib.util, sys
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.sampling import ALWAYS_ON, ALWAYS_OFF
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import get_tracer_provider
from openinference.instrumentation.langchain import LangChainInstrumentor
from kuma import capture
spec=importlib.util.spec_from_file_location('calls',sys.argv[1]); calls=importlib.util.module_from_spec(spec);spec.loader.exec_module(calls)
for sampler in [ALWAYS_ON,ALWAYS_OFF]:
    provider=TracerProvider(sampler=sampler,resource=Resource({}),shutdown_on_exit=False)
    exporter=InMemorySpanExporter();provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor=LangChainInstrumentor();instrumentor.instrument(tracer_provider=provider)
    global_before=get_tracer_provider()
    with capture('Add 2 and 3.',framework='langchain',instrumentation_backend='openinference',tracer_provider=provider,repo_path=sys.argv[2],storage_path=sys.argv[3]) as session:
        assert calls.langchain_call()=='5'
    expected=3 if sampler is ALWAYS_ON else 0
    assert len(session.export()['observation']['spans'])==expected
    assert len(exporter.get_finished_spans())==expected
    assert provider.sampler is sampler and get_tracer_provider() is global_before
    assert instrumentor.is_instrumented_by_opentelemetry
    assert session.export()['instrumentation']['status']=='external_binding_unverified'
    assert calls.langchain_call()=='5'
    assert len(exporter.get_finished_spans())==expected*2
    instrumentor.uninstrument();provider.shutdown()
"""
        with workspace_tree() as (_, repo, store):
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    script,
                    str(ROOT / "examples/instrumented_observation.py"),
                    str(repo),
                    str(store),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    @classmethod
    def setUpClass(cls):
        cls.demo = module_file(
            "real_capture_demo", ROOT / "examples/capture_lifecycle.py"
        )

    def run_demo(self, framework, repo, store):
        value = self.demo.run_sample(framework, str(repo), str(store))
        self.assertEqual(value["result"], "5")
        document, _ = load_capture(
            value["capture_id"], repo_path=repo, storage_path=store
        )
        return value["capture_id"], document

    def test_actual_three_frameworks_preserve_model_tool_and_parent_data(self):
        for framework, count in [("openai", 1), ("langchain", 3), ("langgraph", 5)]:
            with (
                self.subTest(framework=framework),
                workspace_tree() as (_, repo, store),
            ):
                _, document = self.run_demo(framework, repo, store)
                observation = document["observation"]
                spans = observation["spans"]
                self.assertEqual(len(spans), count)
                self.assertEqual(document["requirements"]["objective"], "Add 2 and 3.")
                self.assertEqual(observation["execution_status"], "completed")
                if framework == "openai":
                    self.assertEqual(observation["capture_status"], "partial")
                    self.assertIn(
                        "trace_attribute_not_allowlisted", observation["reasons"]
                    )
                else:
                    self.assertEqual(observation["capture_status"], "complete")
                    self.assertEqual(observation["reasons"], [])
                identities = {(span["trace_id"], span["span_id"]) for span in spans}
                for span in spans:
                    if span["parent_span_id"]:
                        self.assertIn(
                            (span["trace_id"], span["parent_span_id"]), identities
                        )
                model = next(span for span in spans if "model_content" in span)
                self.assertIn(
                    "5", json.dumps(model["model_content"]["output"]["value"])
                )
                if framework != "openai":
                    tool = next(
                        span
                        for span in spans
                        if span["attributes"].get("gen_ai.operation.name")
                        == "execute_tool"
                    )
                    self.assertEqual(
                        tool["attributes"]["gen_ai.tool.call.arguments"],
                        {"a": 2, "b": 3},
                    )
                    self.assertEqual(tool["attributes"]["gen_ai.tool.call.result"], 5)

    def test_separate_process_export_judge_uncertain_outcome_and_same_key_recovery(
        self,
    ):
        with workspace_tree() as (root, repo, store):
            from kuma import capture_to_atif
            from kuma._trace_check import _analyze

            identifier, document = self.run_demo("langgraph", repo, store)
            self.assertEqual(_analyze(document, redact_sensitive=False)["exit_code"], 0)
            steps = capture_to_atif(document, redact_sensitive=False)["steps"]
            calls = [call for step in steps for call in step.get("tool_calls", [])]
            results = [
                result
                for step in steps
                for result in step.get("observation", {}).get("results", [])
            ]
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["arguments"], {"a": 2, "b": 3})
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["source_call_id"], calls[0]["tool_call_id"])
            self.assertEqual(results[0]["content"], "5")
            self.assertIn("5", [s["message"] for s in steps if s["source"] == "agent"])

            incomplete_id, incomplete = standard_capture(
                repo, store, record_reply=False
            )
            report = _analyze(incomplete, redact_sensitive=False)
            self.assertEqual(report["exit_code"], 1)
            self.assertIn("reply_unverified", [f["code"] for f in report["findings"]])
            with (
                patch.object(CAPTURE_MODULE, "KumaClient") as factory,
                self.assertRaises(ValidationError),
            ):
                judge_capture(
                    incomplete_id,
                    repo_path=repo,
                    storage_path=store,
                    redact_sensitive=False,
                )
            factory.assert_not_called()
            exported = cli(
                "export",
                identifier,
                "--repo-path",
                repo,
                "--storage-path",
                store,
                "--output",
                root / "capture.json",
            )
            self.assertEqual(exported.returncode, 0, exported.stderr)
            self.assertEqual(json.loads((root / "capture.json").read_text()), document)
            with judge_boundary(document["requirements"], uncertain=True) as (
                url,
                state,
            ):
                args = [
                    "judge",
                    identifier,
                    "--no-redact-sensitive",
                    "--repo-path",
                    repo,
                    "--storage-path",
                    store,
                    "--base-url",
                    url,
                ]
                failed = cli(*args, "--output", root / "review.json")
                self.assertEqual(failed.returncode, 1, failed.stderr)
                self.assertFalse((root / "review.json").exists())
                recovered = cli(*args, "--output", root / "review.json")
                self.assertEqual(recovered.returncode, 0, recovered.stderr)
                repeated = cli(*args, "--output", root / "replay.json")
                self.assertEqual(repeated.returncode, 0, repeated.stderr)
                self.assertEqual(state["callbacks"], 1)
                requests = state["requests"]
                keys = {
                    item["key"]
                    for item in requests
                    if item["body"]["action"] == "reviews.run"
                }
                self.assertEqual(len(keys), 1)
                self.assertTrue(all(item["authenticated"] for item in requests))
                submitted = requests[0]["body"]["data"]["submission"]
                self.assertEqual(submitted["requirements"]["objective"], "Add 2 and 3.")
                from kuma._trace_admission import partition_source

                source = partition_source(
                    submitted["bundle"]["events"], redact_sensitive=False
                )
                tool = next(
                    result["extra"]["kuma"]["source_span"]
                    for step in source["steps"]
                    for result in step.get("observation", {}).get("results", [])
                )
                self.assertEqual(tool["attributes"]["gen_ai.tool.call.result"], 5)
                before = len(requests)
                for extra, output in [
                    (["--idempotency-key", "bad"], root / "bad.json"),
                    ([], root / "missing" / "report.json"),
                    ([], root / "review.json"),
                ]:
                    result = cli(*args, *extra, "--output", output)
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(len(requests), before)
            self.assertEqual(
                (root / "review.json").read_bytes(), (root / "replay.json").read_bytes()
            )
            self.assertTrue(list((store / ".kuma/captures").glob("review_*.json")))

    def test_concurrent_normal_tools_are_isolated_without_reinstrumenting(self):
        with workspace_tree() as (_, repo, store):
            # Initialize the process hook once; concurrent sessions reuse it.
            self.run_demo("langchain", repo, store)
            with (
                patch(
                    "socket.socket.connect",
                    side_effect=AssertionError("Model network forbidden"),
                ),
                ThreadPoolExecutor(max_workers=2) as executor,
            ):
                values = list(
                    executor.map(
                        lambda _: self.run_demo("langchain", repo, store), range(2)
                    )
                )
            self.assertNotEqual(values[0][0], values[1][0])
            for _, document in values:
                self.assertEqual(len(document["observation"]["spans"]), 3)
            first = {span["span_id"] for span in values[0][1]["observation"]["spans"]}
            second = {span["span_id"] for span in values[1][1]["observation"]["spans"]}
            self.assertTrue(first.isdisjoint(second))

    def test_real_tool_secrets_and_error_remain_redacted_without_losing_agent_failure(
        self,
    ):
        from langchain_core.tools import tool

        from kuma.mask import MaskSpansResult, SpanPatch

        secret = "sk-" + "a" * 48

        def selected_mask(*, params):
            return MaskSpansResult(
                {
                    key: SpanPatch(
                        set_attributes={
                            name: {"ordinary": "safe", "api_key": "[user-masked]"}
                            for name in (
                                "gen_ai.tool.call.arguments",
                                "gen_ai.tool.call.result",
                            )
                            if name in span.attributes
                        }
                    )
                    for key, span in params.spans.items()
                }
            )

        @tool
        def inspect_config(value: dict) -> dict:
            """Return the supplied synthetic configuration locally."""
            return value

        @tool
        def failing_tool() -> str:
            """Raise a synthetic credential-bearing error to verify capture does not echo it."""
            raise ValueError("api_key=" + secret)

        with workspace_tree() as (_, repo, store):
            with capture(
                "Inspect the configuration.",
                framework="langchain",
                instrumentation_backend="openinference",
                repo_path=repo,
                storage_path=store,
                mask_spans=selected_mask,
            ) as recorded:
                inspect_config.invoke(
                    {"value": {"api_key": secret, "ordinary": "safe"}}
                )
            document = recorded.export()
            self.assertNotIn(secret, json.dumps(document))
            self.assertIn("safe", json.dumps(document))
            with (
                self.assertRaises(ValueError),
                capture(
                    "Inspect the configuration.",
                    framework="langchain",
                    instrumentation_backend="openinference",
                    repo_path=repo,
                    storage_path=store,
                ) as failed,
            ):
                failing_tool.invoke({})
            self.assertEqual(
                failed.export()["observation"]["execution_status"], "failed"
            )
            self.assertEqual(
                failed.export()["observation"]["spans"][0]["status"], "error"
            )
            self.assertNotIn(secret, json.dumps(failed.export()))

    def test_small_capture_budget_exposes_real_omission(self):
        from kuma.evidence.trace import TraceEvidenceLimits

        calls = module_file(
            "capture_budget_calls", ROOT / "examples/instrumented_observation.py"
        )
        with workspace_tree() as (_, repo, store):
            with capture(
                "Add 2 and 3.",
                framework="langgraph",
                instrumentation_backend="openinference",
                repo_path=repo,
                storage_path=store,
                limits=TraceEvidenceLimits(max_spans=1),
            ) as recorded:
                self.assertEqual(calls.langgraph_call(), "5")
            observation = recorded.export()["observation"]
            self.assertNotEqual(observation["capture_status"], "complete")
            self.assertTrue(observation["truncated"])
            self.assertIn("trace_span_limit", observation["reasons"])
            self.assertGreater(observation["capture_summary"]["dropped_spans"], 0)

    def test_parent_outside_window_keeps_spans_as_partial_topology(
        self,
    ):
        from kuma.capture_instrumentation import prepare_instrumentation

        calls = module_file(
            "capture_context_calls", ROOT / "examples/instrumented_observation.py"
        )
        provider, _ = prepare_instrumentation("langchain", None, "openinference")
        with (
            workspace_tree() as (_, repo, store),
            provider.get_tracer("external-context-test").start_as_current_span(
                "existing-request"
            ),
        ):
            with capture(
                "Add 2 and 3.",
                framework="langchain",
                instrumentation_backend="openinference",
                repo_path=repo,
                storage_path=store,
            ) as recorded:
                self.assertEqual(calls.langchain_call(), "5")
            observation = recorded.export()["observation"]
            # The enclosing request span started before the capture window. Its
            # children are kept (previously the whole subtree was discarded) and
            # the gap is reported, so the capture is partial, never complete.
            self.assertEqual(observation["capture_status"], "partial")
            self.assertNotEqual(observation["spans"], [])
            self.assertIn("trace_topology_partial", observation["reasons"])
            identities = {s["span_id"] for s in observation["spans"]}
            self.assertTrue(
                any(
                    s["parent_span_id"] is not None
                    and s["parent_span_id"] not in identities
                    for s in observation["spans"]
                )
            )


class BrowserUploadTests(unittest.TestCase):
    """Installed login and upload use real local JSON HTTP, never a real account/vault."""

    def setUp(self):
        self.auth = importlib.import_module("kuma.login")
        self.storage = importlib.import_module("kuma._login_store")
        self.wire = importlib.import_module("kuma._login_wire")
        self.upload = importlib.import_module("kuma._capture_upload")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo, self.saved = self.root / "repo", self.root / "saved"
        self.repo.mkdir()
        self.saved.mkdir()
        self.key = "dfx_offline-browser-key"
        self.grant = "bccf05df-b772-4719-9a2e-4f7b6b09b258"
        self.secrets, self.calls, self.receipts = {}, [], []
        self.challenge = None
        self.started, self.release = threading.Event(), threading.Event()
        self.block = False
        owner = self

        class Vault:
            def get_password(self, service, name):
                return owner.secrets.get((service, name))

            def set_password(self, service, name, value):
                owner.secrets[service, name] = value

            def delete_password(self, service, name):
                owner.secrets.pop((service, name), None)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                owner.calls.append(
                    (self.path, body, self.headers.get("Idempotency-Key"))
                )
                status, response = owner.respond(self.path, body)
                encoded = json.dumps(response).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        contexts.enter_context(
            patch.dict(
                os.environ,
                {"KUMA_CONFIG_HOME": str(self.root / "config"), "KUMA_API_KEY": ""},
            )
        )
        contexts.enter_context(
            patch.object(self.storage, "vault", return_value=Vault())
        )
        for module in (self.storage, self.wire, self.upload):
            contexts.enter_context(patch.object(module, "API_BASE", self.base))

    def respond(self, path, body):
        """Provide frozen synthetic grant/import results through an actual HTTP server."""
        if path.endswith("/start/"):
            self.challenge = body["code_challenge"]
            return 201, dict(
                grant_id=self.grant,
                user_code="ABCDEFGHJK",
                verification_uri=self.wire.VERIFY_URL,
                expires_in=600,
                interval=5,
                content_policy="user_rules_v1",
            )
        if path.endswith(("/exchange/", "/ack/")):
            digest = (
                base64.urlsafe_b64encode(
                    hashlib.sha256(body["code_verifier"].encode()).digest()
                )
                .decode()
                .rstrip("=")
            )
            self.assertEqual(digest, self.challenge)
        if path.endswith("/exchange/"):
            now = datetime.now(timezone.utc)
            return 200, dict(
                status="issued",
                grant_id=self.grant,
                api_key=self.key,
                key_id="offline-key",
                account_id="123",
                api_base_url=self.base,
                scopes=self.wire.SCOPES,
                auto_upload=True,
                content_policy="user_rules_v1",
                expires_at=(now + timedelta(days=15)).isoformat(),
                delivery_expires_at=(now + timedelta(seconds=120)).isoformat(),
            )
        if path.endswith("/ack/"):
            self.assertEqual(
                self.storage.LoginStore(pending=True).load()["state"], "delivered"
            )
            self.assertEqual(body["content_policy"], "user_rules_v1")
            return 200, {"status": "acknowledged", "content_policy": "user_rules_v1"}
        if path.endswith("/logout/"):
            return 200, {"status": "revoked"}
        self.assertEqual(body["action"], "traces.import")
        self.assertTrue(list(self.saved.rglob("*.upload.json")))
        self.started.set()
        if self.block:
            self.assertTrue(self.release.wait(5))
        digest = hashlib.sha256(
            json.dumps(
                body["data"], sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode()
        ).hexdigest()
        result = dict(
            id="a" * 64 + ".traces." + digest,
            kind="traces",
            content_sha256=digest,
            summary={},
        )
        self.receipts.append(result)
        return 200, {"schema_version": "kuma.trajectory_workspace.v1", "result": result}

    def test_login_local_reuse_and_logout_over_real_http(self):
        # Hosted Windows may differ from developer machines. Keep the real
        # protection checks; disclose only fixed stages and identity equality.
        permissions = importlib.import_module("kuma._login_permissions")
        directories = importlib.import_module("kuma.repository._case_file_directory")
        diagnostics = {}

        def tracked(stage, function):
            def invoke(*args, **kwargs):
                try:
                    return function(*args, **kwargs)
                except (OSError, ValueError, RuntimeError):
                    diagnostics["failed_stage"] = stage
                    if stage == "check_private" and os.name == "nt":
                        try:
                            owner, current, entries = permissions._windows_security(
                                args[0]
                            )
                            diagnostics["owner_equals_current"] = owner == current
                            diagnostics["security_read_succeeded"] = True
                            diagnostics["other_principal_write"] = any(
                                kind == 0
                                and bool(
                                    mask & (0x10000000 | 0x40000000 | 0xD0000 | 0x156)
                                )
                                and sid not in {current, "S-1-5-18", "S-1-3-4"}
                                for kind, mask, sid in entries
                            )
                        except (OSError, ValueError, RuntimeError):
                            diagnostics["security_read_succeeded"] = False
                    raise

            return invoke

        with ExitStack() as checks:
            for module, name in (
                (self.storage, "_windows_private"),
                (self.storage, "check_private"),
                (directories, "_windows_pin"),
            ):
                checks.enter_context(
                    patch.object(module, name, tracked(name, getattr(module, name)))
                )
            try:
                result = self.auth.login(open_browser=False)
            except Exception:
                raise AssertionError(
                    "Synthetic login failed: " + json.dumps(diagnostics)
                ) from None
        self.assertEqual(result["account_id"], "123")
        self.assertEqual(self.auth.login(open_browser=False), result)
        self.assertEqual(len(self.calls), 3)
        for file in self.root.rglob("*.json"):
            self.assertNotIn(self.key, file.read_text(encoding="utf-8"))
        self.assertTrue(self.auth.logout()["server_revoked"])
        self.assertFalse(self.secrets)

    @unittest.skipUnless(
        os.environ.get("KUMA_RUN_INSTRUMENTATION_TESTS") == "1",
        "Optional OTel capture matrix",
    )
    def test_explicit_persist_modes_with_real_consent_and_wrapper(self):
        from opentelemetry.sdk.trace import TracerProvider

        from kuma.openai import OpenAI

        self.auth.login(open_browser=False)
        provider = TracerProvider()
        self.addCleanup(provider.shutdown)
        client = OpenAI(api_key="synthetic-provider-key")
        self.addCleanup(client.close)
        for env, mode, auto in (
            ("local", "upload_or_local", True),
            ("upload_or_local", "local", True),
            ("upload_or_local", "upload_or_local", False),
            ("upload_or_local", "upload_or_local", True),
        ):
            with patch.dict(os.environ, {"KUMA_CAPTURE_PERSIST": env}):
                with (
                    client.capture(
                        "Synthetic task",
                        instrumentation_backend="openinference",
                        tracer_provider=provider,
                        repo_path=self.repo,
                        storage_path=self.saved,
                        persist=mode,
                        auto_upload=auto,
                    ) as session,
                    provider.get_tracer("offline.persist").start_as_current_span(
                        "model"
                    ) as span,
                ):
                    span.set_attribute("gen_ai.operation.name", "chat")
                    span.set_attribute("input.value", "Input")
                    span.set_attribute("output.value", "Output")
                self.assertEqual(session.persistence_status, "saved")
                expected = (
                    "uploaded"
                    if env == mode == "upload_or_local" and auto
                    else "disabled"
                )
                self.assertEqual(session.upload_status, expected)
        self.assertEqual(len(self.receipts), 1)

    @unittest.skipUnless(
        os.environ.get("KUMA_RUN_INSTRUMENTATION_TESTS") == "1",
        "Optional OTel capture matrix",
    )
    def test_capture_upload_recovery_cli_and_async_cancellation(self):
        from argparse import Namespace

        from opentelemetry.sdk.trace import TracerProvider

        from kuma import upload_capture
        from kuma.capture_cli import cmd_capture_upload

        self.auth.login(open_browser=False)
        provider = TracerProvider()
        self.addCleanup(provider.shutdown)
        tracer = provider.get_tracer("offline.capture")

        def session(**kwargs):
            return capture(
                "Synthetic task",
                tracer_provider=provider,
                repo_path=self.repo,
                storage_path=self.saved,
                **kwargs,
            )

        def emit():
            with tracer.start_as_current_span("model") as span:
                span.set_attribute("gen_ai.operation.name", "chat")
                span.set_attribute("input.value", "Synthetic input")
                span.set_attribute("output.value", "Synthetic output")

        for value in (1, "yes"):
            with self.assertRaises(ValidationError):
                session(auto_upload=value)
        with session() as captured:
            emit()
        self.assertEqual(captured.upload_status, "uploaded")
        recovered = upload_capture(
            captured.capture_id, repo_path=self.repo, storage_path=self.saved
        )
        self.assertEqual(recovered["uploaded_trace_id"], captured.uploaded_trace_id)
        args = Namespace(
            capture_id=captured.capture_id, repo_path=self.repo, storage_path=self.saved
        )
        self.assertEqual(cmd_capture_upload(args), 0)
        self.auth.set_auto_upload(False)
        self.assertEqual(cmd_capture_upload(args), 2)
        self.auth.set_auto_upload(True)
        imports = [call for call in self.calls if call[2]]
        self.assertEqual(len(imports), 3)
        self.assertTrue(all(call[1:] == imports[0][1:] for call in imports))
        self.check_late_cancellation(session, emit)

    def check_late_cancellation(self, session, emit):
        """Keep original Agent failures while in-flight upload cancellation stays unknown."""
        self.block = True
        original = ValueError("Original Agent exception")

        async def exercise(error):
            self.started.clear()
            self.release.clear()
            recorded = session()

            async def task():
                async with recorded:
                    emit()
                    if error:
                        raise original

            pending = asyncio.create_task(task())
            while not self.started.is_set():
                await asyncio.sleep(0.001)
            pending.cancel()
            try:
                with self.assertRaises(ValueError if error else asyncio.CancelledError):
                    await pending
                await recorded.__aexit__(None, None, None)
            finally:
                self.release.set()
            self.assertEqual(recorded.upload_status, "unknown")

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            asyncio.run(exercise(False))
            asyncio.run(exercise(True))


class RunNameConformance(unittest.TestCase):
    """Public source controls for exact persisted labels, without any service."""

    @unittest.skipUnless(
        os.environ.get("KUMA_RUN_INSTRUMENTATION_TESTS") == "1",
        "set KUMA_RUN_INSTRUMENTATION_TESTS=1 for actual local OTel capture",
    )
    def test_named_review_key_and_same_input_replay(self):
        import hashlib
        import warnings

        from opentelemetry.sdk.trace import TracerProvider

        from kuma.capture_store import encoded

        provider = TracerProvider(shutdown_on_exit=False)
        self.addCleanup(provider.shutdown)
        with tempfile.TemporaryDirectory() as directory, warnings.catch_warnings():
            warnings.simplefilter("ignore")
            root = Path(directory).resolve()
            repo, store = root / "workspace", root / "storage"
            repo.mkdir()
            store.mkdir()
            with (
                capture(
                    "Synthetic task",
                    framework="existing",
                    tracer_provider=provider,
                    repo_path=repo,
                    storage_path=store,
                    run_name="named group",
                    auto_upload=False,
                ) as session,
                provider.get_tracer("synthetic.run-name").start_as_current_span(
                    "model",
                    attributes={
                        "gen_ai.operation.name": "chat",
                        "input.value": "Synthetic input",
                        "output.value": "Synthetic result",
                    },
                ),
            ):
                pass
            named = session.export()
            self.assertEqual(len(named["observation"]["spans"]), 1)
            unnamed = copy.deepcopy(named)
            unnamed.pop("run_name")
            original, original_key = CAPTURE_MODULE._review_inputs(
                unnamed, None, None, redact_sensitive=False
            )
            prepared, named_key = CAPTURE_MODULE._review_inputs(
                named, None, None, redact_sensitive=False
            )
            replay, replay_key = CAPTURE_MODULE._review_inputs(
                copy.deepcopy(named), None, None, redact_sensitive=False
            )
            self.assertEqual(prepared, original)
            self.assertEqual(replay, prepared)
            self.assertEqual(replay_key, named_key)
            self.assertNotEqual(named_key, original_key)
            self.assertEqual(
                original_key,
                "capture-"
                + hashlib.sha256(
                    encoded(
                        {
                            "capture_id": named["capture_id"],
                            "submission": original,
                            "redact_sensitive": False,
                        }
                    )
                ).hexdigest(),
            )

    def test_new_name_validation_and_old_unnamed_document(self):
        for value in ("", " ", " group", "group ", "x" * 201, None, True):
            if value is None:
                continue  # None is the supported omission, not a present label.
            with self.subTest(value=value), self.assertRaises(ValidationError):
                capture("Synthetic task", run_name=value, auto_upload=False)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            repo, store = root / "workspace", root / "storage"
            repo.mkdir()
            store.mkdir()
            for label in (None, "group", "测" * 200):
                with capture(
                    "Synthetic task",
                    framework="existing",
                    tracer_provider=object(),
                    repo_path=repo,
                    storage_path=store,
                    run_name=label,
                    persist="local",
                ) as session:
                    pass
                document, _ = load_capture(
                    session.capture_id, repo_path=repo, storage_path=store
                )
                self.assertEqual(document.get("run_name"), label)
                self.assertEqual("run_name" in document, label is not None)
                if label is not None:
                    # Named protected archives must not be mistaken for raw
                    # merely because they contain an optional metadata field.
                    protected = copy.deepcopy(document)
                    protected.pop("content_privacy", None)
                    protected["observation"].pop("content_privacy", None)
                    from kuma.capture_store import validate_capture

                    self.assertEqual(
                        validate_capture(protected, redact_sensitive=True)["run_name"],
                        label,
                    )

    def test_named_decorator_and_nested_name_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            repo, store = root / "workspace", root / "storage"
            repo.mkdir()
            store.mkdir()
            options = dict(
                framework="existing",
                tracer_provider=object(),
                repo_path=repo,
                storage_path=store,
                run_name="group",
                auto_upload=False,
            )

            @capture("Synthetic task", **options)
            def work():
                return 7

            self.assertEqual(work(), 7)
            with capture("Synthetic task", **options):
                self.assertEqual(work(), 7)

                @capture("Synthetic task", run_name="different", auto_upload=False)
                def other():
                    raise AssertionError("Must reject before body")

                with self.assertRaises(ConfigurationError):
                    other()


# Reuse the public budget controls in the existing opt-in capture job, without
# changing its installation, source coverage list or 100% threshold.
ObservationBudgetTests = module_file(
    "observation_budget_checks", ROOT / "tools" / "verify_review_fixes.py"
).ObservationBudgetTests


if __name__ == "__main__":
    unittest.main(verbosity=2)
