"""Root identity resolution needs only normalized spans, no framework SDK."""

import unittest
from copy import deepcopy

from kuma.capture_v2.trace_mapping import root_agent_identity


def agent(name="calc", version="1", *, op="invoke_agent", parent=None):
    return {
        "parent_span_id": parent,
        "name": "a display name",
        "scope": {"name": "some.library", "version": "9.0"},
        "attributes": {
            "gen_ai.operation.name": op,
            "gen_ai.agent.name": name,
            "gen_ai.agent.version": version,
            "gen_ai.request.model": "local-model",
            "gen_ai.workflow.name": "graph",
        },
    }


class AgentIdentityTests(unittest.TestCase):
    def test_selects_only_the_root_in_any_order_and_does_not_modify_it(self):
        outer = agent("parent", "v2")
        inner = agent("worker", "v3", parent="root")
        snapshot = deepcopy([outer, inner])
        for spans in ([outer, inner], [inner, outer]):
            self.assertEqual(root_agent_identity(spans), ("parent", "v2"))
        self.assertEqual([outer, inner], snapshot)
        self.assertIsNone(root_agent_identity([inner]))
        self.assertIsNone(root_agent_identity([agent(None), inner]))
        self.assertEqual(
            root_agent_identity([agent(version=None), inner]), ("calc", None)
        )

    def test_ambiguous_or_non_agent_sources_do_not_identify_an_agent(self):
        self.assertIsNone(root_agent_identity([]))
        for op in ("chat", "execute_tool", "invoke_workflow", "create_agent"):
            self.assertIsNone(root_agent_identity([agent(op=op)]))
        for name in ("other", None, "calc"):
            self.assertIsNone(root_agent_identity([agent(), agent(name)]))
        legacy = agent()
        legacy["operation_source"] = {"source": "langchain_callback"}
        self.assertIsNone(root_agent_identity([legacy]))

    def test_invalid_labels_do_not_leak_placeholders_or_break_conversion(self):
        for bad in (
            None,
            1,
            ["other"],
            " ",
            "x" * 201,
            "[redacted]",
            "a[REDACTED]",
            "[OMITTED: gap]",
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(root_agent_identity([agent(name=bad)]))
                self.assertEqual(
                    root_agent_identity([agent(version=bad)]), ("calc", None)
                )
        span = agent()
        del span["attributes"]["gen_ai.agent.name"]
        self.assertIsNone(root_agent_identity([span]))
