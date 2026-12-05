"""Legacy operation_source admission; GenAI capture no longer attaches OI provenance.

Older observations may still carry ``operation_source`` from OpenInference-era
captures. New GenAI instrumentor wiring does not emit this field.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

_TYPES = frozenset({"llm", "tool", "chain", "retriever", "unknown"})
_KINDS = frozenset({"LLM", "TOOL", "CHAIN", "AGENT", "RETRIEVER", "unknown"})
_MAPPING = {"llm": "chat", "tool": "execute_tool", "chain": "invoke_workflow"}


def project_source(
    span: Any, attributes: Mapping[str, Any]
) -> tuple[Any, dict[str, str] | None, set[str]]:
    """Pass attributes through without dialect provenance.

    GenAI instrumentors set ``gen_ai.operation.name`` natively. No callback
    wrapping or OpenInference kind projection is performed.
    """
    del span
    return attributes, None, set()


def validate_source(
    span: Mapping[str, Any], reasons: Sequence[str] | None = None
) -> None:
    """Validate optional legacy closed provenance when present on old artifacts.

    Omission is normal for GenAI-era captures. Malformed legacy fields still
    fail closed without echoing values.
    """
    if "operation_source" not in span:
        return
    source = span["operation_source"]
    if not isinstance(source, Mapping) or set(source) != {
        "source",
        "run_type",
        "openinference_kind",
    }:
        raise ValueError("Invalid operation source")
    if (
        source["source"] != "langchain_callback"
        or type(source["run_type"]) is not str
        or source["run_type"] not in _TYPES
        or type(source["openinference_kind"]) is not str
        or source["openinference_kind"] not in _KINDS
    ):
        raise ValueError("Invalid operation source")
    if reasons is None:
        return
    expected = _MAPPING.get(source["run_type"])
    unknown = expected is None
    conflict = expected is not None and (
        span["attributes"].get("gen_ai.operation.name") != expected
    )
    if unknown and "trace_operation_type_unknown" not in reasons:
        raise ValueError("Missing operation source diagnostic")
    if expected is None and "gen_ai.operation.name" in span["attributes"]:
        conflict = True
    if conflict and "trace_operation_type_conflict" not in reasons:
        raise ValueError("Missing operation source diagnostic")
