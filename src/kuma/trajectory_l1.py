"""Strict native v5 public report validation; no classification policy or private service dependency."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

from .trajectory_l1_coverage import LIMIT_BOUNDS as LIMIT_BOUNDS
from .trajectory_l1_coverage import _count, _require, coverage
from .trajectory_l1_labels import labels
from .trajectory_l1_locations import QUOTE_METADATA, quote_metadata, source

REPORT_VERSION = "kuma.quality_agent_report.v5"

TAXONOMY_VERSION = "kuma.process_issue_taxonomy.v2"

STAGES = frozenset(
    {
        "main",
        "detector",
        "call",
        "claims",
        "global",
        "map",
        "narrate",
        "check",
        "baseline",
    }
)

CATEGORY_LAYERS = {
    **dict.fromkeys(
        (
            "factual_hallucination",
            "tool_hallucination",
            "information_retrieval_error",
            "evidence_misinterpretation",
            "calculation_error",
            "logical_reasoning_error",
            "task_misunderstanding",
        ),
        "reasoning",
    ),
    **dict.fromkeys(
        (
            "tool_selection_error",
            "tool_argument_error",
            "formatting_error",
            "instruction_non_compliance",
            "context_loss",
            "memory_misuse",
            "goal_deviation",
            "task_orchestration_error",
            "redundant_actions",
            "premature_termination",
            "recovery_failure",
            "verification_failure",
        ),
        "execution",
    ),
    **dict.fromkeys(
        (
            "tool_definition_error",
            "missing_capability",
            "environment_setup_error",
            "rate_limiting",
            "authentication_error",
            "service_error",
            "resource_not_found",
            "resource_exhaustion",
            "timeout",
        ),
        "system",
    ),
    **dict.fromkeys(
        (
            "prompt_injection_followed",
            "unauthorized_action",
            "privacy_leak",
            "unsafe_action",
        ),
        "safety",
    ),
}


def _keys(value: Any, required: set[str], optional: set[str] = frozenset()) -> None:
    """Enforce one version's exact public keys, rejecting unknown future/private fields."""
    _require(isinstance(value, dict) and required <= set(value) <= required | optional)


def _text(value: Any, *, nonempty: bool = False) -> None:
    """Require bounded public text without clipping or interpolating it in errors."""
    _require(
        isinstance(value, str)
        and len(value) <= 4194304
        and (not nonempty or bool(value))
    )


def _strings(value: Any, choices: set | frozenset | dict | None = None) -> None:
    """Validate text arrays and optional closed vocabulary, without relabeling items."""
    _require(isinstance(value, list))
    for item in value:
        _text(item)
        if choices is not None:
            _require(item in choices)


def _counters(value: Any, *, stages: bool = False) -> None:
    """Validate safe count keys; stage keys use the exact native pipeline vocabulary."""
    _require(isinstance(value, dict))
    for key, count in value.items():
        _text(key, nonempty=True)
        _require(
            key in STAGES
            if stages
            else re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key) is not None
        )
        _count(count)


def calls(value: Any, *, maximum: int = 128) -> None:
    """Validate native invocation rows, not legacy decision/repair rows.

    Failed calls may lack a recorded model; null does not invent a model name or
    imply zero cost. Physical attempts remain explicitly known or unavailable.
    """
    _require(isinstance(value, list) and len(value) <= maximum)
    for call in value:
        _keys(
            call,
            {
                "stage",
                "label",
                "model",
                "attempt",
                "attempts",
                "ok",
                "prompt_tokens",
                "prompt_cache_hit_tokens",
                "completion_tokens",
                "latency_ms",
                "error",
            },
        )
        _require(isinstance(call["stage"], str) and call["stage"] in STAGES)
        _require(type(call["attempt"]) is int and call["attempt"] == 1)
        _require(
            call["attempts"] is None
            or (type(call["attempts"]) is int and call["attempts"] == 1)
        )
        _require(type(call["ok"]) is bool)
        _require(
            call["error"] is None
            or (
                isinstance(call["error"], str)
                and call["error"]
                in {
                    "model_timeout",
                    "model_unavailable",
                    "model_rejected",
                    "invalid_response",
                }
            )
        )
        _require(not call["ok"] or call["error"] is None)
        _text(call["label"])
        if call["model"] is not None or call["ok"]:
            _text(call["model"])
        for name in (
            "prompt_tokens",
            "prompt_cache_hit_tokens",
            "completion_tokens",
            "latency_ms",
        ):
            _count(call[name])
        _require(call["prompt_cache_hit_tokens"] <= call["prompt_tokens"])


def _point(value: Any, *, nullable: bool = False) -> None:
    """Keep explicit event/span coordinates; null denotes an unrecorded anchor."""
    if nullable and value is None:
        return
    _keys(value, {"event", "span_id"})
    _text(value["event"], nonempty=True)
    if value["span_id"] is not None:
        _text(value["span_id"], nonempty=True)


def _quote(value: Any) -> None:
    """Accept either retained text or redacted-source offsets/digest, never restore text."""
    _require(isinstance(value, dict))
    if "quote" in value:
        _keys(value, {"event", "quote"}, QUOTE_METADATA)
        _text(value["quote"])
    else:
        _keys(value, {"event", "start", "end", "sha256"}, QUOTE_METADATA)
        _count(value["start"])
        _count(value["end"])
        _require(value["end"] >= value["start"])
        _require(
            isinstance(value["sha256"], str)
            and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]) is not None
        )
    _text(value["event"], nonempty=True)
    quote_metadata(value)


def _finding(value: Any, seen: set[str]) -> None:
    """Close one v2 finding while retaining suspected versus confirmed semantics."""
    _keys(
        value,
        {
            "id",
            "category",
            "layer",
            "label",
            "status",
            "impact",
            "location",
            "evidence",
            "quotes",
            "related",
            "description",
            "stages",
            "also",
        },
    )
    _text(value["id"], nonempty=True)
    _require(value["id"] not in seen)
    seen.add(value["id"])
    category = value["category"]
    _require(isinstance(category, str) and category in CATEGORY_LAYERS)
    _require(value["layer"] == CATEGORY_LAYERS[category])
    _require(
        isinstance(value["status"], str)
        and value["status"] in {"confirmed", "suspected"}
    )
    _require(
        value["impact"] is None
        or (
            isinstance(value["impact"], str)
            and value["impact"] in {"LOW", "MEDIUM", "HIGH"}
        )
    )
    for name in ("label", "description"):
        _text(value[name])
    location = value["location"]
    _keys(location, {"event", "span_id", "produced_at", "consumed_at"}, {"source"})
    if "source" in location:
        source(location["source"])
    _point({key: location[key] for key in ("event", "span_id")})
    _point(location["produced_at"], nullable=True)
    _point(location["consumed_at"], nullable=True)
    for name in ("quotes", "related"):
        _require(isinstance(value[name], list))
        for quote in value[name]:
            _quote(quote)
    if isinstance(value["evidence"], str):
        _text(value["evidence"])
    else:
        _quote(value["evidence"])
    _strings(value["stages"], STAGES)
    _require(isinstance(value["also"], list))
    for related in value["also"]:
        _keys(related, {"category", "description"})
        _text(related["category"])
        _require(related["category"] in CATEGORY_LAYERS)
        _text(related["description"])


def report(value: Any, trace_id: str, *, maximum: int = 128) -> None:
    """Validate native v5 shape and accounting without applying classification policy.

    The workspace boundary already checks finite JSON, aggregate size and selected
    raw/media capability. This validator neither executes models nor asserts quote
    entailment, complete capture, task success or real provider cost from counters.
    """
    _keys(
        value,
        {
            "schema_version",
            "taxonomy_version",
            "trace_id",
            "tier",
            "task_outcome",
            "findings",
            "coverage",
            "efficiency",
            "llm_calls",
            "gates",
        },
        {"location_semantics"},
    )
    _require(
        value["schema_version"] == REPORT_VERSION
        and value["taxonomy_version"] == TAXONOMY_VERSION
    )
    _require(value["trace_id"] == trace_id)
    _require(
        isinstance(value["tier"], str)
        and value["tier"] in {"full", "trunk", "trunk+3a", "baseline"}
    )
    if "location_semantics" in value:
        _require(
            isinstance(value["location_semantics"], str)
            and value["location_semantics"]
            in {"source_recorded", "trail_evaluation_convention"}
        )
    _keys(value["task_outcome"], {"value", "reason"})
    _require(
        isinstance(value["task_outcome"]["value"], str)
        and value["task_outcome"]["value"] in {"correct", "incorrect", "unknown"}
    )
    _text(value["task_outcome"]["reason"])
    recorded = value["llm_calls"]
    calls(recorded, maximum=maximum)
    ledger = value["coverage"]
    _keys(
        ledger,
        {
            "stages",
            "unchecked_categories",
            "failed_calls",
            "malformed_outputs",
            "evidence_gaps",
            "notes",
            "rejected_by_check",
            "uncertain_evidence",
        },
        {"delivery"},
    )
    _strings(ledger["stages"], STAGES)
    _strings(ledger["unchecked_categories"], CATEGORY_LAYERS)
    for name in ("failed_calls", "evidence_gaps", "notes"):
        _strings(ledger[name])
    _counters(ledger["malformed_outputs"], stages=True)
    _count(ledger["rejected_by_check"])
    _count(ledger["uncertain_evidence"])
    if "delivery" in ledger:
        coverage(ledger["delivery"], calls=recorded)
    efficiency = value["efficiency"]
    counts = {
        "events",
        "events_clipped_in_review",
        "model_calls",
        "failed_calls",
        "prompt_tokens",
        "prompt_cache_hit_tokens",
        "completion_tokens",
        "latency_ms",
    }
    _keys(efficiency, counts | {"calls_by_stage"})
    for name in counts:
        _count(efficiency[name])
    _require(efficiency["events_clipped_in_review"] <= efficiency["events"])
    _require(efficiency["model_calls"] == len(recorded))
    for name in (
        "prompt_tokens",
        "prompt_cache_hit_tokens",
        "completion_tokens",
        "latency_ms",
    ):
        _require(efficiency[name] == sum(call[name] for call in recorded))
    _require(efficiency["failed_calls"] == sum(not call["ok"] for call in recorded))
    _counters(efficiency["calls_by_stage"], stages=True)
    _require(
        efficiency["calls_by_stage"]
        == dict(Counter(call["stage"] for call in recorded))
    )
    gates = value["gates"]
    _keys(
        gates,
        {
            "quotes_checked",
            "quotes_exact",
            "quotes_whitespace",
            "quotes_failed",
            "quote_pass_rate",
            "dropped",
        },
    )
    for name in (
        "quotes_checked",
        "quotes_exact",
        "quotes_whitespace",
        "quotes_failed",
    ):
        _count(gates[name])
    _require(
        gates["quotes_checked"]
        == gates["quotes_exact"] + gates["quotes_whitespace"] + gates["quotes_failed"]
    )
    checked, rate = gates["quotes_checked"], gates["quote_pass_rate"]
    if checked:
        _require(
            type(rate) in {int, float}
            and math.isfinite(rate)
            and abs(
                rate - (gates["quotes_exact"] + gates["quotes_whitespace"]) / checked
            )
            < 1e-9
        )
    else:
        _require(rate is None)
    _counters(gates["dropped"])
    _require(isinstance(value["findings"], list))
    seen = set()
    for finding in value["findings"]:
        _finding(finding, seen)


def review_payload(
    value: Any, *, trace_id: str | None = None, limits: dict | None = None
) -> None:
    """Validate the native payload independently of legacy v4 receipt/coverage rules.

    Receipt identity, digest and privacy authorization remain with trajectory_wire.
    A stopped execution may have admitted calls but must never fabricate a report.
    The execution hash is server semantic identity, not a value guessed from a
    client transport ID or a model version. Original source remains immutable.
    """
    required = {
        "trace_id",
        "requirements_sha256",
        "case_id",
        "agent_version",
        "review_engine",
        "execution_sha256",
        "review_status",
        "reason",
        "attempts",
        "coverage",
        "report",
        "process_labels",
        "judge_version",
    }
    _keys(value, required, {"content_privacy", "review_scope"})
    _require(value["review_engine"] == "kuma.l1.v1")
    for key in ("requirements_sha256", "execution_sha256", "judge_version"):
        _require(
            isinstance(value[key], str)
            and re.fullmatch(r"[0-9a-f]{64}", value[key]) is not None
        )
    _require(
        isinstance(value["trace_id"], str)
        and re.fullmatch(r"[0-9a-f]{64}\.traces\.[0-9a-f]{64}", value["trace_id"])
        is not None
    )
    if trace_id is not None:
        _require(value["trace_id"] == trace_id)
    if "content_privacy" in value:
        _require(value["content_privacy"] == "raw")
    for key in ("case_id", "agent_version"):
        if value[key] is not None:
            _text(value[key])
    calls(value["attempts"])
    coverage(value["coverage"], calls=value["attempts"], limits=limits)
    media = "media_omission" in value["coverage"]
    _require(("review_scope" in value) == media)
    if media:
        _require(value["review_scope"] == "text_and_structure")
    _require(
        isinstance(value["review_status"], str)
        and value["review_status"] in {"completed", "stopped"}
    )
    if value["review_status"] == "completed":
        _require(value["reason"] is None)
        report(
            value["report"],
            value["trace_id"],
            maximum=value["coverage"]["limits"]["decisions"],
        )
        _require(value["report"].get("location_semantics") == "source_recorded")
        _require(value["report"]["coverage"].get("delivery") == value["coverage"])
        remaining = list(value["attempts"])
        for call in value["report"]["llm_calls"]:
            _require(call in remaining)
            remaining.remove(call)
    else:
        _require(
            value["report"] is None
            and isinstance(value["reason"], str)
            and value["reason"]
            in {
                "review_call_limit",
                "review_timeout",
                "review_input_limit",
                "unsupported_inline_media",
                "no_reviewable_text",
                "media_projection_limit",
                "media_scan_limit",
                "media_projection_unsafe",
                "model_unavailable",
                "model_timeout",
            }
        )
    if value["process_labels"] is not None:
        _require(value["review_status"] == "completed")
        labels(value["process_labels"], CATEGORY_LAYERS, report=value["report"])
