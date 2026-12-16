"""Explicit native v1 event construction; no vendor adaptation or execution inference."""

from __future__ import annotations

from types import EllipsisType
from typing import Any, Literal, TypeAlias

from ._json_values import canonical_text
from .errors import ValidationError
from .repository.tool_capabilities import _plain_json

JSONValue: TypeAlias = dict[str, Any] | list[Any] | str | int | float | bool | None


def _text(value: Any) -> None:
    """Require an explicitly supplied nonblank string, without normalizing or echoing it."""
    if type(value) is not str or not value.strip():
        raise ValidationError("Trajectory event text must be a nonblank string")


def _optional(event: dict, fields: tuple[tuple[str, str | None], ...]) -> None:
    """Copy only named optional metadata; missing values never become invented coordinates."""
    for name, value in fields:
        if value is not None:
            _text(value)
            event[name] = value


def _event(value: dict) -> dict[str, Any]:
    """Detach finite plain JSON under the existing tool-content depth/4 MiB bound.

    This is not a privacy projection: caller content stays local and unchanged.
    The existing prepare/encode/submission boundaries own privacy and aggregate
    admission. Structural errors never retain source values or exception chains.
    """
    try:
        detached = _plain_json(value)
        if len(canonical_text(detached, ascii=True).encode("utf-8")) > 4 * 1024 * 1024:
            raise ValueError("event too large")
        canonical_text(detached, ascii=False).encode("utf-8")
    except Exception:
        raise ValidationError(
            "Trajectory event exceeds the finite JSON bounds"
        ) from None
    return detached


def tool_call(
    tool: str,
    arguments: dict[str, Any],
    *,
    turn_id: str | None = None,
    request_id: str | None = None,
    tool_call_id: str | None = None,
) -> dict[str, Any]:
    """Construct one explicitly recorded tool invocation in existing v1 event format.

    Args:
        tool: Required nonblank tool name, preserved exactly, not inferred from arguments.
        arguments: Required plain JSON object containing the recorded arguments.
            No JSON-string parsing, aliases, default arguments or tool execution.
        turn_id: Optional nonblank recorded turn coordinate; None omits the key.
        request_id: Optional nonblank recorded request coordinate; None omits it.
        tool_call_id: Optional nonblank recorded call coordinate; None omits it.
    Returns:
        Detached dict with event='tool_call', tool, arguments and supplied IDs.
    Raises:
        ValidationError: Wrong types, blank text, unsupported/cyclic/nonfinite JSON,
            depth beyond the existing 32-level tool-content bound or over4 MiB.
            Caller values are never echoed.
    Preconditions:
        The caller maps its own fields explicitly and supplies observed facts.
    Postconditions:
        No mutable input container is shared. No success or result is fabricated.
        Passing construction does not guarantee the full bundle fits aggregate bounds.
    Side Effects:
        None: no tool/Agent/model execution, logging, file, environment or network I/O.
    Security/Privacy:
        Does not redact or authorize upload. Use prepare_review/prepare_submission
        with the existing per-operation privacy policy; never send unprepared data.
    """
    _text(tool)
    if type(arguments) is not dict:
        raise ValidationError("Tool arguments must be a plain JSON object")
    event = {"event": "tool_call", "tool": tool, "arguments": arguments}
    _optional(
        event,
        (
            ("turn_id", turn_id),
            ("request_id", request_id),
            ("tool_call_id", tool_call_id),
        ),
    )
    return _event(event)


def tool_result(
    tool: str,
    *,
    arguments: dict[str, Any] | EllipsisType = ...,
    result: JSONValue | EllipsisType = ...,
    output_excerpt: str | None = None,
    ok: bool | EllipsisType = ...,
    error_code: str | None = None,
    turn_id: str | None = None,
    request_id: str | None = None,
    tool_call_id: str | None = None,
) -> dict[str, Any]:
    """Construct a recorded tool result without confusing partial, missing or null output.

    Args:
        tool: Required nonblank tool name; never guessed from another event.
        arguments: Actual tool inputs at dispatch, as a plain JSON object. Omit
            when unknown. An explicit empty object means no parameters. Supply a
            safe snapshot, excluding credentials and other private values.
        result: Optional complete finite JSON output, omitted by default (ellipsis
            sentinel). Explicit None records a present JSON null, not proof of
            complete output or successful execution. Omit when only
            a summary was captured; cannot coexist with output_excerpt.
        output_excerpt: Optional nonblank partial output string, default None omits.
            Stored only as output_excerpt, never copied to a complete result.
        ok: Optional strict bool, omitted by default (ellipsis sentinel). None,
            integers and strings reject. Omission is unknown, not success.
        error_code: Optional nonblank recorded error category; None omits it.
            Prefer a safe category, not provider text, secrets or an exception repr.
        turn_id: Optional nonblank recorded turn coordinate; None omits the key.
        request_id: Optional nonblank recorded request coordinate; None omits it.
        tool_call_id: Optional nonblank recorded call coordinate; None omits it.
    Returns:
        Detached event='tool_result' dict with only the supplied standard fields.
        Both output fields may be absent if no output was recorded (for example
        an error-only result). Such absence does not prove successful execution.
    Raises:
        ValidationError: Conflicting output fields, wrong types, blank metadata,
            nonfinite/unsupported/cyclic JSON, depth or4 MiB overflow. No value echo.
    Preconditions:
        Supply actual recorded values; this helper cannot certify execution or success.
    Postconditions:
        Present-null, partial and absent output remain distinct. No aliases,
        implicit ok, inferred associations, truncation or source mutation.
    Side Effects:
        None; construction is local and never performs or uploads a tool call.
    Security/Privacy:
        Values are not scanned/redacted here. Existing prepare/encode/submission
        privacy controls still apply; constructing an event grants no remote consent.
    """
    _text(tool)
    if ok is not ... and type(ok) is not bool:
        raise ValidationError("Tool result ok must be a boolean when supplied")
    if result is not ... and output_excerpt is not None:
        raise ValidationError("Use complete result or partial output_excerpt, not both")
    event: dict[str, Any] = {"event": "tool_result", "tool": tool}
    if arguments is not ...:
        if type(arguments) is not dict:
            raise ValidationError("Tool arguments must be a plain JSON object")
        event["arguments"] = arguments
    if ok is not ...:
        event["ok"] = ok
    if result is not ...:
        event["result"] = result
    elif output_excerpt is not None:
        _text(output_excerpt)
        event["output_excerpt"] = output_excerpt
    _optional(
        event,
        (
            ("error_code", error_code),
            ("turn_id", turn_id),
            ("request_id", request_id),
            ("tool_call_id", tool_call_id),
        ),
    )
    return _event(event)


def turn_finished(
    terminal_state: Literal["COMPLETED", "FAILED"],
    *,
    terminal_error_code: str | None = None,
    turn_id: str | None = None,
) -> dict[str, Any]:
    """Construct an explicitly recorded terminal state, not a Judge outcome.

    Args:
        terminal_state: Required exact COMPLETED or FAILED string, no default,
            case conversion, bool coercion or inference from tool results.
        terminal_error_code: Optional nonblank recorded terminal error category;
            None omits it. Do not place provider bodies or credentials here.
        turn_id: Optional nonblank recorded turn coordinate; None omits the key.
    Returns:
        Detached event='turn_finished' dict with the supplied terminal declaration.
    Raises:
        ValidationError: Unknown state, non-string/blank metadata or size overflow;
            no caller value is included in the exception text.
    Preconditions:
        The caller observed this state and supplies its own actual turn boundary.
    Postconditions:
        COMPLETED is an execution declaration, not certified task success. No
        error/result/coordinate is inferred, repaired or silently removed.
    Side Effects:
        None: no Agent/tool execution, telemetry, persistence, upload or Judge.
    Security/Privacy:
        No privacy projection or network authorization occurs; use the existing
        local preparation and explicit upload/review controls after construction.
    """
    if type(terminal_state) is not str or terminal_state not in {"COMPLETED", "FAILED"}:
        raise ValidationError("Terminal state must be COMPLETED or FAILED")
    event = {"event": "turn_finished", "terminal_state": terminal_state}
    _optional(
        event, (("terminal_error_code", terminal_error_code), ("turn_id", turn_id))
    )
    return _event(event)


__all__ = ["tool_call", "tool_result", "turn_finished"]
