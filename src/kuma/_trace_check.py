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
    "agent_input_ambiguous": "Pass one nonblank user text argument or configure @kuma.agent(input_parameter=...) for the actual user argument.",
    "agent_reply_unsupported": "Return actual nonblank assistant text or use explicit AgentTrace for structured/streaming results. No reply is inferred.",
    "agent_instrumentation_unavailable": "Install the selected capture extra and use compatible existing provider wiring; the original Agent result remains unchanged.",
    "agent_capture_unavailable": "Inspect local capture configuration, masking and size limits; no incomplete observation is represented as complete evidence.",
    "agent_aborted": "Retain the actual cancelled/interrupted recording; no final reply or successful terminal was inferred.",
    "agent_nested_parent": "Use the outermost Agent recording: nested execution is collected by that active observation rather than duplicated in the nested trace.",
    "agent_worker_incomplete": "Await submitted tools before leaving the Agent; unfinished work cannot prove execution.",
    "agent_dispatch_missing": "A model tool response has no observed execution. Record the actual tool with @kuma.tool and propagate its Agent context.",
    "agent_nested_capture_gap": "A nested Agent requested separate masking or instrumentation. Inspect its separate trace; the outer recording cannot claim complete execution evidence.",
    "agent_raw_mode_required": "This local recording preserves raw content. Explicitly select redact_sensitive=False or --no-redact-sensitive for local checking; remote consent is separate.",
    "agent_events_rejected": "Use kuma.agent_events.v1 with declared agent name/version and an ordered events array. Supply optional task only when it is actual scope; otherwise record the first user message.",
    "agent_projection_invalid": "Recreate ATIF from the original Agent events using agent_events_to_atif. Preserve the recorded source, steps and tool links without edits.",
    "agent_turn_boundary": "Record a real user message before starting a new turn. Resolve all recorded tool dispatches before the next user turn or explicit finish.",
    "agent_turn_id_conflict": "When turn_id is supplied, use one stable ID for the actual turn; do not reuse an earlier turn ID or switch it within the same turn.",
    "agent_identity_required": "Declare the actual Agent name and version as nonblank strings of at most 200 characters.",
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
    "tool_result_blank": "Record the actual tool output. Only for a confirmed empty string return, declare result_empty=true with ok=true on the result (ATIF: result.extra).",
    "raw_atif_requires_choice": "Export protected ATIF with last_atif() or agent_events_to_atif(source). Use --no-redact-sensitive for local raw checks. Only if authorized to send original content, set redact_sensitive=False on upload.",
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


def _declared_empty(check, record, value, ok, location):
    """Require an affirmative, consistent declaration for an intentional blank."""
    if "result_empty" not in record:
        return False
    if (
        record["result_empty"] is True
        and ok is True
        and isinstance(value, str)
        and not value.strip()
    ):
        return True
    check.add("tool_result_blank", location + "/result_empty")
    return False


def _content(check, value, location, code, *, empty=False):
    """Distinguish absent/null/partial content from observed false, zero and empty JSON."""
    if value is _MISSING:
        check.add(code, location)
    elif value is None:
        check.add("tool_result_null", location)
    elif isinstance(value, str) and not value.strip() and not empty:
        check.add("tool_result_blank", location)


def _tool_responses(value):
    """Recognize explicit response coordinates only, without reading result content."""
    messages = value.get("messages") if isinstance(value, dict) else value
    if isinstance(messages, list):
        for message in messages:
            if not isinstance(message, dict):
                continue
            if message.get("role") == "tool":
                yield message.get("tool_call_id")
            if message.get("type") == "function_call_output":
                yield message.get("call_id")
            parts = message.get("parts")
            if isinstance(parts, list):
                for part in parts:
                    if (
                        isinstance(part, dict)
                        and part.get("type") == "tool_call_response"
                    ):
                        yield part.get("id")


def _model(check, span, loc, proposals_seen=None):
    """Check recorded input/reply and return whether output is only tool proposals."""
    fields = span["model_content"]
    if proposals_seen and any(
        isinstance(identity, str) and identity in proposals_seen
        for identity in _tool_responses(fields["input"].get("value"))
    ):
        check.add("agent_dispatch_missing", loc + "/model_content/input")
        proposals_seen.clear()
    if fields["input"]["status"] not in {"present", "redacted"}:
        check.add("model_input_missing", loc + "/model_content/input")
    failed = span["status"] == "error"
    if fields["output"]["status"] not in {"present", "redacted"}:
        if not failed:
            check.add("reply_missing", loc + "/model_content/output")
        return False
    text, representation, proposals, reasons = render_output(fields["output"]["value"])
    if proposals_seen is not None:
        proposals_seen.update(call["tool_call_id"] for call in proposals)
    if not failed:
        if representation != "text" or reasons:
            check.add("reply_structured", loc + "/model_content/output")
        elif not proposals and not _text(text):
            check.add("reply_missing", loc + "/model_content/output")
    return representation == "text" and bool(proposals) and not _text(text)


def _tool_span(check, span, loc, seen, mapping=None):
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
                empty=status == "ok"
                and span["tool_content_status"]["result"] == "present",
            )


def _observation_quality(
    check,
    observation,
    span_locations,
    summary_location,
    activity_location,
    *,
    explicit_boundary=False,
    mapping=None,
):
    """Inspect recorded capture boundaries using the supplied actual coordinates."""
    check.evidence_scope = "capture_model_tool_boundaries"
    activity, seen, models = False, set(), []
    proposals_seen = (
        set()
        if explicit_boundary
        and "user_blocked" not in observation["reasons"]
        and not any("tool_content_status" in span for span in observation["spans"])
        else None
    )
    for span, loc in zip(observation["spans"], span_locations, strict=True):
        if "model_content" in span:
            activity = True
            models.append(_model(check, span, loc, proposals_seen))
        if "tool_content_status" in span:
            activity = True
            _tool_span(check, span, loc, seen, mapping)
    if not explicit_boundary:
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
        extra = _object(result.get("extra"))
        declared = _declared_empty(
            check, extra, result.get("content"), outcome, pos + "/extra"
        )
        if outcome is False:
            continue
        span = _object(_object(extra.get("kuma")).get("source_span"))
        recorded = (
            mapping is not None
            and _object(span.get("tool_content_status")).get("result") == "present"
            and _object(span.get("attributes")).get("gen_ai.tool.call.result")
            == result.get("content")
        )
        _content(
            check,
            result.get("content", _MISSING),
            pos + "/content",
            "tool_result_missing",
            empty=outcome is True and (recorded if span else declared),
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


def _check_agent_recording(check, document, mode):
    """Admit closed recording diagnostics and optional actual owned observation."""
    from .agent_trace import AGENT_RECORDING_ISSUES
    from .trajectory_privacy import local_observation

    if "content_privacy" in document and document["content_privacy"] != "raw":
        check.add("agent_events_rejected", "/content_privacy")
    if mode and document.get("content_privacy") == "raw":
        check.add("agent_raw_mode_required", "/content_privacy")
    issues = document.get("issues", [])
    if not isinstance(issues, list) or any(
        not isinstance(issue, str) or issue not in AGENT_RECORDING_ISSUES
        for issue in issues
    ):
        check.add("agent_events_rejected", "/issues")
    else:
        for index, issue in enumerate(issues):
            check.add(issue, f"/issues/{index}")
    if check.findings or "observation" not in document:
        return
    try:
        observation = document["observation"]
        local_observation(observation, redact_sensitive=False)
        kinds = [event.get("event") for event in document["events"]]
        if document.get("content_privacy") != observation.get(
            "content_privacy"
        ) or kinds not in (
            ["user_message", "assistant_message", "turn_finished"],
            ["user_message", "turn_finished"],
        ):
            raise ValidationError("Observed recording boundary is invalid")
    except Exception:
        check.add("agent_projection_invalid", "/observation")
        return
    _observation_quality(
        check,
        observation,
        [f"/observation/spans/{i}" for i in range(len(observation["spans"]))],
        "/observation/capture_summary",
        "/observation/spans",
        explicit_boundary=True,
        mapping=normalize_trace(observation["spans"], document.get("instrumentation")),
    )


def _check_agent_source(check, document, mode):
    """Run existing native admission and quality with optional observed terminals."""
    from .agent_trace import _native_source
    from .trajectory_atif import _agent_identity_errors

    if isinstance(document, dict):
        _check_agent_recording(check, document, mode)
        if check.findings:
            return None, False
        for field in _agent_identity_errors(document.get("agent")):
            check.add("agent_identity_required", "/agent/" + field)
        if check.findings:
            return None, True
        if not isinstance(document.get("events"), list) or not document["events"]:
            check.add("agent_events_rejected", "/events")
            return None, True

    try:
        source, native = _native_source(document)
    except ValidationError:
        check.add("agent_events_rejected", "/")
        return None, True
    if not _text(native["task"]):
        check.add("task_missing", "/task")
        return None, True
    try:
        _, quality, prefix, _ = admit(native, redact_sensitive=mode)
    except AdmissionError as error:
        check.add(error.stage + "_rejected", "/")
        return None, True
    check.native_prefix = prefix
    _events(check, quality, agent_turns=True)
    return source, False


def _atif_agent_events_quality(check, value, location):
    """Verify converted source lineage using the same original native checker."""
    from ._json_values import canonical_text
    from .agent_trace import _project

    extra = _object(value.get("extra"))
    if "kuma_agent_events" not in extra:
        return None
    prefix = location + "/extra/kuma_agent_events"
    source_check = _Check()
    source, _ = _check_agent_source(source_check, extra["kuma_agent_events"], False)
    for finding in source_check.findings:
        check.add(finding["code"], prefix + finding["location"])
    if source is None or source_check.findings:
        return None
    if canonical_text(_project(source), ascii=False) != canonical_text(
        value, ascii=False
    ):
        check.add("agent_projection_invalid", location or "/")
        return None
    last = source["events"][-1]
    if last["event"] == "turn_finished" and last.get("terminal_state") == "FAILED":
        return "failed"
    return None


def _raw_agent_blocked(check, value, location, allow_raw):
    """Give the same raw-mode advice before protected admission and after partition recovery."""
    if (
        not allow_raw
        and _object(_object(value.get("extra")).get("kuma_agent_events")).get(
            "content_privacy"
        )
        == "raw"
    ):
        check.add(
            "raw_atif_requires_choice",
            location + "/extra/kuma_agent_events/content_privacy",
        )
        return True
    return False


def _atif(check, value, location="", *, allow_raw=False):
    """Check ATIF call/result relationships per declared trajectory scope."""
    if _raw_agent_blocked(check, value, location, allow_raw):
        return
    _atif_node(check, value, location)
    for index, child in enumerate(value.get("subagent_trajectories") or []):
        _atif(
            check,
            child,
            location + f"/subagent_trajectories/{index}",
            allow_raw=allow_raw,
        )


def _atif_node(check, value, location):
    """Keep outcome and call identities local to one admitted node."""
    execution, mapping = _atif_capture_quality(check, value, location)
    agent_execution = _atif_agent_events_quality(check, value, location)
    if mapping is None and not check.findings:
        recorded = _object(_object(value.get("extra")).get("kuma_agent_events"))
        if "observation" in recorded:
            mapping = normalize_trace(
                recorded["observation"]["spans"], recorded.get("instrumentation")
            )
    if agent_execution is not None:
        execution = agent_execution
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
    declared = _declared_empty(check, event, event.get("result"), event.get("ok"), loc)
    if "output_excerpt" in event:
        if not _text(event["output_excerpt"]) or "result" in event:
            raise ValueError
        check.add("tool_result_partial", loc + "/output_excerpt")
    elif event.get("ok") is not False:
        _content(
            check,
            event.get("result", _MISSING),
            loc + "/result",
            "tool_result_missing",
            empty=declared,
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


class _AgentTurn:
    """Track one actual conversation turn; native call/result validation remains shared."""

    def __init__(self, check):
        """Initialize bounded turn state and previously declared turn IDs."""
        self.check = check
        self.start = None
        self.acted = self.reply = False
        self.identity = None
        self.seen = set()
        self.pending = {}
        self.user_seen = False

    def close(self, *, reply_required):
        """Close the observed turn without inventing an assistant response or terminal."""
        if reply_required and not self.reply:
            self.check.add("reply_missing", self.start)
        for loc in self.pending.values():
            self.check.add("agent_turn_boundary", loc)
        self.start = self.identity = None
        self.acted = self.reply = False
        self.pending.clear()

    def bind(self, event, loc):
        """Bind explicit turn metadata without inventing missing coordinates."""
        if "turn_id" not in event:
            return
        identity = event["turn_id"]
        if not _text(identity) or (
            self.identity is not None and identity != self.identity
        ):
            self.check.add("agent_turn_id_conflict", loc + "/turn_id")
        elif self.identity is None:
            if identity in self.seen:
                self.check.add("agent_turn_id_conflict", loc + "/turn_id")
            self.identity = identity
            self.seen.add(identity)

    def on_user(self, event, loc):
        """Treat consecutive unacted user messages as supplements, not invented replies."""
        if self.start is not None and self.acted:
            self.close(reply_required=True)
        if self.start is None:
            self.start = loc
        self.user_seen = True
        self.bind(event, loc)

    def on_action(self, event, loc, role):
        """Require user context and keep tool execution distinct from final reply text."""
        if self.start is None:
            self.check.add("agent_turn_boundary", loc)
            return
        self.bind(event, loc)
        if event["event"] == "turn_finished":
            state = event.get("terminal_state")
            if state not in ("COMPLETED", "FAILED"):
                self.check.add("native_event_fields_invalid", loc)
                return
            self.close(reply_required=state == "COMPLETED")
        elif role in ("agent", "assistant"):
            self.acted = self.reply = True
        else:
            self.acted, self.reply = True, False
            identity = event.get("tool_call_id")
            if _text(identity):
                if event["event"] == "tool_call":
                    self.pending[identity] = loc
                elif self.pending.pop(identity, None) is None:
                    self.check.add("agent_turn_boundary", loc)


def _agent_completion(check, events):
    """Apply the optional-terminal Agent conversation boundary to native records."""
    turn = _AgentTurn(check)
    for index, event in enumerate(events):
        loc = check.native_prefix + f"/{index}"
        kind = event["event"]
        if kind in _MESSAGE_ROLES or kind == "message":
            check.evidence_scope = "native_messages_and_tools"
            role = _native_message(check, event, loc)
            if role == "user":
                turn.on_user(event, loc)
            elif role in {"agent", "assistant"}:
                turn.on_action(event, loc, role)
            elif role == "system" and turn.start is not None:
                turn.bind(event, loc)
        elif kind in {"tool_call", "tool_result", "turn_finished"}:
            turn.on_action(event, loc, None)
    if not turn.user_seen:
        check.add("task_missing", check.native_prefix or "/")
    if turn.start is not None:
        turn.close(reply_required=True)


def _events(check, value, *, agent_turns=False):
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
    if agent_turns:
        _agent_completion(check, events)
    else:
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
        _atif(check, source, allow_raw=not redact_sensitive)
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


def _admitted_quality(
    check,
    kind,
    quality,
    prefix,
    value,
    redact_sensitive,
    capture_result,
    capture_requirements,
):
    """Inspect the already admitted standard source without duplicating admission."""
    if kind == "capture":
        _check_capture_atif(check, quality, capture_result, capture_requirements)
    elif kind == "observation":
        _capture(check, quality, "")
    elif kind == "atif":
        _atif(check, quality, allow_raw=redact_sensitive is False)
    else:
        return _event_quality(
            check,
            quality["events"],
            prefix,
            redact_sensitive is not False,
            value
            if value.get("schema_version") == "kuma.trajectory_submission.v1"
            else None,
        )
    return False


def _analyze(
    value,
    *,
    redact_sensitive=None,
    capture_result=None,
    capture_requirements=None,
    agent_result=None,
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
            from .agent_trace import AGENT_EVENTS_SCHEMA

            if value.get("schema_version") == AGENT_EVENTS_SCHEMA:
                return _check_agent_events(check, value, redact_sensitive, agent_result)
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
            if _raw_agent_blocked(check, value, "", redact_sensitive is False):
                return check.report("atif", True)
            kind, quality, prefix, check.admission_scope = admit(
                value, redact_sensitive=redact_sensitive
            )
            check.native_prefix = prefix
            if _admitted_quality(
                check,
                kind,
                quality,
                prefix,
                value,
                redact_sensitive,
                capture_result,
                capture_requirements,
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


def _check_agent_events(check, document, redact_sensitive, result):
    """Generate and validate the exact standard ATIF used by the local converter."""
    from .agent_trace import _project

    mode = (
        (document.get("content_privacy") != "raw")
        if redact_sensitive is None
        else redact_sensitive
    )
    check.admission_scope = (
        "agent_events_default_source" if mode else "agent_events_raw_source_only"
    )
    source, invalid = _check_agent_source(check, document, mode)
    if source is None or check.findings:
        return check.report("agent_events", invalid)
    try:
        atif = _project(source)
    except ValidationError:
        check.add("agent_projection_invalid", "/observation/spans")
        return check.report("agent_events")
    checked = _analyze(atif, redact_sensitive=mode)
    for finding in checked["findings"]:
        check.add(finding["code"], "/converted_atif" + finding["location"])
    if not checked["exit_code"] and result is not None:
        result.append(atif)
    return check.report("agent_events", checked["exit_code"] == 2)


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


def _read_file(filename, *, source=False):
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
    if len(data) > (512 * 1024 if source else MAX_BYTES):
        raise OverflowError
    if source:
        return data.decode("utf-8-sig")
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
    parser.add_argument(
        "--runtime",
        action="store_true",
        help="audit original Capture evidence separately from import validity",
    )
    parser.add_argument("--atif", help="actual exported ATIF JSON to compare")
    parser.add_argument(
        "--submission", help="actual prepared capture submission JSON to compare"
    )
    parser.add_argument(
        "--adapter", help="Python source for static review only; never executed"
    )


def _run(args):
    """Emit only content-free diagnostics; return 0 pass, 1 evidence gaps, 2 invalid input."""
    try:
        document = _read_file(args.file)
        if args.runtime or args.atif or args.submission or args.adapter:
            from .capture_v2.integration import IntegrationService

            report = IntegrationService.audit_runtime(
                document,
                atif=_read_file(args.atif) if args.atif is not None else None,
                submission=_read_file(args.submission)
                if args.submission is not None
                else None,
                adapter=_read_file(args.adapter, source=True)
                if args.adapter is not None
                else None,
            )
        else:
            report = _analyze(
                document, redact_sensitive=False if args.no_redact_sensitive else None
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
        if "runtime" in report:
            print("Runtime audit:", json.dumps(report["runtime"], sort_keys=True))
        print("Canonical local scope: " + report["admission_scope"])
        print("Recorded evidence scope: " + report["evidence_scope"])
        print("Task success and authenticity are not evaluated.")
        for finding in report["findings"]:
            print(finding["code"] + " " + finding["location"] + " - " + finding["fix"])
    return report["exit_code"]
