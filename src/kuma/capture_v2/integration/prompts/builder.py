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
_LOCATION = re.compile(r"/[a-zA-Z0-9_/.-]{0,240}")


def _template(name, schema=None):
    text = files(__package__).joinpath(name + ".md").read_text(encoding="utf-8").strip()
    if schema is not None:
        text += "\n\n" + json.dumps(schema, ensure_ascii=True, separators=(",", ":"))
    return text


def build_prompt(findings=None):
    """None requests first-time setup. Unrelated failures produce no prompt."""
    sections = [_template("init", MANIFEST), "KUMA SDK " + __version__]
    if findings is not None:
        selected = {}
        for item in findings:
            code = item["code"]
            if code in FIXES and (
                code in _CAPTURE or code.startswith(("tool_", "reply_"))
            ):
                location = item["location"]
                selected.setdefault(
                    code, location if _LOCATION.fullmatch(location) else "/"
                )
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
