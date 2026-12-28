"""Explicit lazy GenAI adapters. No plugin imports during SDK startup."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ...errors import ConfigurationError
from .base import InstrumentationAdapter

AdapterBuilder = Callable[[], InstrumentationAdapter]


@dataclass(frozen=True, slots=True)
class _AdapterRegistration:
    builder: AdapterBuilder
    capabilities: tuple[str, ...]


class InstrumentationFactory:
    """Register builders during setup. Never cache installed hooks or providers."""

    def __init__(self) -> None:
        self._adapters: dict[str, _AdapterRegistration] = {}

    def register(
        self,
        framework: str,
        builder: AdapterBuilder,
        *,
        capabilities: tuple[str, ...] = (),
    ) -> None:
        """Declare covered execution boundaries without importing the adapter."""
        if (
            not isinstance(framework, str)
            or not framework.strip()
            or framework != framework.strip()
            or framework == "existing"
        ):
            raise ValueError("Expected a framework name for a GenAI adapter")
        if framework in self._adapters:
            raise ValueError("Framework already registered")
        if not callable(builder):
            raise TypeError("Expected an adapter builder")
        if any(
            key not in ("agent", "model", "tool", "workflow") for key in capabilities
        ):
            raise ValueError("Unsupported instrumentation boundary")
        self._adapters[framework] = _AdapterRegistration(
            builder, tuple(sorted(set(capabilities)))
        )

    def supports(self, framework: str) -> bool:
        return framework in self._adapters

    def frameworks(self) -> tuple[str, ...]:
        return tuple(sorted(self._adapters))

    def capabilities(self, framework: str) -> tuple[str, ...]:
        """An unregistered framework reserves no execution boundaries."""
        adapter = self._adapters.get(framework)
        return adapter.capabilities if adapter else ()

    def create(self, framework: str) -> InstrumentationAdapter:
        adapter = self._adapters.get(framework)
        if adapter is None:
            raise ConfigurationError(
                "Choose a GenAI framework from " + ", ".join(self.frameworks())
            )
        return adapter.builder()


def _langchain() -> InstrumentationAdapter:
    from .adapter.langchain import ADAPTER

    return ADAPTER


def _openai() -> InstrumentationAdapter:
    from .adapter.openai import ADAPTER

    return ADAPTER


def _anthropic() -> InstrumentationAdapter:
    from .adapter.anthropic import ADAPTER

    return ADAPTER


def _openai_agents() -> InstrumentationAdapter:
    from .adapter.openai_agents import ADAPTER

    return ADAPTER


def _google_adk() -> InstrumentationAdapter:
    from .adapter.google_adk import ADAPTER

    return ADAPTER


DEFAULT_FACTORY = InstrumentationFactory()
_AGENT = ("agent", "model", "tool")
_GRAPH = (*_AGENT, "workflow")
DEFAULT_FACTORY.register("openai_agents", _openai_agents, capabilities=_AGENT)
DEFAULT_FACTORY.register("google_adk", _google_adk, capabilities=_AGENT)
DEFAULT_FACTORY.register("langchain", _langchain, capabilities=_GRAPH)
DEFAULT_FACTORY.register("langgraph", _langchain, capabilities=_GRAPH)
DEFAULT_FACTORY.register("openai", _openai, capabilities=("model",))
DEFAULT_FACTORY.register("anthropic", _anthropic, capabilities=("model",))
