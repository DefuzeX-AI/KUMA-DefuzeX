"""Installed-SDK capture commands; local operations are separate from explicit paid review."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from .capture import export_capture, judge_capture
from .capture_store import list_captures, output_target
from .client import DEFAULT_BASE_URL, KumaClient
from .errors import KumaTimeoutError, ValidationError
from .repository.case_artifact_io import _unique_object
from .trajectory_privacy import REMOTE_WARNING, privacy_operation
from .trajectory_requirements import validate_requirements


def _rules(path: str | None, *, redact_sensitive: bool = True) -> dict | None:
    """Read only an explicitly selected bounded optional advanced profile, before any HTTP.

    Args:
        redact_sensitive: Strict bool, default True. False explicitly retains original
            bounded content for this operation only; existing redaction cannot be undone.
    """
    if path is None:
        return None
    failed = False
    try:
        with open(path, "rb") as stream:
            raw = stream.read(262145)
        if len(raw) > 262144:
            raise ValueError
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_object)
    except (OSError, ValueError, UnicodeError, RecursionError):
        failed = True
    if failed:
        raise ValidationError(
            "Advanced requirements must be bounded readable UTF-8 JSON"
        )
    return validate_requirements(data, redact_sensitive=redact_sensitive)


def cmd_capture_list(args: argparse.Namespace) -> int:
    """Print local metadata only; never upload or expose recorded task/tool bodies."""
    result = list_captures(
        repo_path=args.repo_path,
        storage_path=args.storage_path,
        limit=args.limit,
        redact_sensitive=False if getattr(args, "no_redact_sensitive", False) else None,
    )
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0


def cmd_capture_export(args: argparse.Namespace) -> int:
    """Export one real durable capture atomically without overwriting an existing file."""
    export_capture(
        args.capture_id,
        args.output,
        repo_path=args.repo_path,
        storage_path=args.storage_path,
        redact_sensitive=False if getattr(args, "no_redact_sensitive", False) else None,
    )
    print(json.dumps({"capture_id": args.capture_id, "exported": True}))
    return 0


def cmd_capture_judge(args: argparse.Namespace) -> int:
    """Select explicit CLI privacy policy before reading rules or reserving output."""
    try:
        return _judge(
            args, redact_sensitive=not getattr(args, "no_redact_sensitive", False)
        )
    except KumaTimeoutError as error:
        from .trajectory_async import operation_id

        try:
            identity = operation_id(error.details.get("operation_id"))
        except ValidationError:
            pass  # A pre-acceptance/legacy timeout has no validated recovery UUID.
        else:
            print(json.dumps({"operation_id": identity}), file=sys.stderr)
        raise


def _limits(path: str | None) -> dict | None:
    """Read only the explicitly selected small JSON budget object, before any HTTP.

    UTF-8 JSON is limited to4096 bytes with unique keys. The selected engine's
    existing strict validator subsequently checks types/ranges before upload.
    Failure messages never include paths, source bytes or parser exceptions.
    """
    if path is None:
        return None
    failed = False
    try:
        with open(path, "rb") as stream:
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_object)
        if not isinstance(data, dict):
            raise ValueError
    except (OSError, ValueError, UnicodeError, RecursionError):
        failed = True
    if failed:
        raise ValidationError("L1 limits must be a bounded readable UTF-8 JSON object")
    return data


@privacy_operation(
    REMOTE_WARNING + " The returned review is saved locally as plaintext."
)
def _judge(args: argparse.Namespace, *, redact_sensitive: bool) -> int:
    """Preflight local output/rules, explicitly Judge, retain result, then publish output.

    Auth uses only the ordinary Kuma credential. The stable default request identity
    survives process boundaries. A stopped report is written and exits2; it is not
    a successful task verdict. Any later publication failure retains the reviewed
    response in capture storage and can recover with identical capture/key.
    """
    requirements = _rules(args.requirements, redact_sensitive=redact_sensitive)
    with output_target(args.output) as publish:
        result = judge_capture(
            args.capture_id,
            repo_path=args.repo_path,
            storage_path=args.storage_path,
            client=KumaClient(
                base_url=args.base_url
                or os.environ.get("KUMA_BASE_URL", DEFAULT_BASE_URL),
                timeout=args.timeout,
            ),
            requirements=requirements,
            idempotency_key=args.idempotency_key,
            accept_media_omission=not args.reject_media,
            redact_sensitive=redact_sensitive,
            engine=getattr(args, "engine", "legacy"),
            limits=_limits(getattr(args, "limits", None)),
            wait_timeout=getattr(args, "wait_timeout", None),
        )
        publish(result)
    scope = result.get("coverage", {}).get("media_omission")
    print(
        json.dumps(
            {
                "capture_id": args.capture_id,
                "review_status": result["review_status"],
                "reasons": result["reason"],
                "review_scope": "text_and_structure" if scope else "supplied_source",
                "media_understanding": "not_performed" if scope else None,
            }
        )
    )
    return 0 if result["review_status"] == "completed" else 2


def cmd_capture_upload(args: Any) -> int:
    """Resume one authorized saved upload; report safe status without evaluating it."""
    from ._capture_upload import upload_capture

    result = upload_capture(
        args.capture_id, repo_path=args.repo_path, storage_path=args.storage_path
    )
    # Keep the full repair instructions available to SDK callers only.
    print(json.dumps({k: v for k, v in result.items() if k != "repair_prompt"}))
    return 0 if result["upload_status"] == "uploaded" else 2


def add_capture_parser(subparsers: Any) -> None:
    """Register durable capture operations without importing optional framework libraries."""
    captures = subparsers.add_parser(
        "captures", help="list, export or explicitly Judge saved executions"
    )
    commands = captures.add_subparsers(dest="captures_command", required=True)
    uploaded = commands.add_parser(
        "upload",
        help="upload or resume a saved capture under matching browser consent; no Judge",
    )
    uploaded.add_argument("capture_id")
    uploaded.add_argument("--repo-path", default=".")
    uploaded.add_argument("--storage-path")
    uploaded.set_defaults(func=cmd_capture_upload)
    listed = commands.add_parser(
        "list",
        help="list local capture IDs and gap metadata; saved does not mean spans were captured",
    )
    listed.add_argument("--limit", type=int, default=20)
    listed.set_defaults(func=cmd_capture_list)
    exported = commands.add_parser(
        "export", help="atomically export a saved capture; no upload or fee"
    )
    exported.add_argument("capture_id")
    exported.add_argument("--output", required=True)
    exported.set_defaults(func=cmd_capture_export)
    judged = commands.add_parser(
        "judge", help="explicit paid review with one Kuma credential"
    )
    judged.add_argument("capture_id")
    judged.add_argument("--output", required=True)
    judged.add_argument(
        "--reject-media",
        action="store_true",
        help="retain legacy media rejection and automatic key; default reviews retained text/structure",
    )
    judged.add_argument(
        "--idempotency-key",
        help="optional logical review identity; default is stable for this capture/input",
    )
    judged.add_argument(
        "--requirements", help="optional richer rules retaining the original task"
    )
    judged.add_argument(
        "--base-url", help="public Kuma Backend URL; never a model-provider URL"
    )
    judged.add_argument(
        "--engine",
        choices=("legacy", "l1"),
        default="legacy",
        help="legacy v4 (default) or explicit native L1 v5; no paid fallback",
    )
    judged.add_argument(
        "--limits", help="L1-only UTF-8 JSON budget object, at most4096 bytes"
    )
    judged.add_argument(
        "--wait-timeout",
        type=float,
        help="L1-only positive finite local wait seconds; default660 includes queue time",
    )
    judged.add_argument(
        "--timeout",
        type=float,
        default=180,
        help="per-HTTP request seconds, not the server execution or total wait budget",
    )
    judged.set_defaults(func=cmd_capture_judge)
    for command in (listed, exported, judged):
        command.add_argument(
            "--no-redact-sensitive",
            action="store_true",
            help="explicitly allow original content for this operation; warns before raw storage or upload",
        )
        command.add_argument(
            "--repo-path", default=".", help="original Agent workspace"
        )
        command.add_argument(
            "--storage-path",
            help="original external storage parent; default ~/.kuma-captures",
        )
