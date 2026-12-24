"""Owned-only pinned GenAI handler policy; never mutate process configuration."""

import os

from opentelemetry.util.genai.handler import TelemetryHandler
from opentelemetry.util.genai.types import ContentCapturingMode


class OwnedTelemetryHandler(TelemetryHandler):
    """Preserve explicit upstream content choices, otherwise retain span bodies."""

    def __init__(self, **kwargs):
        """Configure this new handler only; external hooks and exporters are untouched."""
        super().__init__(**kwargs)
        if "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT" not in os.environ:
            self._content_capturing_mode = ContentCapturingMode.SPAN_ONLY
            self._capture_content = True
