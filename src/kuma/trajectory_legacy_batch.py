"""Historical v1/v2 aggregate shapes; never relabel their taxonomy as native v3."""

import re
from collections import Counter

from .trajectory_l1 import _keys, _text
from .trajectory_l1_coverage import _count, _require

COORDINATES = {
    "judge_version",
    "requirements_sha256",
    "agent_version",
    "scope",
    "report_schema",
}
TOPICS = frozenset(
    [
        "wrong_tool",
        "incorrect_tool_args",
        "missing_tool",
        "ignored_tool_result",
        "model_call_failure",
        "tool_failure",
        "application_failure",
        "failed_error_recovery",
        "agent_looping",
        "flawed_plan",
        "broken_flow",
        "capability_gap",
        "missing_capability_awareness",
        "wrong_output",
        "unsupported_claim",
        "missing_requirement",
        "system_prompt_drift",
        "response_truncation",
        "task_evasion",
        "wasted_work",
        "speed",
        "cost",
        "context_explosion",
        "capacity",
        "prompt_injection",
        "guardrail_bypass",
        "unauthorized_action",
        "privacy_leak",
        "unsafe_action",
        "evidence_gap",
    ]
)
OUTCOMES = {
    "completed",
    "partially_completed",
    "not_completed",
    "unknown",
    "not_reviewed",
}
GROUPS = {"confirmed_anomaly", "unverified_risk", "evidence_gap", "information"}
PROCESSES = {
    "confirmed_call_issue",
    "improvement_opportunity",
    "normal_retry",
    "useful_action",
    "unknown",
}


def _coordinate(value: dict) -> tuple:
    """Retain exact nullable historical partition metadata without guessing missing versions."""
    for key in ("judge_version", "requirements_sha256"):
        _require(
            value[key] is None
            or (
                isinstance(value[key], str)
                and re.fullmatch(r"[0-9a-f]{64}", value[key]) is not None
            )
        )
    _require(
        value["agent_version"] is None
        or (
            isinstance(value["agent_version"], str)
            and len(value["agent_version"]) <= 80
        )
    )
    _require(value["scope"] in ("full_source", "text_and_structure", "not_completed"))
    _require(
        value["report_schema"]
        in (None, "kuma.quality_agent_report.v3", "kuma.quality_agent_report.v4")
    )
    return tuple(value[key] for key in sorted(COORDINATES))


def _counts(value: dict) -> Counter:
    """Check historical denominators and return additive typed buckets for exact sums."""
    _keys(
        value,
        {
            "reviews",
            "completed",
            "stopped",
            "failed",
            "task_outcomes",
            "report_groups",
            "process_groups",
            "issue_topics",
            "annotations",
            "annotations_without_process",
        },
    )
    result = Counter()
    for key in (
        "reviews",
        "completed",
        "stopped",
        "failed",
        "annotations",
        "annotations_without_process",
    ):
        _count(
            value[key],
            100 if key in {"reviews", "completed", "stopped", "failed"} else 629145600,
        )
        result[(key,)] = value[key]
    for key, names in (
        ("task_outcomes", OUTCOMES),
        ("report_groups", GROUPS),
        ("process_groups", PROCESSES),
    ):
        _keys(value[key], names)
        for name, amount in value[key].items():
            _count(amount, 100 if key == "task_outcomes" else 629145600)
            result[(key, name)] = amount
    _require(
        value["reviews"]
        == sum(value[key] for key in ("completed", "stopped", "failed"))
        == sum(value["task_outcomes"].values())
    )
    _require(
        value["task_outcomes"]["not_reviewed"] == value["stopped"] + value["failed"]
    )
    _require(sum(value["report_groups"].values()) == value["annotations"])
    _require(
        sum(value["process_groups"].values()) + value["annotations_without_process"]
        == value["annotations"]
    )
    topics, seen = value["issue_topics"], set()
    _require(isinstance(topics, list) and len(topics) <= 31)
    for item in topics:
        _keys(item, {"taxonomy_version", "type", "count"})
        pair = item["taxonomy_version"], item["type"]
        _require(
            pair == (None, None)
            or (
                pair[0] == "kuma.process_issue_taxonomy.v1"
                and isinstance(pair[1], str)
                and pair[1] in TOPICS
            )
        )
        _require(pair not in seen)
        seen.add(pair)
        _count(item["count"], 629145600)
        _require(item["count"] >= 1)
        result[("issue_topics", *pair)] = item["count"]
    _require(sum(item["count"] for item in topics) == value["annotations"])
    return result


def _provenance(value: dict, source: dict, owner: str) -> None:
    """Close v2 trace/attempt provenance while preserving null as unavailable, never zero."""
    _require(
        isinstance(source["trace_id"], str)
        and re.fullmatch(
            re.escape(owner) + r"\.traces\.[0-9a-f]{64}", source["trace_id"]
        )
        is not None
    )
    _require(
        source["agent_identity_resolution"] in ("review_snapshot", "retained_trace")
    )
    _keys(value, {"review_id", "provider_calls", "provider_attempts"})
    _require(value["review_id"] == source["review_id"])
    calls, attempts = value["provider_calls"], value["provider_attempts"]
    if calls is None:
        _require(attempts is None)
    else:
        _count(calls, 12)
        if attempts is not None:
            _count(attempts, 60)
            _require(calls <= attempts <= calls * 5)
        _require(calls != 0 or attempts == 0)


def _examples(value: dict, sources: list) -> None:
    """Retain bounded stored historical annotations with explicit per-source omissions."""
    items = value["examples"]
    _require(isinstance(items, list) and len(items) <= 100)
    indexed = {item["review_id"]: item for item in sources}
    seen, emitted = set(), Counter()
    for item in items:
        _keys(
            item,
            {
                "review_id",
                "assessment_index",
                "report_group",
                "process_classification",
                "issue_type",
                "confirmation_scope",
                "support_reason",
                "title",
                "recommendation",
                "citations",
                "source_pointer",
            },
        )
        reference, pointer = item["review_id"], item["source_pointer"]
        _require(
            isinstance(reference, str)
            and reference in indexed
            and isinstance(pointer, str)
        )
        _require(
            re.fullmatch(
                r"/report/annotation_review/annotations/(0|[1-9][0-9]*)", pointer
            )
            is not None
        )
        _require((reference, pointer) not in seen)
        seen.add((reference, pointer))
        _count(item["assessment_index"], 6291455)
        _require(item["report_group"] in GROUPS)
        _require(
            item["process_classification"] is None
            or item["process_classification"] in PROCESSES
        )
        _require(
            item["issue_type"] is None
            or (isinstance(item["issue_type"], str) and item["issue_type"] in TOPICS)
        )
        for key, maximum in (
            ("confirmation_scope", 1024),
            ("support_reason", 2048),
            ("title", 2048),
            ("recommendation", 4096),
        ):
            _text(item[key], nonempty=key == "title")
            _require(len(item[key].encode("utf-8")) <= maximum)
        citations = item["citations"]
        _require(isinstance(citations, list) and len(citations) <= 5)
        for citation in citations:
            _keys(citation, {"evidence_id", "quote"})
            _text(citation["evidence_id"], nonempty=True)
            _text(citation["quote"])
            _require(
                len(citation["evidence_id"]) <= 128
                and 5 <= len(citation["quote"]) <= 800
            )
        emitted[reference] += 1
    for item in sources:
        _require(
            emitted[item["review_id"]] + item["examples_omitted"]
            == item["counts"]["annotations"]
        )
    _count(value["examples_omitted"])
    _require(
        value["examples_omitted"] == sum(item["examples_omitted"] for item in sources)
    )


def payload(value: dict, owner: str, *, version2: bool) -> None:
    """Validate historical frozen counters and partitions without reading or rerunning their sources."""
    sources, coordinates, total = value["sources"], [], Counter()
    for item in sources:
        _keys(
            item,
            COORDINATES
            | {
                "review_id",
                "content_sha256",
                "case_id",
                "review_status",
                "task_outcome",
                "counts",
                "examples_omitted",
            }
            | (
                {"trace_id", "agent_identity_resolution", "attempt_provenance"}
                if version2
                else set()
            ),
        )
        coordinate = _coordinate(item)
        coordinates.append(coordinate)
        counts = _counts(item["counts"])
        total.update(counts)
        status = item["review_status"]
        _require(status in ("completed", "stopped", "failed"))
        _require(item["counts"]["reviews"] == item["counts"][status] == 1)
        _require(
            item["task_outcome"] in OUTCOMES
            and item["counts"]["task_outcomes"][item["task_outcome"]] == 1
        )
        _require((item["scope"] != "not_completed") == (status == "completed"))
        _require((item["task_outcome"] != "not_reviewed") == (status == "completed"))
        _require(status != "completed" or item["report_schema"] is not None)
        _require(
            item["case_id"] is None
            or (isinstance(item["case_id"], str) and len(item["case_id"]) <= 128)
        )
        _count(item["examples_omitted"], 6291456)
        if version2:
            _provenance(item["attempt_provenance"], item, owner)
    _require(total == _counts(value["totals"]))
    groups = value["groups"]
    _require(isinstance(groups, list) and 1 <= len(groups) <= 100)
    seen = set()
    for item in groups:
        _keys(item, COORDINATES | {"counts"})
        coordinate = _coordinate(item)
        _require(coordinate not in seen and coordinate in coordinates)
        seen.add(coordinate)
        selected = Counter()
        for source, source_coordinate in zip(sources, coordinates, strict=True):
            if source_coordinate == coordinate:
                selected.update(_counts(source["counts"]))
        _require(selected == _counts(item["counts"]))
    _require(seen == set(coordinates))
    if version2:
        _require(len({item["trace_id"] for item in sources}) == len(sources))
        _require(len({item["agent_version"] for item in sources}) == 1)
    _examples(value, sources)
    _require(
        isinstance(value["limitations"], list) and 1 <= len(value["limitations"]) <= 12
    )
    for item in value["limitations"]:
        _text(item, nonempty=True)
        _require(len(item) <= 512)
