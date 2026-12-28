"""User-defined sparse span transformations before any finalized capture sink.

The public snapshot/patch interface follows Moshiii's PR182. KUMA owns lifecycle,
bounded validation and source integrity; callbacks are local code, not a sandbox.
"""

from __future__ import annotations

import copy
import inspect
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ._json_values import canonical_text, freeze_json
from .capture_attributes import body_key, body_value, ordinary_value, valid_key
from .capture_v2 import (
    FUNCTION_STATUS,
    LANGCHAIN_SCOPE,
    LANGCHAIN_TOOL_STATUS,
    ORIGINAL_OPERATION,
)
from .errors import ConfigurationError, ValidationError
from .evidence.trace_semantics import semantic_key
from .evidence.trace_tool_content import TOOL_CONTENT_KEYS, TOOL_METADATA_KEYS

MaskSpansHook = Callable[..., "MaskSpansResult | None"]
__all__ = [
    "MaskSpansHook",
    "MaskSpansParams",
    "MaskSpansResult",
    "SpanPatch",
    "SpanSnapshot",
]


@dataclass(frozen=True, slots=True)
class SpanSnapshot:
    """Detached read-only actual span, with effective canonical model body attributes.

    Fields trace_id/span_id/parent_span_id retain actual source coordinates; name,
    resource_attributes and scope_name/version are observed metadata, not editable.
    attributes exposes bounded retained values plus recorded input.value/output.value
    projections. Nested containers are immutable. No excluded or missing body is
    reconstructed. These snapshots do not include task/requirements or permission.

    Args:
        trace_id: Actual 32-character hexadecimal trace coordinate.
        span_id: Actual 16-character hexadecimal span coordinate, unique in this batch.
        parent_span_id: Recorded parent coordinate or None, never inferred.
        name: Recorded span name; read-only, not the transient session label.
        attributes: Recursively immutable retained attributes and effective recorded bodies.
        resource_attributes: Recursively immutable bounded resource metadata, not patchable.
        scope_name: Recorded instrumentation scope name, not authenticated identity.
        scope_version: Recorded instrumentation version, possibly empty.
    Returns:
        Frozen snapshot; lifecycle-created instances are detached from provider data.
    Side Effects:
        None; constructing this value does not collect, persist or upload content.
    """

    trace_id: str
    span_id: str
    parent_span_id: str | None
    name: str
    attributes: Mapping[str, Any]
    resource_attributes: Mapping[str, Any]
    scope_name: str
    scope_version: str


@dataclass(frozen=True, slots=True)
class MaskSpansParams:
    """Final retained window, not necessarily a complete trace.

    Args:
        spans: Read-only mapping of actual span_id to SpanSnapshot; no blocked spans.
    Returns:
        Callback parameter object; each retained span appears once.
    Side Effects:
        None; does not imply completeness or grant network consent.
    """

    spans: Mapping[str, SpanSnapshot]


@dataclass(frozen=True, slots=True)
class SpanPatch:
    """Sparse content edits: delete_attributes keys first, then set_attributes values.

    Defaults perform no edits. Keys must identify bounded span attributes, not
    structural metadata. Setting a body requires an actually retained source body;
    removing one does not invent tool execution or restore earlier omitted data.

    Args:
        delete_attributes: Tuple/list of attribute keys, default empty; absent keys are no-op.
        set_attributes: Mapping of keys to finite bounded replacement values, default empty.
            Applied after deletion. No source coordinates or execution facts may be forged.
    Returns:
        Patch description; it does not mutate a snapshot or span during construction.
    Side Effects:
        None; the finalizer validates and atomically applies the complete result later.
    """

    delete_attributes: Sequence[str] = ()
    set_attributes: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MaskSpansResult:
    """Sparse transformation request, not a new observation.

    Args:
        span_patches: Mapping of actual span IDs to SpanPatch or None/no-op, default empty.
            Unknown or ambiguous identities fail finalization without echoing them.
    Returns:
        Result description consumed once by the capture/observe finalizer.
    Side Effects:
        None until validated; it cannot directly write files or authorize upload.
    """

    span_patches: Mapping[str, SpanPatch | None] = field(default_factory=dict)


def validate_hook(hook: MaskSpansHook | None) -> None:
    """Reject deferred callback kinds before any collection or storage side effect."""
    call = hook.__call__ if callable(hook) else None
    if hook is not None and (
        not callable(hook)
        or any(
            check(value)
            for value in (hook, call)
            for check in (
                inspect.iscoroutinefunction,
                inspect.isgeneratorfunction,
                inspect.isasyncgenfunction,
            )
        )
    ):
        raise ValidationError("mask_spans must be a synchronous callback or None")


def _effective(span: Mapping[str, Any]) -> dict[str, Any]:
    """Project only recorded canonical bodies, avoiding a second mutable original."""
    result = copy.deepcopy(span["attributes"])
    for direction in ("input", "output"):
        value = span.get("model_content", {}).get(direction, {})
        if value.get("status") in {"present", "redacted"} and "value" in value:
            result[direction + ".value"] = copy.deepcopy(value["value"])
    return result


def _snapshots(document: dict) -> MaskSpansParams:
    """Freeze the final window and reject duplicate map keys across distinct traces."""
    from types import MappingProxyType

    result = {}
    for span in document["spans"]:
        if span["span_id"] in result:
            raise ValueError("ambiguous mask span identity")
        result[span["span_id"]] = SpanSnapshot(
            span["trace_id"],
            span["span_id"],
            span["parent_span_id"],
            span["name"],
            freeze_json(_effective(span)),
            freeze_json(span["resource"]),
            span["scope"]["name"],
            span["scope"]["version"],
        )
    return MaskSpansParams(MappingProxyType(result))


def _protected(key: str, span: dict) -> bool:
    """Keep semantic source/association and usage attributes outside content editing."""
    operation = span["attributes"].get("gen_ai.operation.name")
    canonical = semantic_key(key, operation) or key
    return (
        (
            key == LANGCHAIN_TOOL_STATUS
            and operation == "execute_tool"
            and span["scope"]["name"] == LANGCHAIN_SCOPE
        )
        or key in {FUNCTION_STATUS, ORIGINAL_OPERATION}
        or canonical in TOOL_METADATA_KEYS
        or canonical == "gen_ai.operation.name"
        or canonical.startswith(
            ("gen_ai.usage.", "gen_ai.request.", "gen_ai.response.")
        )
        or canonical in {"gen_ai.provider.name", "gen_ai.system"}
    )


def _model_direction(key: str) -> str | None:
    """Identify canonical and indexed body aliases whose originals must not survive."""
    if key in {
        "input",
        "input.value",
        "gen_ai.input.messages",
        "gen_ai.prompt",
    } or key.startswith(("llm.input_messages.", "gen_ai.prompt.")):
        return "input"
    if key in {
        "output",
        "output.value",
        "gen_ai.output.messages",
        "gen_ai.completion",
    } or key.startswith(("llm.output_messages.", "gen_ai.completion.")):
        return "output"
    return None


def _checked_value(key: str, value: Any, limits: Any) -> Any:
    """Require whole finite replacement values to fit active producer bounds."""
    if body_key(key):
        return body_value(value)
    if not ordinary_value(value):
        raise ValueError("invalid mask attribute")
    values = value if isinstance(value, (list, tuple)) else (value,)
    if any(type(item) is str and len(item) > limits.max_text_length for item in values):
        raise ValueError("mask text exceeds configured limit")
    return copy.deepcopy(value)


def _proposal_coordinates(value: Any, location: tuple) -> dict:
    """Retain recorded proposal identifiers without asserting tool execution."""
    found = {}
    calls = value if isinstance(value, (list, tuple)) else [value]
    for index, call in enumerate(calls):
        if isinstance(call, Mapping):
            for field in ("id", "type", "name"):
                if field in call:
                    found[(*location, index, field)] = call[field]
            function = call.get("function")
            if isinstance(function, Mapping) and "name" in function:
                found[(*location, index, "function", "name")] = function["name"]
    return found


def _model_coordinates(value: Any, path: tuple = ()) -> dict:
    """Extract only recognized message/proposal identities, never infer them from prose.

    Removing a content container may remove its coordinates; any coordinates that
    survive a replacement must have existed at the same source path and value.
    Ordinary business JSON with role/name keys is not automatically a message.
    """
    found = {}
    if isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            found.update(_model_coordinates(child, (*path, index)))
    elif isinstance(value, Mapping):
        message = (
            value.get("role")
            in {"system", "developer", "user", "assistant", "tool", "function"}
            if type(value.get("role")) is str
            else False
        )
        message = message and any(
            key in value
            for key in ("content", "contents", "parts", "tool_calls", "function_call")
        )
        response = (
            value.get("type")
            in {
                "message",
                "function_call",
                "function_call_output",
                "reasoning",
                "tool_call",
                "tool_call_response",
            }
            if type(value.get("type")) is str
            else False
        )
        for key, child in value.items():
            location = (*path, key)
            if (message and key in {"role", "name", "tool_call_id"}) or (
                response and key in {"id", "type", "role", "call_id", "name"}
            ):
                found[location] = child
            if (
                type(key) is str
                and key.startswith(("llm.input_messages.", "llm.output_messages."))
                and key.endswith(
                    (
                        ".role",
                        ".name",
                        ".id",
                        ".tool_call_id",
                        ".function_call_name",
                        ".type",
                    )
                )
            ):
                found[location] = child
            if key in {"tool_calls", "function_call"}:
                found.update(_proposal_coordinates(child, location))
            found.update(_model_coordinates(child, location))
    return found


def _patch_models(content: dict, effective: dict, keys: set, reasons: set) -> None:
    """Reconcile canonical model edits and remove every original directional alias."""
    for direction in ("input", "output"):
        touched = {key for key in keys if _model_direction(key) == direction}
        canonical = direction + ".value"
        if touched and touched != {canonical}:
            raise ValueError("patch canonical model body rather than ambiguous aliases")
        if not touched:
            continue
        previous = content[direction]
        if canonical in effective:
            if previous["status"] not in {"present", "redacted"}:
                raise ValueError("mask cannot create unrecorded model body")
            old_coordinates = _model_coordinates(previous["value"])
            if any(
                key not in old_coordinates or old_coordinates[key] != value
                for key, value in _model_coordinates(effective[canonical]).items()
            ):
                raise ValueError("mask cannot forge model source coordinates")
            content[direction] = {"status": "redacted", "value": effective[canonical]}
            reasons.add("trace_model_content_redacted")
        else:
            content[direction] = {"status": "not_recorded"}
            reasons.add("trace_model_content_not_recorded")
        for key in list(effective):
            if _model_direction(key) == direction:
                effective.pop(key)
    # Untouched effective projections belong only to model_content.
    effective.pop("input.value", None)
    effective.pop("output.value", None)


def _patch_tools(span: dict, effective: dict, keys: set, reasons: set) -> None:
    """Keep recorded tool-body statuses consistent without inventing a tool."""
    for key, field_name in TOOL_CONTENT_KEYS.items():
        if key in keys:
            if "tool_content_status" not in span:
                raise ValueError("mask cannot invent a tool")
            status = "redacted" if key in effective else "not_recorded"
            span["tool_content_status"][field_name] = status
            reasons.add("trace_tool_content_" + status)


def _patch(span: dict, patch: SpanPatch, limits: Any, reasons: set[str]) -> bool:
    """Apply one validated patch transactionally, keeping bodies and statuses coherent."""
    if (
        type(patch) is not SpanPatch
        or not isinstance(patch.delete_attributes, (list, tuple))
        or not isinstance(patch.set_attributes, Mapping)
    ):
        raise ValueError("invalid mask patch")
    deletes, sets = _canonical_patch(patch, span)
    keys = deletes | set(sets)
    if any(not valid_key(key) or _protected(key, span) for key in keys):
        raise ValueError("invalid mask keys")
    original = _effective(span)
    effective = copy.deepcopy(original)
    content = span.get("model_content")
    for key in deletes:
        effective.pop(key, None)
    for key, value in sets.items():
        if body_key(key) and key not in original:
            raise ValueError("mask cannot create unrecorded body")
        if key == "gen_ai.tool.definitions":
            _check_definition_patch(original[key], value)
        effective[key] = _checked_value(key, value, limits)
    if effective == original:
        return False
    if content is not None:
        _patch_models(content, effective, keys, reasons)
    _patch_tools(span, effective, keys, reasons)
    if len(effective) > limits.max_attributes:
        raise ValueError("mask attribute count exceeds configured limit")
    span["attributes"] = effective
    return True


def _check_definition_patch(original: Any, replacement: Any) -> None:
    """Reject fabricated surviving tool declaration identity at its original location."""
    before, after = (
        _definition_coordinates(original),
        _definition_coordinates(replacement),
    )
    if any(path not in before or before[path] != item for path, item in after.items()):
        raise ValueError("mask cannot forge tool definition coordinates")


def _definition_coordinates(value: Any) -> dict:
    """Inspect serialized definitions only for immutable recorded tool coordinates."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return {}
    return _proposal_coordinates(value, ())


def _canonical_patch(patch: SpanPatch, span: dict) -> tuple[set, dict]:
    """Resolve native message edits to canonical bodies without conflicting aliases.

    Only model spans get these two aliases. Existing generic/indexed OI edits
    still use canonical input/output.value. Never create a body omitted upstream.
    Repeated spellings of the same direction are ambiguous and rejected; callers
    should select one spelling, with delete-before-set for that spelling.
    """
    deletes, sets = set(patch.delete_attributes), dict(patch.set_attributes)
    if "model_content" not in span:
        return deletes, sets
    for direction in ("input", "output"):
        native, canonical = f"gen_ai.{direction}.messages", direction + ".value"
        keys = deletes | set(sets)
        if native not in keys:
            continue
        if canonical in keys:
            raise ValueError("conflicting model aliases")
        if native in deletes:
            deletes.remove(native)
            deletes.add(canonical)
        if native in sets:
            sets[canonical] = sets.pop(native)
    return deletes, sets


def _apply_result(document: dict, result: MaskSpansResult, limits: Any) -> dict:
    """Commit sparse edits to a detached copy only after whole-document validation."""
    if type(result) is not MaskSpansResult or not isinstance(
        result.span_patches, Mapping
    ):
        raise ValueError("invalid mask result")
    output = copy.deepcopy(document)
    by_id = {span["span_id"]: span for span in output["spans"]}
    reasons = set(output["reasons"])
    changed = False
    for identity, patch in result.span_patches.items():
        if type(identity) is not str or identity not in by_id:
            raise ValueError("unknown mask identity")
        if patch is not None:
            changed |= _patch(by_id[identity], patch, limits, reasons)
    if changed:
        reasons.add("trace_mask_applied")
        output["reasons"] = sorted(reasons)
        if output["capture_status"] == "complete":
            output["capture_status"] = "partial"
    from .trajectory_privacy import local_observation

    local_observation(output, redact_sensitive=False)
    encoded = canonical_text(output, ascii=True).encode()
    if len(encoded) > limits.max_total_bytes:
        raise ValueError("masked observation exceeds configured limit")
    return output


def run_mask_spans(document: dict, hook: MaskSpansHook | None, limits: Any) -> dict:
    """Invoke once outside locks and return only a fully validated detached result.

    No files, network or state publication occur here. Any callback/validation
    error becomes a fixed exception outside the handler without a private chain.
    The lifecycle owner clears originals and preserves any earlier Agent error.
    KeyboardInterrupt and SystemExit always propagate (after originals are
    cleared): the user asked the process to stop. An earlier Agent exception
    stays reachable as the interrupt's ``__context__``.
    """
    if hook is None:
        return document
    params = result = None
    try:
        params = _snapshots(document)
        result = hook(params=params)
        if inspect.iscoroutine(result):
            result.close()
            raise ValueError("deferred mask result")
        if result is None:
            return document
        return _apply_result(document, result, limits)
    except (KeyboardInterrupt, SystemExit):
        document = params = result = None
        raise
    except BaseException:
        # A user callback cannot replace an already-existing Agent exception.
        # Never retain originals in this sanitized exception's locals after
        # failed finalization.
        document = params = result = None
    raise ConfigurationError(
        "Capture masking failed; no finalized content is available"
    )
