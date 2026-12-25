"""Bind one session without editing process-wide adapter or strategy defaults."""

from threading import RLock

from ...errors import ConfigurationError
from ..instrumentation import DEFAULT_FACTORY
from ..trace_mapping.custom import CustomMapping
from ..trace_mapping.tools import ToolRegistry
from .contracts import CaptureObserver, InstrumentationCapabilities
from .loader import load_plugin

_LOCK = RLock()
_INSTALLED = set()


class Registration:
    def __init__(self, integration):
        self.integration = integration
        self.tools = ToolRegistry(integration.catalog.tools)
        self.mapping = (
            CustomMapping(integration.mapping) if integration.mapping else None
        )
        self.plugin = None
        self.observer = None

    def provider(self, provider, framework):
        if not self.integration.manifest.instrumentation:
            return provider
        from ...capture_instrumentation import _compatible_provider

        try:
            from opentelemetry.trace import get_tracer_provider

            self.prepare(framework)
            chosen = provider if provider is not None else get_tracer_provider()
            return _compatible_provider(chosen, explicit=provider is not None)
        except ConfigurationError:
            raise
        except Exception:
            raise ConfigurationError(
                "Check the local instrumentation plugin and the KUMA otel extra"
            ) from None

    def prepare(self, framework):
        self.integration.manifest.check_framework()
        plugin = load_plugin(self.integration)
        capabilities = plugin.capabilities
        if not isinstance(capabilities, InstrumentationCapabilities):
            raise ConfigurationError(
                "Declare InstrumentationCapabilities on the plugin"
            )
        if any(
            getattr(capabilities, key)
            for key in DEFAULT_FACTORY.capabilities(framework)
        ):
            raise ConfigurationError(
                "Custom hooks overlap a selected framework adapter"
            )
        if not all(
            callable(getattr(plugin, key, None))
            for key in ("is_installed", "install", "uninstall")
        ):
            raise ConfigurationError(
                "Expected install, uninstall and is_installed on the plugin"
            )
        check = getattr(plugin, "check_available", None)
        if check is not None and check() is False:
            raise ConfigurationError("Integration dependencies unavailable")
        self.plugin = plugin

    def install(self, provider, session):
        if self.mapping:
            builtin = session._project_span
            session._project_span = lambda span: self.mapping.project(
                builtin(span) if builtin else span
            )
        if self.plugin is None:
            return
        plugin = self.plugin
        self.observer = CaptureObserver(
            provider, session, plugin.capabilities, self.tools
        )
        with _LOCK:
            if self.integration.root in _INSTALLED or plugin.is_installed():
                raise ConfigurationError("Instrumentation already installed")
            _INSTALLED.add(self.integration.root)
        try:
            plugin.install(self.observer)
            if not plugin.is_installed():
                raise ConfigurationError("Instrumentation installation failed")
        except BaseException:
            self.uninstall()
            raise

    def uninstall(self):
        if self.plugin is None:
            return
        try:
            self.plugin.uninstall()
            if self.plugin.is_installed():
                raise ConfigurationError("Integration hook failed to detach")
        finally:
            with _LOCK:
                _INSTALLED.discard(self.integration.root)
            self.plugin = None
