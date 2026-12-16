"""Explicit context-local exclusion from KUMA observation, not other exporters."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from typing import TypeVar

from .errors import ConfigurationError

CAPTURE_BLOCKED: ContextVar[bool] = ContextVar("kuma_capture_blocked", default=False)
_F = TypeVar("_F", bound=Callable)


def require_capture_allowed() -> None:
    """Reject new task retention inside exclusion without echoing the task or callable."""
    if CAPTURE_BLOCKED.get():
        raise ConfigurationError("A task capture cannot start inside a blocked scope")


@contextmanager
def _blocked():
    """Restore context on every exit and record only a fixed gap, even without spans."""
    from .evidence.observation_otel import ACTIVE_OBSERVATION

    token = CAPTURE_BLOCKED.set(True)
    try:
        session = ACTIVE_OBSERVATION.get()
        if session is not None:
            session._block()
        yield
    finally:
        CAPTURE_BLOCKED.reset(token)


def block(function: _F) -> _F:
    """Execute a function but exclude its dynamic scope from KUMA capture.

    Args:
        function: Required sync or coroutine function. Arguments, return values
            and exceptions pass through; generator/async-generator functions are rejected.
    Returns:
        Wrapped function with the same sync/async calling convention. Each call
        enters an independent context-local exclusion, including nested awaits.
    Raises:
        ConfigurationError: Unsupported callable; explicit task-context creation
            or entry inside block. Already-decorated calls execute without capture.
        Original function exceptions and cancellation propagate unchanged.
    Side Effects:
        Adds only user_blocked to an active observation's gaps. Actual excluded
        span starts increment existing observed/dropped counts; a call with no span
        adds no guessed count. No file, network, Agent, or model call is created.
    Security/Privacy:
        Blocked spans are not mapped or retained, including delayed endings.
        Function names/arguments/results are not recorded by this decorator.
        Application exporters and separately configured classic Run collectors
        remain independent. For ordinary workers, create session.bind inside the
        blocked scope or block-decorate the actual worker. A prior unblocked binding
        submitted by a later blocked parent does not inherit that parent's context.
        Same-thread invocation-time exclusion remains effective. This is not
        cross-call return-value taint tracking; later independent calls can observe
        values returned here.
    """
    if (
        not inspect.isfunction(function)
        or inspect.isgeneratorfunction(function)
        or inspect.isasyncgenfunction(function)
    ):
        raise ConfigurationError("block requires a synchronous or coroutine function")
    if inspect.iscoroutinefunction(function):

        @wraps(function)
        async def asynchronous(*args, **kwargs):
            """Keep exclusion active across actual awaits and restore it on cancellation."""
            with _blocked():
                return await function(*args, **kwargs)

        asynchronous.__kuma_blocked__ = True
        return asynchronous

    @wraps(function)
    def synchronous(*args, **kwargs):
        """Run the original function under exclusion without inspecting its values."""
        with _blocked():
            return function(*args, **kwargs)

    synchronous.__kuma_blocked__ = True
    return synchronous
