"""Local Python tool observations, routed through the session privacy pipeline."""

from __future__ import annotations

import inspect
import json
import os
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from types import SimpleNamespace
from typing import Any, ParamSpec, TypeVar, cast

from .capture_block import CAPTURE_BLOCKED
from .evidence.observation_otel import ACTIVE_OBSERVATION
from .trajectory_events import _event

_P = ParamSpec("_P")
_R = TypeVar("_R")
_PARENT: ContextVar[tuple[Any, SimpleNamespace] | None] = ContextVar(
    "kuma_tool_parent", default=None
)
_INVALID = object()


def _receiver(wrapper: Callable, value: Any) -> bool:
    """Identify actual methods without invoking descriptors or reading instance data."""
    owner = value if isinstance(value, type) else type(value)
    member = inspect.getattr_static(owner, wrapper.__name__, None)
    if isinstance(member, classmethod):
        return member.__func__ is wrapper
    return member is wrapper


def _snapshot(
    wrapper: Callable, signature: inspect.Signature, args: tuple, kwargs: dict
) -> Any:
    """Detach actual inputs before the tool can mutate them."""
    try:
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        values = bound.arguments
        for index, (name, param) in enumerate(signature.parameters.items()):
            if param.kind == inspect.Parameter.VAR_POSITIONAL:
                items = values[name]
                if index == 0 and items and _receiver(wrapper, items[0]):
                    items = items[1:]
                values[name] = list(items)
            elif (
                index == 0
                and param.kind
                in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                )
                and _receiver(wrapper, values[name])
            ):
                del values[name]
        return _event(values)
    except Exception:
        # The standard mapper reports invalid content without invoking repr.
        return _INVALID


@contextmanager
def _record(
    wrapper: Callable, signature: inspect.Signature, args: tuple, kwargs: dict
) -> Iterator[list]:
    """Pair one registered start with its own completion even on cancellation."""
    session = ACTIVE_OBSERVATION.get()
    result: list[Any] = []
    if session is None or session._state != "active" or CAPTURE_BLOCKED.get():
        if session is not None and CAPTURE_BLOCKED.get():
            session._block()
        yield result
        return
    name = wrapper.__name__
    outer = _PARENT.get()
    parent = outer[1] if outer and outer[0] is session else None
    context = SimpleNamespace(
        trace_id=parent.trace_id if parent else uuid.uuid4().int,
        span_id=uuid.uuid4().int >> 64 or 1,
    )
    attributes = {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": name,
        "gen_ai.tool.call.id": uuid.uuid4().hex,
    }
    content = os.environ.get(
        "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "SPAN_ONLY"
    ).strip().upper() in {"SPAN_ONLY", "SPAN_AND_EVENT"}
    if content:
        attributes["gen_ai.tool.call.arguments"] = _snapshot(
            wrapper, signature, args, kwargs
        )
    span = SimpleNamespace(
        context=context,
        parent=parent,
        name=name,
        kind=SimpleNamespace(name="INTERNAL"),
        instrumentation_scope=SimpleNamespace(name="kuma.tool", version=""),
        resource=SimpleNamespace(attributes={}),
        events=(),
        links=(),
        attributes=attributes,
        start_time=time.time_ns(),
    )
    session._start(span)
    token = _PARENT.set((session, context))
    started = time.monotonic_ns()
    try:
        yield result
    finally:
        _PARENT.reset(token)
        span.end_time = span.start_time + time.monotonic_ns() - started
        span.status = SimpleNamespace(
            status_code=SimpleNamespace(name="OK" if result else "ERROR")
        )
        if content and result:
            value = result[0]
            # The mapper parses JSON wire strings. Preserve literal JSON-looking text.
            attributes["gen_ai.tool.call.result"] = (
                json.dumps(value) if type(value) is str else value
            )
        session._end(span)


def tool(function: Callable[_P, _R]) -> Callable[_P, _R]:
    """Record a synchronous or async Python tool inside capture or observe.

    Args:
        function: Python function or method. Decorate the underlying function.

    Returns:
        A wrapper preserving the return value and propagating exceptions.

    Raises:
        TypeError: Generator tools require explicit recording after consumption.
        ValueError: The function has no inspectable signature.

    Side Effects:
        Records one local tool span per invocation in an active session. No upload
        or provider setup. Outside a session only the function runs.

    Security/Privacy:
        Arguments including defaults and successful results use the session
        privacy policy. Use block to exclude a call. Exception text is omitted.
    """
    if inspect.isgeneratorfunction(function) or inspect.isasyncgenfunction(function):
        raise TypeError("Record streaming tools explicitly after consumption")
    if getattr(function, "__kuma_blocked__", False) or getattr(
        function, "__kuma_tool__", False
    ):
        return function
    signature = inspect.signature(function)
    if inspect.iscoroutinefunction(function):

        @wraps(function)
        async def asynchronous(*args: _P.args, **kwargs: _P.kwargs) -> Any:
            with _record(asynchronous, signature, args, kwargs) as result:
                value = await function(*args, **kwargs)
                result.append(value)
                return value

        asynchronous.__kuma_tool__ = True
        return cast(Callable[_P, _R], asynchronous)

    @wraps(function)
    def synchronous(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        with _record(synchronous, signature, args, kwargs) as result:
            value = function(*args, **kwargs)
            result.append(value)
            return value

    synchronous.__kuma_tool__ = True
    return synchronous
