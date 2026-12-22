# Connect a custom Agent to the KUMA SDK

[中文](custom-agent.zh-CN.md) · [API reference](api-reference.md) · [Review and recovery](trajectory-platform.md)

For Python tools, add `@kuma.tool` once and reuse your existing capture. Use manual mapping below for external executors or historical logs. Record each call once.

```python
import kuma

@kuma.tool
def measure(item, unit="mm"):
    return {"width": 80, "unit": unit}

with kuma.observe() as session:
    measure("A")

attrs = session.export()["spans"][0]["attributes"]
print(attrs["gen_ai.tool.call.arguments"])
print(attrs["gen_ai.tool.call.result"])
```

Sync and async functions record a call ID, JSON arguments and defaults before execution, duration, status and successful results. Exceptions propagate without recording their text. Record streams manually after consumption. Raw content is retained by default. Exclude sensitive calls with `@kuma.block` or mask both fields below using `mask_spans`. Missing historical arguments cannot be recovered.

If you already have JSON logs, a database or a custom tool dispatcher, export one task in time order. Map the recorded fields into events without rerunning the Agent. This example checks whether item A measures 80 mm.

With 0.11.2, await tool results before leaving the session. You can use local
tools without OpenTelemetry. Check `session.export()["reasons"]` before treating
inputs as complete. An unsupported or oversized argument may be omitted while
other arguments remain. The combined size limit still applies. A tuple parameter
becomes a list. A nested business object is retained or omitted as a whole.
Valid arguments previously lost alongside unsupported values may now be
retained in plaintext. Apply masks before sharing.

## Map your Agent without a custom adapter

For an existing finalized capture, use `capture_to_atif` with explicit Agent name
and version. Version 0.11.4 adds one user step from the authorized capture task
objective. Model input histories remain context. They are never new questions.
Only unambiguous assistant text parts become display text. Media, reasoning and
multiple candidates remain canonical source data. Ordinary assistant JSON strings
stay literal text. Conversion preserves source spans and never runs or uploads.

For fully custom or genuine multi-turn logs, write standard ATIF-v1.8 directly.
Map each actual user turn to `source="user"` and each actual Agent reply to
`source="agent"`, with ordered unique integer `step_id` and recorded `message`.
Declare nonblank `agent.name` and `agent.version`. Map your dispatch ID to
`tool_calls[].tool_call_id`, name to `function_name`, JSON inputs to `arguments`,
and each actual result to `observation.results[].source_call_id` with the same ID.
Keep failures and missing results explicit. Never copy a proposal into a result.
Native `tool_call`/`tool_result` events are a separate review-bundle path and do
not automatically create conversational turns.

Run [the offline success/failure self-check](../examples/custom_agent_atif.py):
`python examples/custom_agent_atif.py`. All its data is labeled synthetic.
`prepare_atif` checks supported format, bounds and privacy admission. It does not
prove tool execution or validate every semantic association. The example separately
asserts call/result IDs and includes a mismatched-ID negative control.

### Copy this task to Codex

```text
Read this guide and inspect my real repository before changing anything. Choose
existing KUMA capture export, direct standard ATIF for recorded multi-turn logs,
or native events for non-conversational evidence. Show the exact source fields
for user input, Agent output, tool arguments, actual results and stable call IDs.
Implement the smallest mapping or missing observation points. Preserve business
behavior, real content/types, errors and privacy choices. Do not infer aliases,
invent missing calls/results/identities, treat history as fresh user turns, expose
secrets, change provider requests, upload, or run paid Judge. Use synthetic local
success and failure fixtures. Assert user/reply text, ordering, immutable source,
tool-ID association and a mismatched-ID negative control, then prepare locally.
Report commands, exact results, changed paths and remaining gaps. If source data
is absent, explain what must be recorded next time instead of fabricating it.
```

## 1. Run locally without credentials

Use Python 3.10 or later and run `python -m pip install kuma-defuzex==0.11.4`. Save the example as `example.py` and run `python example.py`. It uses synthetic data and prints counts only.

```python
from kuma.trajectory import prepare_review, tool_call, tool_result, turn_finished
from kuma.trajectory_capture import prepare_submission
from kuma.trajectory_requirements import requirements_template


def adapt(row):
    ids = {"tool_call_id": row["id"]} if "id" in row else {}
    if row["kind"] == "request":
        return tool_call(row["name"], row["params"], **ids)
    if row["kind"] == "response":
        fields = dict(ids)
        if "params" in row:
            fields["arguments"] = row["params"]
        if "success" in row:
            fields["ok"] = row["success"]
        if "error_code" in row:
            fields["error_code"] = row["error_code"]
        if "body" in row and "preview" in row:
            raise ValueError("Choose the actual output or its preview")
        if "body" in row:
            fields["result"] = row["body"]
        elif "preview" in row:
            fields["output_excerpt"] = row["preview"]
        return tool_result(row["name"], **fields)
    if row["kind"] == "end":
        return turn_finished(row["state"])
    raise ValueError("Map this event explicitly before continuing")


rows = [
    {"kind": "request", "id": "c1", "name": "measure", "params": {"item": "A"}},
    {"kind": "response", "id": "c1", "name": "measure", "success": True,
     "params": {"item": "A"}, "body": {"item": "A", "width_mm": 80}},
    {"kind": "end", "state": "COMPLETED"},
]

profile = requirements_template()
profile.update(name="Width check", version="1", objective="Measure item A.")
profile["success_criteria"] = [{
    "id": "width",
    "description": "The measured width of A must be 80 mm.",
    "priority": "required",
    "evidence_expected": ["Measurement identifying A and its width in mm"],
}]
events = [adapt(row) for row in rows]
bundle = prepare_review(profile["objective"], events, tools=profile["tools"])
submission = prepare_submission(bundle, profile)
saved = submission["bundle"]["events"]
outputs = [e for e in saved if e["event"] == "tool_result"]
print("events", len(saved),
      "results", sum(e.get("result") is not None for e in outputs),
      "excerpts", sum("output_excerpt" in e for e in outputs),
      "failures", sum(e.get("ok") is False for e in outputs))
```

Expect `events 3 results 1 excerpts 0 failures 0`. This checks the mapping. For your task, replace `rows`, `adapt`, the objective and success criteria. Never copy the sample measurement into a real run.

## 2. Map only observed facts

| Your record | SDK call | Meaning |
|---|---|---|
| Proposed action | `tool_call(name, params)` | Supply a JSON object. A proposal alone does not show execution. |
| Actual dispatch parameters | `tool_result(name, arguments=params, output_excerpt=preview)` | Record safe inputs before execution. Omit arguments if unknown. Use {} only for a call with no parameters. |
| Complete return value | `tool_result(name, result=body)` | Preserve types including zero and false. Never substitute an empty object for a missing output. |
| Preview or truncated output | `tool_result(name, output_excerpt=preview)` | Supply nonblank text. Omit result. |
| Error without output | `tool_result(name, ok=False, error_code="TIMEOUT")` | Omit ok if unknown. Never coerce a string such as "false" to true. |
| End of turn | `turn_finished("COMPLETED")` or `turn_finished("FAILED")` | Execution status alone cannot establish task success. |

Replace `"body": {"item": "A", "width_mm": 80}` with `"preview": "Measurement finished"` to see `results 0 excerpts 1`. The preview does not say how wide A was. Keep the actual measurement if available. If a separate tool verified the final state, record that call and its actual result too. If you only have results, send just those. Never invent calls or identifiers. Use consistent `tool_call_id`, `request_id` and `turn_id` on related events only when recorded.

Existing event dictionaries still work with `prepare_review`. Custom events such as `scene_delta` can supply context. The SDK does not guess their meaning. Remove credentials and sensitive information locally before mapping. Constructors copy and validate data without redaction. Inspect the prepared submission privately before uploading.

## 3. Optional upload and billable review

Configure `KUMA_API_KEY`. Upload requires `sdk:observe` and review requires `judge:run`. For upload only, stop after printing the trace ID. Append the full block only when authorized to send data for model review and incur a fee.

```python
from kuma import KumaClient

client = KumaClient()
trace_id = client.trajectory().upload(submission)["id"]
print("trace_id", trace_id)
review = client.review(trace_id)
if review["review_status"] == "completed":
    print(review["report"]["task_outcome"])
    print(review["report"]["coverage"]["notes"])
else:
    print(review["review_status"], review.get("reason"))
```

Save the trace ID and reuse it for an existing upload. If you have the operation UUID, use `client.review(operation_id, expected_trace_id=trace_id)` for status only. Using `retry=True` can start a separately billed review.

A completed review can still return `unknown`. Read the reason and `coverage.notes`. Check whether the records identify the target and show its final state against the acceptance criteria. Successful tool execution, excerpts or a finished turn alone may leave that question open.

<a id="official-judge-fees"></a>

## 4. Official Case/Run Judge fees (0.11.0)

This native trajectory tutorial uses `client.review`; it is not the official
Case/Run Judge API. The following new tiers apply only to official Judge,
including custom Cases evaluated by the official Judge, single asynchronous
operations and each synchronous batch item. They do not price trajectory review,
CaseGen, relay requests or custom local Judge providers.

| Compact Core Evidence array UTF-8 bytes per task | Credits |
| --- | --- |
| 1–100,000 | 1 |
| 100,001–200,000 | 2 |
| 200,001–300,000 | 3 |
| 300,001 and above | 4 (cap) |

Count the actual normalized array of `name/content/media_type/source` objects,
serialized with `ensure_ascii=False, separators=(',', ':')`. Count JSON escaping
and array/object syntax, not just log bodies or Unicode character counts. Case
files, metadata and multipart boundaries are excluded. Runtime v2/capabilities
use the existing Core v1 source marker. Never edit Evidence to claim a lower fee.

Before an official Judge POST, SDK 0.11 prints each item's numeric byte count and
conditional price, plus the total, to stderr (not machine-readable stdout).
It sends `X-Kuma-Judge-Expected-Credits`: a single ASCII 1..4, or item-order
comma-separated digits for a batch. The server independently computes and checks
the price; the header is not a new idempotency hash field or payment authority.
A successful task is charged once; failed tasks release the reservation and
internal retries add no fee. Same-key replay keeps the original accepted price,
including historical reservations. Status/known-operation recovery only reads;
a submission estimate does not assert that replay incurs a new charge.

A working stderr stream is required before official submission. Pythonw or a
notebook with missing/closed stderr fails with a fixed ValidationError and sends
no Judge POST; provide a usable stderr stream rather than assuming submission.

0.11.0 is a minor upgrade with an upgrade reminder, not automatic installation.
Existing APIs, Evidence bytes, keys, recovery and permissions remain unchanged.
Older SDK versions also pay these server-computed tiers for new official Judge
submissions, but do not display the new pre-submit estimate. Previously accepted
requests keep their original reservation and replay price.
