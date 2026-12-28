"""Names and schema information are local metadata, never proof of execution."""

from dataclasses import dataclass

from jsonschema import Draft202012Validator, SchemaError

from ....errors import ConfigurationError
from .manifest import NAME, check_schema, record

TOOL = record(
    {
        "name": NAME,
        "aliases": {
            "type": "array",
            "items": NAME,
            "uniqueItems": True,
            "maxItems": 64,
        },
        "description": {"type": "string", "maxLength": 4096},
        "type": NAME,
        "namespace": NAME,
        "agent_scope": NAME,
        "input_schema": {"type": "object"},
        "output_schema": {"type": "object"},
    },
    "name",
)
TOOLS = record(
    {
        "schema_version": {"const": "kuma.tools.v1"},
        "tools": {"type": "array", "maxItems": 1024, "items": TOOL},
    },
    "schema_version",
    "tools",
)


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    name: str
    aliases: tuple[str, ...] = ()
    description: str = ""
    type: str | None = None
    namespace: str | None = None
    agent_scope: str | None = None
    input_schema: dict | None = None
    output_schema: dict | None = None

    @classmethod
    def parse(cls, value):
        check_schema(value, TOOL)
        try:
            for field in ("input_schema", "output_schema"):
                if field in value:
                    Draft202012Validator.check_schema(value[field])
        except SchemaError:
            raise ConfigurationError("Invalid JSON schema in tool definition") from None
        return cls(**{**value, "aliases": tuple(value.get("aliases", ()))})


@dataclass(frozen=True, slots=True)
class ToolRegistryContract:
    tools: tuple[ToolDefinition, ...]

    @classmethod
    def parse(cls, value):
        check_schema(value, TOOLS)
        return cls(tuple(ToolDefinition.parse(item) for item in value["tools"]))
