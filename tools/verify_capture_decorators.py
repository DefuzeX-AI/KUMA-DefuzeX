"""Real OTel exclusions and canonical per-invocation capture lifecycle; no network."""

import asyncio
import concurrent.futures
import json
import tempfile
import unittest
import warnings
from contextvars import copy_context
from pathlib import Path
from unittest.mock import patch

from mask_fixtures import content_mask
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kuma import (
    RawContentWarning,
    block,
    capture,
    capture_to_atif,
    observe,
)
from kuma.capture_store import list_captures, load_capture
from kuma.errors import ConfigurationError
from kuma.trajectory_capture import prepare_observation


class CaptureDecoratorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.repo, self.saved = self.root / "repo", self.root / "saved"
        self.repo.mkdir()
        self.saved.mkdir()
        self.provider = TracerProvider(resource=Resource({}), shutdown_on_exit=False)
        self.addCleanup(self.provider.shutdown)
        self.exporter = InMemorySpanExporter()
        self.provider.add_span_processor(SimpleSpanProcessor(self.exporter))
        self.tracer = self.provider.get_tracer("decorator-synthetic")
        self.loop = asyncio.new_event_loop()
        self.addCleanup(self.loop.close)
        self.addCleanup(patch.stopall)
        patch("socket.socket.connect", side_effect=AssertionError("No network")).start()

    def scope(self, **kwargs):
        return capture(
            "Synthetic task",
            tracer_provider=self.provider,
            repo_path=self.repo,
            storage_path=self.saved,
            auto_upload=False,
            **kwargs,
        )

    def span(self, name="normal", body="retained"):
        return self.tracer.start_as_current_span(
            name, attributes={"gen_ai.operation.name": "chat", "output.value": body}
        )

    def test_sync_fresh_sessions_return_exception_and_existing_api(self):
        template = self.scope()

        @template
        def run(value):
            with self.span(body=value):
                return value

        self.assertEqual(run("one"), "one")
        self.assertEqual(run("two"), "two")
        rows = list_captures(repo_path=self.repo, storage_path=self.saved)
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]["capture_id"], rows[1]["capture_id"])
        self.assertEqual(template.persistence_status, "not_saved")
        with template as session, self.span():
            self.assertTrue(callable(session.bind(lambda: None)))
        self.assertEqual(session.persistence_status, "saved")
        self.assertEqual(len(session.export()["observation"]["spans"]), 1)
        with self.assertRaises(ConfigurationError):
            template(lambda: None)
        failure = RuntimeError("original synthetic failure")

        @self.scope()
        def failed():
            with self.span():
                raise failure

        with self.assertRaises(RuntimeError) as result:
            failed()
        self.assertIs(result.exception, failure)

    def test_block_real_start_late_end_and_external_exporter(self):
        late = []

        @block
        def excluded():
            late.append(
                self.tracer.start_span(
                    "blocked-private-name",
                    attributes={
                        "gen_ai.operation.name": "chat",
                        "output.value": "blocked-private-body",
                    },
                )
            )
            return "returned unchanged"

        with self.scope() as session:
            with self.span():
                pass
            self.assertEqual(excluded(), "returned unchanged")
            late[0].end()
        document = session.export()
        observation = document["observation"]
        self.assertNotIn("blocked-private", json.dumps(document))
        self.assertEqual(observation["capture_summary"]["observed_spans"], 2)
        self.assertEqual(observation["capture_summary"]["retained_spans"], 1)
        self.assertEqual(observation["capture_summary"]["dropped_spans"], 1)
        self.assertIn("user_blocked", observation["reasons"])
        self.assertEqual(len(self.exporter.get_finished_spans()), 2)
        self.assertIn(
            "blocked-private-name", [s.name for s in self.exporter.get_finished_spans()]
        )
        stored, _ = load_capture(
            session.capture_id, repo_path=self.repo, storage_path=self.saved
        )
        self.assertEqual(stored, document)
        prepare_observation(observation, document["requirements"])
        capture_to_atif(document, agent_name="Declared", agent_version="1")

    def test_no_span_nested_block_and_capture_cannot_override(self):
        @block
        def inner():
            return 3

        @block
        def outer():
            self.assertEqual(inner(), 3)
            with self.assertRaises(ConfigurationError):
                self.scope()
            with observe(tracer_provider=self.provider) as nested:
                pass
            return nested.export()

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            with observe(tracer_provider=self.provider) as session:
                nested = outer()
        for data in (session.export(), nested):
            self.assertEqual(data["spans"], [])
            self.assertEqual(data["capture_summary"]["observed_spans"], 0)
            self.assertIn("user_blocked", data["reasons"])
            self.assertEqual(data["capture_status"], "failed")
        # A template constructed outside the blocked call must not bypass exclusion.
        template = self.scope()

        @block
        def enter_template():
            with template:
                pass

        with self.assertRaises(ConfigurationError):
            enter_template()

        @template
        def decorated():
            return 1

        @block
        def invoke_decorated():
            return decorated()

        self.assertEqual(invoke_decorated(), 1)

    def test_stacked_decorators_and_blocked_parent_preserve_execution(self):
        failure = RuntimeError("original")

        def action(fail=False):
            with self.span("blocked-private-name", "blocked-private-body"):
                if fail:
                    raise failure
                return 11

        async def async_action(fail=False):
            await asyncio.sleep(0)
            return action(fail)

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            for function in (action, async_action):
                for decorated in (
                    block(self.scope()(function)),
                    self.scope()(block(function)),
                ):
                    if asyncio.iscoroutinefunction(decorated):
                        self.assertEqual(self.loop.run_until_complete(decorated()), 11)
                        with self.assertRaises(RuntimeError) as caught:
                            self.loop.run_until_complete(decorated(True))
                    else:
                        self.assertEqual(decorated(), 11)
                        with self.assertRaises(RuntimeError) as caught:
                            decorated(True)
                    self.assertIs(caught.exception, failure)
            helper = self.scope()(action)

            @block
            def parent():
                return helper()

            async_helper = self.scope()(async_action)

            @block
            async def async_parent():
                return await async_helper()

            self.assertEqual(parent(), 11)
            self.assertEqual(self.loop.run_until_complete(async_parent()), 11)
        # Only capture-outside-block saves; block-outside-capture bypasses persistence.
        rows = list_captures(repo_path=self.repo, storage_path=self.saved)
        self.assertEqual(len(rows), 4)
        for row in rows:
            document, _ = load_capture(
                row["capture_id"], repo_path=self.repo, storage_path=self.saved
            )
            self.assertEqual(document["observation"]["spans"], [])
            self.assertIn("user_blocked", document["observation"]["reasons"])
            self.assertNotIn("blocked-private", json.dumps(document))

    def test_exclusion_failure_cancel_and_closed_context_restore(self):
        failure = RuntimeError("original")

        @block
        def failed():
            with self.span("blocked-private-name", "blocked-private-body"):
                raise failure

        with observe(tracer_provider=self.provider) as session:
            context = copy_context()
            with self.assertRaises(RuntimeError) as caught:
                failed()
            self.assertIs(caught.exception, failure)
            with self.span():
                pass
        before = session.export()
        context.run(block(lambda: None))
        self.assertEqual(session.export(), before)

        async def exercise():
            started = asyncio.Event()

            @block
            async def waiting():
                with self.span("blocked-private-name", "blocked-private-body"):
                    started.set()
                    await asyncio.Event().wait()

            async with observe(tracer_provider=self.provider) as active:
                task = asyncio.create_task(waiting())
                await started.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                with self.span():
                    pass
            return active.export()

        data = self.loop.run_until_complete(exercise())
        self.assertEqual(len(data["spans"]), 1)
        self.assertNotIn("blocked-private", json.dumps(data))

    def test_generator_and_invalid_callable_rejected_without_execution(self):
        def generate():
            yield "not executed"

        async def async_generate():
            yield "not executed"

        for fn in (generate, async_generate, None, 3):
            for decorator in (block, self.scope()):
                with self.assertRaises(ConfigurationError):
                    decorator(fn)

    def test_explicit_policy_warns_once_for_each_fresh_invocation(self):
        with warnings.catch_warnings(record=True) as alerts:
            warnings.simplefilter("always", RawContentWarning)
            template = self.scope(mask_spans=lambda **_: None)
            self.assertEqual(len(alerts), 1)

            @template
            def run():
                with self.span():
                    return 1

            alerts.clear()
            self.assertEqual(run(), 1)
            self.assertEqual(len(alerts), 1)
            alerts.clear()
            self.assertEqual(run(), 1)
            self.assertEqual(len(alerts), 1)

    def test_bound_worker_cannot_clear_calling_or_binding_block(self):
        with self.scope() as session:

            def work():
                with self.span("blocked-private-name", "blocked-private-body"):
                    return 7

            outside = session.bind(work)

            @block
            def invoke():
                self.assertEqual(outside(), 7)
                return session.bind(work)

            inside = invoke()
            with concurrent.futures.ThreadPoolExecutor(1) as executor:
                self.assertEqual(executor.submit(inside).result(), 7)
            with self.span():
                pass
        data = session.export()["observation"]
        self.assertEqual(len(data["spans"]), 1)
        self.assertEqual(data["capture_summary"]["dropped_spans"], 2)
        self.assertNotIn("blocked-private", json.dumps(data))

    def test_prebound_executor_limitation_and_supported_exclusion_patterns(self):
        with (
            concurrent.futures.ThreadPoolExecutor(1) as executor,
            warnings.catch_warnings(),
        ):
            warnings.simplefilter("ignore", RuntimeWarning)
            for mode in (
                "prebound_unblocked",
                "bind_inside_block",
                "block_actual_worker",
            ):
                with self.subTest(mode=mode), self.scope() as session:

                    def work():
                        with self.span("thread-boundary", "thread-boundary-sentinel"):
                            return 9

                    prebound = session.bind(
                        block(work) if mode == "block_actual_worker" else work
                    )

                    @block
                    def parent(mode=mode, prebound=prebound):
                        selected = (
                            session.bind(work)
                            if mode == "bind_inside_block"
                            else prebound
                        )
                        return executor.submit(selected).result()

                    self.assertEqual(parent(), 9)
                observation = session.export()["observation"]
                summary = observation["capture_summary"]
                self.assertIn("user_blocked", observation["reasons"])
                self.assertEqual(summary["observed_spans"], 1)
                if mode == "prebound_unblocked":
                    self.assertEqual(summary["retained_spans"], 1)
                    self.assertEqual(summary["dropped_spans"], 0)
                    self.assertIn("thread-boundary-sentinel", json.dumps(observation))
                else:
                    self.assertEqual(summary["retained_spans"], 0)
                    self.assertEqual(summary["dropped_spans"], 1)
                    self.assertNotIn(
                        "thread-boundary-sentinel", json.dumps(observation)
                    )

    def test_async_concurrency_cancellation_and_user_policy(self):
        async def exercise():
            @block
            async def excluded():
                with self.span("blocked-private-name", "blocked-private-body"):
                    await asyncio.sleep(0)
                return 4

            @self.scope(mask_spans=content_mask(literal="secret"))
            async def run(value):
                self.assertEqual(await excluded(), 4)
                with self.span(body="secret " + value):
                    await asyncio.sleep(0)
                return value

            values = await asyncio.gather(run("one"), run("two"))
            self.assertEqual(values, ["one", "two"])
            started = asyncio.Event()

            @self.scope()
            async def cancelled():
                with self.span():
                    started.set()
                    await asyncio.Event().wait()

            task = asyncio.create_task(cancelled())
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RawContentWarning)
            self.loop.run_until_complete(exercise())
            rows = list_captures(
                repo_path=self.repo, storage_path=self.saved, redact_sensitive=False
            )
            self.assertEqual(len(rows), 3)
            raw = []
            for row in rows:
                document, _ = load_capture(
                    row["capture_id"],
                    repo_path=self.repo,
                    storage_path=self.saved,
                    redact_sensitive=False,
                )
                self.assertNotIn("blocked-private", json.dumps(document))
                if document.get("content_privacy") == "raw":
                    raw.append(document)
            self.assertEqual(len(raw), 3)
            for document in raw:
                self.assertNotIn("secret", json.dumps(document))
                self.assertEqual(len(document["observation"]["spans"]), 1)


if __name__ == "__main__":
    unittest.main()
