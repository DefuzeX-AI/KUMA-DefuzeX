"""Optional hash-only review identity metadata; no Agent authentication or report API."""

import re

UNAVAILABLE = frozenset(
    {
        "missing_declaration",
        "invalid_declaration",
        "declaration_size_limit",
        "conflicting_declaration",
        "redacted_declaration",
    }
)


def _require(condition):
    """Reject contradictory declarations without disclosing hashes or source content."""
    if not condition:
        raise ValueError("Invalid review identity metadata")


def _digest(value):
    """Validate an opaque lowercase SHA256; do not infer original Agent configuration."""
    _require(
        isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None
    )


def validate_review_identity(receipt: dict) -> None:
    """Validate the optional closed summary snapshot and available source binding.

    Legacy absence stays valid. Receipt/list checks bind the review hash; get/run
    also bind the owned trace hash when its ID is present. This checks a retained
    server declaration, not authenticated execution, and never fetches source or
    backfills unavailable historical metadata. Raises ValueError on malformed data.
    """
    summary = receipt["summary"]
    if "agent_identity" not in summary:
        return
    _require(receipt["kind"] == "reviews")
    value = summary["agent_identity"]
    _require(isinstance(value, dict))
    base = {"schema_version", "status", "trace_content_sha256", "review_content_sha256"}
    _require(value.get("schema_version") == "kuma.review_agent_identity.v1")
    _digest(value["trace_content_sha256"])
    _require(value["review_content_sha256"] == receipt["content_sha256"])
    if value["status"] == "available":
        _require(
            set(value)
            == base | {"source", "source_pointer", "agent_declaration_sha256"}
        )
        _require(
            value["source"] == "recorded_atif_root"
            and value["source_pointer"] == "/agent"
        )
        _digest(value["agent_declaration_sha256"])
    else:
        _require(set(value) == base | {"reason"})
        _require(value["status"] == "unavailable" and value["reason"] in UNAVAILABLE)
    payload = receipt.get("payload", receipt if "trace_id" in receipt else None)
    if payload is not None:
        trace = payload["trace_id"]
        _require(
            isinstance(trace, str)
            and re.fullmatch(r"[0-9a-f]{64}\.traces\.[0-9a-f]{64}", trace) is not None
        )
        _require(trace.split(".")[0] == receipt["id"].split(".")[0])
        _require(value["trace_content_sha256"] == trace.rsplit(".", 1)[1])
