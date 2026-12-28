"""Versioned, local integration manifest. Python is loaded only on explicit entry."""

import sys
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version

from jsonschema import Draft202012Validator

from ...._version import __version__
from ....errors import ConfigurationError

NAME = {"type": "string", "minLength": 1, "maxLength": 256, "pattern": r"^\S(?:.*\S)?$"}
VERSION = "kuma.integration.v1"


def record(properties, *required):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def check_schema(value, schema):
    error = next(Draft202012Validator(schema).iter_errors(value), None)
    if error is not None:
        raise ConfigurationError(
            "Invalid integration document. Check the v1 field names and types."
        )


def filename(extension):
    return {
        "type": "string",
        "maxLength": 128,
        "pattern": rf"^[a-zA-Z0-9_][a-zA-Z0-9_.-]*\.{extension}\Z",
    }


MANIFEST = record(
    {
        "schema_version": {"const": VERSION},
        "name": NAME,
        "version": NAME,
        "framework": NAME,
        "description": {"type": "string", "maxLength": 2048},
        "compatibility": record(
            {"python_version": NAME, "framework_version": NAME, "kuma_version": NAME}
        ),
        "instrumentation": filename("py"),
        "tools": filename("json"),
        "mapping": filename("json"),
    },
    "schema_version",
    "name",
    "version",
    "framework",
)
MANIFEST["anyOf"] = [
    {"required": [key]} for key in ("instrumentation", "mapping", "tools")
]


@dataclass(frozen=True, slots=True)
class IntegrationManifest:
    schema_version: str
    name: str
    version: str
    framework: str
    description: str = ""
    compatibility: dict | None = None
    instrumentation: str | None = None
    mapping: str | None = None
    tools: str | None = None

    @classmethod
    def parse(cls, value):
        check_schema(value, MANIFEST)
        compatibility = value.get("compatibility", {})
        if compatibility.get("kuma_version", __version__) != __version__:
            raise ConfigurationError("Integration requires a different KUMA version")
        python = ".".join(map(str, sys.version_info[:3]))
        if compatibility.get("python_version", python) not in (
            python,
            python.rsplit(".", 1)[0],
        ):
            raise ConfigurationError("Integration requires a different Python version")
        return cls(**value)

    def check_framework(self):
        """Only live hooks need the installed target distribution."""
        if not self.compatibility or "framework_version" not in self.compatibility:
            return
        try:
            if version(self.framework) == self.compatibility["framework_version"]:
                return
        except PackageNotFoundError:
            pass
        raise ConfigurationError(
            "Integration requires a matching installed framework version"
        )
