from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any

from ._review_cli import add_review_parser
from ._trace_check import add_check_trace_parser
from .capture_cli import add_capture_parser
from .client import DEFAULT_BASE_URL, KumaClient
from .config import _validate_strategy_scan
from .exceptions import KumaError
from .local_quickstart import run_local_quickstart
from .login_cli import add_login_parser
from .repository.tool_capability_io import (
    load_agent_capabilities,
    save_agent_capabilities,
    scan_agent_tool_manifest,
)
from .requests import list_requests, resume_request, show_request
from .updates import check_for_updates


def _emit(data: Any) -> None:
    """Write one JSON value to standard output for CLI callers."""
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _emit_or_save(data: Any, output: str | None) -> None:
    """Print CLI JSON or atomically replace an explicitly selected output file.

    Args:
        data: JSON-serializable CLI result; serialization is completed before I/O.
        output: Destination path, or None to print to stdout instead.

    Returns:
        None after writing the complete JSON document.

    Raises:
        KumaError: A save fails, using stable ``strategy_scan_invalid`` text.
            A secondary cleanup OSError never masks this original safe failure.

    Side Effects:
        CLI commands create a temporary file beside the destination, flush it,
        and atomically replace the destination. On failure cleanup is best-effort;
        an OS-denied unlink may leave a temporary file. User interrupts propagate.

    Security/Privacy:
        OS paths and raw cleanup errors are not included in the public message.
    """
    if output is None:
        _emit(data)
        return
    destination = Path(output).expanduser().resolve()
    if not destination.parent.is_dir():
        raise KumaError("Output directory does not exist", code="strategy_scan_invalid")
    encoded = (
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        + b"\n"
    )
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=destination.parent,
            prefix=f".{destination.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
    except OSError:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)
        raise KumaError(
            "Strategy Group output could not be saved",
            code="strategy_scan_invalid",
        ) from None


def cmd_whoami(args: argparse.Namespace) -> int:
    """Fetch and print public entitlements for the configured API key."""
    base_url = args.base_url or os.environ.get("KUMA_BASE_URL", DEFAULT_BASE_URL)
    client = KumaClient(base_url=base_url, timeout=args.timeout)
    _emit(client.entitlements())
    return 0


def cmd_quickstart(args: argparse.Namespace) -> int:
    """Run the deterministic credential-free local quickstart command."""
    try:
        result = run_local_quickstart(demonstrate_failure=args.fail_demo)
    except Exception:
        print(
            "Local check could not finish. No account or network was used.",
            file=sys.stderr,
        )
        return 2
    outcome = "PASS" if result.passed else "FAIL"
    print(f"Local check: {outcome}")
    print(f"Score: {result.score}/100")
    print(f"Reason: {result.reason}")
    print(f"Artifact: {result.artifact_path}")
    return 0 if result.passed else 1


def _capability_summary(document: Any, *, path: str | None = None) -> dict[str, Any]:
    """Return a safe CLI summary without printing tool schemas or local content."""
    summary: dict[str, Any] = {
        "provenance": document.provenance,
        "schema_version": document.schema_version,
        "tool_count": len(document.tools),
    }
    if path is not None:
        summary["path"] = path
    return summary


def cmd_tools_scan(args: argparse.Namespace) -> int:
    """Normalize one explicit local manifest and atomically save a review draft."""
    document = scan_agent_tool_manifest(args.manifest)
    destination = save_agent_capabilities(document, args.output)
    _emit(_capability_summary(document, path=str(destination)))
    return 0


def cmd_tools_validate(args: argparse.Namespace) -> int:
    """Validate one canonical manual/scanner capability file without submitting it."""
    document = load_agent_capabilities(args.path)
    _emit(_capability_summary(document))
    return 0


def cmd_strategies_list(args: argparse.Namespace) -> int:
    """Fetch, validate, and print or save the public Strategy Group catalog."""
    base_url = args.base_url or os.environ.get("KUMA_BASE_URL", DEFAULT_BASE_URL)
    catalog = KumaClient(
        base_url=base_url, timeout=args.timeout
    ).strategy_group_catalog()
    _emit_or_save(catalog.to_dict(), args.output)
    return 0


def cmd_strategies_suggest(args: argparse.Namespace) -> int:
    """Reject disabled matching without reading catalog/capability files.

    Args:
        args: Parsed legacy suggestion arguments; paths and output are ignored.

    Raises:
        ConfigurationError: Always ``config_invalid``; the CLI prints the safe
            disabled message and exits nonzero. No files or network are accessed.
    """
    _validate_strategy_scan(True)


def cmd_requests_list(args: argparse.Namespace) -> int:
    """Print bounded non-secret request summaries from one repository ledger."""
    _emit(
        [
            record.to_dict()
            for record in list_requests(args.repo_path, storage_path=args.storage_path)
        ]
    )
    return 0


def cmd_requests_show(args: argparse.Namespace) -> int:
    """Print one exact local request summary without contacting the Backend."""
    _emit(
        show_request(
            args.client_request_id,
            repo_path=args.repo_path,
            storage_path=args.storage_path,
        ).to_dict()
    )
    return 0


def cmd_requests_resume(args: argparse.Namespace) -> int:
    """Resume one addressable Backend operation and print its terminal summary."""
    base_url = args.base_url or os.environ.get("KUMA_BASE_URL", DEFAULT_BASE_URL)
    record = resume_request(
        args.client_request_id,
        repo_path=args.repo_path,
        storage_path=args.storage_path,
        base_url=base_url,
        timeout=args.timeout,
        operation_wait_timeout=args.operation_wait_timeout,
    )
    _emit(record.to_dict())
    return 0


def cmd_updates_check(args: argparse.Namespace) -> int:
    """Print a safe update-status JSON object; offline/disabled checks exit zero.

    Args:
        args: Parsed no-option updates check command; no credentials are read.

    Returns:
        Zero, including required reminders, unavailable or disabled results.

    Side Effects:
        Calls the bounded explicit GitHub check and emits its detached result to
        stdout. Never installs software or calls Backend/Agent/model services.
    """
    _emit(check_for_updates())
    return 0


def _add_update_parser(subparsers: Any) -> None:
    """Register the explicit update command without scheduling checks or I/O."""
    updates = subparsers.add_parser("updates", help="check official GitHub releases")
    update_commands = updates.add_subparsers(dest="updates_command", required=True)
    update_check = update_commands.add_parser(
        "check", help="report update status; never install"
    )
    update_check.set_defaults(func=cmd_updates_check)


def build_parser() -> argparse.ArgumentParser:
    """Build the public CLI parser without performing I/O."""
    parser = argparse.ArgumentParser(prog="kuma")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for register in (
        _add_update_parser,
        add_capture_parser,
        add_login_parser,
        add_review_parser,
        add_check_trace_parser,
    ):
        register(subparsers)
    whoami = subparsers.add_parser(
        "whoami", help="validate KUMA_API_KEY and show entitlements"
    )
    whoami.add_argument("--base-url")
    whoami.add_argument("--timeout", type=float, default=30.0)
    whoami.set_defaults(func=cmd_whoami)
    quickstart = subparsers.add_parser(
        "quickstart",
        help="run a credential-free deterministic local first check",
    )
    quickstart.add_argument(
        "--fail-demo",
        action="store_true",
        help="show the deterministic failed-score output",
    )
    quickstart.set_defaults(func=cmd_quickstart)
    tools = subparsers.add_parser(
        "tools",
        help="create or validate a local Agent tool capability contract",
    )
    tool_commands = tools.add_subparsers(dest="tools_command", required=True)
    scan = tool_commands.add_parser(
        "scan",
        help="normalize one explicit JSON tool manifest without executing tools",
    )
    scan.add_argument("manifest", help="explicit local JSON manifest to read")
    scan.add_argument(
        "--output",
        required=True,
        help="local canonical JSON file to create atomically",
    )
    scan.set_defaults(func=cmd_tools_scan)
    validate = tool_commands.add_parser(
        "validate",
        help="validate a canonical capability file without checking tool existence",
    )
    validate.add_argument("path", help="canonical local capability JSON file")
    validate.set_defaults(func=cmd_tools_validate)
    strategies = subparsers.add_parser(
        "strategies",
        help="list public Strategy Groups (automatic suggestion is disabled)",
    )
    strategy_commands = strategies.add_subparsers(
        dest="strategies_command", required=True
    )
    list_command = strategy_commands.add_parser(
        "list", help="fetch and validate the public Strategy Group catalog"
    )
    list_command.add_argument("--base-url")
    list_command.add_argument("--timeout", type=float, default=30.0)
    list_command.add_argument("--output", help="optional JSON destination")
    list_command.set_defaults(func=cmd_strategies_list)
    suggest = strategy_commands.add_parser(
        "suggest", help="disabled: use the catalog default or an explicit group"
    )
    suggest.add_argument("--catalog", help="unused: matching is disabled")
    suggest.add_argument("--capabilities", help="unused: matching is disabled")
    suggest.add_argument("--output", help="unused: matching is disabled")
    suggest.set_defaults(func=cmd_strategies_suggest)
    requests = subparsers.add_parser(
        "requests", help="inspect or resume official asynchronous requests"
    )
    request_commands = requests.add_subparsers(dest="requests_command", required=True)
    request_list = request_commands.add_parser(
        "list", help="list local non-secret request records"
    )
    request_list.add_argument("--repo-path", default=".")
    request_list.set_defaults(func=cmd_requests_list)
    request_show = request_commands.add_parser(
        "show", help="show one local request record"
    )
    request_show.add_argument("client_request_id")
    request_show.add_argument("--repo-path", default=".")
    request_show.set_defaults(func=cmd_requests_show)
    request_resume = request_commands.add_parser(
        "resume", help="resume one accepted official operation"
    )
    request_resume.add_argument("client_request_id")
    request_resume.add_argument("--repo-path", default=".")
    for command in (request_list, request_show, request_resume):
        command.add_argument("--storage-path", help="External artifact directory")
    request_resume.add_argument("--base-url")
    request_resume.add_argument("--timeout", type=float, default=30.0)
    request_resume.add_argument("--operation-wait-timeout", type=float, default=600.0)
    request_resume.set_defaults(func=cmd_requests_resume)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, invoke the selected command, and return its exit code."""
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except KumaError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
