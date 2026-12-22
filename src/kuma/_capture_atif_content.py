"""Conservative ATIF rendering of recorded model results, never Agent execution."""

from __future__ import annotations

from typing import Any

from ._json_values import canonical_text
from .evidence.trace_tool_content import normalize_tool_content


def canonical(value: Any) -> str:
    """Render an already finite detached source value without losing JSON types."""
    return canonical_text(value, ascii=False)


def _arguments(value: Any) -> dict | None:
    """Decode an observed function argument object once; ambiguity remains unprojected."""
    value, status = normalize_tool_content(value, _redact_sensitive=False)
    return value if status == "present" and isinstance(value, dict) else None


def _proposal(value: Any) -> dict | None:
    """Project explicit OpenAI/LangChain proposals, requiring recorded ID, name and args."""
    if not isinstance(value, dict):
        return None
    function = value.get("function", value)
    if not isinstance(function, dict):
        return None
    identity = value.get("call_id", value.get("id"))
    name = function.get("name")
    arguments = _arguments(function.get("arguments", function.get("args")))
    if (
        not isinstance(identity, str)
        or not identity
        or not isinstance(name, str)
        or not name
        or arguments is None
    ):
        return None
    return {"tool_call_id": identity, "function_name": name, "arguments": arguments}


def _messages(value: Any) -> list[dict] | None:
    """Recognize source message containers only; do not infer roles from span names."""
    if isinstance(value, dict):
        if "generations" in value:
            groups = value["generations"]
            if (
                isinstance(groups, list)
                and len(groups) == 1
                and isinstance(groups[0], list)
                and len(groups[0]) == 1
            ):
                generation = groups[0][0]
                message = (
                    generation.get("message") if isinstance(generation, dict) else None
                )
                if isinstance(message, dict) and isinstance(
                    message.get("kwargs"), dict
                ):
                    return [message["kwargs"]]
            return None
        if "choices" in value:
            choices = value["choices"]
            if (
                isinstance(choices, list)
                and len(choices) == 1
                and isinstance(choices[0], dict)
            ):
                message = choices[0].get("message")
                return [message] if isinstance(message, dict) else None
            return None
        if isinstance(value.get("output"), list):
            return (
                value["output"]
                if all(isinstance(m, dict) for m in value["output"])
                else None
            )
        if value.get("role") == "assistant" or value.get("type") == "ai":
            return [value]
    if isinstance(value, list) and value and all(isinstance(m, dict) for m in value):
        return value
    return None


def _indexed(value: dict) -> list[dict] | None:
    """Read the bounded OpenInference indexed result spelling retained by KUMA."""
    import re

    messages: dict[int, dict] = {}
    calls: dict[tuple[int, int], dict] = {}
    for key, field in value.items():
        match = re.fullmatch(
            r"llm\.output_messages\.(0|[1-9][0-9]{0,2})\.message\.(role|name|tool_call_id|content|tool_calls\.(0|[1-9][0-9]{0,2})\.tool_call\.(id|function\.name|function\.arguments))",
            key,
        )
        if match is None:
            return None
        if int(match[1]) >= 128 or (match[3] is not None and int(match[3]) >= 128):
            return None
        index = int(match[1])
        message = messages.setdefault(index, {})
        if match[3] is None:
            message[match[2]] = field
        else:
            call = calls.setdefault((index, int(match[3])), {"function": {}})
            if match[4] == "id":
                call["id"] = field
            else:
                call["function"][match[4].split(".")[1]] = field
    for (index, _), call in sorted(calls.items()):
        messages[index].setdefault("tool_calls", []).append(call)
    return [messages[index] for index in sorted(messages)] or None


def metadata_only(value: Any) -> bool:
    """Recognize role/name-only historical message projections, never a missing text body.

    An explicit content key (including null/empty) is actual content. Structural
    role/name identifiers alone cannot become an Agent message even when a legacy
    capture labeled them present. Ambiguous generic objects stay opaque source data.
    """
    messages = _messages(value)
    if messages is None and isinstance(value, dict):
        messages = _indexed(value)
    return bool(messages) and all(
        set(message) <= {"role", "name", "id", "type", "tool_call_id", "tool_calls"}
        and isinstance(message.get("tool_calls", []), list)
        and all(
            isinstance(call, dict)
            and set(call) <= {"id", "type", "function"}
            and not call.get("function")
            for call in message.get("tool_calls", [])
        )
        for message in messages
    )


def _message_proposals(message: dict) -> Any:
    """Collect observed OI/GenAI proposals without inferring execution."""
    candidates = message.get("tool_calls", [])
    if message.get("type") == "function_call":
        return [message]
    if isinstance(message.get("parts"), list) and isinstance(candidates, list):
        return [
            *candidates,
            *(
                part
                for part in message["parts"]
                if isinstance(part, dict) and part.get("type") == "tool_call"
            ),
        ]
    return candidates


def _text(messages: list[dict] | None) -> str | None:
    """Render only one unambiguous recorded text message without dropping rich parts."""
    if messages is None or len(messages) != 1:
        return None
    message = messages[0]
    if (
        message.get("role") in (None, "assistant")
        and message.get("type") in (None, "ai")
        and isinstance(message.get("content"), str)
        and set(message)
        <= {
            "role",
            "name",
            "id",
            "type",
            "finish_reason",
            "content",
            "tool_calls",
        }
    ):
        return message["content"]
    parts = message.get("parts")
    if (
        message.get("role") == "assistant"
        and set(message)
        <= {"role", "name", "id", "finish_reason", "parts", "tool_calls"}
        and isinstance(parts, list)
        and parts
        and all(
            isinstance(p, dict)
            and set(p) == {"type", "content"}
            and p["type"] == "text"
            and isinstance(p["content"], str)
            for p in parts
        )
    ):
        return "".join(p["content"] for p in parts)
    return None


def render_output(value: Any) -> tuple[str, str, list[dict], list[str]]:
    """Render one recorded inference, retaining unsupported results as canonical JSON.

    Collection already normalizes supported GenAI message JSON. Arbitrary strings stay text.
    Structured, null, media,
    multi-choice and other results use a labeled canonical-JSON representation;
    their original typed value stays in the step's source span. Proposals are
    not execution facts. Missing IDs/arguments never acquire synthetic values.
    """
    original = value
    if isinstance(value, str):
        return value, "text", [], []
    messages = _messages(value)
    if messages is None and isinstance(value, dict):
        messages = _indexed(value)
    proposals, reasons = [], []
    for message in messages or []:
        candidates = _message_proposals(message)
        if not isinstance(candidates, list):
            reasons.append("unmapped_tool_proposal")
            continue
        for candidate in candidates:
            proposal = _proposal(candidate)
            if proposal is None:
                reasons.append("unmapped_tool_proposal")
            else:
                proposals.append(proposal)
    ids = [p["tool_call_id"] for p in proposals]
    if len(set(ids)) != len(ids):
        proposals = []
        reasons.append("ambiguous_tool_proposal")
    text = _text(messages)
    if text is not None:
        return text, "text", proposals, sorted(set(reasons))
    return (
        (original if isinstance(original, str) else canonical(original)),
        "canonical_json",
        proposals,
        sorted(set(reasons)),
    )


def tool_identity(span: dict) -> str | None:
    """Read an explicit tool-call identity without guessing from timing or tool name."""
    attributes = span["attributes"]
    identities = []
    if "gen_ai.tool.call.id" in attributes:
        identities.append(attributes["gen_ai.tool.call.id"])
    result = attributes.get("gen_ai.tool.call.result")
    if isinstance(result, dict):
        data = result.get("data") if result.get("type") == "tool" else result
        if isinstance(data, dict) and "tool_call_id" in data:
            identities.append(data["tool_call_id"])
    if identities and all(
        isinstance(v, str) and v and v == identities[0] for v in identities
    ):
        return identities[0]
    return None
