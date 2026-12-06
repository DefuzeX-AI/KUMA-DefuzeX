"""Actual OTel finalization proves one masked result and no failed-original fallback."""

import asyncio
import json
import socket
import tempfile
import threading
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanLimits, TracerProvider

from kuma import active_capture, block, capture, capture_to_atif, observe
from kuma.errors import ConfigurationError, ValidationError
from kuma.evidence.trace import TraceEvidenceLimits
from kuma.mask import MaskSpansResult, SpanPatch


class MaskCaptureTests(unittest.TestCase):
    def setUp(self):
        self.provider = TracerProvider(
            resource=Resource({}),
            span_limits=SpanLimits(max_attributes=512),
            shutdown_on_exit=False,
        )
        self.addCleanup(self.provider.shutdown)
        self.tracer = self.provider.get_tracer("synthetic-mask")
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name).resolve()
        self.repo, self.saved = root / "repo", root / "saved"
        self.repo.mkdir()
        self.saved.mkdir()
        self.addCleanup(patch.stopall)
        original_connect = socket.socket.connect

        def local_only(sock, address):
            if isinstance(address, tuple) and address[0] in {"127.0.0.1", "::1"}:
                return original_connect(sock, address)
            raise AssertionError("No external network")

        patch("socket.socket.connect", new=local_only).start()
        warning = warnings.catch_warnings()
        warning.__enter__()
        self.addCleanup(warning.__exit__, None, None, None)
        warnings.simplefilter("ignore")

    def session(self, **kwargs):
        return capture(
            "Caller task unchanged",
            tracer_provider=self.provider,
            repo_path=self.repo,
            storage_path=self.saved,
            auto_upload=False,
            **kwargs,
        )

    def emit(self):
        with self.tracer.start_as_current_span(
            "actual-model",
            attributes={
                "gen_ai.operation.name": "chat",
                "input.value": "original-input",
                "output.value": "original-output",
                "app.stage": "original-custom",
            },
        ):
            pass

    def test_actual_save_export_atif_and_readonly(self):
        calls = []

        def hook(*, params):
            calls.append(params)
            span_id, snap = next(iter(params.spans.items()))
            with self.assertRaises(TypeError):
                snap.attributes["app.stage"] = "mutate"
            return MaskSpansResult(
                {
                    span_id: SpanPatch(
                        delete_attributes=("input.value",),
                        set_attributes={
                            "output.value": "masked-output",
                            "app.stage": "masked-custom",
                        },
                    )
                }
            )

        with self.session(mask_spans=hook, name="local-label") as session:
            self.assertIs(active_capture(), session)
            self.assertEqual(session.name, "local-label")
            self.emit()
        self.assertIsNone(active_capture())
        self.assertEqual(len(calls), 1)
        self.assertEqual(session.persistence_status, "saved")
        doc = session.export()
        self.assertEqual(doc["observation"]["capture_status"], "partial")
        encoded = json.dumps(doc)
        for value in (
            "original-input",
            "original-output",
            "original-custom",
            "local-label",
        ):
            self.assertNotIn(value, encoded)
        self.assertIn("masked-output", encoded)
        self.assertIn("trace_mask_applied", encoded)
        atif = capture_to_atif(doc, agent_name="Caller", agent_version="1")
        self.assertNotIn("original-output", json.dumps(atif))

    def test_failure_preserves_agent_and_never_saves(self):
        def bad(*, params):
            raise RuntimeError("secret callback body")

        session = self.session(mask_spans=bad)
        with self.assertRaises(ConfigurationError) as failure, session:
            self.emit()
        self.assertNotIn("secret", str(failure.exception))
        self.assertEqual(session.persistence_status, "failed")
        with self.assertRaises(ConfigurationError):
            session.export()
        self.assertEqual(list(self.saved.rglob("*.json")), [])
        original = RuntimeError("Agent original")
        with self.assertRaises(RuntimeError) as caught, self.session(mask_spans=bad):
            self.emit()
            raise original
        self.assertIs(caught.exception, original)
        self.assertIsNone(active_capture())

    def test_name_and_async_failure_lifecycle(self):
        for name in ("", " \t", 3, "x" * 257, "\ud800"):
            with self.assertRaises(ValidationError):
                self.session(name=name)

        def bad(*, params):
            raise RuntimeError("callback original must stay private")

        async def exercise():
            session = self.session(mask_spans=bad)
            with self.assertRaises(ConfigurationError):
                async with session:
                    self.emit()
            self.assertEqual(session.persistence_status, "failed")
            self.assertIsNone(active_capture())
            self.assertFalse(await session.__aexit__(None, None, None))
            original = RuntimeError("Agent original")
            with self.assertRaises(RuntimeError) as caught:
                async with self.session(mask_spans=bad):
                    self.emit()
                    raise original
            self.assertIs(caught.exception, original)
            observation = observe(tracer_provider=self.provider, mask_spans=bad)
            with self.assertRaises(ConfigurationError):
                async with observation:
                    self.emit()
            self.assertFalse(await observation.__aexit__(None, None, None))
            with self.assertRaises(ConfigurationError):
                observation.export()

        asyncio.run(exercise())
        self.assertEqual(list(self.saved.rglob("*.json")), [])

    def test_decorators_block_nested_root_and_name(self):
        @capture(
            "task",
            tracer_provider=self.provider,
            repo_path=self.repo,
            storage_path=self.saved,
            auto_upload=False,
        )
        def decorated():
            self.assertEqual(active_capture().name, "decorated")
            self.emit()
            with self.assertRaises(ConfigurationError), self.session():
                self.fail("Nested root entered")
            return 7

        self.assertEqual(decorated(), 7)

        @block
        def excluded():
            self.assertIsNone(active_capture())
            return 3

        with self.session() as session:
            self.emit()
            self.assertEqual(excluded(), 3)
        self.assertIn("user_blocked", session.export()["observation"]["reasons"])

    def test_async_mask_offloop_and_cancel_veto(self):
        entered, release = threading.Event(), threading.Event()
        threads = []

        def hook(*, params):
            self.assertIsNone(active_capture())
            threads.append(threading.get_ident())
            entered.set()
            release.wait(5)
            return None

        session = self.session(mask_spans=hook)

        async def task():
            async with session:
                self.emit()

        async def run():
            main_thread = threading.get_ident()
            worker = asyncio.create_task(task())
            for _ in range(1000):
                if entered.is_set():
                    break
                await asyncio.sleep(0.001)
            self.assertTrue(entered.is_set())
            self.assertNotEqual(threads[0], main_thread)
            worker.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await worker
            release.set()
            await asyncio.sleep(0.02)
            self.assertIsNone(active_capture())

        try:
            asyncio.run(run())
        finally:
            release.set()
        self.assertEqual(session.persistence_status, "failed")
        with self.assertRaises(ConfigurationError):
            session.export()
        self.assertEqual(list(self.saved.rglob("*.json")), [])

    def test_cancel_during_mask_preserves_existing_agent_exception(self):
        entered, release = threading.Event(), threading.Event()
        original = RuntimeError("Agent exception identity")

        def hook(*, params):
            entered.set()
            release.wait(5)

        async def task():
            async with self.session(mask_spans=hook):
                self.emit()
                raise original

        async def exercise():
            worker = asyncio.create_task(task())
            for _ in range(1000):
                if entered.is_set():
                    break
                await asyncio.sleep(0.001)
            self.assertTrue(entered.is_set())
            worker.cancel()
            with self.assertRaises(RuntimeError) as caught:
                await worker
            self.assertIs(caught.exception, original)
            release.set()

        try:
            asyncio.run(exercise())
        finally:
            release.set()
        self.assertEqual(list(self.saved.rglob("*.json")), [])

    def test_capacity_default_and_configured_129(self):
        for configured, expected in ((None, 128), (129, 129)):
            limits = (
                None
                if configured is None
                else TraceEvidenceLimits(max_attributes=configured)
            )
            with (
                observe(tracer_provider=self.provider, limits=limits) as session,
                self.tracer.start_as_current_span(
                    "actual", attributes={f"app.{i}": i for i in range(129)}
                ),
            ):
                pass
            doc = session.export()
            self.assertEqual(len(doc["spans"][0]["attributes"]), expected)
            self.assertEqual(
                "trace_attribute_limit" in doc["reasons"], configured is None
            )
