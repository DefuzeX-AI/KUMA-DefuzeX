"""Small contracts for optional GenAI hooks. Importing this module needs no OTel."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from types import ModuleType
from typing import Any, Protocol

from ...capture_backend import check_genai_configuration


class Instrumentor(Protocol):
    @property
    def is_instrumented_by_opentelemetry(self) -> bool: ...

    def instrument(self, **kwargs: Any) -> None: ...


@dataclass(frozen=True, slots=True)
class InstrumentationAdapter:
    """A family shares one hook even when selected through different frameworks.

    Probe the upstream singleton first. The caller owns the lock, provider and
    installation. Only a new KUMA-owned hook needs our pinned configuration.
    """

    family: str
    upstream: ModuleType
    external_type: type[Instrumentor]
    owned_type: type[Instrumentor]
    model_framework: str | None = None
    check_native: Callable[[Any], None] | None = None

    def check_available(self) -> None:
        if self.check_native is None:
            check_genai_configuration(self.upstream)

    def create_instrumentor(self) -> Instrumentor:
        self.check_available()
        return self.owned_type()
