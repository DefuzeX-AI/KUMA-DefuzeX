"""Finite richer span bodies for local/raw workspace capture, not classic telemetry."""

from __future__ import annotations

import json
import math
from typing import Any

from .repository.tool_capabilities import _plain_json

BODY_KEYS = frozenset(
    {
        "input",
        "input.value",
        "output",
        "output.value",
        "metadata",
        "gen_ai.completion",
        "gen_ai.input.messages",
        "gen_ai.output.messages",
        "gen_ai.prompt",
        "gen_ai.tool.call.arguments",
        "gen_ai.tool.call.result",
        "gen_ai.tool.definitions",
        "gen_ai.system_instructions",
    }
)
BODY_PREFIXES = (
    "gen_ai.completion.",
    "gen_ai.prompt.",
    "llm.input_messages.",
    "llm.output_messages.",
)
BODY_BYTES = 4 * 1024 * 1024


def body_key(key: str) -> bool:
    """Classify only the frozen body keys; this does not infer execution or privacy."""
    return (
        key in BODY_KEYS or key.startswith(BODY_PREFIXES) or ".message.content" in key
    )


def valid_key(key: Any) -> bool:
    """Require a nonempty bounded UTF-8 schema key without echoing it."""
    if type(key) is not str or not 1 <= len(key) <= 256:
        return False
    try:
        key.encode("utf-8")
    except UnicodeError:
        return False
    return True


def body_value(value: Any) -> Any:
    """Detach whole depth-bounded finite JSON under the frozen ASCII canonical cap.

    Unlike tool normalization this does not decode a string as JSON: a body string
    is an observed value. No prefix is returned on size failure. No I/O or scan.
    """
    plain = _plain_json(value)
    encoded = json.dumps(
        plain, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    if len(encoded) > BODY_BYTES:
        raise ValueError("capture body exceeds limit")
    return plain


def ordinary_value(value: Any) -> bool:
    """Validate the existing scalar/short scalar-array shape without new ingress text caps."""
    if isinstance(value, (list, tuple)):
        return len(value) <= 16 and all(
            not isinstance(v, (list, tuple)) and ordinary_value(v) for v in value
        )
    if value is None or type(value) is bool:
        return True
    if type(value) is int:
        return -(2**63) <= value < 2**63
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is str:
        try:
            value.encode("utf-8")
        except UnicodeError:
            return False
        return True
    return False
