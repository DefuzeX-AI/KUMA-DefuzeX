"""Explicit browser authorization and consent controls; no secrets in CLI output."""

import json

from .login import login, logout, set_auto_upload


def _login(args):
    """Print only public account/consent status after durable browser authorization."""
    print(
        json.dumps(
            login(
                open_browser=not args.no_browser,
                timeout=args.timeout,
                resume=not args.new,
            )
        )
    )
    return 0


def _logout(args):
    """Disable consent before optional revocation and report the actual remote outcome."""
    print(json.dumps(logout(revoke=not args.local_only)))
    return 0


def _preference(args):
    """Change only local enabled state; never manufacture missing browser consent."""
    set_auto_upload(args.uploads_command == "enable")
    print("Automatic capture upload preference updated")
    return 0


def add_login_parser(subparsers):
    """Register explicit commands without loading a vault or opening a browser."""
    command = subparsers.add_parser(
        "login", help="authorize in the browser; reuse a dedicated read/observe key"
    )
    command.add_argument(
        "--no-browser",
        action="store_true",
        help="show the trusted URL/code without opening a browser",
    )
    command.add_argument(
        "--new",
        action="store_true",
        help="start a new explicit grant instead of recovering pending delivery",
    )
    command.add_argument(
        "--timeout",
        type=float,
        default=600,
        help="bounded authorization wait in seconds, at most600",
    )
    command.set_defaults(func=_login)
    command = subparsers.add_parser(
        "logout", help="disable automatic upload and revoke this managed key"
    )
    command.add_argument(
        "--local-only",
        action="store_true",
        help="remove local selection without claiming server revocation",
    )
    command.set_defaults(func=_logout)
    command = subparsers.add_parser(
        "uploads", help="control previously approved automatic redacted upload"
    )
    choices = command.add_subparsers(dest="uploads_command", required=True)
    for name in ("enable", "disable"):
        choices.add_parser(name).set_defaults(func=_preference)
