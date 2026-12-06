"""Convert an existing capture file locally; never run an Agent, upload or Judge."""

import argparse
import json
from pathlib import Path

from kuma import capture_to_atif


def main() -> None:
    """Read caller-selected capture JSON and print the detached ATIF document."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture_json", type=Path)
    parser.add_argument("--agent-name", required=True)
    parser.add_argument("--agent-version", required=True)
    parser.add_argument(
        "--no-redact-sensitive",
        action="store_true",
        help="Explicitly retain raw local content after a warning; stdout may contain secrets.",
    )
    args = parser.parse_args()
    document = json.loads(args.capture_json.read_text(encoding="utf-8"))
    result = capture_to_atif(
        document,
        agent_name=args.agent_name,
        agent_version=args.agent_version,
        redact_sensitive=False if args.no_redact_sensitive else None,
    )
    print(json.dumps(result, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
