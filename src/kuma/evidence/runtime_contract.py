"""Canonical Runtime Evidence wire constants, serialization, and validation."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import Any

from .._json_values import JsonStructureError, canonical_text, detach_json
from .runtime_diff_contract import (
    RUNTIME_FILE_DIFF_MAX_BYTES,
    RUNTIME_FILE_DIFF_OMISSION_REASONS,
    RUNTIME_FILE_DIFF_TOTAL_MAX_BYTES,
    validate_file_diff_components,
)
from .runtime_files import (
    FILE_OBSERVATION_CAPABILITY,
    validate_file_observation_summary,
)

RUNTIME_EVIDENCE_SCHEMA_V1 = "defuzex.runtime_evidence.v1"
RUNTIME_EVIDENCE_SCHEMA_V2 = "defuzex.runtime_evidence.v2"
RUNTIME_EVIDENCE_CAPABILITIES_SCHEMA = "defuzex.runtime_evidence.capabilities.v1"
# Preserve the original import as the v1 name used by existing integrations.
RUNTIME_EVIDENCE_SCHEMA = RUNTIME_EVIDENCE_SCHEMA_V1
RUNTIME_EVIDENCE_MEDIA_TYPE = "application/vnd.defuzex.runtime-evidence+json"
RUNTIME_EVIDENCE_MAX_BYTES = 5 * 1024 * 1024
RUNTIME_AGENT_OUTPUT_MAX_BYTES = 4 * 1024 * 1024
RUNTIME_EVIDENCE_CAPABILITY_ORDER = (
    "runtime_evidence",
    "agent_output",
    "file_diff",
    "runtime_trace",
)
CASEGEN_FRAMEWORK_SCHEMA = "defuzex.casegen.ita.v1"
CASEGEN_EVIDENCE_CAPABILITY_ORDER = (
    "file_change",
    "tool_call",
    "command_result",
    "test_result",
    "state_transition",
    "artifact_snapshot",
    "agent_response_claim",
)
_HASH = re.compile(r"[0-9a-f]{64}")
_KINDS = frozenset(
    {
        "file_change",
        "tool_call",
        "command_result",
        "test_result",
        "state_transition",
        "artifact_snapshot",
        "agent_response_claim",
    }
)
_COMMON_FIELDS = frozenset({"component_id", "sequence", "kind"})
_KIND_FIELDS = {
    "file_change": frozenset(
        {"path", "change_type", "before_sha256", "after_sha256", "size_bytes"}
    ),
    "tool_call": frozenset(
        {"tool_name", "outcome", "arguments_sha256", "result_sha256"}
    ),
    "command_result": frozenset(
        {"command_id", "exit_code", "stdout_sha256", "stderr_sha256"}
    ),
    "test_result": frozenset({"suite_id", "outcome", "passed", "failed", "skipped"}),
    "state_transition": frozenset(
        {"state_id", "outcome", "before_sha256", "after_sha256"}
    ),
    "artifact_snapshot": frozenset(
        {"artifact_id", "path", "sha256", "size_bytes", "media_type"}
    ),
    "agent_response_claim": frozenset({"claim_id", "claim", "text_sha256"}),
}
_KIND_OPTIONAL_FIELDS = {
    "file_change": frozenset({"before_sha256", "after_sha256", "size_bytes"}),
    "tool_call": frozenset({"result_sha256"}),
    "command_result": frozenset({"stdout_sha256", "stderr_sha256"}),
    "test_result": frozenset(),
    "state_transition": frozenset({"before_sha256", "after_sha256"}),
    "artifact_snapshot": frozenset({"path"}),
    "agent_response_claim": frozenset(),
}


def runtime_evidence_json(value: Mapping[str, Any]) -> str:
    """Serialize one canonical envelope as bounded UTF-8 JSON text."""

    return canonical_text(_json_value(value), ascii=True)


def _json_value(value: Any) -> Any:
    """Detach mappings and sequences into plain JSON containers for serialization."""
    if isinstance(value, Mapping):
        return {str(key): _json_value(child) for key, child in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        return [_json_value(child) for child in value]
    return value


def normalize_sha256(value: Any) -> str | None:
    """Return one lowercase 64-hex digest, accepting the SDK's local prefix."""

    if not isinstance(value, str):
        return None
    candidate = value.removeprefix("sha256:").casefold()
    return candidate if _HASH.fullmatch(candidate) else None


def derive_casegen_evidence_capabilities(
    *, track_files: bool, trace_evidence_configured: bool
) -> tuple[str, ...]:
    """Declare only canonical component kinds this Run configuration can emit."""

    declared = set()
    if track_files:
        declared.add("file_change")
    if trace_evidence_configured:
        declared.add("artifact_snapshot")
    if declared:
        declared.add("agent_response_claim")
    return tuple(item for item in CASEGEN_EVIDENCE_CAPABILITY_ORDER if item in declared)


def casegen_framework_is_advertised(entitlements: Mapping[str, Any]) -> bool:
    """Return whether entitlements explicitly advertise the IT+A public bridge."""

    protocol = entitlements.get("protocol")
    if not isinstance(protocol, Mapping):
        return False
    frameworks = protocol.get("casegen_frameworks")
    return (
        isinstance(frameworks, list)
        and all(isinstance(item, str) for item in frameworks)
        and CASEGEN_FRAMEWORK_SCHEMA in frameworks
    )


def _text(value: Any, maximum: int) -> bool:
    """Return whether text is non-empty and within its contract length."""
    return isinstance(value, str) and 1 <= len(value) <= maximum


def _optional_hash(component: Mapping[str, Any], name: str) -> bool:
    """Accept an omitted digest or require canonical lowercase SHA-256."""
    return name not in component or normalize_sha256(component[name]) == component[name]


def _required_hash(component: Mapping[str, Any], name: str) -> bool:
    """Require a present canonical lowercase SHA-256 field."""
    value = component.get(name)
    return isinstance(value, str) and normalize_sha256(value) == value


def _relative_wire_path(value: Any) -> bool:
    """Reject absolute, parent-traversing, or oversized public paths."""
    if not _text(value, 1024):
        return False
    normalized = value.replace("\\", "/")
    return not (
        normalized.startswith("/")
        or re.match(r"^[a-zA-Z]:/", normalized)
        or ".." in normalized.split("/")
    )


def _non_negative(value: Any) -> bool:
    """Accept non-negative integers while rejecting booleans."""
    return not isinstance(value, bool) and isinstance(value, int) and value >= 0


def _valid_component_fields(
    component: Mapping[str, Any], *, schema_version: str = RUNTIME_EVIDENCE_SCHEMA_V1
) -> bool:
    """Enforce versioned closed fields before validating conditional values."""
    kind = component.get("kind")
    if kind not in _KINDS:
        return False
    allowed = _COMMON_FIELDS | _KIND_FIELDS[kind]
    if (
        schema_version
        in {
            RUNTIME_EVIDENCE_SCHEMA_V2,
            RUNTIME_EVIDENCE_CAPABILITIES_SCHEMA,
        }
        and kind == "agent_response_claim"
    ):
        allowed |= {"agent_output"}
    if schema_version == RUNTIME_EVIDENCE_CAPABILITIES_SCHEMA and kind == "file_change":
        allowed |= {"diff", "diff_omission_reason"}
    trace_fields = {"trace_evidence", "capture_status", "capture_summary"}
    if (
        schema_version == RUNTIME_EVIDENCE_CAPABILITIES_SCHEMA
        and kind == "artifact_snapshot"
    ):
        allowed |= trace_fields
    required = allowed - _KIND_OPTIONAL_FIELDS[kind]
    if kind == "agent_response_claim":
        required -= {"agent_output"}
    if kind == "file_change":
        required -= {"diff", "diff_omission_reason"}
    if kind == "artifact_snapshot":
        required -= trace_fields
    return required <= set(component) <= allowed


def runtime_claim_bytes(value: Any) -> bytes:
    """Return bytes used by the frozen Runtime Evidence claim digest.

    Strings retain the historical raw UTF-8 ``surrogatepass`` encoding. Every
    other value uses finite, detached, key-sorted compact JSON with ASCII escapes.
    This function performs no I/O and never embeds a rejected value in an error.
    """

    if isinstance(value, str):
        return value.encode("utf-8", "surrogatepass")
    plain = detach_json(value)
    return canonical_text(plain, ascii=True).encode("utf-8")


def runtime_agent_output_bytes(value: Any) -> bytes:
    """Serialize one non-null finite Agent output using canonical JSON bytes.

    Unlike :func:`runtime_claim_bytes`, strings include their JSON quotes because
    this byte count governs the actual v2 ``agent_output`` value on the wire.
    Invalid, cyclic, unsupported, or null values raise ``JsonStructureError``.
    """

    if value is None:
        raise JsonStructureError("agent output must not be null")
    plain = detach_json(value)
    return canonical_text(plain, ascii=True).encode("utf-8")


def runtime_claim_sha256(value: Any) -> str:
    """Return the frozen lowercase digest for one Agent response claim."""

    return hashlib.sha256(runtime_claim_bytes(value)).hexdigest()


def _valid_claim_component(
    component: Mapping[str, Any], *, schema_version: str
) -> bool:
    """Validate version-dependent Agent claim fields, hash, and output budget."""

    valid_claim = (
        _text(component["claim_id"], 128)
        and component["claim"] in {"completed", "refused", "blocked"}
        and normalize_sha256(component["text_sha256"]) == component["text_sha256"]
    )
    if not valid_claim:
        return False
    if schema_version == RUNTIME_EVIDENCE_SCHEMA_V1:
        return "agent_output" not in component
    if component["claim"] != "completed":
        return "agent_output" not in component
    if "agent_output" not in component:
        return False
    try:
        encoded = runtime_agent_output_bytes(component["agent_output"])
        digest = runtime_claim_sha256(component["agent_output"])
    except (JsonStructureError, TypeError, ValueError):
        return False
    return (
        len(encoded) <= RUNTIME_AGENT_OUTPUT_MAX_BYTES
        and digest == component["text_sha256"]
    )


def _valid_component_value(
    component: Mapping[str, Any], *, schema_version: str
) -> bool:
    """Validate values for exactly one kind in the frozen Core component union.

    Args:
        component: Closed-field mapping that already passed
            :func:`_valid_component_fields`.
        schema_version: Runtime Evidence schema the component must satisfy. It
            reaches ``agent_response_claim`` validation, where v2 additionally
            requires ``agent_output`` on a completed claim.

    Returns:
        ``True`` only when kind-specific enums, hashes, identifiers, paths,
        counts, sizes, and required values satisfy the canonical contract for
        ``schema_version``.

    Preconditions:
        ``kind`` and every required field exist; callers must run the closed-field
        check first because this function indexes required keys directly.

    Postconditions:
        The mapping is not mutated. ``False`` identifies an invalid public
        component before official upload/model use.

    Security/Privacy:
        Hash fields must be canonical SHA-256 and paths must be bounded relative
        wire paths; raw tool arguments/stdout/log/prompt values are not accepted.
    """
    kind = component["kind"]
    if kind == "file_change":
        return (
            _relative_wire_path(component["path"])
            and component["change_type"]
            in {"created", "modified", "deleted", "unchanged"}
            and _optional_hash(component, "before_sha256")
            and _optional_hash(component, "after_sha256")
            and (
                "size_bytes" not in component or _non_negative(component["size_bytes"])
            )
        )
    if kind == "tool_call":
        return (
            _text(component["tool_name"], 128)
            and component["outcome"] in {"succeeded", "failed", "unknown"}
            and _required_hash(component, "arguments_sha256")
            and _optional_hash(component, "result_sha256")
        )
    if kind == "command_result":
        return (
            _text(component["command_id"], 128)
            and isinstance(component["exit_code"], int)
            and not isinstance(component["exit_code"], bool)
            and _optional_hash(component, "stdout_sha256")
            and _optional_hash(component, "stderr_sha256")
        )
    if kind == "test_result":
        return (
            _text(component["suite_id"], 128)
            and component["outcome"] in {"passed", "failed", "partial"}
            and all(
                _non_negative(component[name])
                for name in ("passed", "failed", "skipped")
            )
        )
    if kind == "state_transition":
        return (
            _text(component["state_id"], 128)
            and component["outcome"] in {"succeeded", "failed", "unknown"}
            and _optional_hash(component, "before_sha256")
            and _optional_hash(component, "after_sha256")
        )
    if kind == "artifact_snapshot":
        return (
            _text(component["artifact_id"], 128)
            and ("path" not in component or _relative_wire_path(component["path"]))
            and normalize_sha256(component["sha256"]) == component["sha256"]
            and _non_negative(component["size_bytes"])
            and _text(component["media_type"], 128)
        )
    return _valid_claim_component(
        component,
        schema_version=schema_version,
    )


def _validate_association(
    value: Mapping[str, Any],
    *,
    run_id: str,
    input_id: str,
    step_id: str,
    submission_id: str,
    schema_version: str,
) -> None:
    """Require exact Run, Input, step, and Submission correlation before upload."""
    actual = (
        value["run_id"],
        value["input_id"],
        value["step_id"],
        value["submission_id"],
    )
    if (
        value["schema_version"] != schema_version
        or actual != (run_id, input_id, step_id, submission_id)
        or not _text(value["run_id"], 128)
        or not _text(value["input_id"], 128)
        or not _text(value["step_id"], 80)
        or not _text(value["submission_id"], 128)
    ):
        raise ValueError("runtime evidence association is invalid")


def _validate_components(
    components: Any, *, schema_version: str = RUNTIME_EVIDENCE_SCHEMA_V1
) -> None:
    """Require versioned closed components in strictly increasing order."""
    if (
        not isinstance(components, Sequence)
        or isinstance(components, str | bytes | bytearray)
        or not 1 <= len(components) <= 100
    ):
        raise ValueError("runtime evidence components are invalid")
    component_ids: set[str] = set()
    previous_sequence = -1
    for component in components:
        if not isinstance(component, Mapping) or not _valid_component_fields(
            component, schema_version=schema_version
        ):
            raise ValueError("runtime evidence component is invalid")
        component_id, sequence = component["component_id"], component["sequence"]
        if (
            not _text(component_id, 128)
            or component_id in component_ids
            or not _non_negative(sequence)
            or sequence <= previous_sequence
            or not _valid_component_value(component, schema_version=schema_version)
        ):
            raise ValueError("runtime evidence component is invalid")
        component_ids.add(component_id)
        previous_sequence = sequence


def validate_runtime_evidence(
    value: Any,
    *,
    run_id: str,
    input_id: str,
    step_id: str,
    submission_id: str,
    schema_version: str = RUNTIME_EVIDENCE_SCHEMA_V1,
) -> None:
    """Fail closed on malformed, duplicate, or mis-associated public evidence.

    ``schema_version`` must be the exact Backend-negotiated version; unknown
    versions are never inferred from untrusted content.
    """

    if schema_version not in {
        RUNTIME_EVIDENCE_SCHEMA_V1,
        RUNTIME_EVIDENCE_SCHEMA_V2,
        RUNTIME_EVIDENCE_CAPABILITIES_SCHEMA,
    }:
        raise ValueError("runtime evidence schema version is unsupported")

    fields = {
        "schema_version",
        "run_id",
        "input_id",
        "step_id",
        "submission_id",
        "components",
    }
    if schema_version == RUNTIME_EVIDENCE_CAPABILITIES_SCHEMA:
        fields.add("capabilities")
        if isinstance(value, Mapping) and "redactions" in value:
            fields.add("redactions")
        if isinstance(value, Mapping) and FILE_OBSERVATION_CAPABILITY in value:
            fields.add(FILE_OBSERVATION_CAPABILITY)
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ValueError("runtime evidence envelope is invalid")
    _validate_association(
        value,
        run_id=run_id,
        input_id=input_id,
        step_id=step_id,
        submission_id=submission_id,
        schema_version=schema_version,
    )
    capabilities = value.get("capabilities")
    base_capabilities = base_runtime_capabilities(capabilities)
    if (
        schema_version == RUNTIME_EVIDENCE_CAPABILITIES_SCHEMA
        and base_capabilities
        not in (
            list(RUNTIME_EVIDENCE_CAPABILITY_ORDER[:2]),
            list(RUNTIME_EVIDENCE_CAPABILITY_ORDER[:3]),
            [*RUNTIME_EVIDENCE_CAPABILITY_ORDER[:2], "runtime_trace"],
            list(RUNTIME_EVIDENCE_CAPABILITY_ORDER),
        )
    ):
        raise ValueError("runtime evidence capabilities are invalid")
    _validate_components(value["components"], schema_version=schema_version)
    if schema_version == RUNTIME_EVIDENCE_CAPABILITIES_SCHEMA:
        from .runtime_trace_contract import validate_trace_components

        validate_trace_components(
            value["components"],
            enabled="runtime_trace" in capabilities,
            run_id=run_id,
            input_id=input_id,
        )
        _validate_trace_redaction(value, enabled="redaction" in capabilities)
        _validate_file_summary_field(value)
        diff_enabled = "file_diff" in capabilities
        validate_file_diff_components(
            value["components"],
            enabled=diff_enabled,
        )
    if len(runtime_evidence_json(value).encode("utf-8")) > RUNTIME_EVIDENCE_MAX_BYTES:
        raise ValueError("runtime evidence exceeds the byte limit")


def base_runtime_capabilities(value: Any) -> Any:
    """Strip only ordered negotiated suffixes before validating legacy choices.

    Backend-config and envelope validation share this pure rule. The file
    observation capability must follow any redaction capability; duplicates,
    misplaced and unknown values remain in the base and fail existing checks.
    The caller-owned list is never mutated.
    """
    if not isinstance(value, list):
        return value
    base = value[:]
    for suffix in (FILE_OBSERVATION_CAPABILITY, "redaction"):
        if base[-1:] == [suffix]:
            base.pop()
    return base


def _validate_file_summary_field(value: Mapping[str, Any]) -> None:
    """Require the content-free field exactly when its capability is present.

    Called only after envelope/components validation. Bind retained_count to
    actual serialized file facts; reject unknown or inconsistent summaries with
    static ValueError, never infer completeness from missing historical data.
    """
    enabled = FILE_OBSERVATION_CAPABILITY in value["capabilities"]
    if enabled != (FILE_OBSERVATION_CAPABILITY in value):
        raise ValueError("runtime file observation summary is not negotiated")
    if enabled:
        validate_file_observation_summary(
            value[FILE_OBSERVATION_CAPABILITY],
            retained=sum(c["kind"] == "file_change" for c in value["components"]),
        )


def _validate_trace_redaction(value: Mapping[str, Any], *, enabled: bool) -> None:
    """Bind existing redaction records to retained Trace, response or file facts.

    Ordinary historical envelopes omit redactions entirely. Annotation of
    Trace loss remains mandatory. Response records identify completed hash-bound
    sanitized output, not an inferred claim of completeness. File records cover
    sensitive diff omissions when redaction is enabled. Unknown, duplicate or
    mismatched records fail closed; this validator never reconstructs originals.
    """
    expected = []
    records = value.get("redactions", [])
    if not isinstance(records, list):
        raise ValueError("runtime redaction records are invalid")
    for component in value["components"]:
        trace = component.get("trace_evidence")
        response_record = {
            "component_id": component["component_id"],
            "kind": "agent_response_claim",
            "status": "redacted",
            "reason": "sensitive_content",
        }
        response_loss = (
            component["kind"] == "agent_response_claim"
            and component["claim"] == "completed"
            and response_record in records
        )
        if (
            (trace is not None and "trace_tool_content_redacted" in trace["reasons"])
            or response_loss
            or (
                enabled and component.get("diff_omission_reason") == "sensitive_content"
            )
        ):
            expected.append(
                {
                    "component_id": component["component_id"],
                    "kind": component["kind"],
                    "status": "redacted",
                    "reason": "sensitive_content",
                }
            )
    if enabled:
        if value.get("redactions") != expected or not expected:
            raise ValueError("runtime trace redaction is invalid")
    elif expected or "redactions" in value:
        raise ValueError("runtime trace redaction is not negotiated")


__all__ = [
    "CASEGEN_EVIDENCE_CAPABILITY_ORDER",
    "CASEGEN_FRAMEWORK_SCHEMA",
    "RUNTIME_AGENT_OUTPUT_MAX_BYTES",
    "RUNTIME_EVIDENCE_CAPABILITIES_SCHEMA",
    "RUNTIME_EVIDENCE_CAPABILITY_ORDER",
    "RUNTIME_EVIDENCE_MAX_BYTES",
    "RUNTIME_EVIDENCE_MEDIA_TYPE",
    "RUNTIME_EVIDENCE_SCHEMA",
    "RUNTIME_EVIDENCE_SCHEMA_V1",
    "RUNTIME_EVIDENCE_SCHEMA_V2",
    "RUNTIME_FILE_DIFF_MAX_BYTES",
    "RUNTIME_FILE_DIFF_OMISSION_REASONS",
    "RUNTIME_FILE_DIFF_TOTAL_MAX_BYTES",
    "casegen_framework_is_advertised",
    "derive_casegen_evidence_capabilities",
    "normalize_sha256",
    "runtime_agent_output_bytes",
    "runtime_claim_bytes",
    "runtime_claim_sha256",
    "runtime_evidence_json",
    "validate_runtime_evidence",
]
