"""Capture finalize hook for sparse attribute delete/replace (Langfuse-style)."""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from .errors import ConfigurationError, ValidationError
from .evidence.trace_tool_content import TOOL_CONTENT_KEYS

# Attribute values admitted on observation spans after mapping.
AttributeValue = Any

MaskSpansHook = Callable[..., "MaskSpansResult | None"]


@dataclass(frozen=True, slots=True)
class SpanSnapshot:
    """Read-only view of one mapped observation span before finalize persist."""

    trace_id: str
    span_id: str
    parent_span_id: str | None
    name: str
    attributes: Mapping[str, AttributeValue]
    resource_attributes: Mapping[str, AttributeValue]
    scope_name: str
    scope_version: str


@dataclass(frozen=True, slots=True)
class MaskSpansParams:
    """One finalize batch passed to ``mask_spans`` (not necessarily a full trace)."""

    spans: Mapping[str, SpanSnapshot]


@dataclass(frozen=True, slots=True)
class SpanPatch:
    """Sparse attribute changes for one span.

    Deletes run first; ``set_attributes`` wins when the same key appears in both.
    Topology fields (ids, parent, name, timing, status, resource, scope) are not
    patchable through this API.
    """

    delete_attributes: Sequence[str] = ()
    set_attributes: Mapping[str, AttributeValue] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MaskSpansResult:
    """Sparse patches keyed by observation ``span_id``."""

    span_patches: Mapping[str, SpanPatch | None] = field(default_factory=dict)


def _frozen_mapping(value: Any) -> Mapping[str, AttributeValue]:
    if not isinstance(value, Mapping):
        return MappingProxyType({})
    return MappingProxyType(
        {key: copy.deepcopy(child) for key, child in value.items() if isinstance(key, str)}
    )


def _effective_attributes(span: Mapping[str, Any]) -> dict[str, AttributeValue]:
    """Attributes plus model_content bodies projected for mask decisions.

    KUMA moves chat/completion bodies into ``model_content`` and omits those
    source keys from span attributes. Project them back as
    ``gen_ai.input.messages`` / ``gen_ai.output.messages`` (when absent) so
    hooks can delete/replace them like raw OTel GenAI attributes.
    """
    attributes = {
        key: copy.deepcopy(value)
        for key, value in dict(span.get("attributes") or {}).items()
        if isinstance(key, str)
    }
    content = span.get("model_content")
    if isinstance(content, Mapping):
        for direction, key in (
            ("input", "gen_ai.input.messages"),
            ("output", "gen_ai.output.messages"),
        ):
            field = content.get(direction)
            if (
                isinstance(field, Mapping)
                and field.get("status") in {"present", "redacted"}
                and "value" in field
                and key not in attributes
            ):
                attributes[key] = copy.deepcopy(field["value"])
    return attributes


def _span_snapshot(span: Mapping[str, Any]) -> SpanSnapshot | None:
    span_id = span.get("span_id")
    trace_id = span.get("trace_id")
    name = span.get("name")
    if not isinstance(span_id, str) or not isinstance(trace_id, str):
        return None
    if not isinstance(name, str):
        name = ""
    parent = span.get("parent_span_id")
    scope = span.get("scope") if isinstance(span.get("scope"), Mapping) else {}
    return SpanSnapshot(
        trace_id=trace_id,
        span_id=span_id,
        parent_span_id=parent if isinstance(parent, str) else None,
        name=name,
        attributes=MappingProxyType(_effective_attributes(span)),
        resource_attributes=_frozen_mapping(span.get("resource")),
        scope_name=str(scope.get("name") or ""),
        scope_version=str(scope.get("version") or ""),
    )


def _validate_patch(patch: SpanPatch) -> SpanPatch:
    if not isinstance(patch, SpanPatch):
        raise ValidationError("mask_spans patches must be SpanPatch instances")
    deletes = patch.delete_attributes or ()
    if not isinstance(deletes, Sequence) or isinstance(deletes, (str, bytes)):
        raise ValidationError("delete_attributes must be a sequence of attribute keys")
    for key in deletes:
        if type(key) is not str or not key or len(key) > 256:
            raise ValidationError(
                "delete_attributes keys must be nonblank strings of at most 256 characters"
            )
    sets = patch.set_attributes or {}
    if not isinstance(sets, Mapping):
        raise ValidationError("set_attributes must be a mapping")
    for key, value in sets.items():
        if type(key) is not str or not key or len(key) > 256:
            raise ValidationError(
                "set_attributes keys must be nonblank strings of at most 256 characters"
            )
        if isinstance(value, Mapping) and key not in TOOL_CONTENT_KEYS:
            # Observation admission allows mappings only for known tool body keys.
            # Keep hook values scalar/sequence/tool-body shaped.
            pass
    return SpanPatch(
        delete_attributes=tuple(deletes),
        set_attributes=dict(sets),
    )


def _sync_tool_status(span: dict[str, Any], attributes: dict[str, Any]) -> None:
    """Keep tool_content_status consistent with patched tool body attributes."""
    statuses = span.get("tool_content_status")
    if not isinstance(statuses, dict):
        return
    for key, field_name in TOOL_CONTENT_KEYS.items():
        if key in attributes:
            if statuses.get(field_name) not in {"present", "redacted"}:
                statuses[field_name] = "redacted"
        elif statuses.get(field_name) in {"present", "redacted"}:
            statuses[field_name] = "not_recorded"
    span["tool_content_status"] = statuses


def _sync_model_content(
    span: dict[str, Any],
    attributes: dict[str, Any],
    *,
    deleted: set[str],
    replaced: set[str],
) -> set[str]:
    """Align model_content with patched body attributes when either side changed."""
    reasons: set[str] = set()
    content = span.get("model_content")
    if not isinstance(content, dict):
        return reasons
    directions = {
        "input": ("gen_ai.input.messages",),
        "output": ("gen_ai.output.messages",),
    }
    for direction, sources in directions.items():
        field = content.get(direction)
        if not isinstance(field, dict):
            continue
        touched = deleted.intersection(sources) or replaced.intersection(sources)
        if not touched and field.get("status") not in {"present", "redacted"}:
            continue
        if not touched:
            continue
        present = [source for source in sources if source in attributes]
        if present:
            content[direction] = {
                "status": "redacted",
                "value": attributes[present[0]],
            }
            reasons.add("trace_model_content_redacted")
        elif field.get("status") in {"present", "redacted"}:
            content[direction] = {"status": "not_recorded"}
            reasons.add("trace_model_content_not_recorded")
    span["model_content"] = content
    return reasons


def _reconcile_model_reasons(spans: list[Any], reasons: set[str]) -> None:
    model_statuses = {
        span["model_content"][direction]["status"]
        for span in spans
        if isinstance(span, dict) and isinstance(span.get("model_content"), dict)
        for direction in ("input", "output")
        if isinstance(span["model_content"].get(direction), dict)
        and "status" in span["model_content"][direction]
    }
    for status in (
        "not_recorded",
        "redacted",
        "sensitive_content",
        "size_limit",
        "invalid",
    ):
        reason = (
            "trace_model_content_sensitive"
            if status == "sensitive_content"
            else f"trace_model_content_{status}"
        )
        if status in model_statuses:
            reasons.add(reason)
        else:
            reasons.discard(reason)
    tool_statuses = {
        state
        for span in spans
        if isinstance(span, dict) and isinstance(span.get("tool_content_status"), dict)
        for state in span["tool_content_status"].values()
    }
    for state in tool_statuses:
        if state == "present":
            continue
        suffix = "sensitive" if state == "sensitive_content" else state
        reasons.add(f"trace_tool_content_{suffix}")


def apply_span_patches(
    observation: Mapping[str, Any], result: MaskSpansResult | None
) -> dict[str, Any]:
    """Apply sparse attribute patches to a detached observation document."""
    document = copy.deepcopy(dict(observation))
    if result is None:
        return document
    if not isinstance(result, MaskSpansResult):
        raise ValidationError("mask_spans must return MaskSpansResult or None")
    spans = document.get("spans")
    if not isinstance(spans, list) or not result.span_patches:
        return document
    by_id = {
        span["span_id"]: span
        for span in spans
        if isinstance(span, dict) and isinstance(span.get("span_id"), str)
    }
    reasons = set(document.get("reasons") or ())
    applied = False
    for span_id, patch in result.span_patches.items():
        if patch is None:
            continue
        span = by_id.get(span_id)
        if span is None:
            raise ValidationError(
                f"mask_spans patch refers to unknown span_id: {span_id}"
            )
        patch = _validate_patch(patch)
        attributes = dict(span.get("attributes") or {})
        deleted = set(patch.delete_attributes)
        replaced = set(patch.set_attributes)
        for key in patch.delete_attributes:
            attributes.pop(key, None)
        for key, value in patch.set_attributes.items():
            attributes[key] = copy.deepcopy(value)
        span["attributes"] = attributes
        _sync_tool_status(span, attributes)
        reasons.update(
            _sync_model_content(
                span, attributes, deleted=deleted, replaced=replaced
            )
        )
        applied = True
    if applied:
        reasons.add("trace_mask_applied")
        _reconcile_model_reasons(spans, reasons)
        document["spans"] = spans
        document["reasons"] = sorted(reasons)
    return document


def run_mask_spans(
    observation: Mapping[str, Any], hook: MaskSpansHook | None
) -> dict[str, Any]:
    """Build read-only snapshots, invoke ``mask_spans``, and apply returned patches.

    Local save, export and upload all see the patched observation. The hook must
    not mutate snapshots; return sparse ``SpanPatch`` values instead. Exceptions
    from the hook propagate and fail capture finalize.
    """
    if hook is None:
        return copy.deepcopy(dict(observation))
    if not callable(hook):
        raise ConfigurationError("mask_spans must be callable or None")
    spans = observation.get("spans")
    snapshots: dict[str, SpanSnapshot] = {}
    if isinstance(spans, list):
        for span in spans:
            if not isinstance(span, Mapping):
                continue
            snap = _span_snapshot(span)
            if snap is not None:
                snapshots[snap.span_id] = snap
    params = MaskSpansParams(spans=MappingProxyType(snapshots))
    result = hook(params=params)
    return apply_span_patches(observation, result)


def mask_spans(*, params: MaskSpansParams) -> MaskSpansResult | None:
    """No-op ``mask_spans`` hook documented as the expected callback signature.

    Install a real callback via ``capture(..., mask_spans=your_fn)``. Returning
    ``None`` leaves the observation unchanged.
    """
    _ = params
    return None


__all__ = [
    "MaskSpansHook",
    "MaskSpansParams",
    "MaskSpansResult",
    "SpanPatch",
    "SpanSnapshot",
    "apply_span_patches",
    "mask_spans",
    "run_mask_spans",
]
