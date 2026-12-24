"""Local Python tool observations, routed through the session privacy pipeline."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from contextvars import ContextVar
from functools import wraps
from types import SimpleNamespace
from typing import Any, ParamSpec, TypeVar, cast

from ._json_values import canonical_text
from .capture_block import CAPTURE_BLOCKED
from .evidence.observation_otel import ACTIVE_OBSERVATION
from .evidence.runtime_contract import RUNTIME_AGENT_OUTPUT_MAX_BYTES as LIMIT
from .evidence.trace_tool_content import _TOO_LARGE
from .repository.tool_capabilities import _plain_json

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
    if isinstance(member, staticmethod):
        return False
    # Follow common method wrappers such as lru_cache without calling descriptors.
    for _ in range(16):
        if member is wrapper:
            return True
        member = inspect.getattr_static(member, "__wrapped__", None)
        if member is None:
            return False
    return False


def _project(values: dict, losses: set[str]) -> Any:
    """Omit unsupported parameters individually, preserving the aggregate byte limit."""
    # Keep arguments atomic: never remove entries inside a business object.
    cleaned = {}
    total = 2
    for key, value in values.items():
        try:
            if type(value) is tuple:
                value = list(value)
            if type(value) is str and len(value) > LIMIT:
                losses.add("size_limit")
                continue
            item = _plain_json(value, depth=1)
            size = len(canonical_text({key: item}, ascii=True)) - 2
            if size + 2 > LIMIT:
                losses.add("size_limit")
                continue
            canonical_text(item, ascii=False).encode("utf-8")
            total += size + int(bool(cleaned))
            if total > LIMIT:
                losses.add("size_limit")
                return _TOO_LARGE
            cleaned[key] = item
        except Exception:
            losses.add("invalid")
    if not cleaned and losses:
        return _TOO_LARGE if "size_limit" in losses else _INVALID
    return cleaned


def _bind(
    wrapper: Callable, signature: inspect.Signature, args: tuple, kwargs: dict
) -> dict:
    """Resolve defaults, variadic parameters and method binding."""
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
    return values


def _snapshot(
    wrapper: Callable,
    signature: inspect.Signature,
    args: tuple,
    kwargs: dict,
    session: Any,
) -> Any:
    """Detach actual inputs before the tool can mutate them."""
    try:
        values = _bind(wrapper, signature, args, kwargs)
        losses = set()
        for key, param in signature.parameters.items():
            if param.kind == inspect.Parameter.VAR_KEYWORD and values[key]:
                values[key] = _project(values[key], losses)
                if values[key] is _INVALID or values[key] is _TOO_LARGE:
                    del values[key]
        cleaned = _project(values, losses)
        if losses and type(cleaned) is dict:
            with session._lock:
                if session._state == "active":
                    for loss in losses:
                        session._buffer.loss("trace_tool_content_" + loss)
        return cleaned
    except Exception:
        # The standard mapper reports invalid content without invoking repr.
        return _INVALID


def _parent(session: Any) -> Any:
    """Link only to a span registered in the same active observation."""
    outer = _PARENT.get()
    if outer and outer[0] is session:
        return outer[1]
    if session._processor is not None:
        with suppress(Exception):
            from opentelemetry.trace import get_current_span

            ctx = get_current_span().get_span_context()
            with session._lock:
                if ctx.is_valid and (ctx.trace_id, ctx.span_id) in session._pending:
                    return ctx
    return None


# A framework adapter binds only the exact callable it is dispatching.
# Matching the current pending span also excludes other observations and runs.
_FRAMEWORK_CALL: ContextVar[tuple[Callable, Any, str] | None] = ContextVar(
    "kuma_framework_tool_call", default=None
)


def _resolve_tool_call_id(wrapper: Callable, parent: Any) -> tuple[str, bool]:
    """Return the call ID and whether the active framework span already owns it."""
    dispatch = _FRAMEWORK_CALL.get()
    if dispatch is not None:
        function, span_context, call_id = dispatch
        if function is wrapper and parent == span_context:
            # Consume once. A recursive invocation is a new execution.
            _FRAMEWORK_CALL.set(None)
            return call_id, True
    return uuid.uuid4().hex, False


def _start(
    wrapper: Callable, signature: inspect.Signature, args: tuple, kwargs: dict
) -> Any:
    """Start one observation before executing the function, without exporting data."""
    session = ACTIVE_OBSERVATION.get()
    if session is None or session._state != "active":
        return None
    if CAPTURE_BLOCKED.get():
        session._block()
        return None
    name = wrapper.__name__
    parent = _parent(session)
    call_id, already_recorded = _resolve_tool_call_id(wrapper, parent)
    if already_recorded:
        return None
    context = SimpleNamespace(
        trace_id=parent.trace_id if parent else uuid.uuid4().int,
        span_id=uuid.uuid4().int >> 64 or 1,
    )
    attributes = {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": name,
        "gen_ai.tool.call.id": call_id,
    }
    content = os.environ.get(
        "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "SPAN_ONLY"
    ).strip().upper() in {"SPAN_ONLY", "SPAN_AND_EVENT"}
    if content:
        attributes["gen_ai.tool.call.arguments"] = _snapshot(
            wrapper, signature, args, kwargs, session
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
    return session, span, content, time.monotonic_ns()


def _finish(record: tuple, ok: bool, value: Any = None) -> None:
    """Retain a final value only on actual success."""
    session, span, content, started = record
    span.end_time = span.start_time + time.monotonic_ns() - started
    span.status = SimpleNamespace(
        status_code=SimpleNamespace(name="OK" if ok else "ERROR")
    )
    if ok and content:
        # Encode literal text so JSON-looking strings keep their Python type.
        if type(value) is str:
            value = _TOO_LARGE if len(value) > LIMIT else json.dumps(value)
        span.attributes["gen_ai.tool.call.result"] = value
    session._end(span)


async def _wait(record: tuple, awaitable: Any) -> Any:
    """Bind parentage in the awaiting task, including cancellation and failure."""
    token = _PARENT.set((record[0], record[1].context))
    try:
        value = await awaitable
    except BaseException:
        _finish(record, False)
        raise
    finally:
        _PARENT.reset(token)
    _finish(record, True, value)
    return value


def _future_done(record: tuple, future: asyncio.Future) -> None:
    """Observe completion while keeping the original Future and cancellation API."""
    if future.cancelled():
        _finish(record, False)
        return
    try:
        value = future.result()
    except BaseException:
        _finish(record, False)
    else:
        _finish(record, True, value)


def _complete(record: tuple, value: _R) -> _R:
    """Defer asynchronous outcomes without turning a Future into a coroutine."""
    if issubclass(type(value), asyncio.Future):
        if value.done():
            _future_done(record, value)
        else:
            session = record[0]

            def done(future):
                with session._lock:
                    if session._tool_futures.pop(done, None) is not None:
                        _future_done(record, future)

            with session._lock:
                if session._state == "active":
                    session._tool_futures[done] = value
                    value.add_done_callback(done)
    elif inspect.isawaitable(value):
        return cast(_R, _wait(record, value))
    else:
        _finish(record, True, value)
    return value


def tool(function: Callable[_P, _R]) -> Callable[_P, _R]:
    """Record a synchronous or async Python tool inside capture or observe.

    Args:
        function: Python function or method. Decorate the underlying function.

    Returns:
        A wrapper preserving synchronous values and propagating exceptions.
        Await deferred results inside the session. Asyncio Futures retain identity.
        Other awaitables are wrapped to record the outcome at completion.

    Raises:
        TypeError: Generator tools require explicit recording after consumption.
        ValueError: The function has no inspectable signature.

    Side Effects:
        Reuses a matched framework dispatch. Otherwise records one local tool
        span per invocation. No upload or provider setup. Outside a session
        only the function runs.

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
            record = _start(asynchronous, signature, args, kwargs)
            if record is None:
                return await function(*args, **kwargs)
            try:
                pending = function(*args, **kwargs)
            except BaseException:
                _finish(record, False)
                raise
            return await _wait(record, pending)

        asynchronous.__kuma_tool__ = True
        return cast(Callable[_P, _R], asynchronous)

    @wraps(function)
    def synchronous(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        record = _start(synchronous, signature, args, kwargs)
        if record is None:
            return function(*args, **kwargs)
        token = _PARENT.set((record[0], record[1].context))
        try:
            value = function(*args, **kwargs)
        except BaseException:
            _finish(record, False)
            raise
        finally:
            _PARENT.reset(token)
        return _complete(record, value)

    synchronous.__kuma_tool__ = True
    return synchronous
