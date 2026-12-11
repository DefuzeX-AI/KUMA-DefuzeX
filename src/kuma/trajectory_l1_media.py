"""Native media disclosure addresses original sources, not normalized review views."""

import re

from .trajectory_l1_coverage import _count, _require


def omission(value: dict) -> None:
    """Close original-source omission metadata without claiming source-byte verification.

    Normalized views cannot authenticate original slice lengths or total retained
    characters. Core owns that check. The SDK checks bounds, order and truthful
    non-completeness flags, never decodes, fetches or interprets media content.
    """
    _require(
        isinstance(value, dict)
        and set(value)
        == {
            "schema_version",
            "scope",
            "reason",
            "omissions",
            "reviewable_characters",
            "reviewable_delivery_complete",
            "media_understanding",
        }
    )
    _require(value["schema_version"] == "kuma.media_omission.v1")
    _require(value["scope"] == "text_and_structure")
    _require(value["reason"] == "unsupported_media_content")
    _require(value["reviewable_delivery_complete"] is False)
    _require(value["media_understanding"] == "not_performed")
    _count(value["reviewable_characters"])
    entries = value["omissions"]
    _require(isinstance(entries, list) and 1 <= len(entries) <= 1024)
    previous, previous_end = (-1, -1), 0
    for item in entries:
        _require(
            isinstance(item, dict)
            and set(item)
            == {"evidence_id", "offset", "end", "media_kind", "utf8_bytes", "sha256"}
        )
        identity = item["evidence_id"]
        _require(isinstance(identity, str))
        if identity in {"task", "tool-catalog"}:
            rank = 0 if identity == "task" else 1
        else:
            _require(re.fullmatch(r"event-(0|[1-9][0-9]*)", identity) is not None)
            rank = int(identity[6:]) + 2
        for key in ("offset", "end", "utf8_bytes"):
            _count(item[key], 8388608)
        start, end = item["offset"], item["end"]
        _require(start < end and end - start <= item["utf8_bytes"] <= 4 * (end - start))
        _require((rank, start) > previous)
        _require(previous[0] != rank or start >= previous_end)
        previous, previous_end = (rank, start), end
        _require(
            isinstance(item["media_kind"], str)
            and item["media_kind"] in {"image", "audio", "video", "binary"}
        )
        _require(
            isinstance(item["sha256"], str)
            and re.fullmatch(r"[0-9a-f]{64}", item["sha256"]) is not None
        )
