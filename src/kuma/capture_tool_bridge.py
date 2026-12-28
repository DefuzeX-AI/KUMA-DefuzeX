"""Identify an exact decorated callable dispatched by an owned framework hook.

Do not deduplicate spans by names, overlapping times or equal payloads. Only
the supported direct callable dispatch boundary can establish dual recording.
"""

from contextvars import ContextVar

from .evidence.observation_otel import ACTIVE_OBSERVATION

_DIRECT = ContextVar("kuma_direct_tool_dispatch", default=None)
_INSTALLED = set()


def _owned_span(run_manager):
    """Resolve the real active span from an installed owned callback's run identity."""
    from .capture_instrumentation import _OWNED

    run_id = getattr(run_manager, "run_id", None)
    if run_id is None:
        return None
    for key in ("langchain", "genai:langchain"):
        owned = _OWNED.get(key)
        if owned is None or not owned[1].is_instrumented_by_opentelemetry:
            continue
        if key == "langchain":
            span = owned[1]._tracer.get_span(run_id)
        else:
            manager = owned[1]._callback_handler._invocation_manager
            span = getattr(manager.get_invocation(run_id), "span", None)
        if span is not None:
            return span
    return None


def _direct_record(function, run_manager):
    """Bind only a decorated exact callable and an observed live tool span."""
    session = ACTIVE_OBSERVATION.get()
    if session is None or not getattr(function, "__kuma_tool__", False):
        return None
    try:
        span = _owned_span(run_manager)
        ctx = span.get_span_context()
        key = (ctx.trace_id, ctx.span_id)
        with session._lock:
            if session._state == "active" and key in session._pending:
                return session, function, key
    except Exception:
        return None  # Unverified association never suppresses a recording.
    return None


def consume_direct_dispatch(session, function):
    """Suppress only the one proven duplicate; nested/repeated executions still record."""
    marker = _DIRECT.get()
    if marker is None or marker[0] is not session or marker[1] is not function:
        return False
    with session._lock:
        if marker[2] not in session._pending:
            return False
    _DIRECT.set(None)
    return True


def _sync_dispatch(wrapped, instance, args, kwargs):
    """Scope exact synchronous callable ownership to the real framework dispatch."""
    token = _DIRECT.set(_direct_record(instance.func, kwargs.get("run_manager")))
    try:
        return wrapped(*args, **kwargs)
    finally:
        _DIRECT.reset(token)


async def _async_dispatch(wrapped, instance, args, kwargs):
    """Keep the same proof across the actual async callable invocation."""
    token = _DIRECT.set(_direct_record(instance.coroutine, kwargs.get("run_manager")))
    try:
        return await wrapped(*args, **kwargs)
    finally:
        _DIRECT.reset(token)


def attach_owned_tool_bridge():
    """Install owned optional direct dispatch hooks once under the setup lock.

    The framework's standard Tool and StructuredTool methods invoke their exact
    declared callable once. Unknown/custom dispatch boundaries are not guessed.
    An absent optional module is harmless; no hook is installed in existing mode.
    """
    try:
        from langchain_core.tools import StructuredTool, Tool
        from wrapt import wrap_function_wrapper
    except ImportError:
        return
    for cls in (Tool, StructuredTool):
        for name, wrapper in (("_run", _sync_dispatch), ("_arun", _async_dispatch)):
            key = (cls, name)
            if key not in _INSTALLED:
                wrap_function_wrapper(cls.__module__, f"{cls.__name__}.{name}", wrapper)
                _INSTALLED.add(key)
