"""Free combined-report request/read bridge; never starts Judge or renders exported HTML."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import zlib

from ._json_values import detach_json
from .errors import ValidationError
from .repository.case_artifact_io import _unique_object
from .trajectory_l1 import _keys, _text
from .trajectory_l1_batch import SCHEMA
from .trajectory_l1_batch import payload as native_payload
from .trajectory_l1_coverage import _count, _require
from .trajectory_legacy_batch import payload as legacy_payload

READ_ACTIONS = frozenset({"reports.get", "reports.list", "reports.export"})
WRITE_ACTIONS = frozenset({"reports.create"})
MARKERS = {"content_privacy", "contains_media_omission"}


def _digest(value: object) -> None:
    """Check declared digest spelling without treating it as proof of source execution."""
    _require(
        isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None
    )


def _id(value: object, kind: str) -> None:
    """Require an owned-kind opaque coordinate, not a URL or local filename."""
    _require(
        isinstance(value, str)
        and re.fullmatch(r"[0-9a-f]{64}\." + kind + r"\.[0-9a-f]{64}", value)
        is not None
    )


def check_input(action: str, data: dict) -> None:
    """Admit free report actions locally; invalid selection cannot trigger a paid review."""
    if action not in READ_ACTIONS | WRITE_ACTIONS:
        return
    try:
        if action == "reports.create":
            _keys(data, {"review_ids"})
            identities = data["review_ids"]
            _require(isinstance(identities, list) and 1 <= len(identities) <= 100)
            for identity in identities:
                _id(identity, "reviews")
            _require(len(set(identities)) == len(identities))
        elif action == "reports.list":
            limits = {
                "cursor": 4096,
                "task_type": 120,
                "query": 200,
                "agent_version": 80,
                "tag": 120,
            }
            _keys(data, set(), {"limit", *limits})
            _count(data.get("limit", 20), 100)
            _require(data.get("limit", 20) >= 1)
            for key, maximum in limits.items():
                if data.get(key) is not None:
                    _text(data[key], nonempty=True)
                    _require(len(data[key]) <= maximum)
        else:
            _keys(data, {"id", "format"} if action == "reports.export" else {"id"})
            _id(data["id"], "reports")
            if action == "reports.export":
                _require(data["format"] in ("json", "html"))
    except (ValueError, TypeError, KeyError):
        raise ValidationError("Invalid combined report input") from None


def _summary(value: dict) -> None:
    """Close versioned fixed display labels and status denominators, not user source titles."""
    base = {
        "name",
        "task_type",
        "review_count",
        "completed_count",
        "stopped_count",
        "failed_count",
    }
    native = "report_schema" in value
    _keys(
        value,
        base | ({"report_schema", "agent_declaration_sha256"} if native else set()),
        MARKERS | ({"agent_declaration_sha256"} if not native else set()),
    )
    _require(
        value["name"]
        == ("Combined native review report" if native else "Combined review report")
    )
    _require(value["task_type"] == "batch_review_report")
    if native:
        _require(value["report_schema"] == SCHEMA)
    if "agent_declaration_sha256" in value:
        _digest(value["agent_declaration_sha256"])
    for key in ("review_count", "completed_count", "stopped_count", "failed_count"):
        _count(value[key], 100)
    _require(
        value["review_count"] >= 1
        and value["review_count"]
        == sum(
            value[key] for key in ("completed_count", "stopped_count", "failed_count")
        )
    )


def _payload(value: dict, summary: dict, owner: str) -> None:
    """Check native v3 deeply; retain explicitly versioned historical v1/v2 bodies unchanged."""
    version = value.get("schema_version")
    if version == SCHEMA:
        native_payload(value, owner)
    else:
        _require(
            version in {"kuma.batch_review_report.v1", "kuma.batch_review_report.v2"}
        )
        version2 = version == "kuma.batch_review_report.v2"
        _keys(
            value,
            {
                "schema_version",
                "sources",
                "groups",
                "totals",
                "examples",
                "examples_omitted",
                "limitations",
            }
            | ({"agent_scope"} if version2 else set()),
            MARKERS,
        )
        _require(
            isinstance(value["sources"], list) and 1 <= len(value["sources"]) <= 100
        )
        ids = []
        for source in value["sources"]:
            _require(isinstance(source, dict))
            _id(source["review_id"], "reviews")
            _require(source["review_id"].startswith(owner + ".reviews."))
            _require(source["content_sha256"] == source["review_id"].rsplit(".", 1)[1])
            ids.append(source["review_id"])
        _require(ids == sorted(set(ids)))
        legacy_payload(value, owner, version2=version2)
    _require(all(value.get(key) == summary.get(key) for key in MARKERS))
    for key in ("reviews", "completed", "stopped", "failed"):
        _require(
            value["totals"][key]
            == summary["review_count" if key == "reviews" else key + "_count"]
        )
    if "agent_scope" in value:
        scope = value["agent_scope"]
        _keys(
            scope,
            {
                "schema_version",
                "source",
                "comparison",
                "agent_declaration_sha256",
                "authenticated",
            },
        )
        _require(
            scope["schema_version"] == "kuma.report_agent_scope.v1"
            and scope["source"] == "recorded_atif_root"
            and scope["comparison"] == "exact_root_declaration"
            and scope["authenticated"] is False
        )
        _digest(scope["agent_declaration_sha256"])
        _require(
            value["agent_scope"]["agent_declaration_sha256"]
            == summary.get("agent_declaration_sha256")
        )
    else:
        _require("agent_declaration_sha256" not in summary)


def _export(value: dict, data: dict, *, media: bool, privacy: bool) -> None:
    """Verify bounded one-member export bytes and both digests; never render or execute HTML."""
    from .trajectory_wire import _privacy_result, _scoped_result

    _keys(
        value,
        {
            "schema_version",
            "document_id",
            "source_content_sha256",
            "artifact_sha256",
            "filename",
            "media_type",
            "encoding",
            "content",
        },
    )
    form = data["format"]
    _require(
        value["schema_version"] == "kuma.batch_report_export.v1"
        and value["encoding"] == "gzip+base64"
        and value["document_id"] == data["id"]
    )
    digest = data["id"].rsplit(".", 1)[1]
    _require(
        value["source_content_sha256"] == digest
        and value["filename"] == "report." + form
    )
    _require(
        value["media_type"] == ("application/json" if form == "json" else "text/html")
    )
    _digest(value["artifact_sha256"])
    _require(isinstance(value["content"], str) and len(value["content"]) <= 8388608)
    try:
        compressed = base64.b64decode(value["content"], validate=True)
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        maximum = 1048576 if form == "json" else 6291456
        raw = decoder.decompress(compressed, maximum + 1)
        _require(
            len(raw) <= maximum
            and decoder.eof
            and not decoder.unused_data
            and not decoder.unconsumed_tail
        )
        text = raw.decode("utf-8", errors="strict")
    except (ValueError, binascii.Error, zlib.error, UnicodeError):
        raise ValueError("Invalid report export") from None
    _require(hashlib.sha256(raw).hexdigest() == value["artifact_sha256"])
    if form == "json":
        _require(value["artifact_sha256"] == digest)
        body = detach_json(json.loads(text, object_pairs_hook=_unique_object))
        _require(isinstance(body, dict))
        summary = summary_for_export(body)
        record = {"payload": body, "summary": summary}
        _privacy_result(record, redact_sensitive=privacy)
        _scoped_result(record, "reports", accept_media_omission=media)
        _payload(body, summary, data["id"].split(".", 1)[0])


def summary_for_export(value: dict) -> dict:
    """Derive fixed report metadata solely for validating digest-bound JSON exports."""
    native = value.get("schema_version") == SCHEMA
    result = {
        "name": "Combined native review report" if native else "Combined review report",
        "task_type": "batch_review_report",
    }
    for key in ("reviews", "completed", "stopped", "failed"):
        result["review_count" if key == "reviews" else key + "_count"] = value[
            "totals"
        ][key]
    if native:
        result["report_schema"] = SCHEMA
    if "agent_scope" in value:
        result["agent_declaration_sha256"] = value["agent_scope"][
            "agent_declaration_sha256"
        ]
    result.update({key: value[key] for key in MARKERS if key in value})
    _summary(result)
    return result


def result(value: dict, action: str, data: dict, *, media: bool, privacy: bool) -> None:
    """Validate one free report receipt/page/detail/export using the shared workspace boundary."""
    from .trajectory_wire import _page, _privacy_result, _receipt, _scoped_result

    if action == "reports.export":
        _export(value, data, media=media, privacy=privacy)
        return
    _privacy_result(value, redact_sensitive=privacy)
    _scoped_result(value, "reports", accept_media_omission=media)
    if action == "reports.list":
        _page(value, "reports", data)
        for item in value["items"]:
            _summary(item["summary"])
        return
    _receipt(value, "reports")
    _summary(value["summary"])
    fields = {"id", "kind", "content_sha256", "summary"}
    if action == "reports.get":
        fields.add("payload")
        _require(value["id"] == data["id"] and isinstance(value["payload"], dict))
        encoded = json.dumps(
            value["payload"],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        _require(
            len(encoded) <= 1048576
            and hashlib.sha256(encoded).hexdigest() == value["content_sha256"]
        )
        _payload(value["payload"], value["summary"], value["id"].split(".", 1)[0])
    _keys(value, fields)
