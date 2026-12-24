"""Capture-only boundary tests. No optional SDK, model, credentials or network."""

import unittest
from types import SimpleNamespace

from kuma.capture_v2 import (
    ADK_SCOPE,
    ADK_VERSION,
    FUNCTION_STATUS,
    OPENAI_AGENTS_SCOPE,
    ORIGINAL_OPERATION,
)
from kuma.capture_v2.instrumentation import DEFAULT_FACTORY
from kuma.capture_v2.trace_mapping import (
    ToolOutcome,
    normalize_trace,
    root_agent_identity,
)
from kuma.capture_v2.trace_mapping.normalize import span_projector

OP = "gen_ai.operation.name"
CALL = "gen_ai.tool.call.id"
RESULT = "gen_ai.tool.call.result"


def tool(scope, version):
    return {
        "trace_id": "trace",
        "span_id": "tool",
        "scope": {"name": scope, "version": version},
        "attributes": {
            OP: "execute_tool",
            CALL: "call-id",
            RESULT: 0,
            "gen_ai.tool.type": "FunctionTool",
        },
        "status": "unset",
    }


class AgentAdapterTests(unittest.TestCase):
    def test_lazy_frameworks_and_owned_tool_evidence(self):
        for framework, scope, version in (
            ("openai_agents", OPENAI_AGENTS_SCOPE, "1.3b0"),
            ("google_adk", ADK_SCOPE, ADK_VERSION),
        ):
            self.assertTrue(DEFAULT_FACTORY.supports(framework))
            span = tool(scope, version)

            def outcome(owner=framework, status="kuma_enabled", span=span):
                return normalize_trace(
                    [span], {"framework": owner, "status": status}
                ).outcome_for(span)

            self.assertIsNone(outcome())  # a tool result alone does not prove success
            attrs = span["attributes"]
            attrs[FUNCTION_STATUS] = "success"
            self.assertIs(outcome(), ToolOutcome.SUCCESS)
            self.assertIsNone(outcome("langgraph"))
            self.assertIsNone(outcome(status="external_binding_unverified"))
            span["status"] = "error"
            self.assertIs(outcome(), ToolOutcome.CONFLICT)
            attrs[FUNCTION_STATUS] = "error"
            self.assertIs(outcome(), ToolOutcome.ERROR)
            attrs[FUNCTION_STATUS] = "success"
            span["status"] = "unset"
            del attrs[CALL]
            self.assertIsNone(outcome())
            attrs[CALL] = "call-id"
            del attrs[RESULT]
            self.assertIsNone(outcome())
            attrs[RESULT] = 1
            span["scope"]["version"] = "future"
            self.assertIsNone(outcome())

    def test_google_content_alias_does_not_mutate_provider_spans(self):
        project = span_projector("google_adk")
        span = SimpleNamespace(
            instrumentation_scope=SimpleNamespace(name=ADK_SCOPE, version=ADK_VERSION),
            attributes={OP: "generate_content", "gen_ai.output.messages": "answer"},
        )
        mapped = project(span)
        self.assertEqual(mapped.attributes[OP], "chat")
        self.assertEqual(mapped.attributes[ORIGINAL_OPERATION], "generate_content")
        self.assertEqual(span.attributes[OP], "generate_content")
        self.assertIs(mapped.instrumentation_scope, span.instrumentation_scope)
        span.instrumentation_scope.version = "unknown"
        self.assertIs(project(span), span)
        for framework in ("langchain", "openai_agents", "existing", "openai"):
            self.assertIsNone(span_projector(framework))

    def test_merge_requires_exact_adk_metadata_and_no_execution(self):
        project = span_projector("google_adk")
        attrs = {
            OP: "execute_tool",
            "gen_ai.tool.name": "(merged tools)",
            "gen_ai.tool.description": "(merged tools)",
            CALL: "batch",
            "gcp.vertex.agent.event_id": "batch",
        }
        span = SimpleNamespace(
            instrumentation_scope=SimpleNamespace(name=ADK_SCOPE, version=ADK_VERSION),
            attributes=attrs,
        )
        self.assertEqual(project(span).attributes[OP], "kuma.adk.merged_tools")
        for key, value in (
            (CALL, "other"),
            (RESULT, 0),
            ("gen_ai.tool.type", "FunctionTool"),
            ("gen_ai.tool.call.arguments", "{}"),
        ):
            span.attributes = {**attrs, key: value}
            self.assertIs(project(span), span)

    def test_workflow_parent_requires_same_trace_and_unique_direct_agent(self):
        workflow = {
            "trace_id": "t",
            "span_id": "w",
            "attributes": {OP: "invoke_workflow"},
        }
        agent = {
            "trace_id": "t",
            "span_id": "a",
            "parent_span_id": "w",
            "attributes": {OP: "invoke_agent", "gen_ai.agent.name": "calc"},
        }
        child = {**agent, "parent_span_id": "a", "span_id": "child"}
        self.assertEqual(root_agent_identity([agent, child, workflow]), ("calc", None))
        self.assertIsNone(root_agent_identity([agent, child]))
        self.assertIsNone(
            root_agent_identity([agent, {**workflow, "trace_id": "another"}])
        )
        self.assertIsNone(
            root_agent_identity([agent, {**agent, "span_id": "b"}, workflow])
        )
        self.assertIsNone(
            root_agent_identity([agent, {**workflow, "attributes": {OP: "chat"}}])
        )
