"""Read-only local integration diagnostics with closed, content-free findings."""

from __future__ import annotations

import json
import os
import stat
import warnings
from pathlib import Path

from ._capture_atif_content import render_output
from ._trace_admission import AdmissionError, admit, partition_source
from .repository.case_artifact_io import _unique_object

MAX_BYTES = 8 * 1024 * 1024
_MISSING = object()
FIXES = {
    "capture_validation_rejected": "Validate the original saved capture with validate_capture. Preserve required metadata and privacy markers.",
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
    "reply_serialized_container": "This looks like a serialized GenAI message container. Inspect the original capture and re-export. Do not rewrite historical text by guessing.",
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
    """Check retained model input/reply without labeling execution failure a capture failure."""
    fields = span["model_content"]
    if fields["input"]["status"] not in {"present", "redacted"}:
        check.add("model_input_missing", loc + "/model_content/input")
    if span["status"] == "error":
        return
    if fields["output"]["status"] not in {"present", "redacted"}:
        check.add("reply_missing", loc + "/model_content/output")
    elif render_output(fields["output"]["value"])[2]:
        return
    elif render_output(fields["output"]["value"])[1] != "text":
        check.add("reply_structured", loc + "/model_content/output")
    elif not _text(render_output(fields["output"]["value"])[0]):
        check.add("reply_missing", loc + "/model_content/output")


def _tool_span(check, span, loc, seen):
    """Inspect actual same-span tool arguments/results, preserving explicit error semantics."""
    identity = span["attributes"].get("gen_ai.tool.call.id")
    key = (span["trace_id"], identity)
    if not _text(identity):
        check.add("tool_id_missing", loc + "/attributes")
    elif key in seen:
        check.add("tool_id_duplicate", loc + "/attributes")
    seen.add(key)
    for field, code in (
        ("arguments", "tool_arguments_missing"),
        ("result", "tool_result_missing"),
    ):
        if field == "result" and span["status"] == "error":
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


def _proposal_only(span):
    """Recognize recorded tool proposals that supply no readable assistant text."""
    field = span["model_content"]["output"]
    if field["status"] not in {"present", "redacted"}:
        return False
    text, representation, proposals, _ = render_output(field["value"])
    return bool(proposals) and (representation != "text" or not _text(text))


def _capture(check, value):
    """Inspect validated capture boundaries without creating Agent identity or turns."""
    from .capture_store import validate_capture

    validate_capture(value)
    check.evidence_scope = "capture_model_tool_boundaries"
    activity, seen, models = False, set(), []
    for index, span in enumerate(value["observation"]["spans"]):
        loc = f"/observation/spans/{index}"
        if "model_content" in span:
            models.append(span)
            activity = True
            _model(check, span, loc)
        if "tool_content_status" in span:
            activity = True
            _tool_span(check, span, loc, seen)
    if not activity:
        check.add("reply_missing", "/observation/spans")
    elif not models and value["observation"]["execution_status"] == "completed":
        check.add("reply_unverified", "/observation/spans")
    if models and all(_proposal_only(s) for s in models):
        check.add("reply_missing", "/observation/spans")
    reasons = set(value["observation"]["reasons"])
    if value["observation"]["capture_summary"]["dropped_spans"] or reasons & {
        "trace_span_outside_window",
        "trace_model_completion_unconfirmed",
        "trace_capture_failed",
        "trace_topology_partial",
    }:
        check.add("capture_gap", "/observation/capture_summary")


def _object(value):
    """Treat only actual JSON objects as metadata containers."""
    return value if isinstance(value, dict) else {}


def _known_outcome(result):
    """Read confirmed outcome coordinates, refusing conflicting or malformed declarations."""
    extra = _object(result.get("extra"))
    values = []
    if "ok" in extra:
        values.append(extra["ok"])
    execution = _object(_object(extra.get("abb")).get("tool_execution"))
    if "ok" in execution:
        values.append(execution["ok"])
    status = _object(_object(extra.get("kuma")).get("source_span")).get("status")
    if status in ("ok", "error"):
        values.append(status == "ok")
    if values and all(type(v) is bool and v is values[0] for v in values):
        return values[0]
    return None


def _serialized_reply(message):
    """Recognize a narrow serialized GenAI container for advice only, never transformation."""
    try:
        value = json.loads(message, object_pairs_hook=_unique_object)
        return (
            isinstance(value, list)
            and bool(value)
            and all(
                isinstance(m, dict)
                and m.get("role") == "assistant"
                and set(m) <= {"role", "name", "id", "finish_reason", "parts"}
                and isinstance(m.get("parts"), list)
                and bool(m["parts"])
                and all(
                    isinstance(p, dict)
                    and p.get("type") == "text"
                    and isinstance(p.get("content"), str)
                    and set(p) <= {"type", "content"}
                    for p in m["parts"]
                )
                for m in value
            )
        )
    except (ValueError, TypeError, RecursionError):
        return False


def _atif_results(check, step, loc, calls, results):
    """Compare explicit result references with preceding calls in one trajectory scope."""
    for number, result in enumerate(step.get("observation", {}).get("results", [])):
        pos = loc + f"/observation/results/{number}"
        identity = result.get("source_call_id")
        if identity not in calls:
            check.add("tool_result_orphan", pos)
        if identity in results:
            check.add("tool_id_duplicate", pos)
        results.add(identity)
        outcome = _known_outcome(result)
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


def _atif(check, value, location=""):
    """Check ATIF call/result relationships per declared trajectory scope."""
    check.evidence_scope = "atif_conversation_and_tools"
    calls, results = {}, set()
    user, reply = False, False
    for index, step in enumerate(value["steps"]):
        loc = location + f"/steps/{index}"
        user |= step["source"] == "user" and _text(step.get("message"))
        reply |= step["source"] == "agent" and _text(step.get("message"))
        if step["source"] == "agent" and _serialized_reply(step.get("message")):
            check.add("reply_serialized_container", loc + "/message")
        for number, call in enumerate(step.get("tool_calls", [])):
            identity = call["tool_call_id"]
            if not isinstance(call.get("arguments"), dict):
                check.add(
                    "tool_arguments_missing", loc + f"/tool_calls/{number}/arguments"
                )
            if identity in calls:
                check.add("tool_id_duplicate", loc + f"/tool_calls/{number}")
            calls[identity] = loc + f"/tool_calls/{number}"
        _atif_results(check, step, loc, calls, results)
    if not user:
        check.add("task_missing", location + "/steps")
    if not reply:
        check.add("reply_missing", location + "/steps")
    for identity in (key for key in calls if key not in results):
        check.add("tool_call_unresolved", calls[identity])
    for index, child in enumerate(value.get("subagent_trajectories") or []):
        _atif(check, child, location + f"/subagent_trajectories/{index}")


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


def _native_completion(check, events, terminal):
    """Check declared messages and terminal completeness without demanding failed output."""
    conversation, user, reply = False, False, False
    for index, event in enumerate(events):
        if event["event"] in _MESSAGE_ROLES or event["event"] == "message":
            conversation = True
            role = _native_message(check, event, check.native_prefix + f"/{index}")
            if role == "user":
                user, reply = True, False
            elif role in {"agent", "assistant"}:
                reply = True
    if conversation:
        check.evidence_scope = "native_messages_and_tools"
    if conversation and not user:
        check.add("task_missing", check.native_prefix or "/")
    if not terminal:
        check.add("terminal_missing", check.native_prefix or "/")
    elif terminal == "COMPLETED" and not reply:
        check.add(
            "reply_missing" if conversation else "reply_unverified",
            check.native_prefix or "/",
        )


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
    known, terminal = False, None
    for index, event in enumerate(events):
        loc = check.native_prefix + f"/{index}"
        kind = event["event"]
        if kind == "turn_finished":
            if event.get("terminal_state") not in ("COMPLETED", "FAILED"):
                check.add("native_event_fields_invalid", loc)
            else:
                terminal = event["terminal_state"]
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
    _native_completion(check, events, terminal)


def _event_quality(check, events, prefix):
    """Inspect admitted events or exact recoverable ATIF source with true file locations."""
    if any(event["event"].startswith("atif.") for event in events):
        try:
            source = partition_source(events)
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
    else:
        _events(check, {"events": events})


def _analyze(value):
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
                }
                and not (
                    isinstance(value.get("schema_version"), str)
                    and value["schema_version"].startswith("ATIF-v")
                )
                and "events" not in value
            ):
                check.add("format_unsupported", "/")
                return check.report(kind, True)
            kind, quality, prefix, check.admission_scope = admit(value)
            check.native_prefix = prefix
            if kind == "capture":
                _capture(check, quality)
            elif kind == "atif":
                _atif(check, quality)
            else:
                if _event_quality(check, quality["events"], prefix):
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
    parser.set_defaults(func=_run)


def _run(args):
    """Emit only content-free diagnostics; return 0 pass, 1 evidence gaps, 2 invalid input."""
    try:
        report = _analyze(_read_file(args.file))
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
