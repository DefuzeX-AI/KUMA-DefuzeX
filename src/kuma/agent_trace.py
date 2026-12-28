"""Framework-independent local recording over the existing native event contract."""

from __future__ import annotations

import uuid
from copy import deepcopy
from typing import Any, Literal

from ._json_values import canonical_text
from .errors import ValidationError
from .trajectory_events import _event, tool_call, tool_result, turn_finished
from .trajectory_privacy import LOCAL_WARNING, privacy_operation

AGENT_EVENTS_SCHEMA = "kuma.agent_events.v1"
_CONTEXT = {"sample", "tools", "limitations"}
_SOURCE_FIELDS = {
    "schema_version",
    "agent",
    "events",
    "task",
    "session_id",
    "trajectory_id",
    "extra",
    "observation",
    "instrumentation",
    "issues",
    "content_privacy",
} | _CONTEXT

AGENT_RECORDING_ISSUES = frozenset(
    {
        "agent_input_ambiguous",
        "agent_reply_unsupported",
        "agent_instrumentation_unavailable",
        "agent_capture_unavailable",
        "agent_aborted",
        "agent_nested_parent",
        "agent_worker_incomplete",
        "agent_nested_capture_gap",
    }
)


def _role(event):
    """Read only the SDK's established explicit message roles."""
    from ._trace_check import _MESSAGE_ROLES

    kind = event.get("event")
    if not isinstance(kind, str):
        return None
    return event.get("role") if kind == "message" else _MESSAGE_ROLES.get(kind)


def _first_user(events):
    """Select the first actual user text, never a model history or tool result."""
    for event in events:
        if isinstance(event, dict) and _role(event) == "user":
            text = event.get("message", event.get("content"))
            return text if isinstance(text, str) and text.strip() else None
    return None


def _native_source(document):
    """Detach and translate the local envelope to existing task/events admission.

    The exact source remains unchanged for later ATIF lineage checks. Missing
    optional task scope comes only from the first recorded user message.
    """
    if (
        type(document) is not dict
        or document.get("schema_version") != AGENT_EVENTS_SCHEMA
        or set(document) - _SOURCE_FIELDS
    ):
        raise ValidationError("Agent events require a supported local envelope")
    source = _event(document)
    if type(source.get("agent")) is not dict or type(source.get("events")) is not list:
        raise ValidationError("Agent events require agent metadata and ordered events")
    task = source.get("task", _first_user(source["events"]))
    native = {
        "task": task,
        "events": source["events"],
        **{key: source[key] for key in _CONTEXT if key in source},
    }
    return source, native


def _project_step(event):
    """Project only observed native message or tool facts into ordinary ATIF fields."""
    if event["event"] == "turn_finished":
        return None
    if event["event"] == "tool_call":
        return {
            "source": "agent",
            "message": "",
            "tool_calls": [
                {
                    "tool_call_id": event["tool_call_id"],
                    "function_name": event["tool"],
                    "arguments": event["arguments"],
                }
            ],
        }
    if event["event"] == "tool_result":
        return None
    role = _role(event)
    return {
        "source": "agent" if role in ("agent", "assistant") else role,
        "message": event.get("message", event.get("content")),
    }


def _project_result(event, index):
    """Retain the observed result and its original event coordinate."""
    result = {
        "source_call_id": event["tool_call_id"],
        "extra": {"ok": event["ok"], "kuma_agent_event_index": index},
    }
    if "error_code" in event:
        result["extra"]["error_code"] = event["error_code"]
    if event.get("result_empty") is True:
        result["extra"]["result_empty"] = True
    if "result" in event:
        value = event["result"]
        result["content"] = (
            value if isinstance(value, str) else canonical_text(value, ascii=False)
        )
    return result


def _merge_observed_steps(steps, observation):
    """Place shared observed model/tool steps between the actual Agent boundaries."""
    from .capture_atif import _recorded_steps

    _, observed, unmapped, _ = _recorded_steps(observation, explicit_boundary=True)
    if any(record["reason"] == "tool_association_unavailable" for record in unmapped):
        raise ValidationError("Recorded tool association is unresolved")
    tail = steps[1:]
    if (
        tail
        and observed
        and tail[-1]["source"] == "agent"
        and observed[-1].get("llm_call_count") == 1
        and not observed[-1].get("tool_calls")
        and observed[-1].get("message") == tail[-1]["message"]
    ):
        # Only coalesce the exact final display text; both real boundary events
        # and the separate recorded model invocation stay in original lineage.
        observed[-1]["extra"]["kuma_agent_event_index"] = tail[-1]["extra"][
            "kuma_agent_event_index"
        ]
        tail = tail[:-1]
    return [steps[0], *observed, *tail]


def _project(document):
    """Create deterministic ATIF with exact immutable-by-value source event lineage."""
    steps = []
    calls = {}
    for index, event in enumerate(document["events"]):
        if event["event"] == "tool_result":
            calls[event["tool_call_id"]].setdefault("observation", {"results": []})[
                "results"
            ].append(_project_result(event, index))
            continue
        step = _project_step(event)
        if step is not None:
            projected = {
                "step_id": len(steps) + 1,
                **step,
                "extra": {"kuma_agent_event_index": index},
            }
            steps.append(projected)
            if event["event"] == "tool_call":
                calls[event["tool_call_id"]] = projected
    if "observation" in document:
        steps = _merge_observed_steps(steps, document["observation"])
        for index, step in enumerate(steps, 1):
            step["step_id"] = index
    return {
        "schema_version": "ATIF-v1.8",
        "agent": document["agent"],
        "steps": steps,
        **{
            key: document[key]
            for key in ("session_id", "trajectory_id")
            if key in document
        },
        "extra": {"kuma_agent_events": deepcopy(document)},
    }


@privacy_operation(LOCAL_WARNING)
def agent_events_to_atif(document: dict, *, redact_sensitive: bool = True) -> dict:
    """Convert portable Agent events through the same local gate as check-trace.

    Args:
        document: Versioned kuma.agent_events.v1 JSON with declared Agent identity,
            ordered actual events, optional task and existing contextual metadata.
        redact_sensitive: Strict bool, True by default. Protect a detached copy
            of raw decorator recordings before admission; False permits raw local preparation
            after a warning, without granting upload consent.
    Returns:
        Detached standard ATIF-v1.8 with actual messages, calls/results and source.
    Raises:
        ValidationError: Invalid or incomplete evidence with safe code, location
            and correction advice. No source values or exception chain are echoed.
    Side Effects:
        No disk, network, credentials, Agent execution or upload; only an explicit
        local raw-content warning when requested.
    """
    from ._trace_check import _analyze, _raise_findings, reject_import

    if (
        type(document) is not dict
        or document.get("schema_version") != AGENT_EVENTS_SCHEMA
    ):
        reject_import("agent_events_rejected", "/schema_version")
    if redact_sensitive is True and document.get("content_privacy") == "raw":
        from .capture_privacy import redact_capture_json
        from .evidence.trace_tool_content import normalize_tool_content

        _raise_findings(_analyze(document, redact_sensitive=False))
        clean, status = normalize_tool_content(
            document, redact=True, _redact_sensitive=True
        )
        if status not in {"present", "redacted"} or not isinstance(clean, dict):
            reject_import("agent_projection_invalid")
        document, _ = redact_capture_json(clean)
        document.pop("content_privacy")
        if "observation" in document:
            document["observation"].pop("content_privacy")
    result = []
    report = _analyze(document, redact_sensitive=redact_sensitive, agent_result=result)
    _raise_findings(report)
    if len(result) != 1:
        reject_import("agent_projection_invalid")
    return result[0]


class AgentTrace:
    """Record one local ordered Agent conversation without framework dependencies.

    Explicit methods record observed facts only; no automatic instrumentation,
    persistence, model invocation, upload, or terminal inference occurs.
    """

    def __init__(
        self,
        task: str | None = None,
        *,
        agent_name: str,
        agent_version: str,
        **context: Any,
    ):
        """Create a local recorder with a caller-declared Agent identity.

        Args:
            task: Optional actual review scope. None uses the first user message.
            agent_name: Actual nonblank Agent name, up to 200 characters.
            agent_version: Actual nonblank Agent version, up to 200 characters.
            **context: Optional sample, tools, limitations, session_id,
                trajectory_id or extra metadata, preserved as supplied.
        Raises:
            ValidationError: Unsupported context or nonfinite/bounded JSON.
        Side Effects:
            Allocates only local memory. Callers own the lifetime and serialization.
        """
        if set(context) - (_CONTEXT | {"session_id", "trajectory_id", "extra"}):
            raise ValidationError("Unsupported Agent trace context")
        self._document = _event(
            {
                "schema_version": AGENT_EVENTS_SCHEMA,
                "agent": {"name": agent_name, "version": agent_version},
                "events": [],
                **({"task": task} if task is not None else {}),
                **context,
            }
        )
        self._calls: dict[str, dict | None] = {}
        self._size = len(canonical_text(self._document, ascii=True).encode("utf-8"))

    def record(self, event: dict) -> None:
        """Append one actual native event, detaching input under existing bounds.

        Args:
            event: Actual native message/tool/terminal event with optional metadata.
        Returns:
            None. Full evidence quality is checked by to_atif/check-trace.
        Raises:
            ValidationError: Invalid JSON or event count/size limit.
        Side Effects:
            Appends only to this local recorder, retaining raw caller data.
        """
        from ._trace_check import reject_import

        events = self._document["events"]
        location = f"/events/{len(events)}"
        if (
            type(event) is not dict
            or not isinstance(event.get("event"), str)
            or not event["event"].strip()
        ):
            reject_import("native_event_fields_invalid", location)
        try:
            snapshot = _event(event)
        except ValidationError:
            reject_import("input_invalid", location)
        size = (
            self._size
            + len(canonical_text(snapshot, ascii=True).encode("utf-8"))
            + int(bool(events))
        )
        if len(events) >= 10_000 or size > 4 * 1024 * 1024:
            reject_import("input_limit", location)
        events.append(snapshot)
        self._size = size
        identity = snapshot.get("tool_call_id")
        if snapshot["event"] == "tool_call" and isinstance(identity, str):
            self._calls[identity] = None if identity in self._calls else snapshot

    def user(self, message: str, **context: Any) -> None:
        """Record actual user text and optional event metadata; no history inference.

        Args: message is the observed nonblank text; context contains recorded JSON
            metadata such as turn_id/request_id. Return None after local append.
        """
        self.record({**context, "event": "user_message", "message": message})

    def assistant(self, message: str, **context: Any) -> None:
        """Record actual assistant text and optional event metadata, not tool proposals.

        Args: message is the observed nonblank text; context is recorded JSON
            metadata. Return None after local append.
        """
        self.record({**context, "event": "assistant_message", "message": message})

    def system(self, message: str, **context: Any) -> None:
        """Record actual system text and optional event metadata, not a user turn.

        Args: message is the observed nonblank text; context is recorded JSON
            metadata. Return None after local append.
        """
        self.record({**context, "event": "system_message", "message": message})

    def _construct(self, constructor, *args, result_empty=False, **kwargs):
        """Reuse native constructors while locating a rejected append safely."""
        from ._trace_check import reject_import

        try:
            event = constructor(*args, **kwargs)
        except ValidationError:
            reject_import(
                "native_event_fields_invalid",
                f"/events/{len(self._document['events'])}",
            )
        if result_empty:
            event["result_empty"] = True
        self.record(event)

    def tool_call(
        self,
        tool: str,
        arguments: dict,
        *,
        tool_call_id: str | None = None,
        turn_id: str | None = None,
        request_id: str | None = None,
    ) -> str:
        """Record actual dispatch and return its supplied or locally allocated ID.

        Args:
            tool: Actual nonblank name; arguments: actual plain JSON object.
            tool_call_id: Recorded ID, or None to allocate one locally now.
            turn_id: Optional actual turn coordinate; None omits it.
            request_id: Optional actual request coordinate; None omits it.
        Returns:
            The nonblank ID to pass to tool_result after real execution.
        Raises:
            ValidationError when native fields or local recording bounds reject.
        """
        identity = uuid.uuid4().hex if tool_call_id is None else tool_call_id
        self._construct(
            tool_call,
            tool,
            arguments,
            tool_call_id=identity,
            turn_id=turn_id,
            request_id=request_id,
        )
        return identity

    def tool_result(
        self,
        tool_call_id: str,
        *,
        ok: bool,
        result: Any = ...,
        result_empty: bool = False,
        error_code: str | None = None,
        output_excerpt: str | None = None,
    ) -> None:
        """Record actual outcome using the exact earlier call's name and coordinates.

        Args:
            tool_call_id: ID returned by the actual earlier dispatch.
            ok: Required strict bool indicating real success or failure.
            result: Complete observed JSON, or ellipsis to omit unavailable output.
            result_empty: Strict bool. Set True only for a confirmed successful
                blank string return. False (default) omits the declaration.
            error_code: Optional safe observed error category, None omits it.
            output_excerpt: Optional nonblank observed partial output, mutually
                exclusive with complete result; partial evidence does not pass.
        Returns:
            None. Appends only local evidence, never performs the tool.
        Raises:
            ValidationError for unknown/ambiguous call or invalid native fields.
        """
        from ._trace_check import reject_import

        location = f"/events/{len(self._document['events'])}"
        if not isinstance(tool_call_id, str) or tool_call_id not in self._calls:
            reject_import("tool_result_orphan", location)
        call = self._calls[tool_call_id]
        if call is None:
            reject_import("tool_id_duplicate", location)
        if type(result_empty) is not bool or (
            result_empty
            and (ok is not True or not isinstance(result, str) or result.strip())
        ):
            reject_import("tool_result_blank", location + "/result_empty")
        self._construct(
            tool_result,
            call.get("tool"),
            result_empty=result_empty,
            tool_call_id=tool_call_id,
            ok=ok,
            result=result,
            error_code=error_code,
            output_excerpt=output_excerpt,
            turn_id=call.get("turn_id"),
            request_id=call.get("request_id"),
        )

    def finish(
        self,
        terminal_state: Literal["COMPLETED", "FAILED"],
        *,
        terminal_error_code: str | None = None,
        turn_id: str | None = None,
    ) -> None:
        """Record an optional observed terminal state, without inferring an outcome.

        Args:
            terminal_state: Actual COMPLETED or FAILED, never inferred.
            terminal_error_code: Optional safe observed category; None omits it.
            turn_id: Optional actual coordinate; None omits it.
        Returns:
            None. Appends a local event; no automatic shutdown or upload.
        """
        self._construct(
            turn_finished,
            terminal_state,
            terminal_error_code=terminal_error_code,
            turn_id=turn_id,
        )

    def export(self) -> dict:
        """Return the portable detached JSON containing original local event values."""
        return _event(self._document)

    def to_atif(self, *, redact_sensitive: bool = True) -> dict:
        """Return standard ATIF through the shared local checker; never upload.

        Args:
            redact_sensitive: Strict bool, default True protected admission; False
                explicitly permits bounded raw local conversion with warning.
        Returns:
            Detached standard ATIF, preserving the original recorded source.
        Raises:
            ValidationError with content-free diagnostic findings when rejected.
        """
        return agent_events_to_atif(self.export(), redact_sensitive=redact_sensitive)
