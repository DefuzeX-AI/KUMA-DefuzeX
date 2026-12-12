"""One recommended review command; old capture/trajectory commands remain compatible."""

from __future__ import annotations

import argparse
import json
import os
import sys

from .capture_cli import _limits, _rules
from .capture_store import output_target
from .client import DEFAULT_BASE_URL, KumaClient
from .errors import KumaTimeoutError, ValidationError
from .trajectory_async import operation_id
from .trajectory_privacy import REMOTE_WARNING, privacy_operation


def _timeout_coordinate(error: KumaTimeoutError) -> None:
    """Print only a closed public UUID when known; never arbitrary exception details."""
    try:
        identity = operation_id(error.details.get("operation_id"))
    except ValidationError:
        return
    print(json.dumps({"operation_id": identity}), file=sys.stderr)


def cmd_review(args: argparse.Namespace) -> int:
    """Select explicit CLI original-content intent before any raw rules or result I/O."""
    return _run(args, redact_sensitive=not args.no_redact_sensitive)


@privacy_operation(REMOTE_WARNING + " The requested review export is local plaintext.")
def _run(args: argparse.Namespace, *, redact_sensitive: bool) -> int:
    """Preflight one new output, explicitly review, then publish validated JSON and safe IDs.

    CLI main owns safe error exit1. This handler returns0 for completed and2 for
    stopped, neither a task-success judgment. Output failure never refunds or
    restarts completed server work; original input/key/UUID can recover it.
    """
    client = KumaClient(
        base_url=args.base_url or os.environ.get("KUMA_BASE_URL", DEFAULT_BASE_URL),
        timeout=args.timeout,
    )
    try:
        with output_target(args.output) as publish:
            result = client.review(
                args.source,
                requirements=_rules(
                    args.requirements, redact_sensitive=redact_sensitive
                ),
                idempotency_key=args.idempotency_key,
                limits=_limits(args.limits),
                wait_timeout=args.wait_timeout,
                accept_media_omission=not args.reject_media,
                redact_sensitive=redact_sensitive,
                repo_path=args.repo_path,
                storage_path=args.storage_path,
                expected_trace_id=args.expected_trace_id,
                retry=args.retry,
            )
            publish(result)
    except KumaTimeoutError as error:
        _timeout_coordinate(error)
        raise
    print(
        json.dumps(
            {
                "review_id": result["id"],
                "trace_id": result["trace_id"],
                "review_status": result["review_status"],
            }
        )
    )
    return 0 if result["review_status"] == "completed" else 2


def add_review_parser(subparsers: argparse._SubParsersAction) -> None:
    """Register the single native review entry without I/O, aliases or engine selection."""
    parser = subparsers.add_parser(
        "review",
        help="review one capture/trace or resume an operation; explicit native Judge",
    )
    parser.add_argument(
        "source",
        help="local cap_ ID, owned traces document ID or known public operation UUID",
    )
    parser.add_argument(
        "--output", required=True, help="new local JSON destination; never overwritten"
    )
    parser.add_argument(
        "--requirements", help="capture-only bounded optional requirements JSON file"
    )
    parser.add_argument(
        "--repo-path",
        default=".",
        help="capture-only original workspace; default current directory",
    )
    parser.add_argument(
        "--storage-path", help="capture-only original external capture parent"
    )
    parser.add_argument(
        "--idempotency-key",
        help="new-request logical identity; keep original to recover, never use with UUID",
    )
    parser.add_argument(
        "--retry",
        action="store_true",
        help="select one separately billable retry; repeat --retry to recover it; "
        "never with --idempotency-key or a UUID",
    )
    parser.add_argument(
        "--limits", help="new-request bounded L1 limits JSON file; forbidden with UUID"
    )
    parser.add_argument(
        "--expected-trace-id",
        help="optional original trace coordinate for UUID recovery only",
    )
    parser.add_argument(
        "--wait-timeout",
        type=float,
        default=660,
        help="positive finite local wait seconds, including queue time; default660",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30,
        help="per-HTTP request seconds; independent of total local wait",
    )
    parser.add_argument(
        "--base-url", help="public Kuma Backend URL, never a model-provider URL"
    )
    parser.add_argument(
        "--reject-media",
        action="store_true",
        help="reject unsupported media rather than permit text/structure projection",
    )
    parser.add_argument(
        "--no-redact-sensitive",
        action="store_true",
        help="explicitly permit original content for this operation; warns before egress",
    )
    parser.set_defaults(func=cmd_review)
