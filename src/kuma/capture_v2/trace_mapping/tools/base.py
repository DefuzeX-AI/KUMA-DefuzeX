"""A name may be shared by different agents and tool servers."""

from typing import NamedTuple


class ToolKey(NamedTuple):
    agent_scope: str | None
    namespace: str | None
    name: str
