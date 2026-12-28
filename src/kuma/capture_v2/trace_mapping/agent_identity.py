"""Read the declared identity of a single root agent in a validated capture."""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

from .. import AGENT_VERSION, agent_label
from .base import Span


class AgentIdentity(NamedTuple):
    name: str
    version: str | None


def root_agent_identity(spans: Iterable[Span]) -> AgentIdentity | None:
    """Only allow a direct root or an unambiguous agent under a recorded workflow."""
    spans = list(spans)
    workflows = {
        (s["trace_id"], s["span_id"])
        for s in spans
        if s.get("parent_span_id") is None
        and s["attributes"].get("gen_ai.operation.name") == "invoke_workflow"
        and "operation_source" not in s
        and "trace_id" in s
        and "span_id" in s
    }
    root = None
    for span in spans:
        parent = span.get("parent_span_id")
        if parent is not None and (span.get("trace_id"), parent) not in workflows:
            continue
        attrs = span["attributes"]
        if attrs.get("gen_ai.operation.name") != "invoke_agent":
            continue
        # Even an unnamed second agent makes the capture ambiguous. Never
        # promote callback-derived legacy operations or borrow a child's version.
        if root is not None or "operation_source" in span:
            return None
        name = agent_label(attrs.get("gen_ai.agent.name"))
        if name is None:
            return None
        root = AgentIdentity(name, agent_label(attrs.get(AGENT_VERSION)))
    return root
