"""Build local hash-only Evidence and negotiated official transport views."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .._json_values import JsonStructureError, detach_json
from ..contracts import FileChange, FileEvidence
from ..errors import LimitExceededError
from ..repository.privacy import scan_sensitive_path
from .otel_log_mapping import OTEL_LOG_MEDIA_TYPE
from .runtime_contract import (
    RUNTIME_AGENT_OUTPUT_MAX_BYTES,
    RUNTIME_EVIDENCE_MAX_BYTES,
    RUNTIME_EVIDENCE_SCHEMA,
    RUNTIME_EVIDENCE_SCHEMA_V1,
    RUNTIME_EVIDENCE_SCHEMA_V2,
    normalize_sha256,
    runtime_agent_output_bytes,
    runtime_claim_sha256,
    runtime_evidence_json,
    validate_runtime_evidence,
)
from .runtime_files import omit_file_observations, summary_for_projection


@dataclass(frozen=True, slots=True)
class RuntimeEvidenceLimits:
    """Bound one canonical Runtime Evidence envelope before official upload.

    Attributes:
        max_components: Maximum typed facts retained in one step envelope; the
            Core v1 contract permits at most 100.
        max_text_length: Maximum characters accepted for a safe relative path or
            other bounded identifier before that observation is dropped.
        max_content_chars: Maximum UTF-8 bytes in the complete canonical JSON
            content, including identifiers and component envelope overhead. The
            historical attribute name remains because canonical JSON is ASCII.
    """

    max_components: int = 100
    max_text_length: int = 1024
    max_content_chars: int = RUNTIME_EVIDENCE_MAX_BYTES

    def __post_init__(self) -> None:
        """Enforce Core-compatible component, text, and envelope size limits."""
        values = (self.max_components, self.max_text_length, self.max_content_chars)
        if any(
            isinstance(value, bool) or not isinstance(value, int) for value in values
        ):
            raise ValueError("runtime evidence limits must be integers")
        if not 1 <= self.max_components <= 100 or self.max_text_length <= 0:
            raise ValueError("runtime evidence item limits are invalid")
        if not 1024 <= self.max_content_chars <= RUNTIME_EVIDENCE_MAX_BYTES:
            raise ValueError("runtime evidence byte limit is invalid")


@dataclass(frozen=True, slots=True)
class BuiltRuntimeEvidence:
    """Return a canonical envelope together with transparent loss accounting.

    Attributes:
        evidence: Closed ``defuzex.runtime_evidence.v1`` mapping ready for
            serialization as one typed Evidence item.
        missing: Stable reasons explaining unavailable or filtered observations.
        dropped_count: Total observations/components omitted for privacy,
            validity, component-count, or character-budget reasons.
        file_sources: Local-only relative-path to original FileChange index
            binding, captured under the Run root; never part of the wire.
        file_summary: Detached file-only counters for negotiated upload. The
            v1 envelope stays unchanged; historical callers produce unknown.
    """

    evidence: Mapping[str, Any]
    missing: tuple[str, ...] = ()
    dropped_count: int = 0
    file_sources: Mapping[str, int] = field(default_factory=dict)
    file_summary: Mapping[str, Any] | None = None


def runtime_submission_id(run_id: str, input_id: str) -> str:
    """Return the stable public Submission identity used for retries/replays."""

    digest = hashlib.sha256(
        f"defuzex-runtime-submission-v1\0{run_id}\0{input_id}".encode()
    ).hexdigest()
    return f"submission-{digest[:32]}"


def _relative_path(value: Any, root: Path, limit: int) -> str | None:
    """Return a bounded non-sensitive path only when it remains under the Run root.

    File and log observations are already repository-relative: they are joined
    to the Run root without following links, never to the process working
    directory. Absolute values keep the previous resolve-then-relativize check.
    """
    try:
        base = root.resolve()
        candidate = Path(value)
        if candidate.is_absolute():
            relative = candidate.resolve().relative_to(base).as_posix()
        else:
            joined = Path(os.path.normpath(base / candidate))
            relative = joined.relative_to(base).as_posix()
    except (OSError, TypeError, ValueError):
        return None
    if (
        not relative
        or len(relative) > limit
        or scan_sensitive_path(relative, location="runtime_evidence_path")
    ):
        return None
    return relative


def _file_component(change: FileChange, *, path: str, operation: str) -> dict[str, Any]:
    """Project one file observation to canonical hash-only wire fields."""
    result: dict[str, Any] = {
        "kind": "file_change",
        "path": path,
        "change_type": operation,
    }
    size = change.before_size if operation == "deleted" else change.after_size
    if size is not None:
        result["size_bytes"] = size
    before = normalize_sha256(change.before_hash)
    after = normalize_sha256(change.after_hash)
    if before is not None:
        result["before_sha256"] = before
    if after is not None:
        result["after_sha256"] = after
    return result


def _file_components(
    evidence: FileEvidence | None,
    root: Path,
    limits: RuntimeEvidenceLimits,
) -> tuple[list[dict[str, Any]], int]:
    """Order file changes, expand renames, and count unsafe paths as dropped."""
    if evidence is None:
        return [], 0
    result: list[dict[str, Any]] = []
    dropped = 0
    ordered = sorted(
        evidence.changes,
        key=lambda item: (item.path.casefold(), item.change_type, item.old_path or ""),
    )
    for change in ordered:
        path = _relative_path(change.path, root, limits.max_text_length)
        if path is None:
            dropped += 1
            continue
        if change.change_type == "renamed":
            old_path = _relative_path(change.old_path, root, limits.max_text_length)
            if old_path is None:
                dropped += 1
                continue
            result.append(_file_component(change, path=old_path, operation="deleted"))
            result.append(_file_component(change, path=path, operation="created"))
        else:
            result.append(
                _file_component(change, path=path, operation=change.change_type)
            )
    return result, dropped


def _log_components(
    logs: Sequence[Mapping[str, Any]],
    root: Path,
    limits: RuntimeEvidenceLimits,
) -> tuple[list[dict[str, Any]], int]:
    """Represent captured log segments as hashed artifact snapshots."""
    result: list[dict[str, Any]] = []
    dropped = 0
    for index, segment in enumerate(logs):
        digest = normalize_sha256(segment.get("sha256"))
        start, end = segment.get("start_offset"), segment.get("end_offset")
        if (
            digest is None
            or isinstance(start, bool)
            or not isinstance(start, int)
            or isinstance(end, bool)
            or not isinstance(end, int)
            or not 0 <= start <= end
        ):
            dropped += 1
            continue
        media_type = segment.get("media_type")
        component: dict[str, Any] = {
            "kind": "artifact_snapshot",
            "artifact_id": f"log-segment-{index}",
            "sha256": digest,
            "size_bytes": end - start,
            "media_type": (
                OTEL_LOG_MEDIA_TYPE
                if media_type == OTEL_LOG_MEDIA_TYPE
                else "text/plain"
            ),
        }
        path = _relative_path(segment.get("path"), root, limits.max_text_length)
        if path is not None:
            component["path"] = path
        result.append(component)
    return result, dropped


def _trace_component(trace_evidence: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Represent canonical Trace Evidence as a hash-only artifact snapshot."""
    if trace_evidence is None:
        return None
    text = runtime_evidence_json(trace_evidence)
    return {
        "kind": "artifact_snapshot",
        "artifact_id": "opentelemetry-trace-evidence",
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "size_bytes": len(text.encode("utf-8")),
        "media_type": "application/vnd.defuzex.trace-evidence+json",
    }


def _claim_component(status: str, output: Any, error: str | None) -> dict[str, Any]:
    """Hash the Agent response and label it explicitly as an unverified claim."""
    claim_text = output if output is not None else error or ""
    return {
        "kind": "agent_response_claim",
        "claim_id": "submission-response",
        "claim": "completed" if status == "completed" else "blocked",
        "text_sha256": runtime_claim_sha256(claim_text),
    }


def _bounded_plain_agent_output(output: Any) -> tuple[Any, str]:
    """Detach one v2 output and return it with its frozen claim digest.

    Structural failures become value-free ``ValueError`` instances. The
    4 MiB limit is measured against canonical JSON and raises a public
    ``LimitExceededError`` instead of truncating the Agent result.
    """

    try:
        plain_output = detach_json(output)
        output_bytes = runtime_agent_output_bytes(plain_output)
        digest = runtime_claim_sha256(plain_output)
    except (JsonStructureError, RecursionError, TypeError, ValueError):
        raise ValueError("runtime evidence Agent output is invalid") from None
    if len(output_bytes) > RUNTIME_AGENT_OUTPUT_MAX_BYTES:
        raise LimitExceededError(
            "Agent output exceeds the Runtime Evidence upload limit",
            code="agent_output_too_large",
            details={"max_utf8_bytes": RUNTIME_AGENT_OUTPUT_MAX_BYTES},
        )
    return plain_output, digest


def _project_v2_claim(
    projected: Mapping[str, Any], *, status: str, output: Any
) -> None:
    """Mutate only the detached v2 claim after status/hash/size validation."""

    claims = [
        component
        for component in projected["components"]
        if component["kind"] == "agent_response_claim"
    ]
    if len(claims) != 1:
        raise ValueError("runtime evidence must contain exactly one response claim")
    claim = claims[0]
    if status == "completed":
        if claim["claim"] != "completed" or output is None:
            raise ValueError("runtime evidence completed claim is invalid")
        plain_output, digest = _bounded_plain_agent_output(output)
        if digest != claim["text_sha256"]:
            raise ValueError("runtime evidence Agent output hash is invalid")
        claim["agent_output"] = plain_output
    elif claim["claim"] == "completed":
        raise ValueError("runtime evidence claim does not match Submission status")


def project_runtime_evidence_v2(
    value: Mapping[str, Any],
    *,
    run_id: str,
    input_id: str,
    step_id: str,
    submission_id: str,
    status: str,
    output: Any,
) -> dict[str, Any]:
    """Create the negotiated v2 transport view of one stored v1 envelope.

    Args:
        value: Immutable v1 envelope captured transactionally with the
            Submission. It remains unchanged in local history and persistence.
        run_id: Expected Run association from the owning Submission.
        input_id: Expected Input association from the owning Submission.
        step_id: Expected public Case step identifier.
        submission_id: Deterministic Submission identifier used by Core.
        status: Owning Submission status. Only ``completed`` exposes output.
        output: Frozen Submission output; it is detached into plain JSON before
            inclusion and must match the existing v1 claim digest.

    Returns:
        A new closed ``defuzex.runtime_evidence.v2`` mapping. The original v1
        extension and caller-owned values are never mutated.

    Raises:
        LimitExceededError: If canonical Agent output exceeds 4 MiB or adding it
            would exceed the 5 MiB Runtime Evidence envelope cap.
        ValueError: If v1 association, claim cardinality/status/hash, output JSON,
            or the resulting v2 envelope is invalid.

    Security/Privacy:
        This pure projection adds only the final Agent output. Sensitive-data
        enforcement is deliberately performed by the official upload boundary
        immediately before multipart construction.
    """

    identifiers = {
        "run_id": run_id,
        "input_id": input_id,
        "step_id": step_id,
        "submission_id": submission_id,
    }
    validate_runtime_evidence(
        value,
        **identifiers,
        schema_version=RUNTIME_EVIDENCE_SCHEMA_V1,
    )
    projected = json.loads(runtime_evidence_json(value))
    _project_v2_claim(projected, status=status, output=output)
    projected["schema_version"] = RUNTIME_EVIDENCE_SCHEMA_V2
    if (
        len(runtime_evidence_json(projected).encode("utf-8"))
        > RUNTIME_EVIDENCE_MAX_BYTES
    ):
        raise LimitExceededError(
            "Runtime Evidence exceeds the canonical envelope limit",
            code="runtime_evidence_too_large",
            details={"max_utf8_bytes": RUNTIME_EVIDENCE_MAX_BYTES},
        )
    validate_runtime_evidence(
        projected,
        **identifiers,
        schema_version=RUNTIME_EVIDENCE_SCHEMA_V2,
    )
    return projected


def _with_component_ids(
    components: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Assign deterministic unique component IDs and monotonic sequence numbers."""
    return [
        {
            "component_id": f"component-{sequence:04d}",
            "sequence": sequence,
            **component,
        }
        for sequence, component in enumerate(components)
    ]


def _envelope(
    *,
    run_id: str,
    input_id: str,
    step_id: str,
    submission_id: str,
    components: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Build the closed association envelope consumed by Core Judge."""
    return {
        "schema_version": RUNTIME_EVIDENCE_SCHEMA,
        "run_id": run_id,
        "input_id": input_id,
        "step_id": step_id,
        "submission_id": submission_id,
        "components": _with_component_ids(components),
    }


def _fit_components(
    components: list[dict[str, Any]],
    *,
    identifiers: Mapping[str, str],
    limits: RuntimeEvidenceLimits,
    file_summary: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], int, bool]:
    """Fit optional facts without discarding the response or captured Trace.

    The Runtime builder supplies ordered file/log facts, an optional Trace
    hash artifact and the response claim. Reserve mandatory slots first, keep
    the earliest optional facts, and preserve original ordering. Byte trimming
    removes only optional facts. Returned counters feed the existing local
    missing/dropped metadata. Optional detached file_summary records only file
    omissions and reserves its serialized bytes without changing the v1 wire.
    Raise ValueError if mandatory metadata alone cannot fit the supplied limits.
    Input components are never mutated and no I/O occurs.
    """
    required = {
        index
        for index, component in enumerate(components)
        if component["kind"] == "agent_response_claim"
        or component.get("artifact_id") == "opentelemetry-trace-evidence"
    }
    if len(required) > limits.max_components:
        raise ValueError("runtime evidence mandatory metadata exceeds the item limit")
    optional = [index for index in range(len(components)) if index not in required]
    selected = required | set(optional[: limits.max_components - len(required)])
    retained = [
        component for index, component in enumerate(components) if index in selected
    ]
    dropped = len(components) - len(retained)
    if file_summary is not None:
        omit_file_observations(
            file_summary,
            sum(
                c["kind"] == "file_change"
                for i, c in enumerate(components)
                if i not in selected
            ),
            "component_limit",
        )
    envelope = _envelope(**identifiers, components=retained)
    char_limited = False
    while _envelope_budget_size(envelope, file_summary) > limits.max_content_chars:
        removable = next(
            (
                index
                for index in range(len(retained) - 1, -1, -1)
                if retained[index]["kind"] != "agent_response_claim"
                and retained[index].get("artifact_id") != "opentelemetry-trace-evidence"
            ),
            None,
        )
        if removable is None:
            raise ValueError("runtime evidence metadata exceeds the byte limit")
        removed = retained.pop(removable)
        if file_summary is not None and removed["kind"] == "file_change":
            omit_file_observations(file_summary, 1, "byte_limit")
        dropped += 1
        char_limited = True
        envelope = _envelope(**identifiers, components=retained)
    return envelope, dropped, char_limited


def _envelope_budget_size(
    envelope: Mapping[str, Any], file_summary: Mapping[str, Any] | None
) -> int:
    """Reserve mandatory summary bytes while retaining the historical envelope.

    Component fitting invokes this after each removal. Upload projection later
    measures its complete negotiated envelope again, including capabilities and
    output. This pure temporary view cannot strip mandatory Trace or claim data.
    """
    view = dict(envelope)
    if file_summary is not None:
        view["file_observation_summary"] = file_summary
    return len(runtime_evidence_json(view).encode("utf-8"))


def build_runtime_evidence(
    *,
    run_id: str,
    input_id: str,
    step_id: str,
    submission_id: str,
    root: Path,
    status: str,
    output: Any,
    error: str | None,
    file_evidence: FileEvidence | None,
    logs: Sequence[Mapping[str, Any]],
    trace_evidence: Mapping[str, Any] | None,
    limits: RuntimeEvidenceLimits | None = None,
    file_summary: Mapping[str, Any] | None = None,
) -> BuiltRuntimeEvidence:
    """Build bounded v1 facts and detached counters for later negotiated upload.

    The capture coordinator supplies file_summary from enumerated observations
    before path projection. Missing metadata remains unknown, never inferred
    from combined source drop counts. Path/component/byte loss updates only
    detached file counters. Return immutable-source projections; raise ValueError
    for inconsistent counters or mandatory metadata that cannot fit. No I/O is
    performed beyond existing canonical path resolution; no wire is sent here.
    """

    active_limits = limits or RuntimeEvidenceLimits()
    files, file_dropped = _file_components(file_evidence, root, active_limits)
    candidate_files = sum(
        2 if change.change_type == "renamed" else 1
        for change in (file_evidence.changes if file_evidence else ())
    )
    file_summary = summary_for_projection(file_summary, retained=candidate_files)
    omit_file_observations(file_summary, candidate_files - len(files), "path_filtered")
    artifacts, log_dropped = _log_components(logs, root, active_limits)
    trace = _trace_component(trace_evidence)
    components = [*files, *artifacts]
    if trace is not None:
        components.append(trace)
    components.append(_claim_component(status, output, error))
    identifiers = {
        "run_id": run_id,
        "input_id": input_id,
        "step_id": step_id,
        "submission_id": submission_id,
    }
    envelope, limit_dropped, char_limited = _fit_components(
        components,
        identifiers=identifiers,
        limits=active_limits,
        file_summary=file_summary,
    )
    validate_runtime_evidence(envelope, **identifiers)
    missing = []
    if file_dropped or log_dropped:
        missing.append("runtime_evidence_observation_filtered")
    if limit_dropped:
        missing.append("runtime_evidence_component_limit")
    if char_limited:
        missing.append("runtime_evidence_character_limit")
    return BuiltRuntimeEvidence(
        evidence=envelope,
        file_sources=_file_source_indices(file_evidence, root, active_limits),
        file_summary=file_summary,
        missing=tuple(missing),
        dropped_count=file_dropped + log_dropped + limit_dropped,
    )


def _file_source_indices(
    evidence: FileEvidence | None, root: Path, limits: RuntimeEvidenceLimits
) -> dict[str, int]:
    """Bind safe public paths to local observations while the root is known.

    Called by the Runtime builder before local persistence. The same canonical
    path filter as file components excludes out-of-root and sensitive names.
    Duplicate paths are omitted rather than guessed. Returned integer indexes
    refer to the immutable FileEvidence order and contain no absolute paths;
    the uploader consumes this local-only mapping without adding wire fields.
    """
    sources: dict[str, int] = {}
    duplicates: set[str] = set()
    for index, change in enumerate(evidence.changes if evidence else ()):
        paths = (
            (change.path, change.old_path)
            if change.change_type == "renamed"
            else (change.path,)
        )
        for value in paths:
            path = _relative_path(value, root, limits.max_text_length)
            if path is None:
                continue
            if path in sources:
                duplicates.add(path)
            sources[path] = index
    return {path: index for path, index in sources.items() if path not in duplicates}


__all__ = [
    "BuiltRuntimeEvidence",
    "RuntimeEvidenceLimits",
    "build_runtime_evidence",
    "project_runtime_evidence_v2",
    "runtime_submission_id",
]
