"""Pure local conversion of finalized captures to source-bound ATIF 1.8 JSON."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any

from ._capture_atif_content import (
    canonical,
    metadata_only,
    render_output,
    tool_identity,
)
from .capture_privacy import redact_capture_json
from .capture_store import validate_capture
from .capture_v2.trace_mapping import root_agent_identity
from .errors import ValidationError
from .evidence.observation_capture import presentation_start
from .evidence.trace_tool_content import normalize_tool_content
from .trajectory_atif import atif_events
from .trajectory_privacy import LOCAL_WARNING, capture_operation, local_capture_policy

_MODELS = {"chat", "text_completion"}


def _clean(value: Any, redact_sensitive: bool) -> tuple[dict, bool]:
    """Reuse finite graph/size/privacy preparation without changing caller data."""
    clean, state = normalize_tool_content(
        value, redact=True, _redact_sensitive=redact_sensitive
    )
    if state not in {"present", "redacted"} or not isinstance(clean, dict):
        raise ValidationError("Capture ATIF conversion requires bounded JSON objects")
    try:
        canonical(clean).encode("utf-8")
    except UnicodeError:
        raise ValidationError(
            "Capture ATIF conversion requires valid Unicode"
        ) from None
    changed = state == "redacted"
    if redact_sensitive:
        clean, pii = redact_capture_json(clean)
        changed |= pii
    return clean, changed


def _agent(
    name: Any, version: Any, redact_sensitive: bool, *, observation: dict
) -> dict:
    """Caller declaration takes precedence over a recorded root and the recorder."""
    extra = {"identity_source": "caller_declaration"}
    if name is None and version is None:
        root = root_agent_identity(observation["spans"])
        if root is None:
            name, version = "KUMA capture exporter", observation["sdk_version"]
            extra["identity_source"] = "capture_recorder"
        else:
            name, version = root.name, root.version or "unknown"
            extra["identity_source"] = "root_agent_span"
            if root.version is None:
                extra["version_source"] = "unknown"
    if any(
        not isinstance(v, str) or not v.strip() or len(v) > 200 for v in (name, version)
    ):
        raise ValidationError(
            "Declare Agent name and version as nonblank strings up to 200 characters"
        )
    clean, _ = _clean({"name": name, "version": version}, redact_sensitive)
    clean["extra"] = extra
    return clean


def _key(span: dict) -> tuple[str, str]:
    """Use exact recorded trace/span identity, not globally ambiguous span IDs."""
    return span["trace_id"], span["span_id"]


def _model_step(span: dict) -> dict | None:
    """Project recorded output for one model invocation; no placeholder for missing output."""
    field = span.get("model_content", {}).get("output", {})
    if field.get("status") not in {"present", "redacted"} or metadata_only(
        field["value"]
    ):
        return None
    message, representation, proposals, reasons = render_output(field["value"])
    step = {
        "source": "agent",
        "message": message,
        "llm_call_count": 1,
        "extra": {
            "kuma": {
                "source_span": span,
                "message_representation": representation,
                "projection_reasons": reasons,
            }
        },
    }
    model = span["attributes"].get("gen_ai.request.model")
    if isinstance(model, str):
        step["model_name"] = model
    if proposals:
        step["tool_calls"] = proposals
    return step


def _ancestors(span: dict, by_id: dict) -> set:
    """Traverse recorded parent edges only, bounded even on malformed cycles."""
    result = set()
    current = span
    while current.get("parent_span_id") is not None:
        key = (current["trace_id"], current["parent_span_id"])
        if key in result:
            break
        result.add(key)
        current = by_id.get(key)
        if current is None:
            break
    return result


def _attach_tool(span: dict, proposals: dict, by_id: dict, resumed: dict) -> bool:
    """Associate observed results only by explicit call ID and unambiguous recorded lineage.

    Same-trace unique IDs suffice; repeated IDs require exactly one ancestor model.
    Name/argument disagreement is retained as unmapped, never repaired. Multiple
    executions of the same proposal remain separate results with original spans;
    this does not label them retries or infer chronological causality.
    """
    identity = tool_identity(span)
    candidates = proposals.get((span["trace_id"], identity), [])
    if not candidates and identity in resumed:
        step, proposal = resumed[identity]
        model = step["extra"]["kuma"]["source_span"]
        if (
            model["end_time_unix_nano"] <= span["start_time_unix_nano"]
            and "gen_ai.tool.call.arguments" in span["attributes"]
        ):
            candidates = [(step, proposal)]
    if len(candidates) > 1:
        ancestors = _ancestors(span, by_id)
        candidates = [
            (step, proposal)
            for step, proposal in candidates
            if _key(step["extra"]["kuma"]["source_span"]) in ancestors
        ]
    if len(candidates) != 1:
        return False
    step, proposal = candidates[0]
    attributes = span["attributes"]
    if attributes.get("gen_ai.tool.name") != proposal["function_name"] or (
        "gen_ai.tool.call.arguments" in attributes
        and canonical(attributes["gen_ai.tool.call.arguments"])
        != canonical(proposal["arguments"])
    ):
        return False
    result = _tool_result(span, identity)
    step.setdefault("observation", {"results": []})["results"].append(result)
    return True


def _tool_result(span, identity):
    """Project the actual result and its source span, including a recorded error."""
    attributes = span["attributes"]
    result = {"source_call_id": identity, "extra": {"kuma": {"source_span": span}}}
    if "gen_ai.tool.call.result" in attributes:
        value = attributes["gen_ai.tool.call.result"]
        text = _tool_message_text(span, identity)
        if text is not None:
            result["content"] = text
            result["extra"]["kuma"]["content_representation"] = "tool_message_text"
            return result
        result["content"] = value if isinstance(value, str) else canonical(value)
        result["extra"]["kuma"]["content_representation"] = (
            "text" if isinstance(value, str) else "canonical_json"
        )
    return result


def _tool_message_text(span, identity):
    """Extract standard callback ToolMessage text, never generic business JSON."""
    from .evidence.trace_tool_content import callback_tool_message

    data = callback_tool_message(span["attributes"], span.get("operation_source"))
    if (
        data is not None
        and data["tool_call_id"] == identity
        and isinstance(data.get("content"), str)
    ):
        return data["content"]
    return None


def _uses_tool_message_text(steps):
    """Distinguish projections whose displayed result changed from the legacy wrapper."""
    return any(
        result["extra"]["kuma"]["content_representation"] == "tool_message_text"
        for step in steps
        for result in step.get("observation", {}).get("results", [])
        if "content" in result
    )


def _projection_revision(steps, independent, spans):
    """Keep prior deterministic IDs except for genuinely changed projection rules."""
    if _uses_tool_message_text(steps):
        return "task_text_projection_v5"
    if (
        independent
        or any(
            step.get("tool_calls")
            or step.get("extra", {}).get("kuma", {}).get("message_representation")
            == "source_only"
            for step in steps
        )
        or spans
        != sorted(spans, key=lambda span: (span["start_time_unix_nano"], *_key(span)))
    ):
        return "task_text_projection_v4"
    return "task_text_projection_v2"


def _dispatch_step(span, proposals):
    """Represent a standalone actual dispatch without pretending the model proposed it."""
    attributes = span["attributes"]
    identity = tool_identity(span)
    name = attributes.get("gen_ai.tool.name")
    arguments = attributes.get("gen_ai.tool.call.arguments")
    if (
        proposals
        or not identity
        or not isinstance(name, str)
        or not name.strip()
        or not isinstance(arguments, dict)
    ):
        return None
    return {
        "source": "agent",
        "message": "",
        "tool_calls": [
            {"tool_call_id": identity, "function_name": name, "arguments": arguments}
        ],
        "observation": {"results": [_tool_result(span, identity)]},
        "extra": {"kuma": {"tool_call_origin": "recorded_dispatch"}},
    }


def _step_order(step, order):
    """Order visible recorded spans, not inferred causal or execution relationships."""
    span = step.get("extra", {}).get("kuma", {}).get("source_span")
    if span is None:
        span = step["observation"]["results"][0]["extra"]["kuma"]["source_span"]
    return order[_key(span)]


def _presentation_spans(recorded):
    """Preserve recorded cross-clock ties through conversion and replay."""
    previous = None
    keys = {}
    for span in recorded:
        start = span["start_time_unix_nano"]
        keys[_key(span)] = presentation_start(span, previous)
        if previous is None or start >= previous[0]:
            previous = (start, span["scope"]["name"])
    return sorted(recorded, key=lambda span: keys[_key(span)])


def _project_tools(
    spans, steps, unmapped, proposals, execution_status, *, explicit_boundary=False
):
    """Attach proven results or retain standalone dispatches and unresolved records."""
    if (
        not explicit_boundary
        and not steps
        and execution_status not in {"failed", "aborted"}
    ):
        raise ValidationError(
            "Capture has no recorded model output to assemble; original capture is unchanged"
        )
    by_id = {_key(span): span for span in spans}
    # A resumed runtime can open a new trace within the same capture. Require
    # a one-to-one ID across the entire recording, never name or timing alone.
    from collections import Counter

    executions = Counter(
        tool_identity(s)
        for s in spans
        if s["attributes"].get("gen_ai.operation.name") == "execute_tool"
    )
    grouped = {}
    for (_, identity), candidates in proposals.items():
        grouped.setdefault(identity, []).extend(candidates)
    resumed = {
        key: rows[0]
        for key, rows in grouped.items()
        if key and len(rows) == executions[key] == 1
    }
    independent = False
    for span in spans:
        if span["attributes"].get("gen_ai.operation.name") != "execute_tool":
            continue
        if _attach_tool(span, proposals, by_id, resumed):
            continue
        dispatch = _dispatch_step(
            span,
            proposals
            if not explicit_boundary
            else proposals.get((_key(span)[0], tool_identity(span)), []),
        )
        if dispatch is not None:
            steps.append(dispatch)
            independent = True
        else:
            unmapped.append(
                {"reason": "tool_association_unavailable", "source_span": span}
            )
    return independent


def _recorded_steps(observation, *, explicit_boundary=False):
    """Share the existing model/tool projector with explicit Agent boundary recordings.

    In explicit-boundary mode an unexecuted proposal remains in its original
    source span, not an executed ATIF call. Only recorded matching IDs can
    attach a real execution to a proposal; independent dispatches remain distinct.
    """
    spans = _presentation_spans(observation["spans"])
    order = {_key(span): index for index, span in enumerate(spans)}
    observed = {
        (span["trace_id"], tool_identity(span))
        for span in spans
        if span["attributes"].get("gen_ai.operation.name") == "execute_tool"
    }
    steps, unmapped, proposals = [], [], {}
    for span in spans:
        operation = span["attributes"].get("gen_ai.operation.name")
        step = _model_step(span) if operation in _MODELS else None
        if step is not None:
            if explicit_boundary and "tool_calls" in step:
                actual = [
                    p
                    for p in step["tool_calls"]
                    if (span["trace_id"], p["tool_call_id"]) in observed
                ]
                if actual:
                    step["tool_calls"] = actual
                else:
                    step.pop("tool_calls")
                    if not step["message"].strip():
                        unmapped.append(
                            {
                                "reason": "unassociated_model_proposal",
                                "source_span": span,
                            }
                        )
                        continue
            step["step_id"] = len(steps) + 1
            steps.append(step)
            for proposal in step.get("tool_calls", []):
                proposals.setdefault(
                    (span["trace_id"], proposal["tool_call_id"]), []
                ).append((step, proposal))
        elif operation != "execute_tool":
            unmapped.append(
                {
                    "reason": "model_output_unavailable"
                    if operation in _MODELS
                    else "not_model_or_tool_activity",
                    "source_span": span,
                }
            )
    independent = _project_tools(
        spans,
        steps,
        unmapped,
        proposals,
        observation["execution_status"],
        explicit_boundary=explicit_boundary,
    )
    if independent:
        steps.sort(key=lambda step: _step_order(step, order))
    return spans, steps, unmapped, independent


@capture_operation(LOCAL_WARNING)
def capture_to_atif(
    document: Mapping[str, Any],
    *,
    agent_name: str | None = None,
    agent_version: str | None = None,
    redact_sensitive: bool | None = None,
) -> dict[str, Any]:
    """Assemble a finalized local capture into detached ATIF-v1.8 JSON.

    Args:
        document: Required kuma.capture.v1 object from session.export() or
            a decoded saved capture JSON; never a filename or active session. Input is not mutated.
        agent_name: Optional caller-declared Agent name, nonblank, at most 200 characters.
            If both fields are omitted, prefer the single named root agent span.
            Without one, use marked KUMA recorder identity.
            Never inferred from recorded model names.
        agent_version: Optional caller-declared Agent version, same bounds as agent_name.
            Supply both fields or neither. A named root without a version uses
            "unknown". Only the recorder uses the recorded SDK version.
        redact_sensitive: None (default) or False retains content under user rules.
            Omission inherits the stored privacy marker; True rejects raw input.
            Local preservation warns; it never grants upload or paid-Judge consent.
    Returns:
        Plain ATIF-v1.8 dict usable with prepare_atif()/upload_atif(). One initial
        user step contains the authorized capture objective with source provenance.
        It is a task declaration, never reconstructed model input history. One agent step per
        recorded chat/text_completion invocation with retained output, not per span.
        Model input histories remain source metadata, never additional activity.
        Explicit call IDs associate tool results; missing/ambiguous associations and
        container spans remain in extra.kuma_capture.unmapped_spans with reasons.
        Tool-only steps have empty messages. Mixed text and tool proposals preserve
        actual text and use structured calls; opaque model bodies stay source-only.
        Original typed results remain in source_span; no media is fetched or interpreted.
    Raises:
        ValidationError: Invalid capture/declaration/policy, no projectable recorded
            model output, or existing four-MiB/depth-32 preparation bound exceeded.
    Preconditions:
        Capture is finalized. Caller understands this is a partial source projection,
        not proof of complete execution, correctness, retry intent or tool success.
    Postconditions:
        Source capture remains unchanged. Original span IDs, parent edges, statuses,
        model/tool I/O and capture gaps remain in metadata. Step order is deterministic
        start-time presentation with capture order for ties and cross-clock
        datetime rounding, not cross-branch causality. No session,
        reasoning, token/cost totals, Agent result or missing message is invented.
        Historical role/name-only outputs remain unmapped, even if labeled present.
    Side Effects:
        False emits RawContentWarning. Otherwise no I/O, execution, upload or collection.
    Security/Privacy:
        Raw output is plaintext local data; later preparation/upload requires its own
        explicit policy. This converter never changes global privacy or capture state.
    """
    if not isinstance(document, Mapping):
        raise ValidationError(
            "Capture ATIF conversion requires a finalized capture object"
        )
    redact_sensitive = local_capture_policy(dict(document), redact_sensitive)
    clean, changed = _clean(dict(document), redact_sensitive)
    source = validate_capture(clean, redact_sensitive=redact_sensitive)
    observation = source["observation"]
    agent = _agent(agent_name, agent_version, redact_sensitive, observation=observation)
    spans, steps, unmapped, independent = _recorded_steps(observation)
    if not steps:
        raise ValidationError(
            "Capture has no recorded model output to assemble; original capture is unchanged"
        )
    digest = hashlib.sha256(canonical(source).encode("utf-8")).hexdigest()
    steps.insert(
        0,
        {
            "source": "user",
            "message": source["requirements"]["objective"],
            "extra": {
                "kuma": {
                    "source_capture_id": source["capture_id"],
                    "source_sha256": digest,
                    "source_pointer": "/requirements/objective",
                }
            },
        },
    )
    for index, step in enumerate(steps, 1):
        step["step_id"] = index
    projection = _projection_revision(steps, independent, spans)
    document_id = hashlib.sha256(
        canonical(["kuma.capture_atif.v1", projection, digest, agent]).encode()
    ).hexdigest()
    result = {
        "schema_version": "ATIF-v1.8",
        "trajectory_id": "capture-atif:" + document_id,
        "agent": agent,
        "steps": steps,
        "extra": {
            "kuma_capture": {
                "schema_version": "kuma.capture_atif.v1",
                "capture_id": source["capture_id"],
                "source_sha256": digest,
                "identity_origin": "derived_capture_projection",
                "content_status": "redacted" if changed else "unchanged",
                "recorded_requirements": source["requirements"],
                "instrumentation": source["instrumentation"],
                "observation_metadata": {
                    k: v for k, v in observation.items() if k != "spans"
                },
                "unmapped_spans": unmapped,
                "limitations": [
                    "Presentation order does not establish cross-branch causality.",
                    "Model input history is context, not newly executed activity.",
                    "Tool proposals do not prove execution; unassociated spans remain explicit.",
                ],
            }
        },
    }
    # Reuse the existing source adapter's bounded privacy/graph admission, without
    # modifying its historical import behavior or substituting a framework model.
    atif_events(result, redact_sensitive=redact_sensitive)
    return result
