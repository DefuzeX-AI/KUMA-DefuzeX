"""Identity-free, bounded span accounting for explicitly opted-in observation."""

from __future__ import annotations

import copy
import math
from collections import deque
from dataclasses import replace
from typing import Any

from ..capture_privacy import redact_capture_json
from .trace import _capture_summary, _span_priority, _topology_closed
from .trace_mapping import SpanMappingError, json_size, map_span
from .trace_model_content import model_source_keys

MAX_OBSERVATION_BYTES = 5 * 1024 * 1024


def presentation_start(span, previous):
    """Tolerate datetime truncation and epoch-float rounding for presentation."""
    start = span["start_time_unix_nano"]
    if previous is not None:
        prior, scope = previous
        # A datetime can lose <1 us. Converting to float seconds and then
        # nanoseconds adds at most half a ULP at each rounding plus int truncation.
        rounding = (math.ulp(prior / 1e9) * 1e9 + math.ulp(prior)) / 2
        if 0 < prior - start < 1001 + rounding and scope != span["scope"]["name"]:
            return prior
    return start


def _redact_observed_span(mapped: dict[str, Any]) -> tuple[dict[str, Any], set[str]]:
    """Sanitize observation-only known PII before the buffer retains any body.

    The shared Run mapper remains unchanged. Preserve span identity, source
    linkage and existing omission states; retained model/tool bodies that change
    receive their already-supported redacted status and reason. Other changed
    metadata records the existing attribute-filtered gap. The caller enforces
    final byte limits and capture completeness. No original provider span is edited.
    """
    safe, changed = redact_capture_json(mapped)
    reasons: set[str] = set()
    if not changed:
        return safe, reasons
    for direction, field in safe.get("model_content", {}).items():
        if (
            direction in {"input", "output"}
            and field != mapped["model_content"][direction]
            and field["status"] in {"present", "redacted"}
        ):
            field["status"] = "redacted"
            reasons.add("trace_model_content_redacted")
    for field, key in (
        ("arguments", "gen_ai.tool.call.arguments"),
        ("result", "gen_ai.tool.call.result"),
    ):
        if (
            key in safe["attributes"]
            and safe["attributes"][key] != mapped["attributes"][key]
        ):
            safe["tool_content_status"][field] = "redacted"
            reasons.add("trace_tool_content_redacted")
    metadata = {
        key: value
        for key, value in safe.items()
        if key not in {"model_content", "tool_content_status"}
    }
    original = {
        key: value
        for key, value in mapped.items()
        if key not in {"model_content", "tool_content_status"}
    }
    if metadata != original:
        reasons.add("trace_attribute_filtered")
    return safe, reasons


class ObservationBuffer:
    """Own normalized telemetry only; the session serializes access with its lock.

    Reuse Trace mapping, sampling priority, topology and summary contracts without
    constructing a Run, Case or synthetic execution identity. Raw span objects
    are never retained. Counters are capped at the existing wire maximum.
    """

    def __init__(
        self,
        limits: Any,
        *,
        redact_sensitive: bool = True,
    ) -> None:
        """Initialize empty capture bounded by validated TraceEvidenceLimits.

        Args:
            redact_sensitive: Strict bool, default True. False explicitly retains original
                bounded content for this operation only; existing redaction cannot be undone.
        """
        self.limits = replace(
            limits, max_total_bytes=min(limits.max_total_bytes, MAX_OBSERVATION_BYTES)
        )
        self.redact_sensitive = redact_sensitive
        self.spans: list[dict[str, Any]] = []
        self.observed = 0
        self.fields = 0
        self.reasons: set[str] = set()
        self.truncated = False
        # Running compact-JSON size of ``self.spans`` so that each span end costs
        # one span serialization instead of re-serializing the whole buffer.
        self._sizes: dict[tuple[str, str], int] = {}
        self._span_bytes = 0
        self.completed_start = None
        self._presentation: dict[tuple[str, str], int] = {}
        self.boundary_lost = False

    def _refresh(self, span: dict[str, Any]) -> None:
        """Update only one mutated span's cached canonical size."""
        key = self._identity(span)
        size = json_size(span)
        self._span_bytes += size - self._sizes[key]
        self._sizes[key] = size

    def _candidates(self) -> list:
        """Measure each optional field once per pressure event, largest first.

        Compare whole model/tool bodies with repeated state rather than sacrifice
        many small messages for one large result. Identity, usage and error span
        metadata remain; no fragment is presented as a complete body.
        """
        candidates = []
        for span in self.spans:
            attrs = span["attributes"]
            protected = model_source_keys(attrs) if "model_content" in span else set()
            for key, value in attrs.items():
                if (
                    key in protected
                    or key.startswith(
                        ("gen_ai.usage.", "llm.token_count.", "gen_ai.token.usage.")
                    )
                    or key
                    in {
                        "gen_ai.operation.name",
                        "gen_ai.request.model",
                        "gen_ai.response.model",
                        "llm.model_name",
                        "openinference.span.kind",
                        "gen_ai.tool.name",
                        "gen_ai.tool.type",
                        "gen_ai.tool.call.id",
                        "gen_ai.tool.call.arguments",
                        "gen_ai.tool.call.result",
                    }
                ):
                    continue
                candidates.append((json_size({key: value}), span, "state", key))
            for direction in ("input", "output"):
                field = span.get("model_content", {}).get(direction, {})
                if field.get("status") in {"present", "redacted"}:
                    candidates.append((json_size(field), span, "model", direction))
            for direction in ("arguments", "result"):
                key = "gen_ai.tool.call." + direction
                if key in attrs:
                    candidates.append(
                        (json_size({key: attrs[key]}), span, "tool", direction)
                    )
        return sorted(candidates, key=lambda item: item[0], reverse=True)

    def _identity(self, span: dict[str, Any]) -> tuple[str, str]:
        """Return the actual trace/span coordinate used by the byte cache."""
        return span["trace_id"], span["span_id"]

    def _content_size(self) -> int:
        """Return ``json_size(self.spans)`` from the cached per-span sizes."""
        return 2 + self._span_bytes + max(0, len(self.spans) - 1)

    def loss(self, reason: str, *, count: int = 0) -> None:
        """Record unavailable spans and a stable mapper/lifecycle reason."""
        self.observed = min(999_999_999, self.observed + count)
        self.reasons.add(reason)
        self.boundary_lost |= reason in {
            "trace_model_content_size_limit",
            "trace_tool_content_size_limit",
        }
        self.truncated = True

    def add(self, span: Any, *, completed_before_start=None) -> None:
        """Map one actual ended span; failures never retain provider error text.

        Called inside the session lock. Raw local mapping keeps bounded richer span
        attributes; classic/protected, resource and event contracts stay unchanged.
        Sampling favors actual boundaries. Byte pressure omits whole largest
        state/model/tool fields before dropping calls, without touching Run policy.
        """
        self.observed = min(999_999_999, self.observed + 1)
        try:
            mapped, drops, truncated, reasons = map_span(
                span,
                self.limits,
                redact_sensitive=self.redact_sensitive,
                rich_capture=not self.redact_sensitive,
            )
            mapped, privacy_reasons = (
                _redact_observed_span(mapped)
                if self.redact_sensitive
                else (mapped, set())
            )
            reasons.update(privacy_reasons)
        except SpanMappingError as error:
            self.loss(error.reason)
            return
        except Exception:
            self.loss("trace_serialization_failed")
            return
        self.fields = min(999_999_999, self.fields + drops)
        self.reasons.update(reasons)
        self.boundary_lost |= bool(
            reasons
            & {"trace_model_content_size_limit", "trace_tool_content_size_limit"}
        )
        self.truncated |= truncated
        identity = (mapped["trace_id"], mapped["span_id"])
        if identity in self._sizes:
            self.loss("trace_span_duplicate")
            return
        self.spans.append(mapped)
        # Only already-ended work can constrain a subsequent registration.
        # Concurrent callbacks can finish in either order.
        self._presentation[identity] = presentation_start(
            mapped, completed_before_start
        )
        start = mapped["start_time_unix_nano"]
        if self.completed_start is None or start >= self.completed_start[0]:
            self.completed_start = (start, mapped["scope"]["name"])
        self._sizes[identity] = size = json_size(mapped)
        self._span_bytes += size
        if len(self.spans) > min(self.limits.max_spans, 10_000):
            self._remove_low_priority()
            self.loss("trace_span_limit")
            self.reasons.add("trace_span_sampled")
        self._fit(self.limits.max_total_bytes)

    def _remove_low_priority(self) -> None:
        """Remove non-boundaries before calls, then use existing topology rank."""
        parents = {s["parent_span_id"] for s in self.spans}
        worst = max(
            self.spans,
            key=lambda span: (
                not ("model_content" in span or "tool_content_status" in span),
                _span_priority(span, parents),
            ),
        )
        self.boundary_lost |= "model_content" in worst or "tool_content_status" in worst
        self.spans.remove(worst)
        self._presentation.pop(self._identity(worst), None)
        self._span_bytes -= self._sizes.pop(self._identity(worst))

    def _fit(self, budget: int) -> None:
        """Fit a pressure event with one candidate scan, retaining cached sizes."""
        if self._content_size() <= budget:
            return
        measured = self._candidates()
        state = deque(c for c in measured if c[2] == "state")
        bodies = deque(c for c in measured if c[2] != "state")
        # Shed state first only when it can actually make room. Otherwise one
        # large body is preferable to scanning away every small metadata field.
        state_bytes = sum(c[0] - 2 for c in state)
        while self._content_size() > budget:
            if state and (not bodies or state_bytes >= self._content_size() - budget):
                candidate = state.popleft()
                state_bytes -= candidate[0] - 2
            elif bodies:
                candidate = bodies.popleft()
            else:
                candidate = None
            if candidate:
                self._omit(candidate)
                continue
            self._remove_low_priority()
            self.loss("trace_byte_limit")

    def _omit(self, candidate: tuple) -> None:
        """Omit one complete detached field and its aliases with exact loss counts."""
        _, span, kind, direction = candidate
        if kind == "state":
            if direction not in span["attributes"]:
                return
            del span["attributes"][direction]
            aliases = set()
            self.loss("trace_attribute_filtered")
        elif kind == "model":
            span["model_content"][direction] = {"status": "size_limit"}
            aliases = model_source_keys(span["attributes"])
            self.loss("trace_model_content_size_limit")
        else:
            key = "gen_ai.tool.call." + direction
            del span["attributes"][key]
            span["tool_content_status"][direction] = "size_limit"
            aliases = {
                "input.value" if direction == "arguments" else "output.value"
            } & span["attributes"].keys()
            self.loss("trace_tool_content_size_limit")
        for key in aliases:
            del span["attributes"][key]
        if aliases:
            self.fields = min(999_999_999, self.fields + len(aliases))
            self.loss("trace_attribute_filtered")
        self.fields = min(999_999_999, self.fields + 1)
        self._refresh(span)

    def finish(self, metadata: dict[str, Any]) -> dict[str, Any]:
        """Close topology and bound the entire export, including JSON overhead.

        The caller has already stopped registration. Return detached plain JSON;
        no network, flush, persistence or fake evaluation is performed. Empty
        capture is explicitly unavailable rather than proof of no tool activity.
        """
        if not self.spans:
            self.reasons.add("trace_capture_failed")
        while True:
            closed, lost = _topology_closed(self.spans)
            self.spans = list(closed)
            if lost:
                self.loss("trace_topology_partial")
            result = self._export(metadata)
            shell = dict(result, spans=[])
            if json_size(shell) - 2 + self._content_size() <= min(
                MAX_OBSERVATION_BYTES, self.limits.max_total_bytes
            ):
                return copy.deepcopy(result)
            self._fit(self.limits.max_total_bytes - (json_size(shell) - 2))

    def _export(self, metadata: dict[str, Any]) -> dict[str, Any]:
        """Build the shared capture accounting around identity-free metadata."""
        reasons = sorted(self.reasons)
        dropped = min(999_999_999, self.observed - len(self.spans) + self.fields)
        degraded = bool(reasons or dropped or self.truncated)
        return {
            **metadata,
            **({"content_privacy": "raw"} if not self.redact_sensitive else {}),
            "spans": sorted(
                self.spans,
                key=lambda s: self._presentation.get(
                    self._identity(s), s["start_time_unix_nano"]
                ),
            ),
            "capture_status": (
                ("partial" if self.spans else "failed") if degraded else "complete"
            ),
            "capture_summary": _capture_summary(
                observed_spans=self.observed,
                retained_spans=len(self.spans),
                dropped_attribute_events=self.fields,
                topology_complete="trace_topology_partial" not in reasons,
                observed_logs=0,
                retained_logs=0,
                dropped_log_fields=0,
            ),
            "reasons": reasons,
            "dropped_count": dropped,
            "truncated": self.truncated,
        }
