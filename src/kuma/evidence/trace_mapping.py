"""Pure, bounded conversion from ended OpenTelemetry spans to public JSON."""

from __future__ import annotations

import json
import math
from collections.abc import Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ..repository.privacy import scan_sensitive_text
from .trace_model_content import (
    MODEL_OPERATIONS,
    completion_unconfirmed,
    genai_completion_unconfirmed,
    map_model_content,
    model_source_keys,
)
from .trace_semantics import observed_operation, semantic_key
from .trace_tool_content import (
    TOOL_CONTENT_KEYS,
    TOOL_METADATA_KEYS,
    callback_tool_message,
    execution_id,
    normalize_tool_content,
    recorded_tool_ids,
)

if TYPE_CHECKING:
    from .trace import TraceEvidenceLimits

_ALLOWED_GEN_AI_ATTRIBUTES = frozenset(
    {
        "gen_ai.operation.name",
        "gen_ai.provider.name",
        "gen_ai.request.model",
        "gen_ai.response.model",
        "gen_ai.system",
    }
)
_ALLOWED_GEN_AI_PREFIXES = (
    "gen_ai.latency.",
    "gen_ai.token.usage.",
    "gen_ai.usage.",
)
_ALLOWED_RESOURCE_ATTRIBUTES = frozenset(
    {
        "deployment.environment.name",
        "service.name",
        "service.version",
        "telemetry.sdk.language",
        "telemetry.sdk.name",
        "telemetry.sdk.version",
    }
)
_PRIVATE_ATTRIBUTE_TERMS = (
    "api_key",
    "authorization",
    "completion",
    "content",
    "cookie",
    "credential",
    "file.body",
    "file.content",
    "log.body",
    "private_rubric",
    "prompt",
    "source",
    "secret",
    "system_prompt",
    "token",
)
_PRIVATE_ATTRIBUTE_PATTERNS = tuple(
    tuple(term.replace(".", "_").split("_")) for term in _PRIVATE_ATTRIBUTE_TERMS
)
_ATTRIBUTE_ITERATION_ERROR = object()
_MAX_ATTRIBUTE_KEY_LENGTH = 256
_AGENT_OUTPUT_OPERATIONS = frozenset({"invoke_agent", "invoke_workflow"})
_GEN_AI_OUTPUT_MESSAGES = "gen_ai.output.messages"


class SpanMappingError(ValueError):
    """A stable, value-free reason why a required span field was unusable."""

    def __init__(self, reason: str) -> None:
        """Retain only a stable reason code, never the rejected span value."""
        super().__init__(reason)
        self.reason = reason


def json_size(value: Any) -> int:
    """Return the compact UTF-8 JSON size used for Evidence budgeting."""
    return len(
        json.dumps(
            value,
            ensure_ascii=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    )


def _safe_text(
    value: Any, limit: int, *, redact_sensitive: bool = True
) -> tuple[str, bool]:
    """Normalize Unicode, redact detected secrets, and truncate to the text limit.

    Args:
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; existing redaction cannot be undone.
    """
    text = str(value).encode("utf-8", "surrogatepass").decode("utf-8", "replace")
    if redact_sensitive and scan_sensitive_text(text, location="trace"):
        return "[redacted]", True
    if len(text) > limit:
        return text[:limit], True
    return text, False


def _safe_value(value: Any, limit: int) -> tuple[Any | None, bool]:
    """Map one OTel scalar or short sequence into the bounded JSON subset."""
    safe, truncated, _, _ = _safe_value_with_drops(value, limit)
    return safe, truncated


def _safe_value_with_drops(
    value: Any, limit: int, *, redact_sensitive: bool = True
) -> tuple[Any | None, bool, int, set[str]]:
    """Map one value while counting sequence members omitted by normalization.

    This private mapper feeds the Trace attribute accounting boundary. It keeps
    at most sixteen sequence members, counts every observed member it omits, and
    never returns a rejected object's representation.

    Args:
        value: OTel attribute value to normalize.
        limit: Maximum retained characters for each text value.
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; existing redaction cannot be undone.

    Returns:
        The safe JSON value (or ``None``), whether text/sequence data was
        truncated, the number of omitted values, and stable discard reasons.

    Security/Privacy:
        Unsupported values are counted and discarded without reading ``repr``.
    """
    if value is None or isinstance(value, bool):
        return value, False, 0, set()
    if isinstance(value, int):
        return (
            (value, False, 0, set())
            if -(2**63) <= value < 2**63
            else (None, False, 1, {"trace_attribute_invalid"})
        )
    if isinstance(value, float):
        return (
            (value, False, 0, set())
            if math.isfinite(value)
            else (None, False, 1, {"trace_attribute_invalid"})
        )
    if isinstance(value, str):
        safe, truncated = _safe_text(value, limit, redact_sensitive=redact_sensitive)
        filtered = truncated and safe == "[redacted]"
        return (
            safe,
            truncated,
            int(filtered),
            {"trace_attribute_filtered"} if filtered else set(),
        )
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        values: list[Any] = []
        truncated = len(value) > 16
        dropped = max(0, len(value) - 16)
        reasons = {"trace_attribute_limit"} if dropped else set()
        for child in value[:16]:
            safe, child_truncated, child_dropped, child_reasons = (
                _safe_value_with_drops(child, limit, redact_sensitive=redact_sensitive)
            )
            if safe is not None:
                values.append(safe)
            else:
                child_dropped = max(1, child_dropped)
                child_reasons.add("trace_attribute_invalid")
            dropped += child_dropped
            reasons.update(child_reasons)
            truncated = truncated or child_truncated
        return values, truncated, dropped, reasons
    return None, False, 1, {"trace_attribute_invalid"}


def attribute_key_allowed(key: str, *, resource: bool = False) -> bool:
    """Allow only public resource metadata and bounded ``gen_ai`` metrics."""
    if resource:
        return key in _ALLOWED_RESOURCE_ATTRIBUTES
    return (
        key in _ALLOWED_GEN_AI_ATTRIBUTES
        or key in TOOL_METADATA_KEYS
        or key in TOOL_CONTENT_KEYS
        or key.startswith(_ALLOWED_GEN_AI_PREFIXES)
    )


def _safe_attributes(
    attributes: Any,
    limits: TraceEvidenceLimits,
    *,
    resource: bool = False,
    tool_content_status: dict[str, str] | None = None,
    managed_keys: set[str] | None = None,
    redact_sensitive: bool = True,
    rich_capture: bool = False,
) -> tuple[dict[str, Any], int, bool, set[str]]:
    """Filter all observed attributes before bounding retained allowlisted values.

    ``max_attributes`` limits retained public values, not the first mapping
    entries supplied by an instrumentation library. Every observed exclusion is
    counted and receives either an allowlist, privacy-filter, limit, or invalid
    reason without retaining its key or value.

    Args:
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; existing redaction cannot be undone.
    """
    if attributes is None:
        return {}, 0, False, set()
    if not isinstance(attributes, Mapping):
        return {}, 1, True, {"trace_attribute_invalid"}
    result: dict[str, Any] = {}
    dropped = 0
    truncated = False
    reasons: set[str] = set()
    operation = None if resource else observed_operation(attributes)
    items = _semantic_items(attributes, operation, managed_keys)
    if operation in {
        "execute_tool",
        "chat",
        "text_completion",
        "invoke_agent",
        "invoke_workflow",
    }:
        # Reserve the actually observed semantic identity before optional
        # attributes; never infer it from a span name or retained tool body.
        result["gen_ai.operation.name"] = operation
    for item in items:
        if item is _ATTRIBUTE_ITERATION_ERROR:
            dropped += 1
            truncated = True
            reasons.add("trace_attribute_invalid")
            break
        raw_key, raw_value = item
        if raw_key == "gen_ai.operation.name" and raw_key in result:
            continue
        key, value, item_truncated, item_dropped, item_reasons = _safe_attribute(
            raw_key,
            raw_value,
            limits,
            resource=resource,
            retain=len(result) < limits.max_attributes,
            tool_content_status=tool_content_status,
            redact_sensitive=redact_sensitive,
            rich_capture=rich_capture,
        )
        dropped += item_dropped
        reasons.update(item_reasons)
        if key is not None:
            result[key] = value
        if item_truncated:
            truncated = True
            if not item_reasons:
                reasons.add("trace_value_truncated")
    return result, dropped, truncated, reasons


def _semantic_items(
    attributes: Mapping[Any, Any], operation: str | None, managed: set[str] | None
) -> Iterator[tuple[Any, Any] | object]:
    """Yield semantic aliases once, leaving duplicates for normal loss accounting.

    The main mapper applies all limits and privacy rules after projection.
    Model body keys are owned by their bounded normalizer. Native keys win;
    contradictory/duplicate aliases are not hidden, but rejected by the existing
    allowlist with a stable reason. Iterator errors retain their safe sentinel.
    """
    for item in _attribute_items(attributes):
        if item is _ATTRIBUTE_ITERATION_ERROR:
            yield item
            return
        key, value = item
        if type(key) is str and managed is not None and key in managed:
            continue
        canonical = semantic_key(key, operation)
        if canonical is not None and canonical not in attributes:
            key = canonical
            if canonical == "gen_ai.operation.name":
                value = operation
        yield key, value


def _attribute_items(
    attributes: Mapping[Any, Any],
) -> Iterator[tuple[Any, Any] | object]:
    """Yield mapping items and replace iterator failures with one safe sentinel.

    The caller owns discard accounting. This generator never exposes exception
    text or materializes an untrusted mapping, so memory remains bounded while
    all successfully observed items are processed.
    """
    try:
        iterator = iter(attributes.items())
    except Exception:
        yield _ATTRIBUTE_ITERATION_ERROR
        return
    while True:
        try:
            yield next(iterator)
        except StopIteration:
            return
        except Exception:
            yield _ATTRIBUTE_ITERATION_ERROR
            return


def _safe_attribute(
    raw_key: Any,
    raw_value: Any,
    limits: TraceEvidenceLimits,
    *,
    resource: bool,
    retain: bool,
    tool_content_status: dict[str, str] | None = None,
    redact_sensitive: bool = True,
    rich_capture: bool = False,
) -> tuple[str | None, Any | None, bool, int, set[str]]:
    """Classify and optionally retain one attribute without exposing raw values.

    Args:
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; existing redaction cannot be undone.
    """
    key = _normalized_attribute_key(raw_key)
    if key is None:
        return None, None, True, 1, {"trace_attribute_invalid"}
    if rich_capture and not resource:
        from ..capture_attributes import valid_key

        if not valid_key(raw_key):
            return None, None, True, 1, {"trace_attribute_invalid"}
    if not (rich_capture and not resource) and not attribute_key_allowed(
        key, resource=resource
    ):
        reason = (
            "trace_attribute_filtered"
            if _private_attribute_key(key)
            else "trace_attribute_not_allowlisted"
        )
        return None, None, False, 1, {reason}
    if key in TOOL_METADATA_KEYS and tool_content_status is None:
        return None, None, False, 1, {"trace_attribute_not_allowlisted"}
    if key in TOOL_CONTENT_KEYS:
        return _safe_tool_attribute(
            key,
            raw_value,
            retain,
            tool_content_status,
            redact_sensitive=redact_sensitive,
        )
    if not retain:
        return None, None, True, 1, {"trace_attribute_limit"}
    if key in TOOL_METADATA_KEYS and not isinstance(raw_value, str):
        return None, None, False, 1, {"trace_attribute_invalid"}
    return _attribute_value(
        key, raw_value, limits, redact_sensitive, rich_capture and not resource
    )


def _attribute_value(
    key: str,
    raw_value: Any,
    limits: TraceEvidenceLimits,
    redact_sensitive: bool,
    rich_capture: bool,
) -> tuple[str | None, Any | None, bool, int, set[str]]:
    """Bound an admitted raw-body or ordinary value without cutting a whole body."""
    if rich_capture:
        from ..capture_attributes import body_key, body_value, ordinary_value

        if body_key(key):
            try:
                return key, body_value(raw_value), False, 0, set()
            except ValueError:
                return None, None, True, 1, {"trace_attribute_limit"}
            except Exception:
                return None, None, False, 1, {"trace_attribute_invalid"}
        if not ordinary_value(raw_value):
            return None, None, False, 1, {"trace_attribute_invalid"}
    try:
        value, value_truncated, value_dropped, value_reasons = _safe_value_with_drops(
            raw_value, limits.max_text_length, redact_sensitive=redact_sensitive
        )
    except Exception:
        value, value_truncated, value_dropped, value_reasons = (
            None,
            False,
            1,
            {"trace_attribute_invalid"},
        )
    if value is None:
        value_reasons.add("trace_attribute_invalid")
        return None, None, False, max(1, value_dropped), value_reasons
    return (
        key,
        value,
        value_truncated,
        value_dropped,
        value_reasons,
    )


def _safe_tool_attribute(
    key: str,
    raw_value: Any,
    retain: bool,
    tool_content_status: dict[str, str] | None,
    *,
    redact_sensitive: bool = True,
) -> tuple[str | None, Any, bool, int, set[str]]:
    """Retain one whole tool body and update explicit field omission status.

    The allowlist boundary supplies known body keys. No truncation or execution
    inference occurs; attribute-count exhaustion is also recorded separately.

    Args:
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; existing redaction cannot be undone.
    """
    field = TOOL_CONTENT_KEYS[key]
    if tool_content_status is None:
        return None, None, False, 1, {"trace_attribute_not_allowlisted"}
    value, status = (
        normalize_tool_content(
            raw_value, redact=True, _redact_sensitive=redact_sensitive
        )
        if retain
        else (None, "size_limit")
    )
    tool_content_status[field] = status
    if status == "redacted":
        return key, value, False, 0, {"trace_tool_content_redacted"}
    if status != "present":
        reason = "sensitive" if status == "sensitive_content" else status
        reasons = {f"trace_tool_content_{reason}"}
        if not retain:
            reasons.add("trace_attribute_limit")
        return None, None, True, 1, reasons
    return key, value, False, 0, set()


def _normalized_attribute_key(raw_key: Any) -> str | None:
    """Return one bounded text key without truncating standard schema names.

    ``max_text_length`` governs user-controlled values and display names, not
    OTel schema keys. Keys use a fixed internal bound so a small value limit
    cannot turn an allowlisted field into an apparent arbitrary key.
    """
    if not isinstance(raw_key, str):
        return None
    key = raw_key.encode("utf-8", "surrogatepass").decode("utf-8", "replace")
    if not key or len(key) > _MAX_ATTRIBUTE_KEY_LENGTH:
        return None
    return key


def _private_attribute_key(key: str) -> bool:
    """Classify explicit sensitive key segments without substring false positives.

    Attribute retention is still controlled solely by the strict allowlist. This
    helper only chooses the public discard reason: complete key segments such as
    ``token`` remain privacy-filtered, while benign names such as ``max_tokens``
    are reported as ordinary allowlist exclusions.
    """
    segments = tuple(
        segment
        for segment in key.casefold().replace(".", "_").replace("-", "_").split("_")
        if segment
    )
    return any(
        segments[index : index + len(pattern)] == pattern
        for pattern in _PRIVATE_ATTRIBUTE_PATTERNS
        for index in range(len(segments) - len(pattern) + 1)
    )


def _map_events(
    events: Any, limits: TraceEvidenceLimits, *, redact_sensitive: bool = True
) -> tuple[list[dict[str, Any]], int, bool, set[str]]:
    """Map at most the configured number of events and account for omissions.

    Args:
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; existing redaction cannot be undone.
    """
    mapped: list[dict[str, Any]] = []
    dropped = 0
    truncated = False
    reasons: set[str] = set()
    try:
        iterator = iter(events or ())
    except Exception:
        return [], 1, True, {"trace_event_invalid"}
    index = 0
    # StopIteration or the explicit sentinel always terminates this bounded loop.
    # Writing that invariant directly avoids a synthetic, unreachable ``for``
    # exhaustion branch while preserving malformed-iterator failure isolation.
    while True:
        try:
            event = next(iterator)
        except StopIteration:
            break
        except Exception:
            dropped += 1
            truncated = True
            reasons.add("trace_event_invalid")
            break
        if index == limits.max_events_per_span:
            dropped += _event_limit_drop_count(events, index)
            truncated = True
            reasons.add("trace_event_limit")
            break
        try:
            event_data, count, event_truncated, event_reasons = _map_event(
                event, limits, redact_sensitive=redact_sensitive
            )
        except Exception:
            dropped += 1
            truncated = True
            reasons.add("trace_event_invalid")
            index += 1
            continue
        mapped.append(event_data)
        dropped += count
        truncated = truncated or event_truncated
        reasons.update(event_reasons)
        index += 1
    return mapped, dropped, truncated, reasons


def _event_limit_drop_count(events: Any, retained_count: int) -> int:
    """Count omitted events exactly when the OTel collection exposes its size.

    Generic iterators remain bounded: once the first over-limit event is
    observed, the function returns one rather than consuming an unknown or
    potentially infinite source. Standard OTel event collections are sized and
    therefore report their exact omitted count.
    """
    try:
        total = len(events)
    except (TypeError, ValueError, OverflowError):
        return 1
    return max(1, total - retained_count)


def _map_event(
    event: Any, limits: TraceEvidenceLimits, *, redact_sensitive: bool = True
) -> tuple[dict[str, Any], int, bool, set[str]]:
    """Normalize one event name, timestamp, and allowlisted attributes.

    Args:
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; existing redaction cannot be undone.
    """
    name, name_truncated = _safe_text(
        event.name, limits.max_text_length, redact_sensitive=redact_sensitive
    )
    attributes, dropped, truncated, reasons = _safe_attributes(
        getattr(event, "attributes", None), limits, redact_sensitive=redact_sensitive
    )
    if name_truncated:
        reasons.add("trace_value_truncated")
    return (
        {
            "name": name,
            "time_unix_nano": _required_nano(event.timestamp, "event timestamp"),
            "attributes": attributes,
        },
        dropped,
        truncated or name_truncated,
        reasons,
    )


def _required_nano(value: Any, label: str) -> int:
    """Require a non-negative integer nanosecond timestamp."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"invalid {label}")
    return value


def _hex_identifier(value: Any, width: int, label: str) -> str:
    """Validate an OTel numeric identifier and return fixed-width lowercase hex."""
    maximum = 1 << (width * 4)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < maximum:
        raise ValueError(f"invalid {label}")
    return f"{value:0{width}x}"


def _span_core(
    span: Any, limits: TraceEvidenceLimits, *, redact_sensitive: bool = True
) -> tuple[dict[str, Any], bool, set[str]]:
    """Normalize required span identity, topology, timing, kind, and status.

    Args:
        span: Ended OTel-readable span object from the provider callback.
        limits: Text/resource limits governing safe name projection.
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; existing redaction cannot be undone.

    Returns:
        Core span mapping, whether a value was truncated, and stable degradation
        reasons for optional parent/name/enum problems.

    Raises:
        SpanMappingError: If trace/span IDs or required start/end timing are
            invalid. Optional malformed fields degrade instead of exposing text.

    Preconditions:
        The span has ended; mutable/live spans are outside exporter semantics.

    Postconditions:
        Success has fixed-width lowercase identifiers, non-negative duration,
        closed kind/status values, and a bounded name.

    Security/Privacy:
        No attributes, events, output, prompt, or exception body are read here.
    """
    try:
        context = span.context
        trace_id = _hex_identifier(context.trace_id, 32, "trace ID")
        span_id = _hex_identifier(context.span_id, 16, "span ID")
    except Exception as exc:
        raise SpanMappingError("trace_span_context_invalid") from exc
    parent = getattr(span, "parent", None)
    try:
        start = _required_nano(span.start_time, "span start")
        end = _required_nano(span.end_time, "span end")
        if end < start:
            raise ValueError("span end precedes start")
    except Exception as exc:
        raise SpanMappingError("trace_span_timing_invalid") from exc
    reasons: set[str] = set()
    try:
        name, truncated = _safe_text(
            span.name, limits.max_text_length, redact_sensitive=redact_sensitive
        )
    except Exception:
        name, truncated = "[invalid]", True
        reasons.add("trace_value_invalid")
    kind = _enum_name(getattr(span, "kind", None), "UNSPECIFIED").lower()
    status_object = getattr(span, "status", None)
    status = _enum_name(getattr(status_object, "status_code", None), "UNSET").lower()
    parent_span_id = None
    if parent is not None:
        try:
            raw_parent_id = parent.span_id
            if raw_parent_id != 0:
                if getattr(parent, "trace_id", context.trace_id) != context.trace_id:
                    raise ValueError("parent belongs to another trace")
                parent_span_id = _hex_identifier(raw_parent_id, 16, "parent span ID")
        except Exception:
            reasons.add("trace_parent_invalid")
    return (
        {
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_span_id": parent_span_id,
            "name": name,
            "kind": kind
            if kind in {"internal", "server", "client", "producer", "consumer"}
            else "unspecified",
            "status": status if status in {"unset", "ok", "error"} else "unset",
            "start_time_unix_nano": start,
            "end_time_unix_nano": end,
            "duration_nano": end - start,
        },
        truncated,
        reasons,
    )


def _enum_name(value: Any, default: str) -> str:
    """Read an enum name defensively, falling back without leaking object text."""
    try:
        name = getattr(value, "name", default)
        return name if isinstance(name, str) else default
    except Exception:
        return default


def _map_scope(
    span: Any, limits: TraceEvidenceLimits, *, redact_sensitive: bool = True
) -> tuple[dict[str, str], bool, set[str]]:
    """Map bounded instrumentation scope name and version.

    Args:
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; existing redaction cannot be undone.
    """
    try:
        scope = getattr(span, "instrumentation_scope", None)
        name, name_truncated = _safe_text(
            getattr(scope, "name", ""),
            limits.max_text_length,
            redact_sensitive=redact_sensitive,
        )
        version, version_truncated = _safe_text(
            getattr(scope, "version", "") or "",
            limits.max_text_length,
            redact_sensitive=redact_sensitive,
        )
    except Exception:
        return {"name": "", "version": ""}, True, {"trace_scope_invalid"}
    return (
        {"name": name, "version": version},
        name_truncated or version_truncated,
        set(),
    )


def _mapped_model_content(
    attributes: Mapping, operation: str, redact_sensitive: bool
) -> tuple:
    """Normalize source content and diagnose explicit stream termination before masking."""
    content, drops, reasons = map_model_content(
        attributes, redact_sensitive=redact_sensitive
    )
    if operation == "chat" and completion_unconfirmed(content):
        reasons.add("trace_model_completion_unconfirmed")
    return content, drops, reasons


def _native_completion_reasons(attributes: Mapping, scope: Mapping) -> set[str]:
    """Record source-bound termination uncertainty before any user masking."""
    return (
        {"trace_model_completion_unconfirmed"}
        if genai_completion_unconfirmed(attributes, scope)
        else set()
    )


def _ensure_dispatch_id(
    mapped, attributes, original, source, tool_status, limits, rich_capture
):
    """Assign a local identity only to a newly observed owned tool dispatch.

    Explicit IDs, gaps that might hide IDs, and classic Run evidence retain
    their original meaning. The new scalar must fit the caller's limits.
    """
    mapped["tool_content_status"] = tool_status
    message = callback_tool_message(attributes, source) if rich_capture else None
    if message is not None and message["status"] == "error":
        mapped["status"] = "error"
    if (
        rich_capture
        and source is not None
        and source["run_type"] == "tool"
        and "gen_ai.tool.call.id" not in original
        and not recorded_tool_ids(attributes)
        and tool_status["result"] in {"present", "not_recorded"}
        and len(attributes) < limits.max_attributes
    ):
        identity = execution_id(mapped["trace_id"], mapped["span_id"])
        if len(identity) <= limits.max_text_length:
            attributes["gen_ai.tool.call.id"] = identity


def map_span(
    span: Any,
    limits: TraceEvidenceLimits,
    *,
    redact_sensitive: bool = True,
    rich_capture: bool = False,
) -> tuple[dict[str, Any], int, bool, set[str]]:
    """Convert an ended OTel span into bounded, privacy-filtered observations.

    Args:
        span: Actual readable span from the in-process provider callback.
        limits: Capture attribute/event/metadata budgets; tool bodies have a
            separate 4 MiB canonical JSON cap, not the metadata text limit.
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; existing redaction cannot be undone.

    Returns:
        Span mapping, observed omitted-field count, truncation flag and stable
        reasons. Only actual execute_tool attributes can populate tool bodies;
        real context links are retained without inferring authorization.

    Raises:
        SpanMappingError: Required span context or timestamps are invalid.

    Side Effects:
        Reads provider objects only. The caller accounts for omissions and
        chooses complete/partial/failed capture status; no tool or I/O runs.
    """
    mapped, core_truncated, core_reasons = _span_core(
        span, limits, redact_sensitive=redact_sensitive
    )
    span_attributes, attribute_field_reasons = _optional_span_field(
        span, "attributes", "trace_attribute_invalid"
    )
    from ..capture_source import project_source

    span_attributes, operation_source, source_reasons = project_source(
        span, span_attributes, include_tool_arguments=rich_capture
    )
    if operation_source is not None:
        mapped["operation_source"] = operation_source
    tool_status = None
    operation = observed_operation(span_attributes)
    if operation == "execute_tool":
        tool_status = {"arguments": "not_recorded", "result": "not_recorded"}
    model_keys = (
        model_source_keys(span_attributes) if operation in MODEL_OPERATIONS else None
    )
    attributes, dropped, truncated, reasons = _safe_attributes(
        span_attributes,
        limits,
        tool_content_status=tool_status,
        managed_keys=model_keys,
        redact_sensitive=redact_sensitive,
        rich_capture=rich_capture,
    )
    scope, scope_truncated, scope_reasons = _map_scope(
        span, limits, redact_sensitive=redact_sensitive
    )
    reasons.update(_native_completion_reasons(span_attributes, scope))
    if model_keys is not None:
        content, model_drops, model_reasons = _mapped_model_content(
            span_attributes, operation, redact_sensitive
        )
        mapped["model_content"] = content
        dropped += model_drops
        reasons.update(model_reasons)
    if tool_status is not None:
        _ensure_dispatch_id(
            mapped,
            attributes,
            span_attributes,
            operation_source,
            tool_status,
            limits,
            rich_capture,
        )
        if "not_recorded" in tool_status.values():
            reasons.add("trace_tool_content_not_recorded")
    event_source, event_field_reasons = _optional_span_field(
        span, "events", "trace_event_invalid"
    )
    events, event_dropped, event_truncated, event_reasons = _map_events(
        event_source, limits, redact_sensitive=redact_sensitive
    )
    try:
        resource_attributes = getattr(
            getattr(span, "resource", None), "attributes", None
        )
    except Exception:
        resource_attributes = None
        reasons.add("trace_attribute_invalid")
    resource, resource_dropped, resource_truncated, resource_reasons = _safe_attributes(
        resource_attributes, limits, resource=True, redact_sensitive=redact_sensitive
    )
    reasons.update(core_reasons)
    reasons.update(source_reasons)
    reasons.update(attribute_field_reasons)
    reasons.update(event_field_reasons)
    reasons.update(event_reasons)
    reasons.update(resource_reasons)
    reasons.update(scope_reasons)
    if core_truncated or scope_truncated:
        reasons.add("trace_value_truncated")
    mapped.update(
        attributes=attributes,
        events=events,
        resource=resource,
        scope=scope,
    )
    links, link_dropped, link_reasons = _map_links(span)
    mapped["links"] = links
    reasons.update(link_reasons)
    sdk_dropped = 0
    for field, reason in (
        ("dropped_attributes", "trace_attribute_limit"),
        ("dropped_events", "trace_event_limit"),
        ("dropped_links", "trace_link_limit"),
    ):
        count, invalid = _sdk_drop_count(span, field)
        sdk_dropped += count
        if count or invalid:
            reasons.add("trace_value_invalid" if invalid else reason)
    return (
        mapped,
        dropped + event_dropped + resource_dropped + link_dropped + sdk_dropped,
        truncated
        or event_truncated
        or resource_truncated
        or core_truncated
        or scope_truncated,
        reasons,
    )


def _map_links(span: Any) -> tuple[list[dict[str, str]], int, set[str]]:
    """Retain at most 128 actual OTel link contexts, independently of events.

    Args:
        span: Ended readable span. No attributes of links are uploaded.

    Returns:
        Unique trace/span pairs in observed order, omitted-link count and safe
        reasons. External trace targets are valid; they need not be captured.

    Postconditions:
        Every retained identifier is valid lowercase hex. Invalid/duplicate
        links cannot fabricate a parent; sized OTel sources have exact drops.

    Security/Privacy:
        Accessor failures expose no object text and generic iterators are
        bounded. Nothing executes tools, resolves targets or performs I/O.
    """
    result: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    dropped = 0
    reasons: set[str] = set()
    try:
        source = getattr(span, "links", ()) or ()
        iterator = iter(source)
        index = 0
        while True:
            try:
                link = next(iterator)
            except StopIteration:
                break
            if index == 128:
                dropped += _event_limit_drop_count(source, index)
                reasons.add("trace_link_limit")
                break
            index += 1
            try:
                pair = (
                    _hex_identifier(link.context.trace_id, 32, "link trace ID"),
                    _hex_identifier(link.context.span_id, 16, "link span ID"),
                )
            except Exception:
                dropped += 1
                reasons.add("trace_link_invalid")
                continue
            if pair in seen:
                dropped += 1
                reasons.add("trace_link_duplicate")
                continue
            seen.add(pair)
            result.append({"trace_id": pair[0], "span_id": pair[1]})
    except Exception:
        dropped += 1
        reasons.add("trace_link_invalid")
    return result, dropped, reasons


def _sdk_drop_count(span: Any, field: str) -> tuple[int, bool]:
    """Read an OTel-reported pre-export omission count without guessing losses.

    Missing counters mean no observed SDK loss; invalid accessors/values are
    reported separately, without fabricating a record count or leaking text.
    The caller aggregates actual drops into existing capture accounting.
    """
    try:
        value = getattr(span, field, 0)
        if type(value) is int and value >= 0:
            return value, False
    except Exception:
        pass
    return 0, True


def _optional_span_field(span: Any, name: str, reason: str) -> tuple[Any, set[str]]:
    """Read an optional span field and replace accessor failures with a reason code."""
    try:
        return getattr(span, name, None), set()
    except Exception:
        return None, {reason}


def extract_agent_output(
    span: Any, max_bytes: int
) -> tuple[tuple[int, int, int], Any] | None:
    """Return a bounded final output only from Agent/Workflow semantic spans."""

    try:
        return _extract_agent_output(span, max_bytes)
    except Exception:
        return None


def _extract_agent_output(
    span: Any, max_bytes: int
) -> tuple[tuple[int, int, int], Any] | None:
    """Extract actual semantic-convention Agent output with deterministic priority."""
    attributes = getattr(span, "attributes", None)
    if not isinstance(attributes, Mapping):
        return None
    operation = attributes.get("gen_ai.operation.name")
    if operation not in _AGENT_OUTPUT_OPERATIONS:
        return None
    raw_output = attributes.get(_GEN_AI_OUTPUT_MESSAGES)
    for event in getattr(span, "events", None) or ():
        event_attributes = getattr(event, "attributes", None)
        if (
            isinstance(event_attributes, Mapping)
            and _GEN_AI_OUTPUT_MESSAGES in event_attributes
        ):
            raw_output = event_attributes[_GEN_AI_OUTPUT_MESSAGES]
    output = _parse_output_messages(raw_output, max_bytes)
    if output is None:
        return None
    end_time = getattr(span, "end_time", None)
    span_id = getattr(getattr(span, "context", None), "span_id", None)
    if (
        isinstance(end_time, bool)
        or not isinstance(end_time, int)
        or end_time < 0
        or isinstance(span_id, bool)
        or not isinstance(span_id, int)
    ):
        return None
    priority = 1 if operation == "invoke_workflow" else 0
    return (priority, end_time, span_id), output


def _parse_output_messages(value: Any, max_bytes: int) -> list[dict[str, Any]] | None:
    """Accept only a bounded JSON list of output-message objects."""
    if isinstance(value, str):
        if len(value.encode("utf-8", "surrogatepass")) > max_bytes:
            return None
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return None
    elif isinstance(value, tuple):
        value = list(value)
    if not isinstance(value, list) or not value:
        return None
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        normalized = json.loads(encoded)
    except (TypeError, ValueError):
        return None
    if len(encoded) > max_bytes or not all(
        isinstance(message, dict) for message in normalized
    ):
        return None
    return normalized


__all__ = [
    "SpanMappingError",
    "attribute_key_allowed",
    "extract_agent_output",
    "json_size",
    "map_span",
]
