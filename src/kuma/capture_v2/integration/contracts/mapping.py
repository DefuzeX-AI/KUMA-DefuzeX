"""Exact scope and operation selection. Targets are closed and never executable."""

from dataclasses import dataclass

from ....errors import ConfigurationError
from ...trace_mapping.base import OP
from .manifest import NAME, check_schema, record

AGENT = ("gen_ai.agent.name", "gen_ai.agent.version")
MODEL = (
    "gen_ai.request.model",
    "gen_ai.response.model",
    "gen_ai.provider.name",
    "gen_ai.input.messages",
    "gen_ai.output.messages",
)
TOOL = (
    "gen_ai.tool.name",
    "gen_ai.tool.type",
    "gen_ai.tool.call.id",
    "gen_ai.tool.call.arguments",
    "gen_ai.tool.call.result",
)
TARGETS = {
    "chat": MODEL,
    "text_completion": MODEL,
    "invoke_agent": AGENT,
    "invoke_workflow": (),
    "execute_tool": TOOL,
}
SOURCE = {
    "oneOf": [
        NAME,
        record(
            {
                "source": NAME,
                "decode": {"enum": ["json"]},
                "path": {
                    "type": "array",
                    "items": {"oneOf": [NAME, {"type": "integer", "minimum": 0}]},
                    "maxItems": 16,
                },
            },
            "source",
        ),
    ]
}
OUTCOME = record(
    {
        "source": NAME,
        "values": {
            "type": "object",
            "minProperties": 1,
            "maxProperties": 32,
            "propertyNames": NAME,
            "additionalProperties": {"enum": ["success", "error"]},
        },
    },
    "source",
    "values",
)


def operation_schema(operation, fields):
    properties = {
        "operation": {"const": operation},
        "attributes": record({field: {"$ref": "#/$defs/source"} for field in fields}),
    }
    if operation == "execute_tool":
        properties["outcome"] = OUTCOME
    return record(properties, "operation")


MAPPING = record(
    {
        "schema_version": {"const": "kuma.mapping.v1"},
        "match": record(
            {
                "scope": NAME,
                "version": {"type": "string", "maxLength": 256},
                "operation_source": NAME,
            },
            "scope",
            "version",
        ),
        "operations": {
            "type": "object",
            "propertyNames": NAME,
            "minProperties": 1,
            "maxProperties": 128,
            "additionalProperties": {
                "oneOf": [
                    operation_schema(op, fields) for op, fields in TARGETS.items()
                ]
            },
        },
    },
    "schema_version",
    "match",
    "operations",
)


MAPPING["$defs"] = {"source": SOURCE}


@dataclass(frozen=True, slots=True)
class MappingContract:
    scope: str
    version: str
    operation_source: str
    operations: dict

    @classmethod
    def parse(cls, value):
        check_schema(value, MAPPING)
        match = value["match"]
        for source, rule in value["operations"].items():
            if source in TARGETS and rule["operation"] != source:
                raise ConfigurationError("Cannot change an existing standard operation")
            fields = rule.get("attributes", {})
            sources = {
                item if isinstance(item, str) else item["source"]
                for item in fields.values()
            }
            if any(
                (item if isinstance(item, str) else item["source"])
                in set(AGENT + MODEL + TOOL) - {target}
                for target, item in fields.items()
            ):
                raise ConfigurationError(
                    "Cannot repurpose a standard attribute as another field"
                )
            if match.get("operation_source", OP) in sources:
                raise ConfigurationError(
                    "Operation identity cannot also supply a body or argument"
                )
            if "outcome" in rule and rule["outcome"]["source"] in sources | {
                "status",
                "otel.status_code",
                OP,
                match.get("operation_source", OP),
                *TOOL,
            }:
                raise ConfigurationError(
                    "Tool outcomes require a separate dispatch attribute"
                )
        return cls(
            match["scope"],
            match["version"],
            match.get("operation_source", OP),
            value["operations"],
        )
