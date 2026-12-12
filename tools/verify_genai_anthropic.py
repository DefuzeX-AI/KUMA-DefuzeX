"""Actual Anthropic clients/OTel with deterministic model HTTP and no external sockets."""

import asyncio
import importlib
import inspect
import json
import os
import socket
import tempfile
import unittest
import warnings
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import anthropic
from opentelemetry.instrumentation.genai.anthropic import AnthropicInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kuma import block, capture, capture_to_atif
from kuma import capture_instrumentation as wiring
from kuma._genai_anthropic import OwnedAnthropicInstrumentor
from kuma.capture_store import load_capture
from kuma.errors import ConfigurationError
from kuma.mask import MaskSpansResult, SpanPatch
from kuma.trajectory_atif import prepare_atif

# anthropic>=1 is built on httpx2, earlier releases on httpx: use whichever
# HTTP library the installed client actually loaded.
httpx = importlib.import_module(
    "httpx2"
    if hasattr(importlib.import_module("anthropic._base_client"), "httpx2")
    else "httpx"
)


def message(tool=False):
    content = [{"type": "text", "text": "Answer 世界 🙂"}]
    if tool:
        content.append(
            {
                "type": "tool_use",
                "id": "call_synthetic",
                "name": "lookup",
                "input": {"query": "Paris"},
            }
        )
    return {
        "id": "msg_synthetic",
        "type": "message",
        "role": "assistant",
        "model": "synthetic-model",
        "content": content,
        "stop_reason": "tool_use" if tool else "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 7, "output_tokens": 3},
    }


def events(tool=False):
    start = message()
    start.update(content=[], stop_reason=None)
    data = [
        {"type": "message_start", "message": start},
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "Answer 世界 🙂"},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": 3},
        },
        {"type": "message_stop"},
    ]
    if tool:
        data[1]["content_block"] = {
            "type": "tool_use",
            "id": "call_synthetic",
            "name": "lookup",
            "input": {},
        }
        data[2]["delta"] = {
            "type": "input_json_delta",
            "partial_json": '{"query":"Paris"}',
        }
        data[4]["delta"]["stop_reason"] = "tool_use"
    return b"".join(
        f"event: {item['type']}\ndata: {json.dumps(item)}\n\n".encode() for item in data
    )


def parameters():
    return {
        "model": "synthetic-model",
        "max_tokens": 20,
        "system": "instruction-sentinel " * 40,
        "messages": [{"role": "user", "content": "input-sentinel 世界 🙂"}],
        "tools": [
            {
                "name": "lookup",
                "description": "definition-sentinel " * 40,
                "input_schema": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                },
            }
        ],
    }


class GenAIAnthropicTests(unittest.TestCase):
    def test_partial_hook_install_rolls_back(self):
        from opentelemetry.instrumentation.genai import anthropic as upstream

        original = anthropic.resources.messages.Messages.create
        real_wrap = upstream.wrap_function_wrapper
        calls = 0

        def fail_second(*args):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("Synthetic hook installation failure")
            return real_wrap(*args)

        with (
            patch.object(upstream, "wrap_function_wrapper", side_effect=fail_second),
            self.assertRaises(ConfigurationError),
        ):
            wiring.prepare_instrumentation("anthropic", self.provider, "genai")
        self.assertIs(anthropic.resources.messages.Messages.create, original)
        self.assertEqual(wiring._OWNED, {})
        self.assertFalse(OwnedAnthropicInstrumentor().is_instrumented_by_opentelemetry)

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.repo, self.saved = root / "repo", root / "saved"
        self.repo.mkdir()
        self.saved.mkdir()
        self.provider = TracerProvider(resource=Resource({}), shutdown_on_exit=False)
        self.witness = InMemorySpanExporter()
        self.provider.add_span_processor(SimpleSpanProcessor(self.witness))
        self.addCleanup(self.provider.shutdown)
        self.stack.enter_context(patch.object(wiring, "_OWNED", {}))
        self.stack.enter_context(patch.object(wiring, "_SELECTION", None))
        self.stack.enter_context(
            patch.dict(os.environ, {"KUMA_DISABLE_UPDATE_CHECK": "1"})
        )
        os.environ.pop("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", None)
        self.loop = asyncio.new_event_loop()
        self.addCleanup(self.close_loop)
        self.stack.enter_context(
            patch.object(
                socket.socket,
                "connect",
                side_effect=AssertionError("External network forbidden"),
            )
        )
        self.stack.enter_context(warnings.catch_warnings())
        warnings.simplefilter("ignore")
        self.addCleanup(self.cleanup_hook)
        self.requests = []
        self.tool = False

    def close_loop(self):
        self.loop.run_until_complete(self.loop.shutdown_asyncgens())
        self.loop.close()

    def cleanup_hook(self):
        for hook in (OwnedAnthropicInstrumentor(), AnthropicInstrumentor()):
            if hook.is_instrumented_by_opentelemetry:
                hook.uninstrument()

    def http(self, request):
        body = json.loads(request.content)
        self.assertNotIn("synthetic-key", request.content.decode())
        self.requests.append(body)
        if body.get("stream"):
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=events(self.tool),
            )
        return httpx.Response(200, json=message(self.tool))

    def client(self, asynchronous=False, handler=None):
        transport = httpx.MockTransport(handler or self.http)
        options = {
            "api_key": "synthetic-key",
            "base_url": "https://synthetic.invalid",
            "max_retries": 0,
        }
        if asynchronous:
            return anthropic.AsyncAnthropic(
                **options, http_client=httpx.AsyncClient(transport=transport)
            )
        return anthropic.Anthropic(
            **options, http_client=httpx.Client(transport=transport)
        )

    def scope(self, **kwargs):
        return capture(
            "Synthetic task",
            framework="anthropic",
            instrumentation_backend="genai",
            tracer_provider=self.provider,
            repo_path=self.repo,
            storage_path=self.saved,
            auto_upload=False,
            **kwargs,
        )

    def document(self, session, count=1):
        document = session.export()
        loaded, _ = load_capture(
            session.capture_id, repo_path=self.repo, storage_path=self.saved
        )
        self.assertEqual(document, loaded)
        self.assertEqual(len(document["observation"]["spans"]), count)
        self.assertNotIn("synthetic-key", json.dumps(document))
        for span in document["observation"]["spans"]:
            self.assertNotIn("operation_source", span)
            self.assertEqual(span["attributes"]["gen_ai.operation.name"], "chat")
        return document

    def verify_stream(self, session, early):
        doc = self.document(session)
        span = doc["observation"]["spans"][0]
        self.assertEqual(span["model_content"]["output"]["status"], "present")
        self.assertIn("Answer", json.dumps(span["model_content"]))
        self.assertEqual(
            "trace_model_completion_unconfirmed" in doc["observation"]["reasons"], early
        )
        atif = capture_to_atif(doc, agent_name="Caller", agent_version="1")
        prepare_atif("Synthetic task", atif)

    def test_actual_sync_json_and_both_stream_apis(self):
        with self.client() as client:
            for mode in ("json", "full", "early", "manager_full", "manager_early"):
                with self.scope() as session:
                    if mode == "json":
                        result = client.messages.create(**parameters())
                        self.assertEqual(result.content[0].text, "Answer 世界 🙂")
                    else:
                        stream = (
                            client.messages.stream(**parameters())
                            if mode.startswith("manager")
                            else client.messages.create(**parameters(), stream=True)
                        )
                        with stream as opened:
                            for event in opened:
                                if (
                                    mode.endswith("early")
                                    and event.type == "content_block_delta"
                                ):
                                    break
                self.verify_stream(session, mode.endswith("early"))
        self.assertEqual(len(self.requests), 5)
        self.assertEqual(len(self.witness.get_finished_spans()), 5)
        self.assertNotIn(
            "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", os.environ
        )

    def test_actual_async_json_and_both_stream_apis(self):
        async def run():
            async with self.client(True) as client:
                for mode in ("json", "full", "early", "manager_full", "manager_early"):
                    async with self.scope() as session:
                        if mode == "json":
                            await client.messages.create(**parameters())
                        else:
                            stream = (
                                client.messages.stream(**parameters())
                                if mode.startswith("manager")
                                else await client.messages.create(
                                    **parameters(), stream=True
                                )
                            )
                            async with stream as opened:
                                async for event in opened:
                                    if (
                                        mode.endswith("early")
                                        and event.type == "content_block_delta"
                                    ):
                                        break
                    self.verify_stream(session, mode.endswith("early"))

        self.loop.run_until_complete(run())
        self.assertEqual(len(self.requests), 5)
        self.assertEqual(len(self.witness.get_finished_spans()), 5)

    def test_native_tools_system_usage_are_not_tool_execution(self):
        self.tool = True
        args = parameters()
        args["messages"] += [
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "previous",
                        "name": "lookup",
                        "input": {"query": "Rome"},
                    }
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "previous",
                        "content": "historical-result",
                    }
                ],
            },
        ]
        with self.client() as client, self.scope() as session:
            client.messages.create(**args)
        doc = self.document(session)
        self.assertEqual(self.requests, [args])
        span = doc["observation"]["spans"][0]
        for text in (
            "historical-result",
            "instruction-sentinel",
            "definition-sentinel",
            "call_synthetic",
        ):
            self.assertIn(text, json.dumps(span))
        self.assertEqual(span["attributes"]["gen_ai.usage.input_tokens"], 7)
        self.assertEqual(span["attributes"]["gen_ai.usage.output_tokens"], 3)
        self.assertNotIn("tool_content", span)
        atif = capture_to_atif(doc, agent_name="Caller", agent_version="1")
        prepare_atif("Synthetic task", atif)
        self.assertIn("call_synthetic", json.dumps(atif))

    def test_capture_framework_metadata_remains_closed(self):
        from kuma.capture_store import validate_capture
        from kuma.errors import ValidationError

        with self.client() as client, self.scope() as session:
            client.messages.create(**parameters())
        document = self.document(session)
        document["instrumentation"]["framework"] = "future-provider"
        with self.assertRaises(ValidationError):
            validate_capture(document)

    def test_mask_alias_deletion_and_block_no_original_revival(self):
        def mask(*, params):
            return MaskSpansResult(
                span_patches={
                    identity: SpanPatch(
                        delete_attributes=(
                            "input.value",
                            "gen_ai.system_instructions",
                            "gen_ai.tool.definitions",
                        ),
                        set_attributes={"output.value": "replacement"},
                    )
                    for identity in params.spans
                }
            )

        with self.client() as client:

            @block
            def excluded():
                return client.messages.create(
                    model="synthetic-model",
                    max_tokens=20,
                    messages=[{"role": "user", "content": "blocked-sentinel"}],
                )

            with self.scope(mask_spans=mask) as session:
                client.messages.create(**parameters())
                excluded()
        doc = self.document(session)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(len(self.witness.get_finished_spans()), 2)
        serialized = json.dumps(doc)
        for sentinel in (
            "input-sentinel",
            "instruction-sentinel",
            "definition-sentinel",
            "blocked-sentinel",
            "Answer",
        ):
            self.assertNotIn(sentinel, serialized)
        self.assertIn("user_blocked", doc["observation"]["reasons"])
        self.assertIn("trace_mask_applied", doc["observation"]["reasons"])
        atif = capture_to_atif(doc, agent_name="Caller", agent_version="1")
        self.assertIn("replacement", json.dumps(atif))
        prepare_atif("Synthetic task", atif)

    def test_explicit_modes_and_external_hook_remain_unchanged(self):
        for mode in ("NO_CONTENT", "EVENT_ONLY", "SPAN_ONLY", "SPAN_AND_EVENT"):
            self.cleanup_hook()
            os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = mode
            with self.client() as client, self.scope() as session:
                client.messages.create(**parameters())
            doc = self.document(session)
            state = (
                "not_recorded" if mode in {"NO_CONTENT", "EVENT_ONLY"} else "present"
            )
            for direction in ("input", "output"):
                self.assertEqual(
                    doc["observation"]["spans"][0]["model_content"][direction][
                        "status"
                    ],
                    state,
                )
            self.assertEqual(
                os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"], mode
            )
        self.cleanup_hook()
        os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "NO_CONTENT"
        AnthropicInstrumentor().instrument(tracer_provider=self.provider)
        os.environ.pop("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT")
        with self.client() as client, self.scope() as session:
            client.messages.create(**parameters())
        doc = self.document(session)
        self.assertEqual(
            doc["observation"]["spans"][0]["model_content"]["output"]["status"],
            "not_recorded",
        )
        self.assertTrue(AnthropicInstrumentor().is_instrumented_by_opentelemetry)
        self.assertFalse(OwnedAnthropicInstrumentor().is_instrumented_by_opentelemetry)

    def test_exception_and_cancellation_preserve_identity_without_upload(self):
        failure = RuntimeError("synthetic transport failure")

        def fail(request):
            raise failure

        with (
            self.client(handler=fail) as client,
            self.assertRaises(anthropic.APIConnectionError),
            self.scope() as session,
        ):
            client.messages.create(**parameters())
        self.assertNotEqual(session.upload_status, "uploaded")

        async def run():
            entered = asyncio.Event()

            async def wait(request):
                entered.set()
                await asyncio.Future()

            async with self.client(True, wait) as client:
                session = self.scope()

                async def call():
                    async with session:
                        await client.messages.create(**parameters())

                task = asyncio.create_task(call())
                await entered.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertEqual(
                    session.export()["observation"]["execution_status"], "aborted"
                )
                self.assertNotEqual(session.upload_status, "uploaded")

        self.loop.run_until_complete(run())

    def test_missing_wrong_backend_native_client_and_provider_conflicts(self):
        for backend in (None, "openinference"):
            with self.assertRaises(ConfigurationError):
                wiring.prepare_instrumentation("anthropic", self.provider, backend)
        with (
            patch("importlib.metadata.version", return_value="1.17.0"),
            self.assertRaises(ConfigurationError),
        ):
            wiring.prepare_instrumentation("anthropic", self.provider, "genai")

        with (
            patch("importlib.metadata.version", return_value="3.0.0"),
            self.assertRaises(ConfigurationError),
        ):
            wiring.prepare_instrumentation("anthropic", self.provider, "genai")
        self.assertFalse(OwnedAnthropicInstrumentor().is_instrumented_by_opentelemetry)
        wiring.prepare_instrumentation("anthropic", self.provider, "genai")
        self.assertEqual(
            wiring.prepare_instrumentation("anthropic", self.provider, "genai")[1][
                "status"
            ],
            "kuma_reused",
        )
        with self.assertRaises(ConfigurationError):
            wiring.prepare_instrumentation("anthropic", object(), "genai")

    @unittest.skipUnless(
        "open_telemetry" in inspect.signature(anthropic.Anthropic).parameters,
        "client has no built-in tracing",
    )
    def test_native_only_calls_survive_with_and_without_owned_hook(self):
        for existing in (True, False):
            with anthropic.Anthropic(
                api_key="synthetic-key",
                base_url="https://synthetic.invalid",
                max_retries=0,
                http_client=httpx.Client(transport=httpx.MockTransport(self.http)),
                open_telemetry={"tracer_provider": self.provider},
            ) as client:
                bound = client.messages.create
                scope = (
                    capture(
                        "Synthetic task",
                        framework="existing",
                        tracer_provider=self.provider,
                        repo_path=self.repo,
                        storage_path=self.saved,
                        auto_upload=False,
                    )
                    if existing
                    else self.scope()
                )
                with scope as session:
                    bound(**parameters())
                self.assertEqual(len(session.export()["observation"]["spans"]), 1)

    @unittest.skipUnless(
        "open_telemetry" in inspect.signature(anthropic.Anthropic).parameters,
        "client has no built-in tracing",
    )
    def test_builtin_client_tracing_is_not_duplicated(self):
        transport = httpx.MockTransport(self.http)
        client = anthropic.Anthropic(
            api_key="synthetic-key",
            base_url="https://synthetic.invalid",
            max_retries=0,
            http_client=httpx.Client(transport=transport),
            open_telemetry={"tracer_provider": self.provider},
        )
        with self.scope() as session:
            client.messages.create(**parameters())
        document = self.document(session, count=1)
        self.assertEqual(document["observation"]["capture_status"], "complete")

    def test_stream_tool_proposals_and_concurrent_async_scopes(self):
        self.tool = True
        with (
            self.client() as client,
            self.scope() as session,
            client.messages.create(**parameters(), stream=True) as stream,
        ):
            list(stream)
        document = self.document(session)
        self.assertIn("call_synthetic", json.dumps(document))
        self.assertIn("Paris", json.dumps(document))
        self.assertNotIn("tool_content_status", document["observation"]["spans"][0])
        prepare_atif(
            "Synthetic task",
            capture_to_atif(document, agent_name="Caller", agent_version="1"),
        )

        async def run():
            async with self.client(True) as client:

                async def call(index):
                    async with self.scope() as scope:
                        args = parameters()
                        args["messages"][0]["content"] = f"isolated-{index}"
                        async with client.messages.stream(**args) as stream:
                            async for _ in stream:
                                pass
                    doc = self.document(scope)
                    text = json.dumps(doc)
                    self.assertIn(f"isolated-{index}", text)
                    self.assertNotIn(f"isolated-{1 - index}", text)
                    return doc["observation"]["spans"][0]["span_id"]

                ids = await asyncio.gather(call(0), call(1))
                self.assertNotEqual(*ids)

        self.loop.run_until_complete(run())


if __name__ == "__main__":
    unittest.main()
