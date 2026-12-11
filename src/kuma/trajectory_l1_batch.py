"""Native aggregate consistency, distinct from legacy taxonomy and unavailable source judgments."""

import re
from collections import Counter

from .trajectory_l1 import CATEGORY_LAYERS, TAXONOMY_VERSION, _finding, _keys, _text
from .trajectory_l1_coverage import _count, _require

SCHEMA = "kuma.batch_review_report.v3"
COUNT_KEYS = {
    "reviews",
    "completed",
    "stopped",
    "failed",
    "findings",
    "confirmed",
    "suspected",
    "categories",
    "task_outcomes",
}


def _hash(value: object) -> None:
    """Require a declared canonical digest without fetching its source."""
    _require(
        isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None
    )


def _identity(value: object, kind: str, owner: str) -> None:
    """Bind source identities to the aggregate owner's namespace, not an adjacent review."""
    _require(
        isinstance(value, str)
        and re.fullmatch(re.escape(owner) + r"\." + kind + r"\.[0-9a-f]{64}", value)
        is not None
    )


def counts(value: dict) -> None:
    """Validate native denominators without folding v2 categories into legacy buckets."""
    _keys(value, COUNT_KEYS)
    for key in COUNT_KEYS - {"categories", "task_outcomes"}:
        _count(value[key], 100 if key == "reviews" else 629145600)
    _keys(value["categories"], set(CATEGORY_LAYERS))
    _keys(value["task_outcomes"], {"correct", "incorrect", "unknown", "not_reviewed"})
    for collection in (value["categories"], value["task_outcomes"]):
        for amount in collection.values():
            _count(amount, 629145600)
    _require(
        value["reviews"]
        == sum(value[key] for key in ("completed", "stopped", "failed"))
    )
    _require(sum(value["task_outcomes"].values()) == value["reviews"])
    _require(
        value["task_outcomes"]["not_reviewed"] == value["stopped"] + value["failed"]
    )
    _require(
        value["findings"]
        == value["confirmed"] + value["suspected"]
        == sum(value["categories"].values())
    )


def _source(value: dict, owner: str) -> None:
    """Keep one frozen review's nullable physical-call provenance distinct from zero."""
    _keys(
        value,
        {
            "review_id",
            "content_sha256",
            "trace_id",
            "agent_identity_resolution",
            "attempt_provenance",
            "agent_version",
            "judge_version",
            "requirements_sha256",
            "review_status",
            "counts",
            "examples_omitted",
        },
    )
    for key, kind in (("review_id", "reviews"), ("trace_id", "traces")):
        _identity(value[key], kind, owner)
    _require(value["content_sha256"] == value["review_id"].rsplit(".", 1)[1])
    for key in ("judge_version", "requirements_sha256"):
        _hash(value[key])
    if value["agent_version"] is not None:
        _text(value["agent_version"])
        _require(len(value["agent_version"]) <= 80)
    _require(
        isinstance(value["agent_identity_resolution"], str)
        and value["agent_identity_resolution"] in {"review_snapshot", "retained_trace"}
    )
    status = value["review_status"]
    _require(isinstance(status, str) and status in {"completed", "stopped", "failed"})
    counts(value["counts"])
    _require(value["counts"]["reviews"] == value["counts"][status] == 1)
    _count(value["examples_omitted"], value["counts"]["findings"])
    provenance = value["attempt_provenance"]
    _keys(provenance, {"review_id", "provider_calls", "provider_attempts"})
    _require(provenance["review_id"] == value["review_id"])
    calls, attempts = provenance["provider_calls"], provenance["provider_attempts"]
    if calls is None:
        _require(attempts is None)
    else:
        _count(calls, 128)
        if attempts is not None:
            _count(attempts, 128)
            _require(attempts == calls)


def _examples(value: dict, sources: list) -> None:
    """Account emitted findings and explicit per-source omissions, not inferred absent issues."""
    examples = value["examples"]
    _require(isinstance(examples, list) and len(examples) <= 100)
    indexed = {item["review_id"]: item for item in sources}
    seen, emitted, finding_ids = set(), Counter(), {}
    for item in examples:
        _keys(item, {"review_id", "source_pointer", "finding"})
        identity, pointer = item["review_id"], item["source_pointer"]
        _require(
            isinstance(identity, str)
            and identity in indexed
            and isinstance(pointer, str)
        )
        match = re.fullmatch(r"/report/findings/(0|[1-9][0-9]*)", pointer)
        _require(match is not None)
        _require(int(match.group(1)) < indexed[identity]["counts"]["findings"])
        _require((identity, pointer) not in seen)
        seen.add((identity, pointer))
        _finding(item["finding"], finding_ids.setdefault(identity, set()))
        emitted[identity] += 1
    for source in sources:
        _require(
            emitted[source["review_id"]] + source["examples_omitted"]
            == source["counts"]["findings"]
        )
    _count(value["examples_omitted"])
    _require(
        value["examples_omitted"] == sum(item["examples_omitted"] for item in sources)
    )


def payload(value: dict, owner: str) -> None:
    """Close a self-contained native aggregate and recompute sums from its frozen sources.

    This proves only internal wire consistency, not correctness of findings,
    authenticated Agent identity, full original capture or zero unknown cost.
    Privacy/media gates and outer immutable content hashes remain caller-owned.
    """
    _keys(
        value,
        {
            "schema_version",
            "review_engine",
            "taxonomy_version",
            "agent_scope",
            "sources",
            "totals",
            "examples",
            "examples_omitted",
            "limitations",
        },
        {"content_privacy", "contains_media_omission"},
    )
    _require(
        value["schema_version"] == SCHEMA
        and value["review_engine"] == "kuma.l1.v1"
        and value["taxonomy_version"] == TAXONOMY_VERSION
    )
    scope = value["agent_scope"]
    _keys(
        scope,
        {
            "schema_version",
            "source",
            "comparison",
            "agent_declaration_sha256",
            "authenticated",
        },
    )
    _require(
        scope["schema_version"] == "kuma.report_agent_scope.v1"
        and scope["source"] == "recorded_atif_root"
        and scope["comparison"] == "exact_root_declaration"
        and scope["authenticated"] is False
    )
    _hash(scope["agent_declaration_sha256"])
    sources = value["sources"]
    _require(isinstance(sources, list) and 1 <= len(sources) <= 100)
    for item in sources:
        _source(item, owner)
    identities = [item["review_id"] for item in sources]
    _require(identities == sorted(set(identities)))
    _require(len({item["trace_id"] for item in sources}) == len(sources))
    _require(len({item["agent_version"] for item in sources}) == 1)
    total = value["totals"]
    counts(total)
    for key in COUNT_KEYS:
        if isinstance(total[key], dict):
            _require(
                all(
                    total[key][name]
                    == sum(item["counts"][key][name] for item in sources)
                    for name in total[key]
                )
            )
        else:
            _require(total[key] == sum(item["counts"][key] for item in sources))
    _examples(value, sources)
    limitations = value["limitations"]
    _require(isinstance(limitations, list) and 1 <= len(limitations) <= 16)
    for item in limitations:
        _text(item, nonempty=True)
