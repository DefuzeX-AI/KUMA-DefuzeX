"""Closed owner-storage metadata and deletion wire, with no content or quota policy."""

from __future__ import annotations

import re

from .errors import ValidationError

KINDS = (
    "requirements",
    "traces",
    "reviews",
    "datasets",
    "feedback",
    "experiments",
    "reports",
)
ACTIONS = frozenset({"workspace.usage", "artifacts.delete_preview", "artifacts.delete"})
EFFECTS = (
    "selected_document_unavailable",
    "retained_snapshots_unchanged",
    "dependent_new_operations_may_fail",
    "running_reviews_not_cancelled",
    "cached_operation_results_retained",
)
MAX_INTEGER = 2**63 - 1


def _check(condition):
    """Fail without echoing identifiers, private fields or response contents."""
    if not condition:
        raise ValueError("Invalid workspace storage metadata")


def _keys(value, fields):
    """Admit only the exact object shape for this frozen public contract."""
    _check(isinstance(value, dict) and set(value) == fields)


def _integer(value, minimum=0):
    """Reject Boolean, negative and overflowing signed-64-bit metadata counters."""
    _check(type(value) is int and minimum <= value <= MAX_INTEGER)


def check_storage_input(action: str, data: dict) -> None:
    """Apply storage-only request checks with safe unchained public input errors."""
    if action not in ACTIONS:
        return
    failed = False
    try:
        validate_storage_request(action, data)
    except (ValueError, TypeError, KeyError):
        failed = True
    if failed:
        raise ValidationError("Invalid workspace storage request")


def validate_storage_request(action: str, data: dict) -> None:
    """Validate explicit storage actions before HTTP, without inferring ownership.

    Usage accepts no arguments. Deletion binds kind and immutable digest before
    transport; only the authenticated server can authorize the owner or existence.
    Raises ValueError on any malformed input; no filesystem or network I/O occurs.
    """
    if action == "workspace.usage":
        _keys(data, set())
        return
    fields = {"id", "kind"}
    if action == "artifacts.delete":
        fields.add("expected_content_sha256")
    _keys(data, fields)
    _check(isinstance(data["kind"], str) and data["kind"] in KINDS)
    _check(
        isinstance(data["id"], str)
        and re.fullmatch(
            r"[0-9a-f]{64}\." + re.escape(data["kind"]) + r"\.[0-9a-f]{64}", data["id"]
        )
        is not None
    )
    if action == "artifacts.delete":
        _check(data["expected_content_sha256"] == data["id"].rsplit(".", 1)[1])


def validate_storage_result(action: str, data: dict, result: dict) -> None:
    """Bind a closed response to its request; deletion never grants a raw read.

    No report support is added by permitting deletion of a reports coordinate.
    Usage is a snapshot, not a reservation; dependency scans may be incomplete.
    Raises ValueError on contradictions or future fields without rewriting data.
    """
    if action == "workspace.usage":
        _usage(result)
        return
    validate_storage_request(action, data)
    _check(result.get("id") == data["id"] and result.get("kind") == data["kind"])
    if action == "artifacts.delete":
        _keys(result, {"id", "kind", "deleted"})
        _check(type(result["deleted"]) is bool)
    else:
        _preview(result)


def _usage(value):
    """Check canonical seven-kind totals and saturated owner remaining capacity."""
    _keys(
        value,
        {
            "schema_version",
            "documents",
            "bytes",
            "limits",
            "remaining",
            "by_kind",
            "admission",
        },
    )
    _check(
        value["schema_version"] == "kuma.workspace_usage.v1"
        and value["admission"] == "minimum_bound_not_reserved"
    )
    _keys(value["limits"], {"documents", "bytes"})
    _keys(value["remaining"], {"documents", "bytes"})
    rows = value["by_kind"]
    _check(isinstance(rows, list) and len(rows) == len(KINDS))
    for kind, row in zip(KINDS, rows, strict=True):
        _keys(row, {"kind", "documents", "bytes"})
        _check(row["kind"] == kind)
        _integer(row["documents"])
        _integer(row["bytes"])
    for field in ("documents", "bytes"):
        _integer(value[field])
        _integer(value["limits"][field], 1)
        _integer(value["remaining"][field])
        _check(value[field] == sum(row[field] for row in rows))
        _check(
            value["remaining"][field] == max(0, value["limits"][field] - value[field])
        )


def _preview(value):
    """Admit bounded dependency metadata, not a cascade plan or all-copy erasure promise."""
    _keys(
        value,
        {
            "schema_version",
            "id",
            "kind",
            "exists",
            "content_sha256",
            "reclaimable_bytes",
            "dependents",
            "effects",
            "dependency_scan_complete",
        },
    )
    _check(value["schema_version"] == "kuma.artifact_delete_preview.v1")
    _check(
        type(value["exists"]) is bool
        and type(value["dependency_scan_complete"]) is bool
    )
    _integer(value["reclaimable_bytes"])
    if value["exists"]:
        _check(value["content_sha256"] == value["id"].rsplit(".", 1)[1])
    else:
        _check(value["content_sha256"] is None and value["reclaimable_bytes"] == 0)
    rows = value["dependents"]
    _check(isinstance(rows, list) and len(rows) == len(KINDS))
    for kind, row in zip(KINDS, rows, strict=True):
        _keys(row, {"kind", "count"})
        _check(row["kind"] == kind)
        _integer(row["count"])
    effects = value["effects"]
    _check(
        isinstance(effects, list)
        and effects == [effect for effect in EFFECTS if effect in effects]
    )
