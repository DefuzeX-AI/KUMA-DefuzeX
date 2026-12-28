"""A Capture session owns its tool catalog, including dynamic registrations."""

from threading import RLock

from ....errors import ConfigurationError
from .base import ToolKey
from .resolver import resolve


class ToolRegistry:
    def __init__(self, tools=()):
        self._lock = RLock()
        self._index = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool):
        keys = [
            ToolKey(tool.agent_scope, tool.namespace, name)
            for name in (tool.name, *tool.aliases)
        ]
        with self._lock:
            if len(set(keys)) != len(keys) or any(key in self._index for key in keys):
                raise ConfigurationError(
                    "Duplicate tool name or alias in the same scope"
                )
            self._index.update(dict.fromkeys(keys, tool))

    def resolve(self, name, *, agent_scope=None, namespace=None):
        with self._lock:
            return resolve(self._index, name, agent_scope, namespace)
