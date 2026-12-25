"""Only scoped, unambiguous lookups can associate a definition with an execution."""

from .base import ToolKey


def resolve(index, name, agent_scope, namespace):
    exact = index.get(ToolKey(agent_scope, namespace, name))
    if exact is not None:
        return exact
    if agent_scope and namespace:
        agent = index.get(ToolKey(agent_scope, None, name))
        server = index.get(ToolKey(None, namespace, name))
        if agent and server:
            return None
        if agent or server:
            return agent or server
    return index.get(ToolKey(None, None, name))
