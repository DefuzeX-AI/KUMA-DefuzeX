"""Load only files explicitly named by a local v1 manifest."""

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from uuid import uuid4

from ..._json_values import detach_json
from ...errors import ConfigurationError
from ...repository.case_artifact_io import _unique_object
from .contracts import IntegrationManifest, MappingContract, ToolRegistryContract

_MAX_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True)
class Integration:
    root: Path
    manifest: IntegrationManifest
    mapping: MappingContract | None
    catalog: ToolRegistryContract


def _read(root, filename):
    path = root / filename
    if not path.is_file() or path.resolve().parent != root or path.is_symlink():
        raise ConfigurationError(
            "Expected a regular file inside the integration directory"
        )
    with path.open("rb") as stream:
        data = stream.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise ConfigurationError("Integration file exceeds 1 MiB")
    return data


def _json(root, filename):
    return detach_json(
        json.loads(
            _read(root, filename).decode("utf-8-sig"), object_pairs_hook=_unique_object
        )
    )


def load(directory):
    """Read declarative contracts without importing user code, including during replay."""
    try:
        if isinstance(directory, str) and not directory.strip():
            raise ConfigurationError("Supply an explicit integration directory")
        root = Path(directory).resolve(strict=True)
        manifest = IntegrationManifest.parse(_json(root, "manifest.json"))
        mapping = (
            MappingContract.parse(_json(root, manifest.mapping))
            if manifest.mapping
            else None
        )
        tools = (
            ToolRegistryContract.parse(_json(root, manifest.tools))
            if manifest.tools
            else ToolRegistryContract(())
        )
        return Integration(root, manifest, mapping, tools)
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        raise ConfigurationError(
            "Cannot read local KUMA integration. Check paths and JSON."
        ) from None


def load_plugin(integration):
    """An explicit capture integration path trusts the manifest's Python entry point."""
    name = integration.manifest.instrumentation
    path = integration.root / name
    module = ModuleType("_kuma_local_" + uuid4().hex)
    module.__file__ = str(path)
    # Python resolves annotations through sys.modules while building dataclasses.
    sys.modules[module.__name__] = module
    try:
        exec(compile(_read(integration.root, name), str(path), "exec"), module.__dict__)
        return module.create_plugin()
    finally:
        sys.modules.pop(module.__name__, None)
