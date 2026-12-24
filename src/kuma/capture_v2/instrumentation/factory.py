"""Explicit lazy GenAI adapters. No plugin imports during SDK startup."""

from __future__ import annotations

from collections.abc import Callable

from ...errors import ConfigurationError
from .base import InstrumentationAdapter

AdapterBuilder = Callable[[], InstrumentationAdapter]


class InstrumentationFactory:
    """Register builders during setup. Never cache installed hooks or providers."""

    def __init__(self) -> None:
        self._builders: dict[str, AdapterBuilder] = {}

    def register(self, framework: str, builder: AdapterBuilder) -> None:
        if (
            not isinstance(framework, str)
            or not framework.strip()
            or framework != framework.strip()
            or framework == "existing"
        ):
            raise ValueError("Expected a framework name for a GenAI adapter")
        if framework in self._builders:
            raise ValueError("Framework already registered")
        if not callable(builder):
            raise TypeError("Expected an adapter builder")
        self._builders[framework] = builder

    def supports(self, framework: str) -> bool:
        return framework in self._builders

    def frameworks(self) -> tuple[str, ...]:
        return tuple(sorted(self._builders))

    def create(self, framework: str) -> InstrumentationAdapter:
        builder = self._builders.get(framework)
        if builder is None:
            raise ConfigurationError(
                "Choose a GenAI framework from " + ", ".join(self.frameworks())
            )
        return builder()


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
DEFAULT_FACTORY.register("openai_agents", _openai_agents)
DEFAULT_FACTORY.register("google_adk", _google_adk)
DEFAULT_FACTORY.register("langchain", _langchain)
DEFAULT_FACTORY.register("langgraph", _langchain)
DEFAULT_FACTORY.register("openai", _openai)
DEFAULT_FACTORY.register("anthropic", _anthropic)
