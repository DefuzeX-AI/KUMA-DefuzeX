"""Render SDK-owned instructions and bounded finding coordinates only."""

import json
import re
from importlib.resources import files

from ...._trace_check import FIXES
from ...._version import __version__
from ...instrumentation.adapter import list_adapters
from ..contracts.manifest import MANIFEST
from ..contracts.mapping import MAPPING
from ..contracts.tools import TOOLS

_CAPTURE = {
    "capture_gap",
    "capture_atif_rejected",
    "model_input_missing",
    "events_uninterpreted",
}


def _template(name, schema=None):
    text = files(__package__).joinpath(name + ".md").read_text(encoding="utf-8").strip()
    if schema is not None:
        text += "\n\n" + json.dumps(schema, ensure_ascii=True, separators=(",", ":"))
    return text


def build_prompt(findings=None):
    """None requests first-time setup. Unrelated failures produce no prompt."""
    sections = [_template("init", MANIFEST), "KUMA SDK " + __version__]
    if findings is not None:
        sections.append(
            "## Repair the runtime boundary\nKeep the failing recording unchanged. Fix instrumentation at the missing boundary and rerun fresh challenges, never rewrite the exported answer."
        )
        selected = {}
        for item in findings:
            code = item["code"]
            if code in FIXES and (
                code in _CAPTURE or code.startswith(("tool_", "reply_"))
            ):
                location = item["location"]
                selected.setdefault(code, _safe_location(location))
        if not selected:
            return None
        sections.append(
            "## Local preflight findings\n"
            + "\n".join(
                f"- {code} at {loc} — {FIXES[code]}" for code, loc in selected.items()
            )
        )
    sections.extend(
        [
            "## Registered GenAI adapters\n"
            "`from kuma.capture_v2.instrumentation.adapter import list_adapters`. "
            "list_adapters() returns framework names and covered boundaries. "
            "These registrations do not guarantee installed dependencies.\n"
            + json.dumps(list_adapters(), sort_keys=True),
            _template("instrumentation"),
            _template("tools", TOOLS),
            _template("mapping", MAPPING),
            _template("verification"),
        ]
    )
    return "\n\n".join(sections)


def _safe_location(location):
    """Include only SDK coordinates, never caller keys or values."""
    if (
        not isinstance(location, str)
        or len(location) > 240
        or not location.startswith("/")
    ):
        return "/"
    known = {
        "events",
        "observation",
        "spans",
        "model_content",
        "input",
        "output",
        "steps",
        "tool_calls",
        "tool_content_status",
        "arguments",
        "result",
        "results",
        "attributes",
        "status",
        "capture_summary",
        "message",
        "extra",
        "kuma_capture",
        "observation_metadata",
        "source_span",
        "tool_call_id",
    }
    return (
        location
        if all(
            part in known or re.fullmatch(r"[0-9]{1,7}", part)
            for part in location[1:].split("/")
        )
        else "/"
    )
