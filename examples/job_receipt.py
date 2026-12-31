"""Check the recorded tool call after a job submission reply goes missing."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import kuma


def status_agent(read):
    """Give the Agent just the application's account-scoped receipt reader."""

    @kuma.tool
    def read_report(report_id: str) -> dict:
        """Expose only the report state and any completed count to the trace."""
        receipt = read(report_id)
        if receipt is None:
            return {"state": "unavailable"}
        status = {"state": receipt["state"]}
        if receipt["state"] == "succeeded":
            status["count"] = receipt["result"]["minimumInvoices"]
        return status

    @kuma.agent(framework="existing")
    def check(report_id: str) -> str:
        """Answer a status request without starting the calculation."""
        status = read_report(report_id)
        if status["state"] != "succeeded":
            return status["state"]
        count = status["count"]
        return "no exact match" if count is None else f"minimum invoices = {count}"

    return check


def verify(check, report_id, expected_status, expected_answer):
    """Check the actual dispatch and its observation before the next call."""
    answer = check(report_id)
    first, dispatch, final = check.last_atif()["steps"]
    (call,) = dispatch["tool_calls"]
    (result,) = dispatch["observation"]["results"]
    assert first["message"] == report_id
    assert call["function_name"] == "read_report"
    assert call["arguments"] == {"report_id": report_id}
    assert result["source_call_id"] == call["tool_call_id"]
    assert json.loads(result["content"]) == expected_status
    assert final["message"] == answer == expected_answer
    print(f"{report_id} | {call['function_name']} | {answer}")


def main():
    """Use a real temporary queue to separate checking from doing the work."""
    from first_worker.app_jobs.jobs import Jobs

    with TemporaryDirectory() as directory:
        path = Path(directory).resolve() / "reports.sqlite"
        jobs = Jobs(path)
        jobs.init()
        batch = {"payment": 1000, "invoices": [*range(10, 100), 460, 540]}
        jobs.submit(1, "march", batch)  # Deliberately discard the reply.

        check = status_agent(lambda key: Jobs(path).read(1, key))
        verify(check, "march", {"state": "pending"}, "pending")

        # Run the approved calculation explicitly, outside the Agent.
        worker = Jobs(path)
        if not worker.work_approved(1, "march", jobs.revision, batch):
            raise AssertionError("Expected the report to still be pending")
        done = {"state": "succeeded", "count": 2}
        verify(check, "march", done, "minimum invoices = 2")

        other = status_agent(lambda key: Jobs(path).read(2, key))
        verify(other, "march", {"state": "unavailable"}, "unavailable")
        assert jobs.read(2, "march") is None


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O so the evidence checks are enabled.")
    main()
