"""Local SDK tool compatibility checks with no external API calls."""

import asyncio
import functools
import os
import unittest
import warnings
from unittest.mock import patch

import kuma

ARGS = "gen_ai.tool.call.arguments"
RESULT = "gen_ai.tool.call.result"
MODE = "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"


class ToolCompatibility(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        """Select local spans independent of the developer's environment."""
        ctx = patch.dict(os.environ, {MODE: "SPAN_ONLY"})
        ctx.start()
        self.addCleanup(ctx.stop)
        warn = warnings.catch_warnings()
        warn.__enter__()
        self.addCleanup(warn.__exit__, None, None, None)
        warnings.simplefilter("ignore", kuma.RawContentWarning)

    def test_client(self):
        class Client:
            def __repr__(self):
                raise AssertionError("Do not stringify clients")

        client_default = Client()

        @kuma.tool
        def search(query, client=client_default, tags=(), **options):
            return query

        with kuma.observe() as session:
            self.assertEqual(search("abc", top=2), "abc")
        doc = session.export()
        (span,) = doc["spans"]
        self.assertEqual(
            span["attributes"][ARGS],
            {"query": "abc", "tags": [], "options": {"top": 2}},
        )
        self.assertEqual(doc["capture_status"], "partial")
        self.assertIn("trace_tool_content_invalid", doc["reasons"])

    def test_no_provider(self):
        @kuma.tool
        def search(query):
            return False

        with (
            patch("kuma.observation.attach", return_value=None),
            kuma.observe() as session,
        ):
            search("A")
        self.assertEqual(session.export()["capture_status"], "complete")
        with kuma.observe(tracer_provider=object()) as broken:
            search("A")
        self.assertIn("trace_capture_failed", broken.export()["reasons"])

    def test_cached(self):
        class Tools:
            @kuma.tool
            def search(receiver, query):
                return query

        Tools.search = functools.lru_cache(Tools.search)
        tools = Tools()
        with kuma.observe() as session:
            tools.search("A")
            tools.search("A")
        (span,) = session.export()["spans"]
        self.assertEqual(span["attributes"][ARGS], {"query": "A"})

    def test_oversize(self):
        @kuma.tool
        def search(query, blob):
            return 5

        with kuma.observe() as session:
            search("A", "a" * 4194305)
        doc = session.export()
        self.assertIn("trace_tool_content_size_limit", doc["reasons"])
        self.assertNotIn("trace_tool_content_invalid", doc["reasons"])
        self.assertEqual(doc["spans"][0]["attributes"][ARGS], {"query": "A"})
        with kuma.observe() as session:
            search("a" * 2200000, "b" * 2200000)
        self.assertEqual(
            session.export()["spans"][0]["tool_content_status"]["arguments"],
            "size_limit",
        )

    def test_parent(self):
        try:
            from opentelemetry.sdk.trace import TracerProvider
        except ImportError:
            self.skipTest("Requires the optional OpenTelemetry SDK")
        provider = TracerProvider(shutdown_on_exit=False)
        self.addCleanup(provider.shutdown)

        @kuma.tool
        def search(query):
            return query

        with (
            kuma.observe(tracer_provider=provider) as session,
            provider.get_tracer("local").start_as_current_span("task"),
        ):
            search("A")
        spans = {s["name"]: s for s in session.export()["spans"]}
        self.assertEqual(spans["search"]["trace_id"], spans["task"]["trace_id"])
        self.assertEqual(spans["search"]["parent_span_id"], spans["task"]["span_id"])

    async def test_delayed(self):
        @kuma.tool
        async def inner(n):
            await asyncio.sleep(0)
            if n == 1:
                raise TimeoutError("hidden")
            if n == 2:
                raise asyncio.CancelledError()
            return n

        @kuma.tool
        def dispatch(n):
            return inner(n)

        with kuma.observe() as session:
            values = await asyncio.gather(
                *(dispatch(n) for n in range(3)), return_exceptions=True
            )
        self.assertEqual(values[0], 0)
        self.assertIsInstance(values[1], TimeoutError)
        self.assertIsInstance(values[2], asyncio.CancelledError)
        spans = session.export()["spans"]
        self.assertEqual(len(spans), 6)
        for n in range(3):
            pair = {s["name"]: s for s in spans if s["attributes"][ARGS]["n"] == n}
            self.assertEqual(
                pair["inner"]["parent_span_id"], pair["dispatch"]["span_id"]
            )
            self.assertEqual(pair["dispatch"]["status"], "ok" if n == 0 else "error")
        self.assertNotIn("hidden", str(spans))

    async def test_future(self):
        f = asyncio.get_running_loop().create_future()

        @kuma.tool
        def send():
            return f

        with kuma.observe() as session:
            self.assertIs(send(), f)
            f.set_result(12)
            await asyncio.sleep(0)
        self.assertEqual(session.export()["spans"][0]["attributes"][RESULT], 12)

    async def test_immediate_future_failure(self):
        future = asyncio.get_running_loop().create_future()

        @kuma.tool
        def submit():
            return future

        with kuma.observe() as session:
            submit().set_exception(LookupError("hidden"))
        (span,) = session.export()["spans"]
        self.assertEqual(span["status"], "error")
        self.assertNotIn("hidden", str(span))
        with self.assertRaises(LookupError):
            await future

    async def test_pending_at_exit(self):
        future = asyncio.get_running_loop().create_future()

        @kuma.tool
        def submit():
            return future

        with kuma.observe() as session:
            submit()
        future.set_result(3)
        self.assertFalse(session.export()["spans"])
        self.assertIn("trace_span_outside_window", session.export()["reasons"])

    def test_kwargs(self):
        @kuma.tool
        def submit(**options):
            return True

        with kuma.observe() as session:
            submit(query="A", client=object())
        (span,) = session.export()["spans"]
        self.assertEqual(span["attributes"][ARGS], {"options": {"query": "A"}})

    async def test_awaitable_and_finished_futures(self):
        class Later:
            def __await__(self):
                return asyncio.sleep(0, result=False).__await__()

        @kuma.tool
        def invoke(kind):
            if kind == "later":
                return Later()
            f = asyncio.get_running_loop().create_future()
            if kind == "cancel":
                f.cancel()
            else:
                f.set_result(None)
            return f

        with kuma.observe() as session:
            self.assertFalse(await invoke("later"))
            self.assertIsNone(await invoke("done"))
            cancelled = invoke("cancel")
            self.assertTrue(cancelled.cancelled())
            (outcome,) = await asyncio.gather(cancelled, return_exceptions=True)
            self.assertIsInstance(outcome, asyncio.CancelledError)
        rows = {s["attributes"][ARGS]["kind"]: s for s in session.export()["spans"]}
        self.assertEqual(rows["cancel"]["status"], "error")
        self.assertIsNone(rows["done"]["attributes"][RESULT])
        self.assertIs(rows["later"]["attributes"][RESULT], False)

    def test_unrepresentable_fields(self):
        @kuma.tool
        def fetch(query, extra):
            return {"items": []}

        cyclic = []
        cyclic.append(cyclic)
        for bad in [cyclic, float("nan"), {"part": object()}, b"binary", object()]:
            with self.subTest(kind=type(bad)), kuma.observe() as session:
                fetch("A", bad)
            doc = session.export()
            self.assertEqual(doc["spans"][0]["attributes"][ARGS], {"query": "A"})
            self.assertIn("trace_tool_content_invalid", doc["reasons"])

    async def test_parallel_and_scopes(self):
        @kuma.tool
        def dispatch(index):
            return asyncio.sleep(0, result=index)

        self.assertEqual(await dispatch(3), 3)
        with kuma.observe() as session:
            self.assertEqual(
                await asyncio.gather(*(dispatch(i) for i in range(64))), list(range(64))
            )
        rows = session.export()["spans"]
        self.assertEqual(len(rows), 64)
        self.assertEqual(
            len({s["attributes"]["gen_ai.tool.call.id"] for s in rows}), 64
        )
        for span in rows:
            self.assertIsNone(span["parent_span_id"])
            self.assertEqual(
                span["attributes"][ARGS]["index"], span["attributes"][RESULT]
            )

    def test_bad_input_and_no_content(self):
        @kuma.tool
        def read(query, client):
            return query

        with patch.dict(os.environ, {MODE: "NO_CONTENT"}), kuma.observe() as session:
            read("hidden", object())
        doc = session.export()
        self.assertNotIn("hidden", str(doc))
        self.assertNotIn("trace_tool_content_invalid", doc["reasons"])

    def test_outer_session_isolation(self):
        try:
            from opentelemetry.sdk.trace import TracerProvider
        except ImportError:
            self.skipTest("Requires the optional OpenTelemetry SDK")
        provider = TracerProvider(shutdown_on_exit=False)
        self.addCleanup(provider.shutdown)

        @kuma.tool
        def read():
            return 1

        with (
            kuma.observe(tracer_provider=provider) as outer,
            provider.get_tracer("local").start_as_current_span("task"),
            kuma.observe(tracer_provider=provider) as inner,
        ):
            read()
        (parent,) = outer.export()["spans"]
        (child,) = inner.export()["spans"]
        self.assertIsNone(child["parent_span_id"])
        self.assertNotEqual(parent["trace_id"], child["trace_id"])

    async def test_bad_call(self):
        @kuma.tool
        async def read(query):
            return query

        self.assertTrue(await read(True))
        with kuma.observe() as session, self.assertRaises(TypeError):
            await read()
        (span,) = session.export()["spans"]
        self.assertEqual(span["status"], "error")
        self.assertEqual(span["tool_content_status"]["arguments"], "invalid")

    def test_utf8_and_empty_kwargs(self):
        @kuma.tool
        def run(**options):
            return True

        with kuma.observe() as session:
            run(a="界" * 720000)
            run(b=object())
        self.assertEqual(
            {s["tool_content_status"]["arguments"] for s in session.export()["spans"]},
            {"invalid", "size_limit"},
        )

    def test_aggregate_kwargs_gap(self):
        @kuma.tool
        def variable(**options):
            return True

        @kuma.tool
        def sibling(query, **options):
            return query

        with kuma.observe() as session:
            variable(first="a" * 2200000, second="b" * 2200000)
            sibling("safe", first="a" * 2200000, second="b" * 2200000)
        doc = session.export()
        self.assertEqual(doc["capture_status"], "partial")
        self.assertIn("trace_tool_content_size_limit", doc["reasons"])
        rows = {s["name"]: s for s in doc["spans"]}
        self.assertEqual(
            rows["variable"]["tool_content_status"]["arguments"], "size_limit"
        )
        self.assertNotIn(ARGS, rows["variable"]["attributes"])
        self.assertEqual(rows["sibling"]["attributes"][ARGS], {"query": "safe"})
