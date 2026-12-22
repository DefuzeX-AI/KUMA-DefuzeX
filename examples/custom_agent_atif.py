"""Offline synthetic ATIF success/failure mapping and explicit association checks."""

from kuma.trajectory_atif import prepare_atif


def check_links(trajectory):
    """Check this example's explicit call/result relationship independently of admission."""
    step = trajectory["steps"][1]
    assert (
        step["tool_calls"][0]["tool_call_id"]
        == step["observation"]["results"][0]["source_call_id"]
    )


def example(ok):
    """Build declared synthetic observations without executing an Agent or a tool."""
    return {
        "schema_version": "ATIF-v1.8",
        "trajectory_id": "synthetic-success" if ok else "synthetic-failure",
        "agent": {"name": "Declared custom Agent", "version": "1"},
        "steps": [
            {"step_id": 1, "source": "user", "message": "Measure A."},
            {
                "step_id": 2,
                "source": "agent",
                "message": "Inspecting A.",
                "tool_calls": [
                    {
                        "tool_call_id": "call-1",
                        "function_name": "measure",
                        "arguments": {"item": "A"},
                    }
                ],
                "observation": {
                    "results": [
                        {
                            "source_call_id": "call-1",
                            "content": "width=80" if ok else "Synthetic tool failure",
                            "extra": {"synthetic": True, "ok": ok},
                        }
                    ]
                },
            },
            {
                "step_id": 3,
                "source": "agent",
                "message": "Width is 80." if ok else "Measurement unavailable.",
            },
        ],
        "extra": {"synthetic": True},
    }


def main():
    """Validate synthetic declarations locally and print only an outcome summary."""
    for ok in (True, False):
        trajectory = example(ok)
        assert trajectory["steps"][0]["source"] == "user"
        assert trajectory["steps"][-1]["source"] == "agent"
        check_links(trajectory)
        prepare_atif("Measure A.", trajectory)
        trajectory["steps"][1]["observation"]["results"][0]["source_call_id"] = "wrong"
        try:
            check_links(trajectory)
        except AssertionError:
            pass
        else:
            raise AssertionError("Association control must reject mismatched IDs")
    print(
        "PASS: synthetic success/failure, user/agent text and tool ID checks; no upload"
    )


if __name__ == "__main__":
    main()
