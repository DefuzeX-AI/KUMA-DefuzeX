"""Opt-in ordinary Agent function boundary over existing local observation hooks."""

from __future__ import annotations

import importlib.util
import inspect
import sys
import uuid
import warnings
from contextlib import suppress
from contextvars import ContextVar
from copy import deepcopy
from functools import wraps
from typing import Any

from . import _agent_threads
from ._version import __version__
from .agent_trace import AGENT_EVENTS_SCHEMA, agent_events_to_atif
from .capture_block import CAPTURE_BLOCKED
from .capture_instrumentation import capture_instrumentation
from .errors import ConfigurationError, ValidationError
from .observation import observe
from .trajectory_events import _event, turn_finished
from .trajectory_privacy import RawContentWarning, warned_substep

_ACTIVE_AGENT = ContextVar("kuma_active_agent_owner", default=None)


def _warn(message):
    """Report only fixed safe guidance, even under warnings-as-errors policies."""
    with suppress(Exception):
        warnings.warn(message, RuntimeWarning, stacklevel=3)


def _input(signature, parameter, args, kwargs):
    """Resolve only an explicitly bound user argument, without guessing among values."""
    try:
        bound = signature.bind(*args, **kwargs).arguments
    except TypeError:
        return None
    if parameter is not None or "question" in signature.parameters:
        value = bound.get(parameter or "question")
    else:
        names = [
            name
            for index, name in enumerate(signature.parameters)
            if not (index == 0 and name in {"self", "cls"})
        ]
        value = bound.get(names[0]) if len(names) == 1 else None
    return (
        value if type(value) is str and value.strip() and len(value) <= 12000 else None
    )


def _capture_provider(framework, provider, backend):
    """Select the existing process hook; auto mode never replaces an application provider."""
    if framework != "auto":
        return capture_instrumentation(framework, provider, backend)
    if importlib.util.find_spec("openai") is not None:
        return capture_instrumentation("openai", provider, backend)
    if backend is not None:
        raise ConfigurationError("Install OpenAI and the requested capture extra")
    return capture_instrumentation("existing", provider)


def _capture_extra(framework, backend):
    """Name the existing optional integration extra in safe configuration advice."""
    family = (
        "openai"
        if framework == "auto"
        else "langchain"
        if framework == "langgraph"
        else framework
    )
    if family == "existing":
        return "Configure your existing tracer provider."
    prefix = "capture-" if backend == "openinference" else "capture-genai-"
    family = family.replace("_", "-")
    return f"Install with pip install 'kuma-defuzex[{prefix}{family}]' or use existing wiring."


def _empty(observation):
    """Distinguish a window with no observed activity from actual dropped evidence."""
    return (
        not observation["spans"]
        and observation["capture_summary"]["observed_spans"] == 0
        and observation["dropped_count"] == 0
        and set(observation["reasons"]) <= {"trace_capture_failed"}
    )


class _Invocation:
    """Own one explicit boundary and reuse the existing ObservationSession lifecycle."""

    def __init__(self, identity, question):
        """Initialize a bounded local raw source without writing or uploading anything."""
        self.document = {
            "schema_version": AGENT_EVENTS_SCHEMA,
            "content_privacy": "raw",
            "trajectory_id": "agent:" + uuid.uuid4().hex,
            "agent": deepcopy(identity),
            "events": [],
        }
        self.session = None
        self.token = None
        self.pending_tools = set()
        if question is None:
            self.issue("agent_input_ambiguous")
        else:
            try:
                self.document["events"].append(
                    _event({"event": "user_message", "message": question})
                )
            except ValidationError:
                self.issue("agent_input_ambiguous")

    def issue(self, code):
        """Retain only closed diagnostic categories, never exception details."""
        issues = self.document.setdefault("issues", [])
        if code not in issues:
            issues.append(code)

    def start(self, framework, provider, backend, mask_spans):
        """Attach the optional existing hook and open one owner-context observation."""
        try:
            chosen, integration = _capture_provider(framework, provider, backend)
        except Exception:
            chosen = provider
            integration = {"framework": framework, "status": "unavailable"}
            _warn(
                "KUMA model capture is unavailable. "
                + _capture_extra(framework, backend)
                + " The Agent call continues."
            )
            if framework != "auto" or backend is not None:
                self.issue("agent_instrumentation_unavailable")
        self.document["instrumentation"] = integration
        try:
            with suppress(Exception):
                warnings.warn(
                    "KUMA records original Agent content in local memory; saving it creates plaintext. This is not upload consent.",
                    RawContentWarning,
                    stacklevel=3,
                )
            with warned_substep():
                session = observe(tracer_provider=chosen, mask_spans=mask_spans)
            session._configure_instrumentation(integration)
            session.__enter__()
            self.session = session
        except Exception:
            self.issue("agent_capture_unavailable")
            _warn(
                "KUMA Agent observation could not start; inspect the capture configuration."
            )

    def outcome(self, result, exc_type):
        """Record only a real returned string or an actual failed/aborted execution."""
        if self.session is not None:
            with self.session._lock:
                if any(not future.done() for future in self.pending_tools):
                    self.issue("agent_worker_incomplete")
                self.pending_tools.clear()
        if exc_type is not None:
            if issubclass(exc_type, Exception):
                self.document["events"].append(
                    turn_finished("FAILED", terminal_error_code="agent_error")
                )
            else:
                self.issue("agent_aborted")
            return
        if type(result) is not str or not result.strip():
            self.issue("agent_reply_unsupported")
            return
        try:
            self.document["events"].append(
                _event({"event": "assistant_message", "message": result})
            )
            self.document["events"].append(turn_finished("COMPLETED"))
            if (
                self.session is not None
                and "agent_input_ambiguous" not in self.document.get("issues", [])
            ):
                self.session._agent_boundary_complete = True
        except ValidationError:
            self.issue("agent_reply_unsupported")

    def _export_observation(self):
        """Publish only the finalized, already masked observation; never raw fallback."""
        if self.session is None:
            return
        try:
            with warned_substep():
                observation = self.session.export()
            if not _empty(observation):
                self.document["observation"] = observation
        except Exception:
            self.issue("agent_capture_unavailable")

    def close(self, exc_info):
        """Finish synchronously without letting recording failure replace Agent outcome."""
        if self.session is not None:
            try:
                self.session.__exit__(*exc_info)
            except Exception:
                self.issue("agent_capture_unavailable")
            except BaseException:
                self.issue("agent_aborted")
                if exc_info[0] is None:
                    raise
        self._export_observation()

    async def aclose(self, exc_info):
        """Respect the original async cancellation and existing off-loop mask lifecycle."""
        if self.session is not None:
            try:
                await self.session.__aexit__(*exc_info)
            except Exception:
                self.issue("agent_capture_unavailable")
            except BaseException:
                self.issue("agent_aborted")
                if exc_info[0] is None:
                    raise
        self._export_observation()


def _identity(function, input_parameter, agent_name, agent_version):
    """Validate declaration and return the signature and reported identity."""
    if (
        not inspect.isfunction(function)
        or inspect.isgeneratorfunction(function)
        or inspect.isasyncgenfunction(function)
    ):
        raise ConfigurationError("agent requires a synchronous or coroutine function")
    signature = inspect.signature(function)
    if input_parameter is not None and (
        not isinstance(input_parameter, str)
        or input_parameter not in signature.parameters
    ):
        raise ConfigurationError(
            "input_parameter must name the actual function parameter"
        )
    if (agent_name is None) != (agent_version is None):
        raise ConfigurationError(
            "Declare both agent_name and agent_version, or neither"
        )
    identity = (
        {
            "name": function.__name__,
            "version": __version__,
            "extra": {
                "identity_source": "decorated_function",
                "version_source": "kuma_sdk_recorder",
            },
        }
        if agent_name is None
        else {"name": agent_name, "version": agent_version}
    )
    from .trajectory_atif import _agent_identity_errors

    if _agent_identity_errors(identity):
        raise ConfigurationError(
            "Declare nonblank Agent identity fields of at most 200 characters"
        )
    return signature, identity


class _Recorder:
    """Context-local invocation ownership and last-recording access."""

    def __init__(
        self,
        function,
        signature,
        identity,
        input_parameter,
        framework,
        instrumentation_backend,
        tracer_provider,
        mask_spans,
    ):
        self.function = function
        self.signature = signature
        self.identity = identity
        self.input_parameter = input_parameter
        self.framework = framework
        self.backend = instrumentation_backend
        self.provider = tracer_provider
        self.mask = mask_spans
        self.last = ContextVar("kuma_agent_last_trace", default=None)

    def begin(self, args, kwargs):
        """Isolate each physical invocation; blocked scopes leave no previous recording."""
        self.last.set(None)
        if CAPTURE_BLOCKED.get() or getattr(self.function, "__kuma_blocked__", False):
            return None
        invocation = _Invocation(
            self.identity, _input(self.signature, self.input_parameter, args, kwargs)
        )
        from .evidence.observation_otel import ACTIVE_OBSERVATION

        outer = ACTIVE_OBSERVATION.get()
        owner = _ACTIVE_AGENT.get()
        if outer is not None and outer._state == "active":
            if (
                self.mask is None
                and self.framework in {"auto", "existing"}
                and self.backend is None
                and self.provider is None
            ):
                invocation.document["instrumentation"] = {
                    "framework": "existing",
                    "status": "parent_owned",
                }
                invocation.issue("agent_nested_parent")
                return invocation
            if owner is not None and owner.session is outer:
                owner.issue("agent_nested_capture_gap")
            else:
                with outer._lock:
                    outer._buffer.loss("trace_capture_failed")
        invocation.start(self.framework, self.provider, self.backend, self.mask)
        invocation.token = _ACTIVE_AGENT.set(invocation)
        _agent_threads.enter()
        return invocation

    def publish(self, invocation):
        """Publish only to this calling context; no global history or automatic persistence."""
        try:
            try:
                source = _event(invocation.document)
            except ValidationError:
                invocation.issue("agent_capture_unavailable")
                source = deepcopy(invocation.document)
            self.last.set(source)
            from ._trace_check import _analyze

            try:
                report = _analyze(source, redact_sensitive=False)
                for finding in report["findings"][:5]:
                    _warn(
                        f"KUMA Agent evidence: {finding['code']} {finding['location']} - {finding['fix']}"
                    )
            except Exception:
                _warn(
                    "KUMA Agent evidence could not be checked; inspect the local recording."
                )
        finally:
            if invocation.token is not None:
                _agent_threads.leave()
                _ACTIVE_AGENT.reset(invocation.token)

    def last_trace(self):
        """Return detached local source in the calling context."""
        return deepcopy(self.last.get())

    def last_atif(self, *, redact_sensitive=True):
        """Validate and project the latest local recording."""
        source = self.last_trace()
        if source is None:
            raise ValidationError(
                "No Agent recording is available in this calling context"
            )
        return agent_events_to_atif(source, redact_sensitive=redact_sensitive)


def _wrap_sync(function, recorder):
    """Wrap a synchronous function without changing its execution."""

    @wraps(function)
    def synchronous(*args, **kwargs):
        """Execute exactly once and preserve the return value and original exception."""
        invocation = recorder.begin(args, kwargs)
        if invocation is None:
            return function(*args, **kwargs)
        try:
            result = function(*args, **kwargs)
        except BaseException:
            exc_info = sys.exc_info()
            invocation.outcome(None, exc_info[0])
            try:
                invocation.close(exc_info)
            finally:
                recorder.publish(invocation)
            raise
        invocation.outcome(result, None)
        try:
            invocation.close((None, None, None))
        finally:
            recorder.publish(invocation)
        return result

    return synchronous


def _wrap_async(function, recorder):
    """Wrap an asynchronous function across its actual awaits."""

    @wraps(function)
    async def asynchronous(*args, **kwargs):
        """Own the recording over actual awaits, with original cancellation semantics."""
        invocation = recorder.begin(args, kwargs)
        if invocation is None:
            return await function(*args, **kwargs)
        try:
            result = await function(*args, **kwargs)
        except BaseException:
            exc_info = sys.exc_info()
            invocation.outcome(None, exc_info[0])
            try:
                await invocation.aclose(exc_info)
            finally:
                recorder.publish(invocation)
            raise
        invocation.outcome(result, None)
        try:
            await invocation.aclose((None, None, None))
        finally:
            recorder.publish(invocation)
        return result

    return asynchronous


def _decorate(
    function,
    *,
    framework,
    instrumentation_backend,
    tracer_provider,
    input_parameter,
    agent_name,
    agent_version,
    mask_spans,
):
    """Attach one recorder to the callable, with a separate context per invocation."""
    signature, identity = _identity(
        function, input_parameter, agent_name, agent_version
    )
    recorder = _Recorder(
        function,
        signature,
        identity,
        input_parameter,
        framework,
        instrumentation_backend,
        tracer_provider,
        mask_spans,
    )
    wrapper = (_wrap_async if inspect.iscoroutinefunction(function) else _wrap_sync)(
        function, recorder
    )
    wrapper.last_trace = recorder.last_trace
    wrapper.last_atif = recorder.last_atif
    return wrapper


def agent(
    function=None,
    *,
    framework: str = "auto",
    instrumentation_backend: str | None = None,
    tracer_provider: Any = None,
    input_parameter: str | None = None,
    agent_name: str | None = None,
    agent_version: str | None = None,
    mask_spans: Any = None,
):
    """Opt in to local Agent evidence without changing the original sync/async API.

    Args:
        function: Ordinary sync or coroutine function, or None for configured decorator.
        framework: auto (default) uses native OpenAI when available; existing
            respects application wiring, other existing capture framework selectors work.
        instrumentation_backend: Existing optional backend selector; None keeps its default.
        tracer_provider: Optional caller-owned compatible provider; None uses existing policy.
        input_parameter: Actual user text argument name; None uses question or sole bound text.
        agent_name: Optional declared Agent name; supply both identity fields or neither.
        agent_version: Optional declared Agent version; default marked SDK recorder identity.
        mask_spans: Existing optional observation mask hook, only for actual captured spans.
    Returns:
        Wrapped callable (or decorator) preserving original results and errors.
        last_trace() returns detached local JSON in the same calling context;
        last_atif() checks and returns protected ATIF. Pass redact_sensitive=False
        only to retain original content locally. Upload requires its own choice.
    Raises:
        ConfigurationError for unsupported decoration/configuration; original Agent
        errors propagate unchanged. Invalid/incomplete evidence is reported locally.
    Side Effects:
        Opens one local observation window and may install existing optional hooks;
        no file, upload, authentication, Judge or additional provider call is created.
    Security/Privacy:
        Actual user and returned text are local raw data. Existing block excludes
        the entire invocation; the span mask applies only to observed spans.
        Independent nested/concurrent scopes never share mutable recordings.
    """
    from .capture_backend import validate_backend
    from .capture_instrumentation import validate_framework

    if framework != "auto":
        validate_framework(framework)
    validate_backend(instrumentation_backend, framework)

    def decorate(target):
        """Apply options without invoking the Agent or installing a hook at import time."""
        return _decorate(
            target,
            framework=framework,
            instrumentation_backend=instrumentation_backend,
            tracer_provider=tracer_provider,
            input_parameter=input_parameter,
            agent_name=agent_name,
            agent_version=agent_version,
            mask_spans=mask_spans,
        )

    return decorate if function is None else decorate(function)
