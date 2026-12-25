"""Forward only KUMA recording state on ordinary Agent thread-pool submissions."""

import concurrent.futures as futures
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
from threading import RLock
from types import FunctionType, MethodType
from weakref import ref

from ._tool import _PARENT
from .capture_block import CAPTURE_BLOCKED
from .capture_tool_bridge import _DIRECT
from .evidence.observation_otel import ACTIVE_OBSERVATION

_LOCK = RLock()
_users = 0
_installed = None
_INTERPRETER_POOL = getattr(futures, "InterpreterPoolExecutor", ())


def _run(owner, session, blocked, parent, direct, fn, args, kwargs):
    """Restore worker-local bindings even on exceptions and stale submissions."""
    from ._agent import _ACTIVE_AGENT

    bindings = (
        (_ACTIVE_AGENT, owner),
        (ACTIVE_OBSERVATION, session),
        (CAPTURE_BLOCKED, blocked or CAPTURE_BLOCKED.get()),
        (_PARENT, parent),
        (_DIRECT, direct),
    )
    tokens = [(var, var.set(value)) for var, value in bindings]
    try:
        return fn(*args, **kwargs)
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


def _wrap(original):
    """Keep external calls untouched; bind the submitting invocation, never a global session."""

    @wraps(original)
    def submit(pool, fn, /, *args, **kwargs):
        from ._agent import _ACTIVE_AGENT

        owner = _ACTIVE_AGENT.get()
        session = ACTIVE_OBSERVATION.get()
        if (
            owner is None
            or session is None
            or owner.session is not session
            or session._state != "active"
            or isinstance(pool, _INTERPRETER_POOL)
        ):
            return original(pool, fn, *args, **kwargs)
        blocked = CAPTURE_BLOCKED.get()
        future = original(
            pool,
            _run,
            owner,
            session,
            blocked,
            _PARENT.get(),
            _DIRECT.get(),
            fn,
            args,
            kwargs,
        )
        if (
            not blocked
            and type(fn) in (FunctionType, MethodType)
            and getattr(fn, "__kuma_tool__", False)
        ):
            with session._lock:
                owner.pending_tools.add(future)

            reference = ref(owner)

            def done(completed):
                invocation = reference()
                if invocation is None:
                    return
                with invocation.session._lock:
                    invocation.pending_tools.discard(completed)

            future.add_done_callback(done)
        return future

    return submit


def enter():
    """Install for overlapping Agent windows only, preserving prior wrappers."""
    global _users, _installed
    with _LOCK:
        if not _users:
            _installed = _wrap(ThreadPoolExecutor.submit)
            ThreadPoolExecutor.submit = _installed
        _users += 1


def leave():
    """Restore only our own hook; never overwrite another library's replacement."""
    global _users, _installed
    with _LOCK:
        _users -= 1
        if not _users:
            if ThreadPoolExecutor.submit is _installed:
                ThreadPoolExecutor.submit = _installed.__wrapped__
            _installed = None
