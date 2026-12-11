"""Close native label templates and bind them to frozen reports, never certify gold labels."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .trajectory_l1_coverage import _count, _require


def _digest(value: Any) -> None:
    """Require a lowercase declared SHA-256 digest."""
    _require(
        isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None
    )


def _hash(value: Any) -> str:
    """Hash finite public JSON with the workspace canonical UTF-8 serialization."""
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def labels(value: Any, categories: dict, *, report: dict | None = None) -> None:
    """Validate v2 declarations; optional report binding verifies every template coordinate.

    These are declared review labels, not evidence of independent human review or
    missed-issue recall. No predictions are copied into expected labels here.
    """
    _require(
        isinstance(value, dict)
        and set(value)
        == {"schema_version", "taxonomy_version", "label_source", "split", "labels"}
    )
    _require(value["schema_version"] == "kuma.process_labels.v2")
    _require(value["taxonomy_version"] == "kuma.process_issue_taxonomy.v2")
    _require(
        isinstance(value["label_source"], str)
        and value["label_source"] in {"unreviewed", "engineering_fixture", "human"}
    )
    _require(
        isinstance(value["split"], str)
        and value["split"] in {"development", "held_out"}
    )
    items = value["labels"]
    _require(isinstance(items, list) and 1 <= len(items) <= 10000)
    seen = set()
    findings = (
        {} if report is None else {item["id"]: item for item in report["findings"]}
    )
    digest = None if report is None else _hash(report)
    for item in items:
        _require(
            isinstance(item, dict)
            and set(item)
            == {
                "trace_id",
                "report_sha256",
                "finding_id",
                "finding_sha256",
                "expected",
                "note",
            }
        )
        for key, maximum in (("trace_id", 256), ("finding_id", 128), ("note", 1500)):
            _require(isinstance(item[key], str) and len(item[key]) <= maximum)
            _require(key == "note" or bool(item[key]))
        for key in ("report_sha256", "finding_sha256"):
            _digest(item[key])
        coordinate = item["trace_id"], item["finding_id"]
        _require(coordinate not in seen)
        seen.add(coordinate)
        expected = item["expected"]
        if expected is not None:
            _require(
                isinstance(expected, dict) and set(expected) == {"category", "status"}
            )
            _require(
                isinstance(expected["status"], str)
                and expected["status"]
                in {"confirmed", "suspected", "absent", "unknown"}
            )
            if expected["status"] in {"absent", "unknown"}:
                _require(expected["category"] is None)
            else:
                _require(
                    isinstance(expected["category"], str)
                    and expected["category"] in categories
                )
        if report is not None:
            _require(item["trace_id"] == report["trace_id"])
            _require(item["report_sha256"] == digest and item["finding_id"] in findings)
            _require(item["finding_sha256"] == _hash(findings[item["finding_id"]]))
    if report is not None:
        _require({key[1] for key in seen} == set(findings))


def calibration(value: Any, reference: dict, categories: dict) -> None:
    """Check v2 comparison counts against supplied declarations, not missing-issue recall."""
    _require(
        isinstance(value, dict)
        and set(value)
        == {
            "schema_version",
            "taxonomy_version",
            "label_source",
            "split",
            "counts",
            "disagreements",
            "limitations",
        }
    )
    _require(value["schema_version"] == "kuma.process_calibration.v2")
    _require(value["taxonomy_version"] == "kuma.process_issue_taxonomy.v2")
    _require(value["label_source"] == reference["label_source"] != "unreviewed")
    _require(value["split"] == reference["split"])
    indexed = {
        (item["trace_id"], item["finding_id"]): item for item in reference["labels"]
    }
    _require(all(item["expected"] is not None for item in indexed.values()))
    counts = value["counts"]
    names = {
        "labels",
        "exact_agreement",
        "unknown_reference",
        "suspected_predictions",
        "unsupported_confirmed",
        "category_disagreements",
    }
    _require(isinstance(counts, dict) and set(counts) == names)
    for count in counts.values():
        _count(count, len(indexed))
    _require(counts["labels"] == len(indexed))
    disagreements = value["disagreements"]
    _require(isinstance(disagreements, list))
    _require(len(disagreements) == counts["labels"] - counts["exact_agreement"])
    _require(
        counts["unknown_reference"]
        == sum(item["expected"]["status"] == "unknown" for item in indexed.values())
    )
    seen = set()
    for item in disagreements:
        _require(
            isinstance(item, dict)
            and set(item) == {"trace_id", "finding_id", "expected", "predicted", "note"}
        )
        coordinate = item["trace_id"], item["finding_id"]
        _require(coordinate in indexed and coordinate not in seen)
        seen.add(coordinate)
        _require(item["expected"] == indexed[coordinate]["expected"])
        predicted = item["predicted"]
        _require(
            isinstance(predicted, dict) and set(predicted) == {"category", "status"}
        )
        _require(
            isinstance(predicted["category"], str)
            and predicted["category"] in categories
        )
        _require(
            isinstance(predicted["status"], str)
            and predicted["status"] in {"confirmed", "suspected"}
        )
        _require(predicted != item["expected"])
        _require(isinstance(item["note"], str) and len(item["note"]) <= 1500)
    limitations = value["limitations"]
    _require(
        isinstance(limitations, list)
        and all(isinstance(item, str) for item in limitations)
    )


def feedback(value: Any, categories: dict) -> None:
    """Close a native feedback artifact while retaining legacy v1 payload compatibility."""
    if not isinstance(value.get("labels"), dict):
        return
    version = value["labels"].get("schema_version")
    comparison = value.get("comparison", {})
    native = version == "kuma.process_labels.v2"
    native = native or (
        isinstance(comparison, dict)
        and comparison.get("schema_version") == "kuma.process_calibration.v2"
    )
    if not native:
        _require(version in {None, "kuma.process_labels.v1"})
        return
    required = {
        "review_id",
        "labels",
        "actor_namespace",
        "comparison",
        "independence_certified",
    }
    _require(required <= set(value) <= required | {"review_scope", "content_privacy"})
    _require(
        isinstance(value["review_id"], str)
        and re.fullmatch(r"[0-9a-f]{64}\.reviews\.[0-9a-f]{64}", value["review_id"])
        is not None
    )
    _require(value["actor_namespace"] == value["review_id"].split(".", 1)[0])
    _require(value["independence_certified"] is False)
    labels(value["labels"], categories)
    _require(value["labels"]["label_source"] == "human")
    calibration(value["comparison"], value["labels"], categories)
