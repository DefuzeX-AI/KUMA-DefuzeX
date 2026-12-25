"""Local SDK regressions for observer, saved replay, consent and prompt generation."""

import asyncio
import copy
import io
import json
import os
import tempfile
import unittest
import warnings
from contextlib import redirect_stdout
from contextvars import copy_context
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import kuma
from kuma.capture_v2.instrumentation import DEFAULT_FACTORY, InstrumentationFactory
from kuma.capture_v2.instrumentation.adapter import list_adapters
from kuma.capture_v2.integration import IntegrationService
from kuma.errors import ConfigurationError

PLUGIN = """
from kuma.capture_v2.integration.contracts import InstrumentationCapabilities

class Plugin:
    capabilities = InstrumentationCapabilities(agent=True, model=True, tool=True, streaming=True)
    observer = None
    def install(self, observer):
        self.observer = observer
    def uninstall(self):
        self.observer = None
    def is_installed(self):
        return self.observer is not None

def create_plugin():
    return Plugin()
"""

PROPOSAL = {
    "role": "assistant",
    "content": "",
    "tool_calls": [{"name": "add", "args": {"a": 2, "b": 3}, "id": "call1"}],
}
MAPPING = {
    "schema_version": "kuma.mapping.v1",
    "match": {"scope": "example.agent", "version": "1", "operation_source": "event"},
    "operations": {
        "inference": {
            "operation": "chat",
            "attributes": {
                "gen_ai.input.messages": "input_data",
                "gen_ai.output.messages": "output_data",
            },
        },
        "dispatch": {
            "operation": "execute_tool",
            "attributes": {
                "gen_ai.tool.name": "function",
                "gen_ai.tool.call.id": "correlation",
                "gen_ai.tool.call.arguments": "args",
                "gen_ai.tool.call.result": "value",
            },
            "outcome": {
                "source": "state",
                "values": {"completed": "success", "failed": "error"},
            },
        },
    },
}


def execution(doc):
    (tool,) = [
        s
        for s in doc["observation"]["spans"]
        if s["attributes"].get("gen_ai.tool.call.id") == "call1"
    ]
    return tool


class IntegrationFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "repo"
        self.store = self.root / "store"
        self.repo.mkdir()
        self.store.mkdir()
        self.env = patch.dict(
            os.environ,
            {"OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "SPAN_ONLY"},
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        ctx = warnings.catch_warnings()
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        warnings.simplefilter("ignore", kuma.RawContentWarning)
        self.paths = {"repo_path": self.repo, "storage_path": self.store}

    def write(self, name, value):
        (self.repo / name).write_text(
            value if isinstance(value, str) else json.dumps(value), encoding="utf-8"
        )

    def manifest(self, **modules):
        self.write(
            "manifest.json",
            {
                "schema_version": "kuma.integration.v1",
                "name": "test",
                "version": "1",
                "framework": "custom",
                **modules,
            },
        )

    def capture(self, **kwargs):
        return kuma.capture(
            "Add 2 and 3", integration=self.repo, **self.paths, **kwargs
        )


class IntegrationTests(IntegrationFixture):
    def test_contracts_and_scope(self):
        self.manifest(mapping="../other.json")
        with self.assertRaises(ConfigurationError):
            IntegrationService.register(self.repo)
        self.manifest(tools="tools.json")
        catalog = {
            "schema_version": "kuma.tools.v1",
            "tools": [{"name": "add", "agent_scope": "agent", "aliases": ["plus"]}],
        }
        self.write("tools.json", catalog)
        reg = IntegrationService.register(self.repo)
        self.assertEqual(reg.tools.resolve("plus", agent_scope="agent").name, "add")
        self.assertIsNone(reg.tools.resolve("plus", agent_scope="other"))
        catalog["tools"].append({"name": "plus", "agent_scope": "agent"})
        self.write("tools.json", catalog)
        with self.assertRaises(ConfigurationError):
            IntegrationService.register(self.repo)
        self.manifest(mapping="map.json")
        rule = copy.deepcopy(MAPPING)
        rule["operations"]["dispatch"]["attributes"]["status"] = "state"
        self.write("map.json", rule)
        with self.assertRaises(ConfigurationError):
            IntegrationService.register(self.repo)

    def test_repair_uses_live_adapter_metadata_without_loading_hooks(self):
        factory = InstrumentationFactory()

        def unexpected():
            self.fail("discovery should not import or create an adapter")

        factory.register("new_sdk", unexpected, capabilities=("tool", "model"))
        with patch(
            "kuma.capture_v2.instrumentation.adapter.main.DEFAULT_FACTORY", factory
        ):
            snapshot = list_adapters()
            self.assertEqual(snapshot, {"new_sdk": ("model", "tool")})
            snapshot.clear()
            factory.register("another_sdk", unexpected, capabilities=("agent",))
            prompt = IntegrationService.initialize(
                [{"code": "reply_missing", "location": "/observation/spans"}]
            )
            self.assertIn(json.dumps(list_adapters(), sort_keys=True), prompt)
            self.assertIn("another_sdk", prompt)
            self.assertIn("kuma.tools.v1", prompt)
            self.assertIn("ask the user", prompt)
            self.assertIn("model_end(handle, [message])", prompt)
            self.assertIn('"framework": "custom"', prompt)

        self.assertEqual(tuple(list_adapters()), DEFAULT_FACTORY.frameworks())
        self.assertEqual(list_adapters()["openai"], ("model",))
        self.assertEqual(list_adapters()["langgraph"], list_adapters()["langchain"])
        self.assertEqual(DEFAULT_FACTORY.capabilities("existing"), ())

    def test_upload_cli_keeps_prompt_on_sdk_result_only(self):
        from kuma.capture_cli import cmd_capture_upload

        original = {
            "upload_status": "blocked",
            "upload_error": "reply_missing",
            "uploaded_trace_id": None,
            "upload_findings": [{"code": "reply_missing", "location": "/"}],
        }
        sdk_result = {**original, "repair_prompt": "Detailed SDK instructions"}
        args = SimpleNamespace(capture_id="test", **self.paths)
        with (
            patch("kuma._capture_upload.upload_capture", return_value=sdk_result),
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(cmd_capture_upload(args), 2)
        self.assertEqual(json.loads(output.getvalue()), original)
        self.assertIn("repair_prompt", sdk_result)

    def test_prompt_filters(self):
        self.assertIn("kuma.tools.v1", IntegrationService.initialize())
        self.assertIsNone(IntegrationService.initialize([{"code": "unauthorized"}]))
        text = IntegrationService.initialize(
            [
                {
                    "code": "tool_status_unknown",
                    "location": "/events/0",
                    "fix": "doSomethingPrivate",
                }
            ]
        )
        self.assertIn("tool_status_unknown", text)
        self.assertNotIn("doSomethingPrivate", text)
        self.assertIn("/events/0", text)
        text = IntegrationService.initialize(
            [{"code": "tool_status_unknown", "location": "/events/privateCanary"}]
        )
        self.assertNotIn("privateCanary", text)


@unittest.skipUnless(
    find_spec("opentelemetry") and find_spec("opentelemetry.sdk"), "needs otel"
)
class ObserverTests(IntegrationFixture):
    def setUp(self):
        super().setUp()
        from opentelemetry.sdk.trace import TracerProvider

        self.provider = TracerProvider(shutdown_on_exit=False)
        self.addCleanup(self.provider.shutdown)
        self.manifest(instrumentation="hooks.py")
        self.write("hooks.py", PLUGIN)

    def test_capture_and_trajectory(self):
        with self.capture(auto_upload=False) as session:
            observer = session._registration.observer
            plugin = session._registration.plugin
            observer.tool_register(
                {"name": "sum", "aliases": ["add"], "type": "function"}
            )
            with observer.agent_start("math", version="1.2") as agent:
                with observer.model_start("add") as model:
                    observer.model_end(model, PROPOSAL)
                with observer.tool_start("add", "call1", {"a": 2, "b": 3}) as call:
                    observer.tool_end(call, 2 + 3)
                with observer.model_start("tool result: 5") as model:
                    observer.model_chunk(model, "Answer ")
                    observer.model_chunk(model, "5")
                    observer.model_end(model)
                observer.agent_end(agent)
        self.assertFalse(plugin.is_installed())
        self.assertFalse(observer.active)
        doc = session.export()
        report = IntegrationService.validate(doc)
        self.assertEqual(report["exit_code"], 0, report["findings"])
        atif = kuma.capture_to_atif(doc)
        self.assertEqual(atif["agent"]["name"], "math")
        self.assertEqual(atif["steps"][-1]["message"], "Answer 5")
        self.assertEqual(
            atif["steps"][1]["observation"]["results"][0]["source_call_id"], "call1"
        )
        self.assertEqual(execution(doc)["attributes"]["gen_ai.tool.type"], "function")

    def test_prompt_tool_policy_and_local_catalog_are_separate(self):
        self.manifest(instrumentation="hooks.py", tools="tools.json")
        self.write(
            "tools.json",
            {
                "schema_version": "kuma.tools.v1",
                "tools": [{"name": "add", "type": "function", "aliases": ["sum"]}],
            },
        )
        policy = {
            "name": "add",
            "description": "Sum two integers",
            "availability": "Available to the calculator",
            "input_schema": {"type": "object"},
            "output_schema": None,
            "use_when": [],
            "avoid_when": [],
            "prerequisites": [],
            "effects": [],
            "expected_errors": [],
        }
        for tools in (None, [policy]):
            with self.capture(auto_upload=False, tools=tools) as session:
                self.assertEqual(session.tool_registry.resolve("sum").name, "add")
                observer = session._registration.observer
                with observer.agent_start("math") as agent:
                    with observer.model_start("add") as model:
                        observer.model_end(model, [PROPOSAL])
                    with observer.tool_start("add", "call1", {"a": 2, "b": 3}) as call:
                        observer.tool_end(call, 5)
                    with observer.model_start("tool result: 5") as model:
                        observer.model_end(
                            model, [{"role": "assistant", "content": "5"}]
                        )
                    observer.agent_end(agent)
            doc = session.export()
            self.assertEqual(IntegrationService.validate(doc)["exit_code"], 0)
            self.assertEqual(doc["requirements"]["tools"], tools)
            atif = kuma.capture_to_atif(doc)
            self.assertEqual(atif["agent"]["version"], "unknown")
            self.assertEqual(
                atif["extra"]["kuma_capture"]["recorded_requirements"]["tools"], tools
            )
            self.assertEqual(atif["steps"][1]["tool_calls"][0]["tool_call_id"], "call1")

    def test_overlap_uses_the_same_registered_capabilities_as_discovery(self):
        registration = IntegrationService.register(self.repo)
        for name, capabilities in list_adapters().items():
            if "model" in capabilities:
                with (
                    self.subTest(name=name),
                    self.assertRaisesRegex(ConfigurationError, "overlap"),
                ):
                    registration.prepare(name)

    def test_failed_uninstall_and_nested_integration(self):
        self.write(
            "hooks.py",
            PLUGIN.replace(
                "self.observer = None", "raise RuntimeError('cannot detach')"
            ),
        )
        with (
            patch("kuma._capture_upload._send") as send,
            self.capture(auto_upload=True) as session,
        ):
            observer = session._registration.observer

            @kuma.capture("other", integration=self.store, **self.paths)
            def nested():
                self.fail()

            with self.assertRaises(ConfigurationError):
                nested()
            with observer.model_start("question") as call:
                observer.model_end(call, "answer")
        send.assert_not_called()
        self.assertIn(
            "trace_capture_failed", session.export()["observation"]["reasons"]
        )

    def test_manual_tool_and_custom_dispatch_share_call(self):
        @kuma.tool
        def add(a, b):
            return a + b

        with self.capture(auto_upload=False) as session:
            obs = session._registration.observer
            with obs.agent_start("math") as agent:
                with obs.model_start("add") as model:
                    obs.model_end(model, PROPOSAL)
                with obs.tool_start(
                    "add", "call1", {"a": 2, "b": 3}, function=add
                ) as tool:
                    obs.tool_end(tool, add(2, 3))
                with obs.model_start("result") as model:
                    obs.model_end(model, "Answer 5")
                obs.agent_end(agent)
        doc = session.export()
        self.assertEqual(len(doc["observation"]["spans"]), 4)
        self.assertEqual(IntegrationService.validate(doc)["status"], "pass")

    def test_parallel_registration_conflict_leaves_owner_active(self):
        async def run():
            ready = asyncio.Event()
            done = asyncio.Event()

            async def owner():
                async with self.capture(auto_upload=False) as session:
                    ready.set()
                    await done.wait()
                    obs = session._registration.observer
                    with obs.model_start("first") as handle:
                        obs.model_end(handle, "done")
                return session.export()

            async def second():
                await ready.wait()
                try:
                    with (
                        self.assertRaises(ConfigurationError),
                        warnings.catch_warnings(),
                    ):
                        warnings.simplefilter("ignore")
                        async with self.capture(auto_upload=False):
                            self.fail()
                finally:
                    done.set()
                self.assertIsNone(kuma.active_capture())

            return await asyncio.gather(owner(), second())

        doc, _ = asyncio.run(run())
        self.assertEqual(IntegrationService.validate(doc)["status"], "pass")

    def test_wrong_scope_and_missing_results(self):
        self.manifest(mapping="map.json")
        mapping = copy.deepcopy(MAPPING)
        mapping["match"]["version"] = "different"
        self.write("map.json", mapping)
        original = self.native(auto_upload=False).export()
        self.assertNotEqual(
            IntegrationService.validate(original, integration=self.repo)["exit_code"], 0
        )
        mapping["match"]["version"] = "1"
        self.write("map.json", mapping)
        tool = next(
            s
            for s in original["observation"]["spans"]
            if s["attributes"].get("event") == "dispatch"
        )
        tool["attributes"].pop("value")
        report = IntegrationService.validate(original, integration=self.repo)
        self.assertIn("tool_result_missing", {f["code"] for f in report["findings"]})

    def test_content_disabled_and_plugin_error(self):
        with (
            patch.dict(
                os.environ,
                {"OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "NO_CONTENT"},
            ),
            self.capture(auto_upload=False) as session,
        ):
            obs = session._registration.observer
            with obs.model_start("secret-question") as model:
                obs.model_end(model, "secret-answer")
        self.assertNotIn("secret-", json.dumps(session.export()))
        with (
            self.assertRaisesRegex(ValueError, "agent-failure"),
            self.capture(auto_upload=False) as session,
        ):
            obs = session._registration.observer
            with obs.tool_start("add", "call1", {}) as tool:
                raise ValueError("agent-failure")
        self.assertTrue(tool.closed)
        self.assertEqual(execution(session.export())["status"], "error")
        self.assertNotIn("agent-failure", json.dumps(session.export()))

    def test_async_rejection_prompt(self):
        async def run():
            async with self.capture(auto_upload=True) as session:
                observer = session._registration.observer
                with observer.model_start("private text") as model:
                    observer.model_cancel(model)
            return session

        with (
            patch("kuma._capture_upload._send") as send,
            self.assertWarns(RuntimeWarning),
        ):
            session = asyncio.run(run())
        send.assert_not_called()
        self.assertEqual(session.upload_status, "blocked")
        self.assertIn("reply_missing", session.repair_prompt)
        self.assertNotIn("private text", session.repair_prompt)
        with self.assertWarns(RuntimeWarning):
            result = kuma.upload_capture(session.capture_id, **self.paths)
        self.assertEqual(result["repair_prompt"], session.repair_prompt)

    def test_rollback(self):
        self.write(
            "hooks.py",
            PLUGIN.replace(
                "self.observer = observer",
                "self.observer = observer\n        raise RuntimeError('failure')",
            ),
        )
        with self.assertRaises(RuntimeError), warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with self.capture(auto_upload=False):
                self.fail()
        self.assertIsNone(kuma.active_capture())
        self.write("hooks.py", PLUGIN)
        with self.capture(auto_upload=False) as session:
            obs = session._registration.observer
            with obs.model_start("question") as model:
                obs.model_end(model, "5")
        self.assertEqual(
            IntegrationService.validate(session.export())["status"], "pass"
        )

    def native(self, state="completed", status=None, **kwargs):
        tracer = self.provider.get_tracer("example.agent", "1")
        with (
            kuma.capture(
                "add", tracer_provider=self.provider, **self.paths, **kwargs
            ) as session,
            tracer.start_as_current_span("root"),
        ):
            tracer.start_span(
                "model",
                attributes={
                    "event": "inference",
                    "input_data": "question",
                    "output_data": json.dumps(PROPOSAL),
                },
            ).end()
            tool = tracer.start_span(
                "tool",
                attributes={
                    "event": "dispatch",
                    "args": '{"a":2,"b":3}',
                    "value": 5,
                    "correlation": "call1",
                    "function": "add",
                    "state": state,
                },
            )
            if status:
                tool.set_status(status)
            tool.end()
            tracer.start_span(
                "model",
                attributes={
                    "event": "inference",
                    "input_data": "result",
                    "output_data": "Answer 5",
                },
            ).end()
        return session

    def test_offline_replay_without_python(self):
        doc = self.native(auto_upload=False).export()
        original = copy.deepcopy(doc)
        self.manifest(mapping="mapping.json", instrumentation="hooks.py")
        self.write("hooks.py", "raise AssertionError('must never run during replay')")
        self.write("mapping.json", MAPPING)
        self.assertTrue(IntegrationService.validate(doc)["exit_code"])
        report = IntegrationService.validate(doc, integration=self.repo)
        self.assertEqual(report["exit_code"], 0, report["findings"])
        self.assertEqual(doc, original)
        self.assertTrue(IntegrationService.validate(doc)["exit_code"])
        with patch("kuma._capture_upload._consent", return_value=None) as consent:
            result = kuma.upload_capture(
                doc["capture_id"], integration=self.repo, **self.paths
            )
        consent.assert_called_once()
        self.assertEqual(result["upload_error"], "upload_content_consent_required")
        self.assertNotIn("repair_prompt", result)

    def test_plain_upload_ignores_inherited_mapping(self):
        from kuma._trace_check import _analyze
        from kuma.capture_v2.trace_mapping.custom import validation_scope

        self.manifest(mapping="mapping.json")
        self.write("mapping.json", MAPPING)
        session = self.native(integration=self.repo, auto_upload=False)
        doc = session.export()

        def plain_upload():
            with (
                patch("kuma._capture_upload._consent", return_value=None) as consent,
                self.assertWarns(RuntimeWarning),
            ):
                result = kuma.upload_capture(session.capture_id, **self.paths)
            self.assertEqual(result["upload_error"], "tool_status_unknown")
            consent.assert_not_called()

        with validation_scope(session._registration.mapping, doc):
            inherited = copy_context()
            plain_upload()
            self.assertEqual(_analyze(doc)["exit_code"], 0)
        inherited.run(plain_upload)
        self.assertEqual(_analyze(doc)["findings"][0]["code"], "tool_status_unknown")

    def test_mapping_preserves_status_and_requires_dispatch(self):
        from opentelemetry.trace import StatusCode

        self.manifest(mapping="mapping.json")
        self.write("mapping.json", MAPPING)
        with patch("kuma._capture_upload._consent", return_value=None) as consent:
            session = self.native(integration=self.repo, auto_upload=True)
        consent.assert_called_once()
        self.assertIsNone(session.repair_prompt)
        doc = session.export()
        self.assertEqual(execution(doc)["status"], "unset")
        self.assertEqual(
            IntegrationService.validate(doc, integration=self.repo)["status"], "pass"
        )
        for state, status in [("unset", None), ("completed", StatusCode.ERROR)]:
            with self.assertWarns(RuntimeWarning):
                session = self.native(
                    state, status, integration=self.repo, auto_upload=True
                )
            self.assertEqual(session.upload_error, "tool_status_unknown")
            self.assertIn("kuma.tools.v1", session.repair_prompt)
