"""Exact matches only. An unknown instrumentor/version keeps KUMA's base mapping."""

from __future__ import annotations

from .base import MappingStrategy


class MappingRegistry:
    """Choose a stateless strategy per span, independently of the outer framework."""

    def __init__(self) -> None:
        self._rules: dict[tuple[str, str, str], MappingStrategy] = {}
        self._projection_scopes: dict[str, set[tuple[str, str]]] = {}

    def project_operations(self, framework: str, scope: str, version: str) -> None:
        """Opt a scope into operation mapping before content extraction."""
        self._projection_scopes.setdefault(framework, set()).add((scope, version))

    def projection_scopes(self, framework: str) -> frozenset[tuple[str, str]]:
        return frozenset(self._projection_scopes.get(framework, ()))

    def register(
        self, scope: str, version: str, operation: str, strategy: MappingStrategy
    ) -> None:
        key = (scope, version, operation)
        if not all(isinstance(v, str) and v.strip() == v and v for v in key):
            raise ValueError("Expected a scope, version and operation")
        if not callable(strategy) or key in self._rules:
            raise ValueError("Invalid or duplicate capture mapping")
        self._rules[key] = strategy

    def resolve(
        self, scope: str, version: str, operation: str
    ) -> MappingStrategy | None:
        return self._rules.get((scope, version, operation))
