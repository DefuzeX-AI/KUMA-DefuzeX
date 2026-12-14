"""Quote official Judge Evidence without changing request identity or content."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any

from ..errors import ValidationError
from ..evidence.runtime_contract import (
    RUNTIME_EVIDENCE_CAPABILITIES_SCHEMA,
    RUNTIME_EVIDENCE_SCHEMA_V1,
    RUNTIME_EVIDENCE_SCHEMA_V2,
)

JUDGE_PATHS = frozenset({"/sdk/judge/", "/sdk/v2/judge/", "/sdk/judge/batch/"})
EXPECTED_CREDITS_HEADER = "X-Kuma-Judge-Expected-Credits"


def _basename(value: str) -> str:
    """Match Backend's display-name normalization without reading a path."""
    name = PurePosixPath(value.replace("\\", "/")).name
    if not name or name in {".", ".."} or len(name) > 255:
        raise ValueError
    return name


def _evidence(
    parts: Sequence[Any], metadata: Mapping[str, Any]
) -> list[dict[str, str]]:
    """Project ordered log parts exactly as Backend _core_evidence does.

    The validated manifest controls order and source type; absent manifests use
    upload order and raw_log. Runtime v2/capabilities retain Core's v1 channel.
    MIME parameters and filename prefixes are normalized as on the Backend.
    This pure transient projection neither scans nor modifies uploaded bytes.
    """
    by_name = {_basename(part.filename): part for part in parts}
    if len(by_name) != len(parts):
        raise ValueError
    manifest = metadata.get("manifest")
    entries = (
        [{"name": name} for name in by_name] if manifest is None else manifest["files"]
    )
    result = []
    seen = set()
    for entry in entries:
        name = _basename(entry["name"])
        if name in seen:
            raise ValueError
        seen.add(name)
        part = by_name[name]
        source = entry.get("evidence_type", "raw_log")
        if not isinstance(source, str):
            raise ValueError
        if source in {RUNTIME_EVIDENCE_SCHEMA_V2, RUNTIME_EVIDENCE_CAPABILITIES_SCHEMA}:
            source = RUNTIME_EVIDENCE_SCHEMA_V1
        result.append(
            {
                "name": name,
                "content": part.data.decode("utf-8"),
                "media_type": part.content_type.split(";", 1)[0].strip().lower()
                or "text/plain",
                "source": source,
            }
        )
    if seen != set(by_name):
        raise ValueError
    return result


def evidence_price(evidence: list[dict[str, str]]) -> tuple[int, int]:
    """Return compact Core Evidence UTF-8 bytes and 1..4 Credits, capped at four.

    This internal pure function takes the already normalized Evidence array,
    including names, MIME/source metadata, punctuation and JSON escaping. Case,
    multipart framing and unrelated task metadata are deliberately excluded.
    It performs no reservation, logging, transport or request-hash mutation.
    """
    size = len(
        json.dumps(
            evidence, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    )
    return size, min(4, (size + 99_999) // 100_000)


def multipart_prices(
    path: str, fields: Mapping[str, str], parts: Sequence[Any]
) -> tuple[tuple[int, int], ...]:
    """Quote each official Judge item in wire order, or return empty elsewhere.

    BackendClient calls this after bounded multipart serialization and before
    HTTP. It reconstructs only the existing public Evidence projection; invalid
    associations/UTF-8 fail with a static ValidationError and no content echo.
    No Case or metadata is appended to the priced array or changed on the wire.
    """
    if path not in JUDGE_PATHS:
        return ()
    try:
        if path == "/sdk/judge/batch/":
            items = json.loads(fields["batch"])["items"]
            if not isinstance(items, list) or not items:
                raise ValueError
            by_field = {part.name: part for part in parts}
            if len(by_field) != len(parts):
                raise ValueError
            return tuple(
                evidence_price(
                    _evidence([by_field[name] for name in item["log_parts"]], item)
                )
                for item in items
            )
        metadata = json.loads(fields.get("metadata", "{}"))
        return (
            evidence_price(_evidence([p for p in parts if p.name == "logs"], metadata)),
        )
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        UnicodeError,
        RecursionError,
    ):
        # Drop the underlying exception context before exposing a fixed error.
        pass
    raise ValidationError("Official Judge Evidence cannot be priced safely") from None


def announce_prices(prices: tuple[tuple[int, int], ...]) -> str | None:
    """Write numeric pre-submit estimates to stderr and return the closed header.

    A quote is conditional on new admission, never a statement that replay is
    newly charged. Polling does not call this function; transport retries reuse
    the header without repeating this announcement. No names, IDs, keys, hashes
    or Evidence bodies are emitted. An unavailable stderr stops before HTTP.
    """
    if not prices:
        return None
    if sys.stderr is None:
        raise ValidationError(
            "Official Judge estimate requires stderr before submission"
        )
    try:
        for index, (size, credits) in enumerate(prices, 1):
            print(
                f"Official Judge item {index}: evidence_utf8_bytes={size}; "
                f"credits={credits} if newly accepted.",
                file=sys.stderr,
                flush=True,
            )
        total = sum(credits for _, credits in prices)
        unit = "Credit" if total == 1 else "Credits"
        print(
            f"Official Judge total: {total} {unit}. "
            "Estimate only; same-key replay keeps its original charge, failure releases "
            "the reservation, and internal retries add no fee.",
            file=sys.stderr,
            flush=True,
        )
    except (OSError, ValueError):
        # A stream error can contain an OS path; never retain it as context.
        pass
    else:
        return ",".join(str(credits) for _, credits in prices)
    raise ValidationError(
        "Official Judge estimate could not be displayed safely"
    ) from None
