"""The local plugin contract shares KUMA's standard observer and invocation handles."""

from dataclasses import dataclass
from typing import Protocol

from ....errors import ConfigurationError
from ...instrumentation.observer import CaptureObserver, InvocationContext

__all__ = [
    "CaptureObserver",
    "InstrumentationCapabilities",
    "InstrumentationPlugin",
    "InvocationContext",
]


@dataclass(frozen=True, slots=True)
class InstrumentationCapabilities:
    agent: bool = False
    model: bool = False
    tool: bool = False
    workflow: bool = False
    streaming: bool = False
    asynchronous: bool = False
    native_otel: bool = False

    def __post_init__(self):
        if any(type(getattr(self, key)) is not bool for key in self.__slots__):
            raise ConfigurationError("Capabilities must be booleans")
        if self.streaming and not self.model:
            raise ConfigurationError("Streaming requires model capability")


class InstrumentationPlugin(Protocol):
    """A trusted local module exposes create_plugin() returning this interface."""

    capabilities: InstrumentationCapabilities

    def is_installed(self) -> bool: ...
    def install(self, observer: CaptureObserver) -> None: ...
    def uninstall(self) -> None: ...
