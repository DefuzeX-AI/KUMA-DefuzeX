"""Offline failure -> fix collection -> recapture example for kuma check-trace."""

import json
import tempfile
from pathlib import Path

from kuma.cli import main as kuma_main


def record(*, include_result, fail=False):
    """Execute only synthetic local arithmetic, recording what really happened."""
    call = {
        "event": "tool_call",
        "tool": "double",
        "arguments": {"number": 0},
        "tool_call_id": "synthetic-1",
    }
    events = [{"event": "user_message", "message": "Double the recorded zero."}, call]
    try:
        if fail:
            raise ValueError("synthetic local failure")
        result = 0 * 2
    except ValueError:
        events.append(
            {
                "event": "tool_result",
                "tool": "double",
                "tool_call_id": "synthetic-1",
                "ok": False,
                "error_code": "synthetic_failure",
            }
        )
    else:
        if include_result:
            events.append(
                {
                    "event": "tool_result",
                    "tool": "double",
                    "tool_call_id": "synthetic-1",
                    "ok": True,
                    "result": result,
                }
            )
        events.append(
            {"event": "agent_message", "message": f"The recorded double is {result}."}
        )
    events.append(
        {"event": "turn_finished", "terminal_state": "FAILED" if fail else "COMPLETED"}
    )
    return {"task": "Double the recorded zero.", "events": events}


def main():
    """Write disposable synthetic traces and assert diagnostic exit codes locally."""
    with tempfile.TemporaryDirectory() as directory:
        for index, (value, expected) in enumerate(
            (
                (record(include_result=False), 1),
                (record(include_result=True), 0),
                (record(include_result=True, fail=True), 0),
            )
        ):
            path = Path(directory).resolve() / f"trace-{index}.json"
            path.write_text(json.dumps(value), encoding="utf-8")
            assert kuma_main(["check-trace", str(path), "--json"]) == expected
    print(
        "PASS: missing recording detected; corrected collection recaptured; explicit failure preserved"
    )


if __name__ == "__main__":
    main()
