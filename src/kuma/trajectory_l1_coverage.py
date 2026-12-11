"""Strict L1 normalized-view delivery and budget validation, never full-capture certification."""

from __future__ import annotations

from typing import Any

LIMIT_BOUNDS = {
    "decisions": (1, 128),
    "seconds": (1, 600),
    "source_bytes": (1024, 4194304),
    "outbound_bytes": (1024, 8388608),
    "concurrency": (1, 4),
}

DEFAULT_LIMITS = {
    "decisions": 64,
    "seconds": 600,
    "source_bytes": 4194304,
    "outbound_bytes": 8388608,
    "concurrency": 4,
}


def _require(condition: bool) -> None:
    """Reject contradictory public data without echoing report or source values."""
    if not condition:
        raise ValueError("Invalid L1 review response")


def _count(value: Any, maximum: int = 2**63 - 1) -> None:
    """Require a strict nonnegative bounded integer, never a bool or float count."""
    _require(type(value) is int and 0 <= value <= maximum)


def _view(value: Any) -> bool:
    """Check canonical Unicode-range union, exact complement and complete flag.

    Adjacent delivered intervals must already be merged. No source string is
    fetched, reconstructed or rewritten; character offsets are not byte offsets.
    """
    _require(
        isinstance(value, dict)
        and set(value)
        == {"characters", "delivered_ranges", "uncovered_ranges", "fully_delivered"}
    )
    size = value["characters"]
    _count(size)
    intervals = value["delivered_ranges"]
    _require(isinstance(intervals, list))
    cursor, previous_end, complement = 0, None, []
    for interval in intervals:
        _require(isinstance(interval, list) and len(interval) == 2)
        start, end = interval
        _require(type(start) is int and type(end) is int and 0 <= start < end <= size)
        _require(previous_end is None or start > previous_end)
        if cursor < start:
            complement.append([cursor, start])
        cursor = previous_end = end
    if cursor < size:
        complement.append([cursor, size])
    missing = value["uncovered_ranges"]
    _require(isinstance(missing, list))
    for interval in missing:
        _require(
            isinstance(interval, list)
            and len(interval) == 2
            and all(type(v) is int for v in interval)
        )
    _require(missing == complement)
    _require(
        type(value["fully_delivered"]) is bool
        and value["fully_delivered"] == (not complement)
    )
    return value["fully_delivered"]


def coverage(
    value: Any, *, calls: list | None = None, limits: dict | None = None
) -> None:
    """Validate exact L1 coverage and aggregate budget arithmetic.

    The caller supplies an already finite, size-bounded JSON graph. Raises only
    ValueError for a public contract mismatch; outer workspace validation maps
    that to a safe ProviderError. Legacy v4 coverage does not call this branch.
    """
    _require(
        isinstance(value, dict)
        and set(value) - {"media_omission"}
        == {
            "schema_version",
            "views",
            "view_delivery_complete",
            "privacy_projected_windows",
            "source_delivery_complete",
            "scope",
            "capture_completeness_certified",
            "semantic_recall_certified",
            "delivery_is_attention",
            "calls_admitted",
            "outbound_body_bytes",
            "peak_model_concurrency",
            "limits",
        }
    )
    _require(
        value["schema_version"] == "kuma.l1_coverage.v1"
        and value["scope"] == "normalized_source_views"
    )
    if "media_omission" in value:
        # Keep the original-source validator separate from normalized view ranges.
        from .trajectory_l1_media import omission

        omission(value["media_omission"])
    for flag in (
        "source_delivery_complete",
        "capture_completeness_certified",
        "semantic_recall_certified",
        "delivery_is_attention",
    ):
        _require(value[flag] is False)
    expected = limits
    limits = value["limits"]
    _require(isinstance(limits, dict) and set(limits) == set(LIMIT_BOUNDS))
    for key, (low, high) in LIMIT_BOUNDS.items():
        _require(type(limits[key]) is int and low <= limits[key] <= high)
    _count(value["calls_admitted"], limits["decisions"])
    if expected is not None:
        _require(limits == {**DEFAULT_LIMITS, **expected})
    if calls is not None:
        _require(len(calls) <= value["calls_admitted"])
    _count(value["outbound_body_bytes"], limits["outbound_bytes"])
    _count(value["peak_model_concurrency"], limits["concurrency"])
    _count(value["privacy_projected_windows"], value["calls_admitted"])
    _require(value["peak_model_concurrency"] <= value["calls_admitted"])
    _require(not value["calls_admitted"] or value["peak_model_concurrency"] > 0)
    views = value["views"]
    _require(isinstance(views, dict))
    complete = []
    for identity, record in views.items():
        _require(isinstance(identity, str) and bool(identity))
        complete.append(_view(record))
    _require(
        type(value["view_delivery_complete"]) is bool
        and value["view_delivery_complete"] == (bool(views) and all(complete))
    )
