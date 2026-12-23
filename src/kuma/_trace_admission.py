"""Canonical local admission for check-trace, without guessing submission context."""

from ._json_values import canonical_text
from .capture_store import validate_capture
from .errors import ValidationError
from .trajectory import encode_review, prepare_review
from .trajectory_atif import atif_events
from .trajectory_capture import prepare_observation
from .trajectory_client import _request_data, _upload_data
from .trajectory_privacy import capture_atif_policy, local_capture_policy


def _partition_nodes(events):
    """Copy source records without filling missing fields or interpreting bodies."""
    import copy
    import re

    nodes = {}
    for event in events:
        if event.get("event") == "atif.trajectory":
            pointer = event["source_pointer"]
            if pointer in nodes:
                raise ValueError
            node = copy.deepcopy(event["record"])
            node["steps"] = []
            state = event["children_state"]
            if state == "list":
                node["subagent_trajectories"] = []
            elif state == "null":
                node["subagent_trajectories"] = None
            elif state != "absent":
                raise ValueError
            nodes[pointer] = node
        elif event.get("event") == "atif.step":
            match = re.fullmatch(r"(.*)/steps/(0|[1-9][0-9]*)", event["source_pointer"])
            if match is None:
                raise ValueError
            steps = nodes[match[1]]["steps"]
            if len(steps) != int(match[2]):
                raise ValueError
            steps.append(copy.deepcopy(event["record"]))
        else:
            raise ValueError
    return nodes


def partition_source(events, *, redact_sensitive=None):
    """Recover a complete recorded ATIF partition only after exact formal round-trip.

    This is not an alternate ATIF validator. Missing records, changed coordinates
    or hashes fail the canonical atif_events comparison. No task or body is filled.
    """
    import re

    nodes = _partition_nodes(events)
    for pointer, node in nodes.items():
        if pointer == "":
            continue
        match = re.fullmatch(r"(.*)/subagent_trajectories/(0|[1-9][0-9]*)", pointer)
        if match is None:
            raise ValueError
        children = nodes[match[1]]["subagent_trajectories"]
        if not isinstance(children, list) or len(children) != int(match[2]):
            raise ValueError
        children.append(node)
    source = nodes[""]
    mode = capture_atif_policy(source, redact_sensitive)
    _same(events, atif_events(source, redact_sensitive=mode))
    return source


class AdmissionError(ValueError):
    """Identify a fixed formal step without retaining source values or exceptions."""

    def __init__(self, stage):
        self.stage = stage
        super().__init__(stage)


def _step(stage, function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except Exception:
        raise AdmissionError(stage) from None


def _same(original, admitted):
    """Reject canonicalization that would silently repair or discard supplied fields."""
    if canonical_text(original, ascii=False) != canonical_text(admitted, ascii=False):
        raise ValidationError("Local admission would change supplied content")


def admit(value, *, redact_sensitive=None):
    """Reuse actual SDK admission and return its checked scope plus untouched quality input.

    Bare arrays lack an actual task and cannot be prepared. Simple task/events
    objects map only explicit documented prepare_review arguments; omitted options
    use that function's existing defaults. Complete bundles and submissions must
    survive exact default protected preflight. An existing raw capture marker
    selects local raw preflight only and grants no upload permission. ATIF source-only checks cannot assess a review
    task/requirements that the caller has not supplied.
    """
    schema = value.get("schema_version") if isinstance(value, dict) else None
    if schema == "kuma.capture.v1":
        mode = _step(
            "capture_validation", local_capture_policy, value, redact_sensitive
        )
        _step(
            "capture_validation",
            _same,
            value,
            _step("capture_validation", validate_capture, value, redact_sensitive=mode),
        )
        submission = _step(
            "prepare_observation",
            prepare_observation,
            value["observation"],
            value["requirements"],
            redact_sensitive=mode,
        )
        if mode:
            _step(
                "prepare_observation",
                _same,
                submission,
                _step(
                    "prepare_observation",
                    prepare_observation,
                    value["observation"],
                    value["requirements"],
                    redact_sensitive=False,
                ),
            )
        data = _step(
            "upload",
            _upload_data,
            submission,
            redact_sensitive=mode,
            run_name=value.get("run_name"),
        )
        _step(
            "request",
            _same,
            data,
            _step(
                "request", _request_data, "traces.import", data, redact_sensitive=mode
            ),
        )
        return (
            "capture",
            value,
            "/observation",
            "capture_default_preflight" if mode else "capture_raw_local_only",
        )
    if isinstance(schema, str) and schema.startswith("ATIF-v"):
        mode = _step("atif_events", capture_atif_policy, value, redact_sensitive)
        # The same source admission used by prepare_atif, without inventing task text.
        events = _step("atif_events", atif_events, value, redact_sensitive=False)
        if mode:
            _step(
                "atif_events",
                _same,
                events,
                _step("atif_events", atif_events, value, redact_sensitive=True),
            )
        return "atif", value, "", "atif_source_only" if mode else "atif_raw_source_only"
    if schema == "kuma.trajectory_submission.v1":
        mode = True if redact_sensitive is None else redact_sensitive
        data = _step("upload", _upload_data, value, redact_sensitive=mode)
        _step("upload", _same, value, data["submission"])
        _step(
            "request",
            _same,
            data,
            _step(
                "request", _request_data, "traces.import", data, redact_sensitive=mode
            ),
        )
        return (
            "events",
            value["bundle"],
            "/bundle/events",
            "default_submission_preflight" if mode else "raw_submission_preflight",
        )
    if schema == "kuma.observation.v1":
        from . import observation_contract

        body = _step(
            "observation",
            observation_contract.checked,
            observation_contract.export,
            value,
        )
        _step("observation", _same, value, body)
        return "observation", body, "", "cloud_observation_preflight"
    if schema == "kuma.trajectory_review_bundle.v1":
        import json

        mode = True if redact_sensitive is None else redact_sensitive
        _step(
            "encode_review",
            _same,
            value,
            json.loads(
                _step("encode_review", encode_review, value, redact_sensitive=mode)
            ),
        )
        return (
            "events",
            value,
            "/events",
            "default_bundle_encoding" if mode else "raw_bundle_encoding",
        )
    if (
        schema is None
        and isinstance(value, dict)
        and "task" in value
        and "events" in value
    ):
        if set(value) - {"task", "events", "sample", "tools", "limitations"}:
            raise AdmissionError("prepare_review")
        mode = True if redact_sensitive is None else redact_sensitive
        prepared = _step(
            "prepare_review", prepare_review, **value, redact_sensitive=mode
        )
        _step("prepare_review", _same, value, {key: prepared[key] for key in value})
        return (
            "events",
            value,
            "/events",
            "default_native_preparation" if mode else "raw_native_preparation",
        )
    raise ValidationError("Source lacks a supported local admission context")
