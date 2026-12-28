"""Offline Capture V2 tests. Framework cases need the corresponding GenAI extras."""

import asyncio
import os
import tempfile
import unittest
import warnings
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import Mock, patch

import kuma
from kuma import capture_instrumentation as wiring
from kuma.capture_v2.instrumentation import DEFAULT_FACTORY, InstrumentationFactory

MODE = "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"
OP = "gen_ai.operation.name"
CALL = "gen_ai.tool.call.id"
STATUS = "kuma.langchain.tool.status"


def installed(module):
    try:
        return find_spec(module) is not None
    except ModuleNotFoundError:
        return False


class FactoryTests(unittest.TestCase):
    def test_legacy_and_genai_distributions_share_one_selection(self):
        from importlib.metadata import PackageNotFoundError

        with (
            patch.object(wiring, "_OWNED", {}),
            patch.object(wiring, "version") as version,
        ):
            self.assertEqual(wiring.default_backend("anthropic"), "genai")
            version.assert_not_called()
            version.return_value = "1.3b0"
            self.assertEqual(wiring.default_backend("openai"), "genai")
            version.side_effect = [PackageNotFoundError(), "0.1.76"]
            self.assertEqual(wiring.default_backend("langgraph"), "openinference")
            version.side_effect = PackageNotFoundError()
            self.assertEqual(wiring.default_backend("langchain"), "genai")
            legacy = Mock(is_instrumented_by_opentelemetry=False)
            wiring._OWNED["langchain"] = (object(), legacy)
            self.assertEqual(wiring.default_backend("langchain"), "genai")
            legacy.is_instrumented_by_opentelemetry = True
            self.assertEqual(wiring.default_backend("langgraph"), "openinference")

    def test_lazy_registration_and_errors(self):
        factory = InstrumentationFactory()
        build = Mock()
        factory.register("demo", build)
        self.assertEqual(factory.frameworks(), ("demo",))
        self.assertTrue(factory.supports("demo"))
        for name in ("demo", "existing", " ", ""):
            with self.assertRaises(ValueError):
                factory.register(name, build)
        with self.assertRaises(kuma.ConfigurationError):
            factory.create("missing")
        build.assert_not_called()
        self.assertIs(factory.create("demo"), build.return_value)
        build.assert_called_once_with()
        self.assertFalse(DEFAULT_FACTORY.supports("demo"))

    def test_missing_dependency_is_sanitized(self):
        with (
            patch.object(
                DEFAULT_FACTORY, "create", side_effect=ImportError("sensitive")
            ),
            self.assertRaises(kuma.ConfigurationError) as exc,
        ):
            wiring.prepare_instrumentation("openai", None, "genai")
        self.assertIn("capture-genai-openai", str(exc.exception))
        self.assertIsNone(exc.exception.__context__)
        self.assertNotIn("sensitive", str(exc.exception))

    def test_selected_legacy_backend_is_inherited_and_existing_is_untouched(self):
        provider = object()
        with (
            patch.object(wiring, "_SELECTION", None),
            patch.object(wiring, "_OWNED", {}),
            patch.object(wiring, "version", return_value="1.3b0"),
            patch.object(wiring, "_probe_hook") as probe,
            patch.object(DEFAULT_FACTORY, "create") as create,
        ):
            probe.return_value = ("openai", Mock(is_instrumented_by_opentelemetry=True))
            kuma.instrument(
                "openai",
                tracer_provider=provider,
                instrumentation_backend="openinference",
            )
            wiring.capture_instrumentation(None, None)
            probe.assert_called_with("openai", None)
            create.assert_not_called()
            self.assertEqual(
                wiring.capture_instrumentation("existing", provider)[1]["status"],
                "application_owned",
            )
            wiring.capture_instrumentation("openai", provider, "genai")
            create.assert_called_once_with("openai")
            kuma.instrument(False)
            wiring.capture_instrumentation(None, None)
            self.assertEqual(create.call_count, 1)
            kuma.instrument("openai", tracer_provider=provider)
            self.assertEqual(create.call_count, 2)

    def test_native_provider_is_checked_before_creating_hooks(self):
        adapter = Mock(model_framework=None)
        chosen = object()
        adapter.check_native.side_effect = kuma.ConfigurationError("wrong provider")
        with self.assertRaises(kuma.ConfigurationError):
            wiring._prepare_adapter(adapter, None, chosen)
        adapter.check_native.assert_called_once_with(chosen)
        adapter.create_instrumentor.assert_not_called()
        adapter.check_native.side_effect = None
        hook, provider = wiring._prepare_adapter(adapter, None, chosen)
        self.assertIs(hook, adapter.create_instrumentor.return_value)
        self.assertIs(provider, chosen)

    def test_agent_uses_model_provider_and_rejects_unverified_binding(self):
        adapter = Mock(check_native=None, model_framework="openai")
        model_provider = object()
        with patch.object(wiring, "prepare_instrumentation") as prepare:
            prepare.return_value = (model_provider, {"status": "kuma_reused"})
            hook, provider = wiring._prepare_adapter(adapter, None, object())
            prepare.assert_called_once_with("openai", None, "genai")
            self.assertIs(hook, adapter.create_instrumentor.return_value)
            self.assertIs(provider, model_provider)
            prepare.return_value = (
                model_provider,
                {"status": "external_binding_unverified"},
            )
            with self.assertRaisesRegex(kuma.ConfigurationError, "existing mode"):
                wiring._prepare_adapter(adapter, model_provider, model_provider)

    def test_external_provider_keeps_ownership(self):
        adapter = Mock(family="openai")
        adapter.external_type.__name__ = "OpenAIInstrumentor"
        adapter.external_type.return_value.is_instrumented_by_opentelemetry = True
        provider = object()
        with (
            patch.object(wiring, "_OWNED", {}),
            patch.object(DEFAULT_FACTORY, "create", return_value=adapter),
        ):
            chosen, status = wiring.prepare_instrumentation("openai", provider, "genai")
        self.assertIs(chosen, provider)
        self.assertEqual(status["status"], "external_binding_unverified")
        adapter.create_instrumentor.assert_not_called()


@unittest.skipUnless(
    installed("opentelemetry.instrumentation.genai.langchain")
    and installed("langgraph"),
    "requires capture-genai-langgraph",
)
class LangGraphTests(unittest.TestCase):
    def setUp(self):
        from opentelemetry.sdk.trace import TracerProvider

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name).resolve() / "repo"
        self.store = self.repo.parent / "store"
        self.repo.mkdir()
        self.store.mkdir()
        self.provider = TracerProvider(shutdown_on_exit=False)
        self.addCleanup(self.provider.shutdown)
        for ctx in (
            patch.dict(os.environ, {MODE: "SPAN_ONLY"}),
            patch.object(wiring, "_OWNED", {}),
            patch.object(wiring, "_SELECTION", None),
            warnings.catch_warnings(),
        ):
            ctx.__enter__()
            self.addCleanup(ctx.__exit__, None, None, None)
        warnings.simplefilter("ignore", kuma.RawContentWarning)
        self.addCleanup(self.uninstall)

    def uninstall(self):
        for _, hook in wiring._OWNED.values():
            hook.uninstrument()

    def capture(self):
        return kuma.capture(
            "Add 2 and 3",
            repo_path=self.repo,
            storage_path=self.store,
            framework="langgraph",
            tracer_provider=self.provider,
            auto_upload=False,
        )

    def test_model_without_name_keeps_real_output_and_tool(self):
        from langchain.agents import create_agent
        from langchain_core.language_models.chat_models import BaseChatModel
        from langchain_core.messages import AIMessage, ToolMessage
        from langchain_core.outputs import ChatGeneration, ChatResult
        from langchain_core.tools import tool

        class Model(BaseChatModel):
            @property
            def _llm_type(self):
                return "local"

            def bind_tools(self, tools, **kwargs):
                return self

            def _generate(self, messages, **kwargs):
                if isinstance(messages[-1], ToolMessage):
                    msg = AIMessage(content="Answer is 5")
                else:
                    msg = AIMessage(
                        content="",
                        tool_calls=[
                            {"name": "add", "args": {"a": 2, "b": 3}, "id": "calc_1"}
                        ],
                    )
                return ChatResult(generations=[ChatGeneration(message=msg)])

        @tool
        def add(a: int, b: int) -> int:
            """Add two numbers."""
            return a + b

        with self.capture() as session:
            agent = create_agent(Model(), [add])
            agent.invoke({"messages": [("user", "Add 2 and 3")]})
        doc = session.export()
        spans = doc["observation"]["spans"]
        chats = [s for s in spans if s["attributes"].get(OP) == "chat"]
        self.assertEqual(len(chats), 2)
        for chat in chats:
            self.assertNotIn("gen_ai.request.model", chat["attributes"])
            self.assertEqual(chat["model_content"]["output"]["status"], "present")
        (execution,) = [s for s in spans if s["attributes"].get(OP) == "execute_tool"]
        self.assertEqual(execution["status"], "unset")
        self.assertEqual(execution["attributes"][STATUS], "success")
        self.assertEqual(execution["attributes"][CALL], "calc_1")
        self.assertEqual(execution["attributes"]["gen_ai.tool.call.result"], 5)
        from kuma._trace_check import _analyze, prepare_capture_upload

        self.assertEqual(
            execution["scope"],
            {
                "name": "opentelemetry.instrumentation.genai.langchain",
                "version": "1.3b0",
            },
        )
        atif = kuma.capture_to_atif(doc, redact_sensitive=False)
        for source in (doc, atif):
            report = _analyze(source, redact_sensitive=False)
            self.assertEqual(report["exit_code"], 0, report["findings"])
        submission = prepare_capture_upload(doc, redact_sensitive=False)
        self.assertEqual(_analyze(submission, redact_sensitive=False)["exit_code"], 0)
        self.assertEqual(execution["status"], "unset")
        # A raw local observation alone is not admissible as a cloud observation.
        with patch("kuma._trace_check.normalize_trace") as mapping:
            report = _analyze(doc["observation"], redact_sensitive=False)
            self.assertIn(
                "observation_rejected", {f["code"] for f in report["findings"]}
            )
            mapping.assert_not_called()

        # Changing the exported source must not let a conflicting declaration win.
        result = atif["steps"][1]["observation"]["results"][0]
        result["extra"]["ok"] = False
        report = _analyze(atif, redact_sensitive=False)
        self.assertIn("tool_status_unknown", {f["code"] for f in report["findings"]})
        del result["extra"]["ok"]
        execution["status"] = "error"
        report = _analyze(doc, redact_sensitive=False)
        self.assertIn("tool_status_unknown", {f["code"] for f in report["findings"]})
        execution["status"] = "unset"
        del execution["attributes"][STATUS]
        report = _analyze(doc, redact_sensitive=False)
        self.assertIn("tool_status_unknown", {f["code"] for f in report["findings"]})
        steps = atif["steps"]
        self.assertEqual(steps[-1]["message"], "Answer is 5")
        self.assertEqual(
            steps[1]["observation"]["results"][0]["source_call_id"], "calc_1"
        )

    def test_direct_dispatch_is_recorded_once_and_nested_calls_survive(self):
        from langchain_core.tools import tool

        @kuma.tool
        def child(x: int) -> int:
            return x + 1

        @kuma.tool
        def outer(x: int) -> int:
            """A real nested call must still be recorded."""
            return child(x)

        wrapped = tool("renamed", outer)
        with self.capture() as session:
            for key in ("t1", "t2"):
                result = wrapped.invoke(
                    {
                        "name": "renamed",
                        "args": {"x": 2},
                        "id": key,
                        "type": "tool_call",
                    }
                )
                self.assertEqual(result.content, "3")
            self.assertEqual(outer(2), 3)
        spans = session.export()["observation"]["spans"]
        tools = [
            s["attributes"] for s in spans if s["attributes"].get(OP) == "execute_tool"
        ]
        self.assertEqual(len(tools), 6)
        self.assertEqual(
            {a[CALL] for a in tools if a["gen_ai.tool.name"] == "renamed"}, {"t1", "t2"}
        )
        self.assertEqual(sum(a["gen_ai.tool.name"] == "child" for a in tools), 3)
        self.assertEqual(len({a[CALL] for a in tools}), 6)

    def test_parallel_manual_decorators_and_recursive_calls(self):
        from langchain_core.tools import tool

        @kuma.tool
        async def recursive(n: int) -> int:
            """Re-enter the same callable once."""
            await asyncio.sleep(0)
            return await recursive(n - 1) if n else 0

        wrapped = tool(recursive)

        async def run():
            await asyncio.gather(
                *(
                    wrapped.ainvoke(
                        {
                            "name": "recursive",
                            "type": "tool_call",
                            "id": key,
                            "args": {"n": 1},
                        }
                    )
                    for key in ("left", "right")
                )
            )

        with self.capture() as session:
            asyncio.run(run())
        spans = session.export()["observation"]["spans"]
        self.assertEqual(len(spans), 4)
        self.assertEqual(
            {s["attributes"][CALL] for s in spans if STATUS in s["attributes"]},
            {"left", "right"},
        )
        self.assertEqual(len({s["attributes"][CALL] for s in spans}), 4)

    def test_reusing_an_id_does_not_hide_a_second_execution(self):
        from langchain_core.tools import tool

        @tool
        @kuma.tool
        def repeated(a: int) -> int:
            """Increment."""
            return a + 1

        with self.capture() as session:
            for a in (1, 2):
                repeated.invoke(
                    {
                        "name": "repeated",
                        "args": {"a": a},
                        "id": "same",
                        "type": "tool_call",
                    }
                )
        spans = session.export()["observation"]["spans"]
        self.assertEqual([s["attributes"][CALL] for s in spans], ["same", "same"])
        self.assertEqual(len({s["span_id"] for s in spans}), 2)

    def test_error_preserves_caller_exception_and_manual_tracking(self):
        from langchain_core.tools import tool

        @kuma.tool
        def fail(a: int) -> int:
            """Fail."""
            raise RuntimeError("expected")

        wrapped = tool(fail)
        with self.capture() as session:
            with self.assertRaisesRegex(RuntimeError, "expected"):
                wrapped.invoke(
                    {
                        "name": "fail",
                        "args": {"a": 1},
                        "id": "fail-1",
                        "type": "tool_call",
                    }
                )
            with self.assertRaisesRegex(RuntimeError, "expected"):
                fail(1)
        spans = session.export()["observation"]["spans"]
        self.assertEqual([s["status"] for s in spans], ["error", "error"])
        self.assertEqual(spans[0]["attributes"][CALL], "fail-1")
        self.assertNotEqual(spans[1]["attributes"][CALL], "fail-1")

    def test_agent_identity_in_local_export_and_upload_preparation(self):
        from langchain.agents import create_agent
        from langchain_core.language_models.fake_chat_models import FakeListChatModel

        from kuma._trace_admission import partition_source
        from kuma._trace_check import prepare_capture_upload

        for metadata, expected in (
            ({"agent_version": "1.2"}, "1.2"),
            ({"gen_ai.agent.version": "v3"}, "v3"),
            ({"agent_version": "1", "gen_ai.agent.version": "2"}, None),
            ({}, None),
        ):
            with self.subTest(metadata=metadata), self.capture() as session:
                agent = create_agent(FakeListChatModel(responses=["5"]), name="calc")
                agent.invoke(
                    {"messages": [("user", "Add 2 and 3")]},
                    config={"metadata": metadata, "run_name": "example"},
                )
            doc = session.export()
            spans = doc["observation"]["spans"]
            (root,) = [s for s in spans if not s.get("parent_span_id")]
            self.assertEqual(root["attributes"].get("gen_ai.agent.version"), expected)
            atif = kuma.capture_to_atif(doc, redact_sensitive=False)
            identity = atif["agent"]
            self.assertEqual(identity["name"], "calc")
            self.assertEqual(identity["version"], expected or "unknown")
            self.assertEqual(identity["extra"]["identity_source"], "root_agent_span")
            self.assertEqual("version_source" in identity["extra"], expected is None)
            submission = prepare_capture_upload(doc, redact_sensitive=False)
            uploaded = partition_source(
                submission["bundle"]["events"], redact_sensitive=False
            )
            self.assertEqual(uploaded["agent"], identity)
            explicit = kuma.capture_to_atif(
                doc, agent_name="custom", agent_version="9", redact_sensitive=False
            )
            self.assertEqual(
                explicit["agent"],
                {
                    "name": "custom",
                    "version": "9",
                    "extra": {"identity_source": "caller_declaration"},
                },
            )
            with self.assertRaises(kuma.ValidationError):
                kuma.capture_to_atif(doc, agent_name="custom", redact_sensitive=False)

    def test_known_model_hook_reuse_and_stream(self):
        from langchain_core.language_models.fake_chat_models import FakeListChatModel

        with self.capture() as session:
            provider, info = wiring.prepare_instrumentation("langchain", None, "genai")
            self.assertIs(provider, self.provider)
            self.assertEqual(info["status"], "kuma_reused")
            with self.assertRaises(kuma.ConfigurationError):
                wiring.prepare_instrumentation("langgraph", object(), "genai")
            model = FakeListChatModel(responses=["hello"])
            chunks = model.stream(
                "question", config={"metadata": {"ls_model_name": "local-demo"}}
            )
            self.assertEqual("".join(chunk.content for chunk in chunks), "hello")
        (chat,) = session.export()["observation"]["spans"]
        self.assertEqual(chat["attributes"]["gen_ai.request.model"], "local-demo")
        self.assertIn("hello", str(chat["model_content"]["output"]))

    def test_content_opt_out(self):
        from langchain_core.language_models.fake_chat_models import FakeListChatModel

        os.environ[MODE] = "NO_CONTENT"
        with self.capture() as session:
            FakeListChatModel(responses=["private-output"]).invoke("private-input")
        (chat,) = session.export()["observation"]["spans"]
        self.assertEqual(chat["attributes"][OP], "chat")
        self.assertNotIn("private-output", str(chat))
        self.assertNotIn("private-input", str(chat))

    def test_concurrent_tools_error_success_and_unknown(self):
        from langchain_core.tools import ToolException, tool

        @tool
        async def lookup(key: int) -> int:
            """Synthetic lookup."""
            await asyncio.sleep(0)
            if key < 0:
                raise ToolException("unavailable")
            return key

        lookup.handle_tool_error = True

        async def run():
            await asyncio.gather(
                *(
                    lookup.ainvoke(
                        {
                            "name": "lookup",
                            "type": "tool_call",
                            "id": str(key),
                            "args": {"key": key},
                        }
                    )
                    for key in (1, -1)
                )
            )
            await lookup.ainvoke({"key": 3})

        with self.capture() as session:
            asyncio.run(run())
        spans = session.export()["observation"]["spans"]
        self.assertEqual(len(spans), 3)
        attrs = [s["attributes"] for s in spans]
        (standalone,) = [a[CALL] for a in attrs if STATUS not in a]
        self.assertTrue(standalone.startswith("kuma-execution:"))
        self.assertEqual(
            {a.get(CALL): a.get(STATUS) for a in attrs},
            {"1": "success", "-1": "error", standalone: None},
        )


if __name__ == "__main__":
    unittest.main()
