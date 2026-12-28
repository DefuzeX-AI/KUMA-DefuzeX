"""Explicit local mappings. Only detached attributes enter Capture's normal filters."""

import json
from contextlib import contextmanager

from ..._json_values import canonical_text
from ...errors import ConfigurationError
from ...evidence.trace_model_content import MODEL_OPERATIONS, map_model_content
from ...evidence.trace_tool_content import TOOL_CONTENT_KEYS, normalize_tool_content
from ...repository.case_artifact_io import _unique_object
from .. import ORIGINAL_OPERATION
from .base import OP, ToolOutcome
from .normalize import _OUTCOMES, _ProjectedSpan
from .strategies import DEFAULT_REGISTRY

_MISSING = object()


def _attribute(attrs, source):
    if isinstance(source, str):
        return attrs.get(source, _MISSING)
    value = attrs.get(source["source"], _MISSING)
    if value is _MISSING:
        return value
    if source.get("decode") == "json":
        value = json.loads(value, object_pairs_hook=_unique_object)
    for key in source.get("path", ()):
        if isinstance(value, dict) and isinstance(key, str):
            value = value.get(key, _MISSING)
        elif isinstance(value, list) and type(key) is int and key < len(value):
            value = value[key]
        else:
            return _MISSING
    return value


def _project_fields(original, rule):
    attrs = dict(original)
    for target, source in rule.get("attributes", {}).items():
        value = _attribute(original, source)
        if value is _MISSING:
            continue
        if target in original and canonical_text(
            original[target], ascii=True
        ) != canonical_text(value, ascii=True):
            raise ConfigurationError(
                "Custom field conflicts with recorded standard value"
            )
        key = source if isinstance(source, str) else source["source"]
        # A second unmasked copy of a projected body must not survive in attributes.
        if key != target and key != OP:
            attrs.pop(key, None)
        attrs[target] = value
    return attrs


def _outcome(rule, attrs):
    spec = rule.get("outcome")
    if spec is None:
        return ToolOutcome.UNKNOWN
    value = attrs.get(spec["source"])
    if type(value) is bool:
        value = "true" if value else "false"
    if not isinstance(value, str) or value.strip().lower() in {
        "",
        "unknown",
        "unset",
        "none",
        "null",
    }:
        return ToolOutcome.UNKNOWN
    return {"success": ToolOutcome.SUCCESS, "error": ToolOutcome.ERROR}.get(
        spec["values"].get(value), ToolOutcome.UNKNOWN
    )


class CustomMapping:
    """One integration per capture. Exact scope/version/operation lookup only."""

    def __init__(self, contract):
        self.contract = contract
        for source, rule in contract.operations.items():
            if any(
                DEFAULT_REGISTRY.resolve(contract.scope, contract.version, op)
                for op in (source, rule["operation"])
            ):
                raise ConfigurationError(
                    "Custom rule conflicts with a built-in strategy"
                )

    def match(self, scope, version, attrs):
        if (scope, version) != (self.contract.scope, self.contract.version):
            return None
        source = attrs.get(self.contract.operation_source)
        if self.contract.operation_source == OP and ORIGINAL_OPERATION in attrs:
            original = attrs[ORIGINAL_OPERATION]
            rule = (
                self.contract.operations.get(original)
                if isinstance(original, str)
                else None
            )
            if rule and rule["operation"] == source:
                return rule
        if isinstance(source, str):
            return self.contract.operations.get(source)
        return None

    def attributes(self, attrs, rule):
        from ..integration.contracts.mapping import TARGETS

        old = attrs.get(OP)
        new = rule["operation"]
        if (
            old is not None
            and old != new
            and (old in TARGETS or self.contract.operation_source != OP)
        ):
            raise ConfigurationError(
                "Custom operation contradicts a standard operation"
            )
        projected = _project_fields(attrs, rule)
        if old is not None and old != new:
            if ORIGINAL_OPERATION in attrs:
                raise ConfigurationError("Multiple operation projections")
            projected[ORIGINAL_OPERATION] = old
        projected[OP] = new
        return projected

    def project(self, span):
        scope = span.instrumentation_scope
        attrs = span.attributes
        if scope is None or not attrs:
            return span
        rule = self.match(scope.name, scope.version or "", attrs)
        return _ProjectedSpan(span, self.attributes(attrs, rule)) if rule else span

    def replay(self, document):
        """Project only surviving original fields in a validated, detached capture."""
        observation = document["observation"]
        reasons = set(observation["reasons"])
        for span in observation["spans"]:
            attrs = span["attributes"]
            rule = self.match(span["scope"]["name"], span["scope"]["version"], attrs)
            if not rule:
                continue
            attrs = self.attributes(attrs, rule)
            span["attributes"] = attrs
            if attrs[OP] in MODEL_OPERATIONS:
                _model(span, attrs)
                if any(
                    span["model_content"][direction]["status"] == "not_recorded"
                    for direction in ("input", "output")
                ):
                    reasons.add("trace_model_content_not_recorded")
            elif attrs[OP] == "execute_tool":
                _tool(span, attrs)
                if "not_recorded" in span["tool_content_status"].values():
                    reasons.add("trace_tool_content_not_recorded")
        if reasons and observation["capture_status"] == "complete":
            observation["capture_status"] = "partial"
        observation["reasons"] = sorted(reasons)

    def outcomes(self, spans):
        results = {}
        for span in spans:
            attrs = span["attributes"]
            rule = self.match(span["scope"]["name"], span["scope"]["version"], attrs)
            if (
                rule
                and attrs.get(OP) == "execute_tool"
                and rule["operation"] == "execute_tool"
            ):
                outcome = _outcome(rule, attrs)
                if outcome is not ToolOutcome.UNKNOWN:
                    results[span["trace_id"], span["span_id"]] = (attrs, outcome)
        return results


def _model(span, attrs):
    content, drops, _ = map_model_content(attrs, redact_sensitive=False)
    if drops:
        raise ConfigurationError("Invalid model content for replay")
    previous = span.setdefault("model_content", content)
    for direction in ("input", "output"):
        field = content[direction]
        if field["status"] == "present":
            if previous[direction]["status"] != "not_recorded" and canonical_text(
                previous[direction], ascii=True
            ) != canonical_text(field, ascii=True):
                raise ConfigurationError("Cannot replace recorded model content")
            previous[direction] = field
            attrs.pop(f"gen_ai.{direction}.messages", None)


def _tool(span, attrs):
    statuses = span.setdefault(
        "tool_content_status", {"arguments": "not_recorded", "result": "not_recorded"}
    )
    for key, field in TOOL_CONTENT_KEYS.items():
        if key in attrs and statuses[field] == "not_recorded":
            value, status = normalize_tool_content(
                attrs[key], redact=True, _redact_sensitive=False
            )
            if status != "present":
                raise ConfigurationError("Invalid tool content for replay")
            attrs[key] = value
            statuses[field] = status


@contextmanager
def validation_scope(mapping, document):
    """Carry exact execution evidence through the source, ATIF and import checks."""
    outcomes = mapping.outcomes(document["observation"]["spans"]) if mapping else None
    token = _OUTCOMES.set(outcomes)
    try:
        yield
    finally:
        _OUTCOMES.reset(token)
