"""Map recorded fields explicitly, then prepare a submission entirely offline.

This synthetic example does not execute inspect or run an Agent/model. Real
callers replace the literal observations with their own recorded fields.
"""

import json

from kuma.trajectory import prepare_review, tool_call, tool_result, turn_finished
from kuma.trajectory_capture import prepare_submission
from kuma.trajectory_requirements import requirements_template


def main() -> int:
    """Prepare explicit synthetic messages and tool events; never upload or invoke Judge."""
    profile = requirements_template()
    profile.update(
        name="Recorded inspection",
        version="1",
        objective="Inspect the object dimensions.",
    )
    profile["success_criteria"] = [
        {
            "id": "width",
            "description": "Report the recorded width.",
            "priority": "required",
            "evidence_expected": ["Recorded inspection result"],
        }
    ]
    coordinates = {
        "turn_id": "turn-1",
        "request_id": "request-1",
        "tool_call_id": "call-1",
    }
    events = [
        {"event": "user_message", "message": "Inspect the object dimensions."},
        tool_call("inspect", {"object": "building"}, **coordinates),
        tool_result(
            "inspect",
            arguments={"object": "building"},
            result={"width": 8},
            ok=True,
            **coordinates,
        ),
        {"event": "agent_message", "message": "The recorded width is eight."},
        turn_finished("COMPLETED", turn_id="turn-1"),
    ]
    bundle = prepare_review(profile["objective"], events, tools=profile["tools"])
    submission = prepare_submission(bundle, profile)
    print(
        json.dumps(
            {
                "schema_version": submission["schema_version"],
                "events": len(submission["bundle"]["events"]),
            }
        )
    )
    # Separate explicit network steps, only when the caller intends them:
    # from kuma import KumaClient
    # client = KumaClient()  # sdk:observe for upload, judge:run for review.
    # trace = client.trajectory().upload(submission)
    # reviewed = client.review(trace["id"])  # Existing Judge fees can apply.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
