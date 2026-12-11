"""Validate native source addresses without fetching or reconstructing source content."""

from __future__ import annotations

import re
from typing import Any

from .trajectory_l1_coverage import _count, _require

QUOTE_METADATA = frozenset(
    {"source_locations", "source_locations_omitted", "source_location_status"}
)


def _text(value: Any) -> None:
    """Require a recorded JSON string, including explicitly empty source pointers."""
    _require(isinstance(value, str))


def _digest(value: Any) -> None:
    """Check a declared SHA-256 address, not its unavailable original source bytes."""
    _require(
        isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None
    )


def _pointer(value: Any) -> None:
    """Accept only RFC6901 root or slash-prefixed pointers with valid tilde escapes."""
    _text(value)
    _require(not value or value.startswith("/"))
    _require(re.search(r"~(?![01])", value) is None)


def source(value: Any) -> None:
    """Close an adapter-supplied finding address; do not infer execution or causality."""
    _require(isinstance(value, dict))
    required = {"evidence_id", "source_file"}
    optional = {
        "event_index",
        "turn_number",
        "turn_id",
        "source_pointer",
        "trajectory_id",
        "trajectory_id_origin",
        "parent_trajectory_id",
        "atif_step_id",
        "turn_origin",
    }
    _require(required <= set(value) <= required | optional)
    for key in required:
        _text(value[key])
    if "event_index" in value:
        _require({"turn_number", "turn_id"} <= set(value))
        _count(value["event_index"])
        if value["turn_number"] is not None:
            _count(value["turn_number"])
            _require(value["turn_number"] >= 1)
        if value["turn_id"] is not None:
            _text(value["turn_id"])
    else:
        _require(set(value) == required)
    for key in ("trajectory_id", "parent_trajectory_id", "turn_origin"):
        if key in value:
            _text(value[key])
    if "source_pointer" in value:
        _pointer(value["source_pointer"])
    if "trajectory_id_origin" in value:
        _require(value["trajectory_id_origin"] == "source_pointer_sha256")
    if "atif_step_id" in value:
        _count(value["atif_step_id"])
        _require(value["atif_step_id"] >= 1)


def _location(value: Any) -> None:
    """Check an exact decoded-value or packet-text Unicode address and its coordinate tag."""
    required = {
        "evidence_id",
        "source_file",
        "event_index",
        "source_pointer",
        "trajectory_id",
        "field_pointer",
        "coordinate_space",
        "offset_unit",
        "start",
        "end",
        "sha256",
    }
    _require(isinstance(value, dict))
    packet = value.get("coordinate_space") == "packet_source_text"
    _require(set(value) == required | ({"source_text_sha256"} if packet else set()))
    _require(value["coordinate_space"] in {"decoded_json_value", "packet_source_text"})
    _require(value["offset_unit"] == "unicode_codepoints")
    for key in ("evidence_id", "source_file"):
        _text(value[key])
    for key in ("source_pointer", "trajectory_id"):
        if value[key] is not None:
            _pointer(value[key]) if key == "source_pointer" else _text(value[key])
    if value["event_index"] is not None:
        _count(value["event_index"])
    _pointer(value["field_pointer"])
    _count(value["start"])
    _count(value["end"])
    _require(value["end"] > value["start"])
    _digest(value["sha256"])
    if packet:
        _require(value["field_pointer"] == "")
        _digest(value["source_text_sha256"])


def quote_metadata(value: dict) -> None:
    """Validate the all-or-none bounded address list and explicit ambiguity/omission counts."""
    present = set(value) & QUOTE_METADATA
    if not present:
        return
    _require(present == QUOTE_METADATA)
    locations = value["source_locations"]
    _require(isinstance(locations, list) and len(locations) <= 16)
    omitted = value["source_locations_omitted"]
    _count(omitted)
    _require(not omitted or len(locations) == 16)
    total = len(locations) + omitted
    expected = "exact" if total == 1 else "ambiguous" if total else "unlocated"
    _require(value["source_location_status"] == expected)
    for item in locations:
        _location(item)
