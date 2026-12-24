"""Read-only local integration diagnostics with closed, content-free findings."""

from __future__ import annotations

import json
import os
import stat
import warnings
from pathlib import Path

from ._capture_atif_content import _proposal, render_output, tool_identity_resolution
from ._trace_admission import AdmissionError, admit, partition_source
from .capture_v2.trace_mapping import normalize_trace
from .errors import ValidationError
from .repository.case_artifact_io import _unique_object

MAX_BYTES = 8 * 1024 * 1024
_MISSING = object()
FIXES = {
    "capture_validation_rejected": "Validate the original saved capture with validate_capture. Preserve required metadata and privacy markers.",
    "observation_rejected": "Validate the complete protected observation export before upload; retain its original metadata and privacy markers.",
    "capture_projection_invalid": "Prepare the actual observation again with prepare_observation; preserve the recorded summary, spans, identity and inventory without editing them.",
    "capture_atif_required": "Use the original saved capture and capture_to_atif, then prepare_atif and prepare_submission. Span-only capture submissions cannot be imported.",
    "capture_atif_rejected": "Inspect the original captured model output, tool IDs/arguments/results and capture limits. Convert the corrected capture to ATIF and check it again; do not invent content or identity.",
    "prepare_observation_rejected": "Use prepare_observation with the recorded observation and actual requirements. Correct the original collection rather than inventing missing context.",
    "prepare_review_rejected": "Use prepare_review with the actual task and explicit events. Check its sample, tools and limitations arguments without dropping supplied fields.",
    "encode_review_rejected": "Use encode_review on the complete original bundle. Correct its required fields, sample and unique tool definitions.",
    "upload_rejected": "Run upload's local submission preflight. Preserve requirements revision, metadata and hashes; default upload also rejects sensitive content.",
    "request_rejected": "Check the complete traces.import request data against request's local preflight, including nesting and size. No request was sent.",
    "atif_events_rejected": "Validate the original ATIF with atif_events. Supply declared agent identity and valid steps; use an explicit local raw mode only when already recorded.",
    "input_invalid": "Use finite UTF-8 JSON with unique keys, depth at most 32 and a supported envelope.",
    "native_event_fields_invalid": "Use the existing native event constructors for known tool/terminal fields. Preserve unknown facts rather than coercing them.",
    "message_role_invalid": "Use user_message, agent_message, assistant_message or system_message, or event=message with an explicit role user/agent/assistant/system. Conflicting roles are not inferred.",
    "message_content_invalid": "Record actual nonblank string text in message or content. If both exist they must agree exactly. Preserve structured or conflicting originals and map their observed text explicitly; do not stringify or invent a reply.",
    "context_required": "Supply the actual task with native events, or the original standard ATIF source. Missing preparation context is not inferred.",
    "input_unavailable": "Select an existing regular local file. Do not use links or network paths.",
    "input_limit": "Export a smaller bounded local trace. Keep original data separately.",
    "format_unsupported": "Export a saved KUMA capture, standard ATIF, or task/events bundle. Map fields explicitly.",
    "task_missing": "Record the actual user task or user turn. Do not reconstruct it from model history.",
    "reply_missing": "Record the actual final reply when produced. Preserve failure when no reply was produced.",
    "reply_unverified": "No final reply can be verified from this recording. Tool results alone do not establish conversational text. If a reply was produced, record explicit native user/agent messages, standard ATIF steps or a captured model output. For tool-only work, retain this scope limitation; do not invent a reply.",
    "reply_structured": "Inspect the original structured output and map observed text only. Keep media and reasoning intact.",
    "reply_serialized_container": "This looks like a serialized assistant message container. Inspect the original capture and re-export actual text and structured tool calls. Do not rewrite historical text by guessing.",
    "atif_events_require_source": "Check the original standard ATIF JSON instead of its prepared atif.step event wrapper. Do not invent native events or terminal states.",
    "model_input_missing": "Record actual model input at its boundary, subject to your privacy rules.",
    "tool_arguments_missing": "Snapshot actual JSON arguments before dispatch. Empty objects are valid.",
    "tool_result_missing": "Record the actual completed result or an explicit failure. Never copy a proposal as output.",
    "tool_result_null": "The recorded result is null. Preserve it and verify the tool contract; do not invent a complete result.",
    "tool_result_partial": "Keep the partial marker. Capture a complete result next time if one was actually produced.",
    "tool_id_missing": "Record a stable call ID at dispatch and copy it to its real result.",
    "tool_id_duplicate": "Disambiguate recorded call or attempt IDs. Do not merge distinct executions.",
    "tool_result_orphan": "Match a result to one earlier recorded call in the same scope using its actual ID.",
    "tool_call_unresolved": "Record the actual result or explicit failure for this call. Missing data stays unknown.",
    "tool_identity_mismatch": "Use the same recorded tool name and arguments for the matched call and result.",
    "tool_status_unknown": "Record a strict boolean ok when the native result outcome is known. Do not assume success.",
    "terminal_missing": "Record the actual terminal state for the native event sequence.",
    "capture_gap": "Inspect original capture counts and omission markers. Fix collection and recapture; do not invent history.",
    "events_uninterpreted": "This event is outside the supported native message/tool/terminal contract. Its content and display cannot be verified. Map actual text to explicit native messages or standard ATIF user/agent steps, or use captured model/tool boundaries. Preserve the original event; no application aliases are inferred.",
    "findings_limit": "Check a smaller trace segment, preserving its task and call coordinates.",
}


def _text(value):
    """Recognize recorded nonblank text without coercing or reflecting values."""
    return isinstance(value, str) and bool(value.strip())


class _Check:
    """Accumulate bounded findings with only fixed keys and numeric locations."""

    def __init__(self):
        """Start an empty, unprivileged diagnostic report."""
        self.findings = []
        self.native_prefix = "/events"
        self.admission_scope = "none"
        self.evidence_scope = "none"

    def add(self, code, location):
        """Record a closed code and a schema-owned location, never source values."""
        if len(self.findings) < 100:
            self.findings.append(
                {"code": code, "location": location, "fix": FIXES[code]}
            )
        elif self.findings[-1]["code"] != "findings_limit":
            self.findings[-1] = {
                "code": "findings_limit",
                "location": "/",
                "fix": FIXES["findings_limit"],
            }

    def report(self, kind, invalid=False):
        """Return stable machine output independent of exception or source text."""
        exit_code = 2 if invalid else int(bool(self.findings))
        return {
            "schema_version": "kuma.trace_check.v1",
            "format": kind,
            "status": "invalid" if invalid else "gaps" if exit_code else "pass",
            "exit_code": exit_code,
            "admission_scope": self.admission_scope,
            "evidence_scope": self.evidence_scope,
            "default_upload_preflight_checked": self.admission_scope
            in {"capture_default_preflight", "default_submission_preflight"},
            "findings": self.findings,
            "limitations": [
                "Checks only the named canonical local scope and recorded evidence. Does not prove task success, authenticity, unseen activity, upload privacy selection, remote permissions or quota."
            ],
        }


def _content(check, value, location, code):
    """Distinguish absent/null/partial content from observed false, zero and empty JSON."""
    if value is _MISSING:
        check.add(code, location)
    elif value is None:
        check.add("tool_result_null", location)


def _model(check, span, loc):
    """Check recorded input/reply and return whether output is only tool proposals."""
    fields = span["model_content"]
    if fields["input"]["status"] not in {"present", "redacted"}:
        check.add("model_input_missing", loc + "/model_content/input")
    failed = span["status"] == "error"
    if fields["output"]["status"] not in {"present", "redacted"}:
        if not failed:
            check.add("reply_missing", loc + "/model_content/output")
        return False
    text, representation, proposals, reasons = render_output(fields["output"]["value"])
    if not failed:
        if representation != "text" or reasons:
            check.add("reply_structured", loc + "/model_content/output")
        elif not proposals and not _text(text):
            check.add("reply_missing", loc + "/model_content/output")
    return representation == "text" and bool(proposals) and not _text(text)


def _tool_span(check, span, loc, seen, mapping):
    """Inspect actual same-span tool arguments/results, preserving explicit error semantics."""
    identity, conflict = tool_identity_resolution(span)
    key = (span["trace_id"], identity)
    if conflict:
        check.add("tool_identity_mismatch", loc + "/attributes")
    elif not _text(identity):
        check.add("tool_id_missing", loc + "/attributes")
    elif key in seen:
        check.add("tool_id_duplicate", loc + "/attributes")
    seen.add(key)
    outcome = mapping.outcome_for(span) if mapping is not None else None
    status = outcome.value if outcome is not None else span["status"]
    if status not in {"ok", "error"}:
        check.add("tool_status_unknown", loc + "/status")
    for field, code in (
        ("arguments", "tool_arguments_missing"),
        ("result", "tool_result_missing"),
    ):
        if field == "result" and status == "error":
            continue
        if span["tool_content_status"][field] not in {"present", "redacted"}:
            check.add(code, loc + "/tool_content_status/" + field)
        elif field == "result":
            _content(
                check,
                span["attributes"].get("gen_ai.tool.call.result", _MISSING),
                loc + "/attributes/gen_ai.tool.call.result",
                code,
            )


def _observation_quality(
    check,
    observation,
    span_locations,
    summary_location,
    activity_location,
    *,
    mapping=None,
):
    """Inspect recorded capture boundaries using the supplied actual coordinates."""
    check.evidence_scope = "capture_model_tool_boundaries"
    activity, seen, models = False, set(), []
    for span, loc in zip(observation["spans"], span_locations, strict=True):
        if "model_content" in span:
            activity = True
            models.append(_model(check, span, loc))
        if "tool_content_status" in span:
            activity = True
            _tool_span(check, span, loc, seen, mapping)
    if not activity:
        check.add("reply_missing", activity_location)
    elif not models and observation["execution_status"] == "completed":
        check.add("reply_unverified", activity_location)
    if observation["execution_status"] == "completed" and models and all(models):
        check.add("reply_missing", activity_location)
    reasons = set(observation["reasons"])
    if mapping is not None and mapping.completion_unconfirmed:
        reasons.add("trace_model_completion_unconfirmed")
    intentional = "user_blocked" in reasons and reasons <= {
        "user_blocked",
        "trace_attribute_not_allowlisted",
        "trace_mask_applied",
    }
    if (
        observation["capture_summary"]["dropped_spans"] and not intentional
    ) or reasons & {
        "trace_span_outside_window",
        "trace_model_completion_unconfirmed",
        "trace_capture_failed",
        "trace_topology_partial",
    }:
        check.add("capture_gap", summary_location)


def _capture(check, value, prefix="/observation", *, mapping=None):
    """Check admitted observation fields without creating identities or turns."""
    _observation_quality(
        check,
        value,
        [f"{prefix}/spans/{index}" for index in range(len(value["spans"]))],
        prefix + "/capture_summary",
        prefix + "/spans",
        mapping=mapping,
    )


def _capture_events(check, events, prefix, redact_sensitive, submission=None):
    """Check the exact existing capture event projection, without recreating lost metadata."""
    from . import observation_contract
    from ._json_values import canonical_text
    from .evidence.runtime_trace_contract import _span, _validate_capture
    from .trajectory_capture import _inventory_from_recorded

    summary = events[0]
    if (
        set(summary)
        != {
            "event",
            "observation_id",
            "capture_status",
            "capture_summary",
            "execution_status",
            "reasons",
            "duration_ms",
        }
        or summary["event"] != "capture_summary"
    ):
        check.add("capture_projection_invalid", prefix + "/0")
        return True
    try:
        observation_contract.identifier(summary["observation_id"])
        observation_contract.recorded_metadata(summary)
        observation_contract.recorded_reasons(summary["reasons"])
    except Exception:
        check.add("capture_projection_invalid", prefix + "/0")
        return True
    spans = []
    for index, event in enumerate(events[1:], 1):
        if set(event) != {"event", "span"} or event["event"] != "span_completed":
            check.add("events_uninterpreted", prefix + f"/{index}")
            continue
        span = event["span"]
        try:
            _span(
                span,
                redact_sensitive=redact_sensitive,
                rich_capture=not redact_sensitive,
            )
        except Exception:
            check.add("capture_projection_invalid", prefix + f"/{index}/span")
            return True
        spans.append((span, prefix + f"/{index}/span"))
    observation = {**summary, "spans": [span for span, _ in spans]}
    try:
        identities = {(span["trace_id"], span["span_id"]) for span, _ in spans}
        if len(identities) != len(spans):
            raise ValueError
        _validate_capture(observation, observation, identities, projected=True)
        if submission is not None and (
            submission["observation_id"] != summary["observation_id"]
            or canonical_text(submission["inventory"], ascii=False)
            != canonical_text(_inventory_from_recorded(observation), ascii=False)
        ):
            raise ValueError
    except Exception:
        check.add("capture_projection_invalid", prefix + "/0/capture_summary")
        return True
    _observation_quality(
        check,
        observation,
        [location for _, location in spans],
        prefix + "/0/capture_summary",
        prefix + "/0",
    )


def _object(value):
    """Treat only actual JSON objects as metadata containers."""
    return value if isinstance(value, dict) else {}


def _known_outcome(result, mapping=None):
    """Read confirmed outcome coordinates, refusing conflicting or malformed declarations."""
    extra = _object(result.get("extra"))
    values = []
    if "ok" in extra:
        values.append(extra["ok"])
    execution = _object(_object(extra.get("abb")).get("tool_execution"))
    if "ok" in execution:
        values.append(execution["ok"])
    source = _object(_object(extra.get("kuma")).get("source_span"))
    outcome = mapping.outcome_for(source) if mapping is not None and source else None
    if outcome is not None:
        identity, conflict = tool_identity_resolution(source)
        if conflict or not identity or identity != result.get("source_call_id"):
            return None
        if outcome.value not in {"ok", "error"}:
            return None
    status = outcome.value if outcome is not None else source.get("status")
    if status in ("ok", "error"):
        values.append(status == "ok")
    if values and all(type(v) is bool and v is values[0] for v in values):
        return values[0]
    return None


def _serialized_reply(message):
    """Recognize a narrow serialized GenAI container for advice only, never transformation."""
    try:
        value = json.loads(message, object_pairs_hook=_unique_object)
        values = value if isinstance(value, list) else [value]
        return bool(values) and all(_serialized_message(m) for m in values)
    except (ValueError, TypeError, RecursionError):
        return False


def _serialized_message(message):
    """Recognize only closed serialized assistant containers, not arbitrary JSON answers."""
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return False
    parts = message.get("parts")
    if (
        isinstance(parts, list)
        and parts
        and set(message) <= {"role", "name", "id", "finish_reason", "parts"}
    ):
        return all(
            isinstance(part, dict)
            and (
                (
                    set(part) == {"type", "content"}
                    and part["type"] == "text"
                    and isinstance(part["content"], str)
                )
                or (part.get("type") == "tool_call" and _proposal(part) is not None)
            )
            for part in parts
        )
    calls = message.get("tool_calls")
    return (
        set(message) <= {"role", "name", "id", "finish_reason", "content", "tool_calls"}
        and (message.get("content") is None or isinstance(message["content"], str))
        and isinstance(calls, list)
        and bool(calls)
        and all(_proposal(call) is not None for call in calls)
    )


def _atif_results(check, step, loc, calls, results, mapping):
    """Compare explicit result references with preceding calls in one trajectory scope."""
    for number, result in enumerate(step.get("observation", {}).get("results", [])):
        pos = loc + f"/observation/results/{number}"
        identity = result.get("source_call_id")
        if identity not in calls:
            check.add("tool_result_orphan", pos)
        if identity in results:
            check.add("tool_id_duplicate", pos)
        results.add(identity)
        outcome = _known_outcome(result, mapping)
        if outcome is None:
            check.add("tool_status_unknown", pos + "/extra")
        if outcome is False:
            continue
        _content(
            check,
            result.get("content", _MISSING),
            pos + "/content",
            "tool_result_missing",
        )


def _atif_capture_spans(value, capture, location):
    """Enumerate actual model, tool and unmapped source spans carried by capture ATIF."""
    for index, step in enumerate(value["steps"]):
        prefix = location + f"/steps/{index}"
        source = _object(_object(step.get("extra")).get("kuma"))
        if "source_span" in source:
            yield source["source_span"], prefix + "/extra/kuma/source_span"
        for number, result in enumerate(step.get("observation", {}).get("results", [])):
            source = _object(_object(result.get("extra")).get("kuma"))
            if "source_span" in source:
                yield (
                    source["source_span"],
                    prefix + f"/observation/results/{number}/extra/kuma/source_span",
                )
    for index, record in enumerate(capture["unmapped_spans"]):
        yield (
            record["source_span"],
            location + f"/extra/kuma_capture/unmapped_spans/{index}/source_span",
        )


def _check_capture_step_messages(check, value, location):
    """Bind projected chat/proposals to retained source spans, including old exports."""
    from ._json_values import canonical_text

    for index, step in enumerate(value["steps"]):
        loc = location + f"/steps/{index}"
        provenance = _object(_object(step.get("extra")).get("kuma"))
        if (
            provenance.get("tool_call_origin") == "recorded_dispatch"
            and step.get("message") != ""
        ):
            check.add("capture_projection_invalid", loc + "/message")
        span = provenance.get("source_span")
        if not isinstance(span, dict) or "model_content" not in span:
            continue
        field = span["model_content"]["output"]
        if field["status"] not in {"present", "redacted"}:
            continue
        text, representation, proposals, _ = render_output(field["value"])
        if (
            step.get("message") != text
            or provenance.get("message_representation") != representation
        ):
            check.add("capture_projection_invalid", loc + "/message")
        if canonical_text(step.get("tool_calls", []), ascii=False) != canonical_text(
            proposals, ascii=False
        ):
            check.add("capture_projection_invalid", loc + "/tool_calls")


def _atif_capture_quality(check, value, location):
    """Keep original captured I/O gaps visible after the standard ATIF conversion."""
    from .trajectory_privacy import capture_atif_policy, local_observation

    capture = _object(_object(value.get("extra")).get("kuma_capture"))
    if capture.get("schema_version") != "kuma.capture_atif.v1":
        return None, None
    prefix = location + "/extra/kuma_capture"
    try:
        pairs = list(_atif_capture_spans(value, capture, location))
        metadata = capture["observation_metadata"]
        observation = local_observation(
            {**metadata, "spans": [span for span, _ in pairs]},
            redact_sensitive=capture_atif_policy(value, None),
        )
    except Exception:
        check.add("capture_projection_invalid", prefix)
        return None, None
    mapping = normalize_trace(observation["spans"], capture.get("instrumentation"))
    _observation_quality(
        check,
        observation,
        [loc for _, loc in pairs],
        prefix + "/observation_metadata/capture_summary",
        prefix + "/observation_metadata",
        mapping=mapping,
    )
    _check_capture_step_messages(check, value, location)
    for index, record in enumerate(capture["unmapped_spans"]):
        if record.get("reason") == "tool_association_unavailable":
            check.add("tool_result_orphan", prefix + f"/unmapped_spans/{index}")
    return observation["execution_status"], mapping


def _atif(check, value, location=""):
    """Check ATIF call/result relationships per declared trajectory scope."""
    execution, mapping = _atif_capture_quality(check, value, location)
    check.evidence_scope = "atif_conversation_and_tools"
    calls, results = {}, set()
    _atif_turn(check, value, location, execution)
    for index, step in enumerate(value["steps"]):
        loc = location + f"/steps/{index}"
        for number, call in enumerate(step.get("tool_calls", [])):
            identity = call["tool_call_id"]
            if not isinstance(call.get("arguments"), dict):
                check.add(
                    "tool_arguments_missing", loc + f"/tool_calls/{number}/arguments"
                )
            if identity in calls:
                check.add("tool_id_duplicate", loc + f"/tool_calls/{number}")
            calls[identity] = loc + f"/tool_calls/{number}"
        _atif_results(check, step, loc, calls, results, mapping)
    for identity in (key for key in calls if key not in results):
        check.add("tool_call_unresolved", calls[identity])
    for index, child in enumerate(value.get("subagent_trajectories") or []):
        _atif(check, child, location + f"/subagent_trajectories/{index}")


def _atif_turn(check, value, location, execution):
    """Require a reply after the latest recorded user message, without inventing a terminal."""
    user, reply = False, False
    last_user = location + "/steps"
    for index, step in enumerate(value["steps"]):
        loc = location + f"/steps/{index}"
        if step["source"] == "user":
            last_user = loc
            reply = False
            if _text(step.get("message")):
                user = True
            else:
                check.add("task_missing", loc + "/message")
        elif step["source"] == "agent" and _text(step.get("message")):
            reply = True
        if step["source"] == "agent" and _serialized_reply(step.get("message")):
            check.add("reply_serialized_container", loc + "/message")
    if not user:
        check.add("task_missing", location + "/steps")
    if not reply and execution not in {"failed", "aborted"}:
        check.add("reply_unverified", last_user)


def _event_result(check, event, loc, identity, calls, results):
    """Check actual native outcomes and strict identity without coercing false or zero."""
    if "ok" in event and type(event["ok"]) is not bool:
        raise ValueError
    if "ok" not in event:
        check.add("tool_status_unknown", loc + "/ok")
    if identity not in calls:
        check.add("tool_result_orphan", loc)
    else:
        original = calls[identity][1]
        if event["tool"] != original["tool"] or (
            "arguments" in event
            and json.dumps(event["arguments"], sort_keys=True)
            != json.dumps(original.get("arguments"), sort_keys=True)
        ):
            check.add("tool_identity_mismatch", loc)
    if identity in results and identity is not None:
        check.add("tool_id_duplicate", loc)
    results.add(identity)
    if "output_excerpt" in event:
        if not _text(event["output_excerpt"]) or "result" in event:
            raise ValueError
        check.add("tool_result_partial", loc + "/output_excerpt")
    elif event.get("ok") is not False:
        _content(
            check, event.get("result", _MISSING), loc + "/result", "tool_result_missing"
        )


def _native_tool(check, event, loc, calls, results):
    """Check one named native call/result without recognizing arbitrary aliases."""
    if not _text(event.get("tool")):
        raise ValueError
    identity = event.get("tool_call_id")
    if not _text(identity):
        check.add("tool_id_missing", loc)
        identity = None
    if event["event"] == "tool_result":
        _event_result(check, event, loc, identity, calls, results)
        return
    if not isinstance(event.get("arguments"), dict):
        check.add("tool_arguments_missing", loc + "/arguments")
    if identity is not None:
        if identity in calls:
            check.add("tool_id_duplicate", loc)
        calls[identity] = (loc, event)


_MESSAGE_ROLES = {
    "user_message": "user",
    "agent_message": "agent",
    "assistant_message": "assistant",
    "system_message": "system",
}


def _native_message(check, event, loc):
    """Read only the explicit native message contract without aliases or text coercion."""
    role = _MESSAGE_ROLES.get(event["event"], event.get("role"))
    if role not in ("user", "agent", "assistant", "system") or (
        "role" in event and event["role"] != role
    ):
        check.add("message_role_invalid", loc)
        return None
    fields = [event[key] for key in ("message", "content") if key in event]
    if not fields or not all(_text(field) and field == fields[0] for field in fields):
        check.add("message_content_invalid", loc)
        return None
    if role in {"agent", "assistant"} and _serialized_reply(fields[0]):
        check.add(
            "reply_serialized_container",
            loc + ("/message" if "message" in event else "/content"),
        )
    return role


def _native_completion(check, events):
    """Keep the original user context but close reply evidence at each turn boundary."""
    conversation, user, reply = False, False, False
    start = 0
    for index, event in enumerate(events):
        loc = check.native_prefix + f"/{index}"
        if event["event"] == "turn_finished":
            state = event.get("terminal_state")
            if state not in ("COMPLETED", "FAILED"):
                check.add("native_event_fields_invalid", loc)
                continue
            if state == "COMPLETED" and not reply:
                check.add("reply_missing" if conversation else "reply_unverified", loc)
            start, reply = index + 1, False
        elif event["event"] in _MESSAGE_ROLES or event["event"] == "message":
            conversation = True
            check.evidence_scope = "native_messages_and_tools"
            role = _native_message(check, event, loc)
            if role == "user":
                user, reply = True, False
            elif role in {"agent", "assistant"}:
                reply = True
    if conversation and not user:
        check.add("task_missing", check.native_prefix or "/")
    if start < len(events):
        check.add("terminal_missing", check.native_prefix + f"/{start}")


def _events(check, value):
    """Inspect every native event; tool evidence never certifies a conversational reply.

    Unknown application events remain legal generic upload data, but each gets a
    content-free quality gap at its actual coordinate. Failed/interrupted work
    is not required to invent a final reply. No alias or reason for missing data
    is inferred, and formal admission remains owned by the canonical validators.
    """
    check.evidence_scope = "native_tool_execution"
    events = value["events"]
    calls, results = {}, set()
    known = False
    for index, event in enumerate(events):
        loc = check.native_prefix + f"/{index}"
        kind = event["event"]
        if kind in _MESSAGE_ROLES or kind == "message":
            known = True
        elif kind in ("tool_call", "tool_result"):
            known = True
            try:
                _native_tool(check, event, loc, calls, results)
            except ValueError:
                check.add("native_event_fields_invalid", loc)
        elif kind != "turn_finished":
            check.add("events_uninterpreted", loc)
    for identity in (key for key in calls if key not in results):
        check.add("tool_call_unresolved", calls[identity][0])
    if not known:
        check.add("events_uninterpreted", check.native_prefix or "/")
    _native_completion(check, events)


def _event_quality(check, events, prefix, redact_sensitive=True, submission=None):
    """Inspect admitted events or exact recoverable ATIF source with true file locations."""
    if any(event["event"].startswith("atif.") for event in events):
        try:
            source = partition_source(
                events, redact_sensitive=False if not redact_sensitive else None
            )
        except Exception:
            check.add("atif_events_require_source", prefix or "/")
            return True
        _atif(check, source)
        # Findings refer to recorded partition fields, not an invented
        # top-level ATIF source in this bundle/submission.
        for finding in check.findings:
            if finding["location"].endswith("/steps"):
                finding["location"] = prefix
                continue
            matches = [
                (
                    len(event["source_pointer"]),
                    index,
                    event["source_pointer"],
                )
                for index, event in enumerate(events)
                if finding["location"] == event["source_pointer"]
                or finding["location"].startswith(event["source_pointer"] + "/")
            ]
            _, index, pointer = max(matches)
            finding["location"] = (
                prefix + f"/{index}/record" + finding["location"][len(pointer) :]
            )
    elif events and any(
        event["event"] in {"capture_summary", "span_completed"} for event in events
    ):
        invalid = _capture_events(check, events, prefix, redact_sensitive, submission)
        if not invalid:
            check.add("capture_atif_required", prefix)
        return invalid
    else:
        _events(check, {"events": events})


def _analyze(
    value, *, redact_sensitive=None, capture_result=None, capture_requirements=None
):
    """Admit with actual SDK functions before extra quality checks; never repair input."""
    check, kind = _Check(), "unknown"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            if isinstance(value, list) or (
                isinstance(value, dict)
                and value.get("schema_version") is None
                and "events" in value
                and "task" not in value
            ):
                check.native_prefix = "" if isinstance(value, list) else "/events"
                check.add("task_missing", "/")
                check.add("context_required", "/")
                return check.report("events", True)
            if not isinstance(value, dict):
                raise ValueError
            if (
                value.get("schema_version")
                not in {
                    "kuma.capture.v1",
                    "kuma.trajectory_submission.v1",
                    "kuma.trajectory_review_bundle.v1",
                    "kuma.observation.v1",
                }
                and not (
                    isinstance(value.get("schema_version"), str)
                    and value["schema_version"].startswith("ATIF-v")
                )
                and "events" not in value
            ):
                check.add("format_unsupported", "/")
                return check.report(kind, True)
            kind, quality, prefix, check.admission_scope = admit(
                value, redact_sensitive=redact_sensitive
            )
            check.native_prefix = prefix
            if kind == "capture":
                _check_capture_atif(
                    check, quality, capture_result, capture_requirements
                )
            elif kind == "observation":
                _capture(check, quality, "")
            elif kind == "atif":
                _atif(check, quality)
            else:
                if _event_quality(
                    check,
                    quality["events"],
                    prefix,
                    redact_sensitive is not False,
                    value
                    if value.get("schema_version") == "kuma.trajectory_submission.v1"
                    else None,
                ):
                    return check.report(kind, True)
    except AdmissionError as error:
        check = _Check()
        check.add(error.stage + "_rejected", "/")
        return check.report(kind, True)
    except Exception:
        scope = check.admission_scope
        check = _Check()
        check.admission_scope = scope
        check.add("input_invalid", "/")
        return check.report(kind, True)
    return check.report(kind)


def _check_capture_atif(check, document, result, requirements):
    """Require the actual converted ATIF submission to pass the same local gate."""
    from .trajectory_capture import _prepare_capture_atif

    observation = document["observation"]
    mapping = normalize_trace(observation["spans"], document["instrumentation"])
    _capture(check, observation, mapping=mapping)
    if check.findings:
        return
    mode = check.admission_scope == "capture_default_preflight"
    profile = document["requirements"] if requirements is None else requirements
    try:
        submission = _prepare_capture_atif(document, profile, redact_sensitive=mode)
        checked = _analyze(submission, redact_sensitive=mode)
    except Exception:
        check.add("capture_atif_rejected", "/observation/spans")
        return
    if checked["exit_code"]:
        check.add("capture_atif_rejected", "/observation/spans")
        for finding in checked["findings"]:
            check.add(finding["code"], "/converted_atif" + finding["location"])
        return
    if result is not None:
        result.append(submission)


def prepare_capture_upload(document, requirements=None, *, redact_sensitive=True):
    """Return the exact validated ATIF submission; no raw-span fallback or transport."""
    result = []
    report = _analyze(
        document,
        redact_sensitive=redact_sensitive,
        capture_result=result,
        capture_requirements=requirements,
    )
    _raise_findings(report)
    return result[0]


def require_upload_quality(value, *, redact_sensitive=True):
    """Block local upload using the exact check-trace report, without exposing source data."""
    from ._json_values import detach_json

    try:
        value = detach_json(value)
    except Exception:
        # The checker reports this as a closed invalid input, without the cause.
        value = None
    report = _analyze(value, redact_sensitive=redact_sensitive)
    _raise_findings(report)
    return value


def _raise_findings(report):
    """Raise safe findings for any nonpassing local report."""
    if report["exit_code"]:
        findings = report["findings"]
        first = findings[0]
        raise _TraceQualityError(
            first["code"] + " " + first["location"] + " - " + first["fix"],
            code=first["code"],
            details={"findings": findings},
        )


class _TraceQualityError(ValidationError):
    """A content-free local checker finding that may safely reach capture warnings."""


def reject_import(code, location="/", fix=None):
    """Raise the same safe finding envelope for transport-local metadata errors."""
    finding = {
        "code": code,
        "location": location,
        "fix": FIXES[code] if fix is None else fix,
    }
    raise _TraceQualityError(
        code + " " + location + " - " + finding["fix"],
        code=code,
        details={"findings": [finding]},
    ) from None


def require_import_quality(data, *, redact_sensitive=True):
    """Check the original low-level import before request normalization or authentication."""
    from ._json_values import detach_json

    try:
        data = detach_json(data)
        if not isinstance(data, dict) or not isinstance(data.get("submission"), dict):
            raise ValueError
        if data["submission"].get("schema_version") != "kuma.trajectory_submission.v1":
            raise ValueError
    except Exception:
        reject_import(
            "upload_rejected",
            "/submission",
            "Use prepare_submission or prepare_observation to build a complete v1 submission.",
        )
    require_upload_quality(data["submission"], redact_sensitive=redact_sensitive)
    return data


def _read_file(filename):
    """Read bounded regular local JSON without writing, resolving URLs or echoing paths.

    Reject UNC, remote Windows drives, links and reparse parents. Pin the parent
    while opening read-only, compare the opened file identity, and close its
    descriptor even on read failure. Size/mtime checks reject concurrent changes.
    Read at most eight MiB plus one sentinel byte. Parsing errors propagate only
    to the CLI's closed error mapper, never to diagnostics as raw exception text.
    """
    from .repository._case_file_directory import pinned_case_directory

    raw = os.fspath(filename)
    if not raw or raw.startswith(("\\\\", "//")):
        raise OSError
    path = Path(os.path.abspath(raw))
    if os.name == "nt":
        import ctypes

        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3:
            raise OSError
    with pinned_case_directory(Path(path.anchor), path.parent):
        before = path.lstat()
        if (
            not stat.S_ISREG(before.st_mode)
            or getattr(before, "st_file_attributes", 0) & 0x400
        ):
            raise OSError
        if before.st_size > MAX_BYTES:
            raise OverflowError
        descriptor = os.open(
            path,
            os.O_RDONLY
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0),
        )
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode) or (before.st_dev, before.st_ino) != (
                opened.st_dev,
                opened.st_ino,
            ):
                raise OSError
            data = os.read(descriptor, MAX_BYTES + 1)
            after = os.fstat(descriptor)
            if len(data) != opened.st_size or (opened.st_size, opened.st_mtime_ns) != (
                after.st_size,
                after.st_mtime_ns,
            ):
                raise OSError
        finally:
            os.close(descriptor)
    if len(data) > MAX_BYTES:
        raise OverflowError
    return json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_object)


def add_check_trace_parser(subparsers):
    """Register read-only check-trace FILE [--json] without constructing a client."""
    parser = subparsers.add_parser(
        "check-trace",
        help="check local integration evidence without network, upload or Judge",
    )
    parser.add_argument(
        "file",
        help="existing local capture, ATIF or event-bundle JSON; read only, at most 8 MiB",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit kuma.trace_check.v1 JSON with fixed codes and safe locations",
    )
    parser.add_argument(
        "--no-redact-sensitive",
        action="store_true",
        help="check explicit raw trajectory mode locally; does not authorize upload",
    )
    parser.set_defaults(func=_run)


def _run(args):
    """Emit only content-free diagnostics; return 0 pass, 1 evidence gaps, 2 invalid input."""
    try:
        report = _analyze(
            _read_file(args.file),
            redact_sensitive=False if args.no_redact_sensitive else None,
        )
    except Exception as error:
        check = _Check()
        code = (
            "input_limit"
            if isinstance(error, OverflowError)
            else "input_invalid"
            if isinstance(error, (ValueError, UnicodeError, RecursionError))
            else "input_unavailable"
        )
        check.add(code, "/")
        report = check.report("unknown", True)
    if args.json:
        print(json.dumps(report, ensure_ascii=True))
    else:
        print("Trace check: " + report["status"])
        print("Canonical local scope: " + report["admission_scope"])
        print("Recorded evidence scope: " + report["evidence_scope"])
        print("Task success and authenticity are not evaluated.")
        for finding in report["findings"]:
            print(finding["code"] + " " + finding["location"] + " - " + finding["fix"])
    return report["exit_code"]
