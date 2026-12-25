"""Read registered adapter metadata without installing or probing optional SDKs."""

from ..factory import DEFAULT_FACTORY


def list_adapters() -> dict[str, tuple[str, ...]]:
    """Return a fresh framework-to-boundaries snapshot, independent of installed extras."""
    return {
        name: DEFAULT_FACTORY.capabilities(name)
        for name in DEFAULT_FACTORY.frameworks()
    }
