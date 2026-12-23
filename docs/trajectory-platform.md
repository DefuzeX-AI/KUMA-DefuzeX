# Agent execution review workspace

### ATIF declarations and exact run grouping (unreleased follow-up)

Every `atif_events`/`prepare_atif` source node, including nested subagents, must
declare nonblank string `agent.name` and `agent.version`, each at most 200
characters. `upload_atif` checks this before HTTP. Titles, models and outer
upload `agent_version` do not supply missing declarations; caller objects and
valid source hashes remain unchanged. Old stored artifacts are still readable.

Optional `capture(..., run_name="nightly-1")` metadata follows local save, normal
and OpenAI-wrapper scopes/decorators, acknowledged automatic upload and explicit
capture upload/review. The name is bound into named recovery; old unnamed hashes
and keys remain unchanged. New capture/list names require exact safe 1..200
characters without surrounding whitespace, while legacy explicit upload retains
its existing safe 200-character contract. `request("traces.list", {"run_name":
"nightly-1"})` filters exactly; name+`ungrouped=True` is invalid. See the
[lifecycle contract](capture-lifecycle.md#unreleased-identity-and-run-grouping-follow-up).

## Recommended trajectory review

**KUMA 0.9.0 interface; not available in 0.8.x.** New callers use
`KumaClient.review(source, ...)` / `kuma review SOURCE --output PATH`.
They always use native L1 v5; do not select an engine or manually orchestrate start/poll.

Since 0.9.2, the recommended Python and CLI
entry points log a warning through `kuma.review` (stderr by default) for a
stopped review or a completed report with omitted media. Check `reason` for
the stop code and `coverage.media_omission.omissions` for omitted ranges.
A stopped review has no report or review charge. A fresh review can incur a
separate fee. No automatic retry, JSON changes or exit code changes.

```python
from kuma import KumaClient

client = KumaClient(timeout=30)  # Existing Kuma credential; per-HTTP seconds.
review = client.review(recorded.capture_id, redact_sensitive=False)
# Already uploaded: same trace and choices share the same new automatic key.
review = client.review(trace_id, redact_sensitive=False)
# Known accepted native L1 UUID: status-only recovery; never starts work.
review = client.review(operation_id, expected_trace_id=trace_id, redact_sensitive=False)
```

The first two calls are explicit paid-review requests, not automatic capture actions.
The UUID call is read-only recovery. `completed` is not an Agent Pass; `stopped`
is an honest report-null/scope result. No retry, legacy fallback, remote cancel or
replacement paid key is created. Old entry-point recovery keeps its original key/UUID.

### Current authorization and retention boundaries

Capture and export remain local and credential-free, retaining plaintext after
user mask/block exclusions. Review is separate: capture upload needs `sdk:observe`;
native start/status needs `judge:run`. A browser upload grant is not Judge permission.
Remote `redact_sensitive=True` and `accept_media_omission=True` remain strict defaults.
Explicit False permits originals for that operation only, warns first, and can
store content privately/send it to the Judge model. It does not expand browser consent.
Media omission marks text/structure scope, never visual understanding; original
source/media stays unchanged. Size/finite JSON, owner, identity/hash and safe-error
limits continue to apply. These current restrictions are not historical exceptions.

Keep original raw/media modes, normalized budgets and logical key for recovery.
Known-UUID timeouts retain `details["operation_id"]`; total local wait includes queue
time and does not change the client's per-HTTP timeout. Unknown acceptance never
fabricates a UUID. Same-input/key explicit re-entry uses existing durable recovery;
changing keys can charge another review. No new sidecar/state platform is created.

## Explicitly map native events (0.10.0)

These helpers are available in 0.10.0. There is no new
bundle schema, client adapter or event registry. Choose your own explicit field
mapping; the SDK never guesses aliases or copies a summary into a full result:

```python
from kuma.trajectory import tool_call, tool_result, turn_finished

# These dictionaries stand for observations exported by your own application.
recorded_call = {"implementation_name": "inspect", "payload": {"object": "building"}}
recorded_summary = {"brief_text": "Only the first returned row was captured."}
events = [
    tool_call(recorded_call["implementation_name"], recorded_call["payload"], tool_call_id="recorded-call-1"),
    tool_result("inspect", output_excerpt=recorded_summary["brief_text"], tool_call_id="recorded-call-1"),
    turn_finished("COMPLETED", turn_id="recorded-turn-1"),
]
```

Supply real IDs only when recorded. No identity, arguments, `ok` or terminal state
is inferred. Tool-call arguments must be a plain JSON object. A supplied `ok`
must be strict bool; omission is unknown, not True. Choose at most one of complete
`result` or nonblank partial `output_excerpt`. An observed `result=None` remains
present-null, not complete-output or task-success evidence. Error-only observations
can omit output entirely. COMPLETED/FAILED are recorded execution declarations,
not a Judge verdict; subsequent activity or conflicting data is not repaired.

Construction copies finite JSON locally under existing 32-level/4 MiB bounds and
does not execute, log, scan, redact, store or upload anything. Always pass the
events through existing `prepare_review` and `prepare_submission`; use the same
explicit per-operation privacy choice there when retaining originals. This avoids
introducing another hidden sanitizer or remote permission. Aggregate bundle bounds
still apply even when an individual event fits. Legacy custom events, old prepared
bytes/hashes, capture and ATIF imports keep their original paths.

For a shortest complete offline submission, run
`python examples/standard_trajectory_events.py` from the repository root.
It prints only schema and event count, runs no Agent/tool/model, and never uploads.
Its optional network comments are separate caller actions with existing scopes,
raw/media choices and possible Judge fees. See the
[constructor parameter reference](api-reference.md#explicit-native-v1-events-0100).

## Short local-to-review workflow

```python
from kuma import KumaClient, capture

with capture(task, framework="langgraph", persist="local") as recorded:
    answer = my_agent.invoke({"messages": [("user", task)]})
review = KumaClient().review(recorded.capture_id, redact_sensitive=False)
```

```sh
python -m kuma review cap_REPLACE_WITH_PRINTED_ID --no-redact-sensitive --output review.json
python -m kuma review NATIVE_L1_OPERATION_UUID --no-redact-sensitive --output recovered.json
```

Only `source` and CLI `--output` are required. Capture-only `requirements`,
`repo_path` and `storage_path` reject on trace/UUID. New-request `idempotency_key`
and `limits` reject on UUID. `expected_trace_id` is UUID-only; new requests bind
their real uploaded/given trace. A failed review is stored under its automatic key,
so re-running the same command returns the same failure; add `--retry`
(`retry=True`) to select one separately billable retry. Repeat the same flag and inputs to recover it. Only use a new manual key without the flag when intentionally starting another review. See [the complete parameter contract](api-reference.md#kumaclientreview).
CLI `--limits` / `--requirements` reuse bounded unique-key JSON readers;
`--timeout` is per HTTP, `--wait-timeout` is total local wait (default660).
Full review JSON goes only to the requested new file; stdout is safe status/IDs.
Known-UUID timeout recovery emits only the safe UUID on stderr. Exit0 means
completed,2 stopped,1 safe error; no task-success claim follows.


## Current supporting API and optional workflows

Import/preparation, stored-result reads/aggregation, task declarations, storage
management and human feedback remain current supporting workflows. Their full
contracts follow. New analysis uses KumaClient.review; old manual analysis and
dated migration narratives are collected separately at the end.


### Read or combine saved reviews without Judge

KUMA0.9.0 exposes free saved-report actions through the existing
`request` method;
it does not add a second reporting client or change `export()`'s legacy kinds.

```python
combined = workspace.request("reports.create", {"review_ids": [review["id"]]})
saved = workspace.request("reports.get", {"id": combined["id"]})
page = workspace.request("reports.list", {"limit": 20})
artifact = workspace.request(
    "reports.export", {"id": combined["id"], "format": "json"},
)
```

Creation selects1..100 distinct owned review IDs, not trace IDs. It aggregates
stored final interpretations only: no new model call, Judge fee, score or ranking.
The service requires one declared Agent cohort and rejects mixed legacy/native
selections. A source already included in a self-contained report need not remain
stored for that report to be read. Opaque IDs do not grant raw/media permission;
pass the same explicit per-operation flags when needed. Do not re-Judge simply
because an old reader rejects a new schema.

Get returns a digest-bound payload; list returns metadata plus a continuation
cursor without automatic pagination. Export accepts only `json` or `html` and
returns the validated `kuma.batch_report_export.v1` envelope with gzip+base64
content. Its source digest identifies the frozen report; its artifact digest
identifies exact exported bytes. JSON must match both. HTML is checked for UTF-8,
bounded decompression and artifact integrity but is never rendered or executed by
the SDK; the authenticated service owns HTML content and capability validation.

Historical v1/v2 aggregate bodies and v3/v4 source reports remain historical,
not rewritten into v3 aggregates/v5 source reports. Native finding examples use
the32-category taxonomyv2. Nullable call/attempt provenance means unavailable,
not zero cost. Native process-label templates are unreviewed declarations with
exact report/finding hashes, not certified gold; human feedback comparison counts
only frozen proposed findings and does not measure missed-issue recall.

### Delete an owned trace

Use the existing workspace request method with the exact ID returned by upload:

```python
workspace = client.trajectory()
result = workspace.request("traces.delete", {"id": trace["id"]})
print(result["deleted"])  # True when removed; False if already absent for this owner.
```

This write requires `sdk:observe` for an API key (or the existing workspace write
permission for JWT). Only the selected owned trace is deleted and its storage
quota reclaimed. Reports, dataset snapshots and experiment snapshots are not
cascade-deleted; already-started Judge work is not cancelled. Later trace reads
and new Judge requests return not-found. Foreign-owner or wrong-kind IDs return
404 from the service. The SDK rejects malformed/wrong-kind input locally.
Deleting raw traces does not require `redact_sensitive=False`: no source content
is returned. The closed result is exactly `{id, deleted}`, with the same requested
ID and a Boolean. No automatic retry or new convenience API is introduced.

If workspace storage is full, Judge may return HTTP 507 as `ServiceError` with
code `workspace_storage_exceeded`, `retryable=False`, and the message
"Workspace storage is full. Contact support before running Judge again."
The SDK preserves the response request ID and does not automatically retry this
error. It is distinct from temporary processing `capacity_exceeded`; increasing
retry counts does not free storage. No storage quota is increased by this patch.

### Current remote privacy and media controls

Requirements validation and explicit remote `TrajectoryClient` operations accept
`redact_sensitive: bool = True`. Default behavior remains protected. Explicit `False`
retains bounded original domain content after a content-free `RawContentWarning`;
it does not recover earlier redaction, disable authentication or enlarge size/shape
limits. Capture-aware local preparation instead inherits its stored content marker
under the current capture lifecycle; no remote permission is inferred. Upload/Judge may store originals in private Core
and send them to the configured model provider. See the [capture lifecycle privacy
guide](capture-lifecycle.md#explicit-original-content) for timing and persistence.

The original manual review example is retained in the final compatibility section;
new callers pass the uploaded trace to KumaClient.review.

Only explicit `False` is sent at command top level and included in request identity;
omit/`True` retains old wire/hash semantics. Same direct key plus changed policy
conflicts, never silently re-evaluates. `run_experiment` includes raw policy in its
automatic child keys; changing it can start new paid reviews. Later reads and
transitive reuse need an explicit opt-out again. Protected readers safely refuse raw
artifacts; raw reads return owned original bytes, not a re-redacted representation.
Stored payload and safe summary wrappers have consistent `content_privacy: "raw"`;
the original submission/source/hash is not rewritten. Dataset, experiment, feedback
and review lineage retains this marker. Summaries/logs/errors do not expose secrets.

Classic Case/Run, cloud Observation and legacy `allow_sensitive` are unchanged.
Media scope is an independent capability and still requires its own read flag.
For standard OpenAI clients using the existing model gateway, pass
`extra_body={"redact_sensitive": False}` only when intentionally sending originals.
The gateway consumes this field before forwarding; it is not a model-provider
parameter. Direct gateway responses expose a generic `X-Kuma-Content-Warning` header.
KUMA adds no model client and does not change your Agent's input or external exporters.



#### Text-and-structure review with unreviewed media

KUMA 0.6.0 high-level `evaluate`, `judge_capture` and `run_experiment` default to
`accept_media_omission=True`. Compatible services omit recognized unsupported
media only from model input, retain structured task/tool facts, and review the
remaining text. Original capture, stored trace, source hashes and exact trace
exports remain unchanged. No image/audio/video understanding is performed.

Inspect `coverage.media_omission` when present: `scope="text_and_structure"`,
`media_understanding="not_performed"`, bounded omission coordinates/hashes and
`reviewable_delivery_complete` describe this restricted review. Physical
`source_delivery_complete` remains false. `completed` is neither full-source
review nor proof of Agent success/failure. Safe completed restricted review uses
the existing fixed Judge fee; unsafe or pure-media inputs stop before model work
and are not charged. External references are not fetched; detection is bounded,
not a guarantee of recognizing every encoding.

Pass `accept_media_omission=False` (CLI `kuma captures judge ... --reject-media`)
to retain legacy rejection and automatic capture/experiment keys. True adds mode
to automatically generated keys. Changing a directly submitted manual review key's
mode conflicts; keep the original mode on recovery. Experiment parent keys are
local seeds, not remote operations: switching mode generates new child keys and
can request another paid review. No automatic retry or re-review occurs.

Low-level `workspace.request(...)` remains legacy by default. For scoped review
reads, lists, feedback and experiment operations, explicitly supply
`accept_media_omission=True`; `workspace.export(...)` does so by default. Old
readers receive a safe compatibility error for scoped artifacts rather than a
rewritten report or silently filtered page. Original trace reads stay unchanged.
Scoped/full-source experiment cases are not blindly compared. Upgrade compatible
services before using the new option; the SDK never silently falls back.

```python
review = workspace.evaluate(trace_id, idempotency_key="review-text-scope-01")
omission = review.get("coverage", {}).get("media_omission")
if omission:
    print("Text and structure only; media was not reviewed.")
saved = workspace.request("reviews.get", {"id": review["id"]},
                          accept_media_omission=True)
```

No separate storage or model key belongs in your Agent. `KumaClient().trajectory()` reuses your Kuma
credential. Preparation is local. Capture saves locally and, with the browser-login
consent already available in0.8.0, may upload only under acknowledged matching
consent unless explicitly disabled;
see [browser login](browser-login.md). Your ordinary Agent
model/tool credentials remain your application's responsibility.


### Describe the task and available tools

Start with `kuma.trajectory_requirements.requirements_template()`. Fill the actual rules that
applied during execution, not rules invented after seeing a result. Validate with
`validate_requirements(requirements)`. Both functions are local and have no paid side effects.
`requirements_fingerprint(requirements)` returns the SHA-256 of the validated canonical UTF-8
JSON. Changing content creates a different revision even if the declared version stays the same.

All fields of `kuma.trajectory_requirements.v1` are required. Use the documented empty/null
sentinels where information is unknown; never guess a tool's availability.

| Field | Meaning and bounds |
| --- | --- |
| `schema_version` | Exactly `kuma.trajectory_requirements.v1`. |
| `name`, `version` | Nonblank caller labels, at most 200/80 characters. |
| `task_type` | Caller classification, at most 120 characters; empty means unclassified. |
| `objective` | Original task, nonblank, at most 12,000 characters. |
| `success_criteria` | 1–16 conditions; each has a distinct `id` (1–64), `description` (1–1500), `priority` (`required`/`preferred`), and `evidence_expected` (0–8 nonblank strings, each ≤1500). These are requirements, not scoring gold labels. |
| `constraints`, `limitations` | Lists of up to 32 nonblank strings, each ≤1500; empty means no supplied constraints/gaps, not proof of completeness. |
| `tools` | `null`: unknown catalog; `[]`: explicitly no tools; otherwise ≤256 distinct named tool policies. |
| `retry_policy` | `normal_conditions` and `stop_conditions`, each a list bounded like constraints. Unknown rules may remain empty; retries receive no blanket penalty. |
| `budgets` | `duration_ms`/`tool_calls`: integers; `cost_usd`: finite number. Each is null (unknown) or nonnegative ≤10¹². Zero is a real zero budget. |
| `reference` | Optional expected outcome/reference, null or nonblank ≤12,000 characters. A reference is not proof of execution. |

Each tool policy contains all of: `name` (1–200), `description` and `availability` (1–1500),
`input_schema`/`output_schema` (JSON objects or null), and `use_when`, `avoid_when`,
`prerequisites`, `effects`, `expected_errors` (0–16 nonblank strings of ≤1500 characters).
Schemas describe tools; Judge never executes them. Tool policies state when use makes sense,
when it does not, required permissions/context, effects and expected failures.

Profiles are limited to 256 KiB, finite JSON and depth 32. Core additionally limits the formatted task policy (excluding the tool catalog) to 60,000 characters; larger policies are rejected before review instead of silently shortened. Unsafe requirements are rejected for
correction rather than silently changing your rules. Automated privacy detection covers known
patterns; inspect your data and remove credentials before any explicit submission.

### Capture, prepare and explicitly submit

The original manual-analysis example is retained in Compatibility and historical
reference; preparation/upload remain current supporting APIs.

For an existing `ObservationSession.export()` use `prepare_observation(observation, requirements,
sample="trajectory")`. It preserves recorded spans, IDs, timestamps, statuses, links and capture gaps.
`classify_observation(observation)` groups retained spans by explicit model/tool/retrieval/
embedding/Agent operation metadata; it never equates a tool error with Agent fault. These local
helpers return detached JSON and do not modify original captures or charge credits.

`prepare_submission(bundle, requirements, observation_id=None, inventory=None)` binds the
exact task/tool declarations and canonical requirements hash. `observation_id` is null or
`obs_` plus 32 lowercase hex digits. `inventory` is null or a structural capture inventory from
the helper. The exact submission fields are `schema_version`, `bundle`, `requirements`,
`requirements_sha256`, `observation_id`, `inventory`; full submissions are limited to 4 MiB.
Native bundles contain 1–10,000 ordered events; missing turns stay unknown.

#### Existing App ATIF exports

`workspace.upload_atif(document, requirements, agent_version=None, case_id=None, tags=None)`
prepares and explicitly uploads an in-memory `ATIF-v1.0` through `ATIF-v1.8` JSON object. `requirements` is the
complete validated profile described above; optional labels have the same bounds as `upload`.
It returns the normal trace receipt, requires `sdk:observe`, and does not call Judge or execute
an Agent. Invalid input raises `ValidationError` before transport; network errors use the normal
Kuma error categories. Caller objects remain unchanged. Only the existing Kuma key is needed.

For local-only preparation, use `kuma.trajectory_atif.prepare_atif(task, document,
sample="trajectory", tools=None, limitations=())`, then `prepare_submission`. `task` is the
actual scope (1–12,000 characters); `sample` is a nonblank label of at most 200 characters.
`tools` has the catalog semantics above. `limitations` is a list/tuple of at most 32 known gaps;
format notes use remaining slots. The helper returns a detached v1 bundle, performs no I/O,
redacts recognized sensitive patterns and raises `ValidationError` for invalid/oversized input.

Full trajectory metadata and original steps are retained as portable records, including nested
subagents, unknown fields and exact JSON integers. Root `trajectory_id` may be absent or null.
Versions 1.0..1.6 require an existing string `session_id`, including empty/whitespace strings;
versions 1.7/1.8 additionally permit absent/null sessions. Those states are preserved, never
filled from a parent or converted into a document identity. Embedded
children must have nonempty IDs unique within the same parent's array; different parents may
reuse an ID. Sessions may repeat across siblings and are not reference-matching keys. Each
node retains its actual 1.0..1.8 version, including mixed-version documents; each node obeys
its own version's session requirement. Positive, unique
integer step IDs retain source order; historical nonsequential IDs remain supported. Four-MiB/depth-32 preparation and
the 10,000-record limit apply; transport overhead also counts toward submission limits. Hashes
refer to sanitized original content. External artifact references are retained but never opened.

When the root ID is absent/null or recorded IDs repeat across parent scopes, every envelope
uses a deterministic internal coordinate and `trajectory_id_origin="source_pointer_sha256"`.
The coordinate is `atif-derived:` plus SHA256 of canonical UTF-8 JSON
`["kuma.atif.coordinate.v1", sanitized_source_sha256, original_node_pointer]`
(unescaped Unicode, sorted keys, compact separators, finite numbers only). It is a source
location, not a recorded execution/session ID. Original `record` IDs and reference values
remain unchanged. Parent/turn coordinates use the same mode. Explicit globally unique IDs
keep the old envelopes without this origin field. Core independently verifies coordinates
against reconstructed sanitized source. Only these nine known versions' common record shapes
are supported, not arbitrary future versions or external media resolution. Legacy session-only
references remain exactly as recorded: KUMA does not apply newer reference-resolution rules,
rewrite them to modern IDs, infer causality, or fetch their targets. This is lossless partitioning,
not a full Harbor schema validator or format migration. Compatible server support is required for
new formats/derived coordinates; older servers may reject them rather than silently rewrite.

Report locations add `source_pointer` (original JSON pointer), `trajectory_id`, nullable
`parent_trajectory_id`, nullable `atif_step_id` and nullable `turn_origin`. Derived coordinates
also carry `trajectory_id_origin="source_pointer_sha256"`; native locations omit it. A turn derives only
from ordered user steps within that trajectory (`ordered_atif_user_step`); otherwise it is
unknown. `event_index` remains the zero-based portable-record index. Traversal order across
concurrent subagents does not establish causality.

The original manual-analysis example is retained in Compatibility and historical
reference; preparation/upload remain current supporting APIs.

### Client methods and effects

`KumaClient.trajectory(timeout=180)` returns an optional client with its own request timeout.
The timeout must be positive and finite seconds. Parent client configuration is unchanged.
All workspace HTTP calls disable automatic retries. No new account, model client or dependency
is added to the SDK.

| Method | Inputs and result |
| --- | --- |
| `save_requirements(requirements)` | Validated complete profile; returns `{id, kind, content_sha256, summary}`. |
| `upload(submission, agent_version=None, case_id=None, tags=None)` | Complete prepared submission with passing local recorded-evidence checks; optional nonblank version ≤80, case ID ≤128 and ≤32 tags of 1–120 characters. Returns a trace receipt. A case ID explicitly identifies the same task across versions. |
| `export(kind, identity)` | One of requirements/traces/reviews/datasets/experiments/feedback and an owned ID. Returns hash-verified JSON bytes ≤6 MiB, preserving original numeric values. Caller owns saving. |
| `request(action, data, idempotency_key=None)` | Explicit action below and finite action data. Returns the detached result. Review keys are mandatory; other calls use a fresh transport request ID if omitted. No automatic pagination. |

Local errors raise `ValidationError` before network use. Missing credentials raise
`AuthenticationError`; malformed remote responses raise `ProviderError`. Auth, scope, credit,
idempotency, timeout and availability failures use existing `KumaError` categories. Error messages
do not echo source/credentials. A timeout is an unknown server outcome: retry explicitly with
the **same key and input**, not a new key. A deliberate new paid review needs a new key.

Reads require `sdk:read`; save/import/dataset/experiment/feedback writes require `sdk:observe`;
reviews require `judge:run`. Existing keys are not silently granted new scopes. Only completed,
validated reviews settle the configured existing Judge fixed fee in public Credits. Storage,
imports, reads and human feedback do not invoke Judge or consume that fee. Internal accounting
continues using existing integer units; the SDK never multiplies your displayed balance.


### Action data

| Actions | Exact data |
| --- | --- |
| `requirements.save` | `{requirements}`. |
| `workspace.usage` | `{}`; owner-only seven-kind storage snapshot, not a reservation. |
| `artifacts.delete_preview` | `{kind, id}`; metadata-only advisory preview for one owned immutable artifact. |
| `artifacts.delete` | `{kind, id, expected_content_sha256}`; delete one owned workspace document only if its digest still matches. |
| `traces.delete` | `{id}`; existing trace-only deletion protocol remains unchanged. |
| `traces.import` | SDK uses `{submission, agent_version, case_id, tags}`. Browser may instead supply `{source, requirements_id, agent_version, case_id, tags}` with raw ordered events/native bundle and a saved requirements ID. Prepared source already binds requirements, so its requirements ID must be null/omitted. |
| `<kind>.get`, `<kind>.export` | `{id}` for any of the six categories. |
| `<kind>.list` | Optional `limit` (1–100, default 20), `cursor` (null or ≤4096), `query` (name substring ≤200), `task_type` (exact ≤120), `agent_version` (exact ≤80), `tag` (exact ≤120). Unknown fields are rejected. Returns metadata-only `items` and nullable `next_cursor`. Writes commit synchronously; listing reads committed, owner-bound documents with stable keyset pagination and the supplied kind/filters. Pass the returned cursor unchanged with the same filters. |
| `datasets.create` | `{name, trace_ids}`; nonblank name ≤200 and 1–100 unique owned IDs. Immutable ordered snapshot. |
| `experiments.create` | `{name, dataset_id, review_ids}`; 1–100 unique owned reviews from that dataset. Missing/stopped cases remain visible. |
| `experiments.compare` | `{baseline_id, candidate_id}`. Only unique matching case IDs with identical requirements/Judge revisions and completed reviews are compared. Reports gaps and category deltas; no overall winner or retry penalty. |
| `feedback.submit` | `{review_id, labels}`. Start from the report's blank `process_labels`; inspect evidence, fill each `expected` and set `label_source="human"`. Backend records the authenticated actor. This is a human declaration, not certified independence. |

Details add `payload` to a receipt. Completed review results additionally contain `trace_id`,
`review_status`, `reason`, `attempts`, `report`, `process_labels`, `judge_version`,
`requirements_sha256`, `case_id`, `agent_version`. Attempts contain serving provider/model,
actual token usage, latency and attempt count; no private instructions or credentials.
Stopped work has no successful report and must never become a failing Agent score.

#### Owner storage and selective deletion

Use the existing `workspace.request()` interface; no new client or CLI is required:

```python
usage = workspace.request("workspace.usage", {})
preview = workspace.request("artifacts.delete_preview", {
    "kind": "traces", "id": trace_id,
})
# Inspect the preview and explicitly decide whether to remove this document.
if preview["exists"]:
    result = workspace.request("artifacts.delete", {
        "kind": "traces", "id": trace_id,
        "expected_content_sha256": preview["content_sha256"],
    })
```

`kind` is exactly one of `requirements`, `traces`, `reviews`, `datasets`,
`feedback`, `experiments`, `reports`; the ID must have the same kind. Supporting
deletion of a reports coordinate is independent of the current free
report creation/read bridge described above; official0.8.0 has no such bridge.
Usage and preview use `sdk:read`; delete uses `sdk:observe`. All remain owner-only.
Raw-content permission is not needed to delete because no original content is read
back. There is no automatic retry or Judge/model call for these actions.

Usage schema `kuma.workspace_usage.v1` includes integer `documents` and `bytes`,
`limits` and `remaining` objects with those same keys, and `by_kind` in the order
above. Each row is `{kind, documents, bytes}`; sums equal totals and remaining is
`max(0, limit-used)`. Counters are strict nonnegative signed-64-bit integers;
limits are positive. `admission="minimum_bound_not_reserved"` explicitly means
that this snapshot and the pre-Judge minimum-size check are **not storage
reservations**. Concurrent writes or final artifact size can still prevent saving.
It exposes no global usage, other owners or content; it does not expand quota.

Preview schema `kuma.artifact_delete_preview.v1` contains exactly `id`, `kind`,
`exists`, `content_sha256`, `reclaimable_bytes`, `dependents`, `effects`,
`dependency_scan_complete` plus `schema_version`. `exists` and scan completeness
are strict Booleans. Missing owned targets have null hash and zero reclaimable
bytes. Dependents are the same seven ordered `{kind, count}` rows, with bounded
nonnegative counts and no names/IDs/bodies. An incomplete scan means zero is not
proof of no dependencies. `effects` is an ordered subset of:
`selected_document_unavailable`, `retained_snapshots_unchanged`,
`dependent_new_operations_may_fail`, `running_reviews_not_cancelled`,
`cached_operation_results_retained`.

Preview is advisory, not a lock spanning two requests. Delete binds
`expected_content_sha256` to the immutable ID and the server's actual stored
target. Response is exactly `{id, kind, deleted}` with a strict Boolean; repeating
a valid missing owned target returns false. Foreign/cross-kind requests remain
safe errors. Only the selected workspace row is removed and its quota reclaimed.
**This is not all-copy erasure:** idempotency responses and billing/audit records
remain and an old same-key operation may replay a cached result. There is no
cascade or running-Judge cancellation. Self-contained retained reports/reviews
remain readable; new operations requiring the deleted source can fail with 404.

#### Optional recorded Agent identity summary

New review receipts may contain `summary.agent_identity`, a closed hash-only
`kuma.review_agent_identity.v1` object. Legacy absence remains valid; unavailable
does not mean an Agent is invalid or that no execution occurred. Both alternatives
include `status`, `trace_content_sha256` and `review_content_sha256`. Available
metadata additionally has `source="recorded_atif_root"`, `source_pointer="/agent"`
and `agent_declaration_sha256`. Unavailable metadata instead has exactly one
`reason`: `missing_declaration`, `invalid_declaration`, `declaration_size_limit`,
`conflicting_declaration` or `redacted_declaration`. Hashes bind the retained
review and source; get/run also check the source coordinate when available.
This is a retained declaration, **not authenticated Agent identity or proof of
execution**. Unknown versions/fields or contradictory hashes are rejected; the
client neither fetches a missing source nor backfills historical identity.

Reports separate calling issues, improvement opportunities, reasonable retries, useful actions
and insufficient evidence. They preserve citations, zero-based event indices, recorded turn
locations and conservative later-recovery explanations. Numeric scores and automatic penalties
are not generated by this workflow. Human disagreement counts cover only reviewed claims;
they do not establish overall accuracy or prove that no issue was missed.


## Compatibility and historical reference

These analysis entry points and dated notes remain supported reference for old
callers, not a deprecation or a recommendation to manually orchestrate new reviews.
Current owner/privacy/media/size and billing constraints remain binding above.

### Choose a review entry point

| Entry point | Engine and availability | Recovery boundary |
| --- | --- | --- |
| `judge_capture` / `captures judge` | Default remains saved capture -> upload -> legacy synchronous v4. Version 0.9.0 adds explicit `engine="l1"` / `--engine l1`, returning native v5 after existing start/wait. | Keep the same capture, rules, engine, limits, privacy/media modes and logical key; no Agent rerun or paid fallback. |
| `evaluate` / low-level `reviews.run` | Published 0.8.0: genuine legacy v4, not native L1. | Same trace/body/key; no automatic paid fallback. Legacy accepted client budgets do not extend the service's 120-second execution bound. |
| `run_experiment` with or without checkpoint | Published 0.8.0: serial legacy v4 children, not a server batch job. | Preserve stable child keys and checkpoint bindings; do not switch engine to resume. |
| `start_review` -> `review_status` / `wait_review` | Version 0.9.0: native L1 v5 asynchronous server execution. | Retain the public operation UUID and original modes; status reads do not start a second review. |

Do not substitute these methods or their limit dictionaries. Stopping a local
wait does not remotely cancel work. For display, read/export a stored result
rather than request Judge again. See the [privacy/authority matrix](capture-lifecycle.md#privacy-and-upload-authority-by-operation)
for the distinct local and remote `redact_sensitive` contracts and consent-bound
`upload_capture` versus explicit `workspace.upload`.

### Native L1 asynchronous review (0.9.0)

KUMA0.9.0 supports native L1 reports with compatible enabled services. Earlier
0.8.x retains its existing interface and genuine legacy v4 path. Package
availability does not certify a particular service or frontend deployment.
A Judge-authorized credential is still required for native
start/status; no forced upgrade, automatic install or paid legacy fallback exists.

```python
workspace = client.trajectory()
accepted = workspace.start_review(
    trace["id"], idempotency_key="owned-l1-review-001",
    limits={"decisions": 64, "seconds": 600},
    redact_sensitive=False,  # Explicit original-content operation, if needed.
)
# Save this safe public UUID in your own run metadata before waiting.
operation_id = accepted["operation_id"]
review = workspace.wait_review(
    operation_id, expected_trace_id=trace["id"],
    poll_interval=accepted["poll_after_ms"] / 1000, redact_sensitive=False,
)
print(review["review_status"])  # completed or stopped; neither is an Agent Pass.
```

`start_review` submits once and expects HTTP202. `review_status` reads once;
`wait_review` serially reads status until a terminal result or a local deadline.
These are synchronous Python methods for asynchronous server execution, not
asyncio coroutines. Default local wait660seconds includes queue time and is not
a completion guarantee. Each HTTP read is capped by the remaining local wait.
No daemon or new local checkpoint platform is created.

Keep the original trace coordinate with the UUID and pass expected_trace_id when
recovering if it is available. It checks terminal source identity locally without
fetching the trace or sending a new server field. With None, authorization and
original-source binding remain the service's responsibility; the SDK does not
claim independent knowledge of an earlier submission it did not observe.

New limits are strict integers: decisions1..128(default64), seconds1..600(600),
source_bytes1024..4194304(4194304), outbound_bytes1024..8388608(8388608) and
concurrency1..4(4). The budgets are shared across stages and retries; byte counts
include repeated context. They are not independent per-stage grants, a measured
host capacity, token usage or cost estimate. Other fields fail locally.

Cancellation/KeyboardInterrupt stops this Python wait, not remote work. A local
timeout retains operation_id in safe error details. Later call wait_review or
review_status with that same UUID and the original privacy/media flags. Failed
operations return control without automatic retries. A lost start response means
unknown acceptance: explicitly reuse the same key/body/modes, never a fresh paid
key. No reviews.cancel action is invented. Reads can reconcile original
once-only settlement/release but cannot create another review.

Native reportv5 and taxonomyv2 are parsed separately from historical v3/v4; no
v5-to-v4 relabeling or automatic topic conversion occurs. The new normalized-view
coverage distinguishes view delivery from original capture completeness, model
attention and semantic recall. A stopped report remains null. Saved get/export
checks IDs/digests/owner coordinates and explicit raw/media capabilities, not a
guess that rerunning Judge will repair an incompatible reader. The actual new
process-labelv2/calibrationv2 and native batchv3 readers retain their own declared
versions. Protocol conformance does not establish real-model detection quality,
source accuracy, latency, cost or semantic recall; evaluate these for your own task.
Call rows distinguish logical `attempt=1` from physical `attempts=1|null`.
Null means the reliable physical send count was not recorded, not zero sends or
zero cost; the SDK does not guess it from a logical call or an error category.

Legacy evaluate()/reviews.run and existing experiment child keys/checkpoints keep
their original v4 path and bridge-safe execution contract. Do not swap them to a
new engine during recovery. A newly completed L1 review uses the same configured
fixed Judge fee; this SDK does not alter fees, reservations, provider policies or
captured content.

Explicit upload metadata `run_name="Experiment A"` may group uploaded traces.
None omits that field and preserves old import identity. It is a caller declaration,
not recorded Agent identity; it never changes transient capture(name), source ATIF
or historical ungrouped records. The SDK does not guess a run name from service,
sample, tool or Agent labels.

### Explicit privacy policy (0.7.0)

The binding flags remain in [Current remote privacy and media controls](#current-remote-privacy-and-media-controls);
the dated migration narrative below does not supersede those current restrictions.

The following original0.7.0 remote-operation policy is historical context. Current
0.8 capture/observe and capture-aware local derivation retain content by default
under mask_spans/block, without the old built-in scanner; remote workspace/Run
operations still require their own explicit original-content choice. See the
current capture lifecycle guide; do not apply an old collection default to new
capture data or infer cloud consent from local retention.

Available in KUMA 0.4.0, this capability is part of KUMA, not a second SDK. It connects local capture,
task/tool requirements, stored traces, datasets, process Judge reports, human correction and
version comparisons through the existing public Backend. The hosted trajectory Judge is enabled.
Self-hosted use requires compatible enabled services; clients never configure private storage.

#### Legacy explicit remote review example

```python
workspace = client.trajectory()
uploaded = workspace.upload(submission, redact_sensitive=False)
review = workspace.evaluate(
    uploaded["id"], idempotency_key="owned-review-001", redact_sensitive=False
)
stored = workspace.request("reviews.get", {"id": review["id"]},
                           accept_media_omission=True, redact_sensitive=False)
original_json = workspace.export("reviews", review["id"],
                                 accept_media_omission=True, redact_sensitive=False)
```

### Quick start: one Kuma Key

Install `python -m pip install --upgrade kuma-defuzex`. Set `KUMA_API_KEY` to an ordinary Kuma
key with `sdk:observe` and `judge:run`; reads/exports additionally need `sdk:read`. Existing keys
are not silently granted scopes: check `kuma whoami` and use a key with the required permissions.
No DeepSeek, OpenRouter or database key is needed. Agent execution/model/tool credentials remain
your Agent's responsibility; reviewing an existing trace does not run the Agent again.

```python
import json
from pathlib import Path
from kuma import KumaClient

workspace = KumaClient().trajectory()
document = json.loads(Path("trace.json").read_text(encoding="utf-8"))
requirements = json.loads(Path("requirements.json").read_text(encoding="utf-8"))
capture = workspace.upload_atif(document, requirements)
review = workspace.evaluate(capture["id"], idempotency_key="my-agent-run-001-review-01")
print(review["review_status"])
```

`trace.json` is an existing ATIF-v1.0 through ATIF-v1.8 export. `requirements.json` describes the original task and
known tool rules using the template below. Unknown information stays null/empty rather than being
invented. Local preparation and upload do not run Judge. `evaluate` is an explicit fixed-fee
operation; only validated completed reviews settle the account's configured Judge fee. Inspect
`review["report"]` and `review["coverage"]`; `stopped` is an incomplete review, not an Agent failure.
Reuse the **same key and input** after a timeout; a fresh key requests a separate paid review.

The runnable `examples/review_trajectory.py` creates a blank template with
`--write-requirements-template requirements.json` (no key/network), then accepts
`--trace trace.json --requirements requirements.json --output review.json`. It supports ATIF,
prepared KUMA bundles and ObservationSession exports, writes exclusively and derives a stable
review key from the immutable capture ID. It validates an explicit request key and reserves a
writable exclusive output file before any network call. On failure it removes only its own
empty reservation, so the same input/key/output can be retried. Nonempty partial output remains;
choose a new output path to recover. Later disk failures cannot be prevented by preflight.
Repeating identical input recovers the same review; use `--idempotency-key` only when deliberately
selecting a different logical review.

### Legacy explicit submission examples

```python
from kuma import KumaClient
from kuma.trajectory import prepare_review
from kuma.trajectory_capture import prepare_submission
from kuma.trajectory_requirements import requirements_template

requirements = requirements_template()
requirements.update(name="Inspect dimensions", version="1", task_type="inspection",
                    objective="Inspect the object dimensions.")
requirements["success_criteria"] = [{
    "id": "width", "description": "Report the recorded width.", "priority": "required",
    "evidence_expected": ["Inspection result"],
}]
bundle = prepare_review(requirements["objective"], [
    {"event": "user_message", "message": "Inspect the object dimensions."},
    {"event": "tool_call", "tool": "inspect", "tool_call_id": "c1", "arguments": {}},
    {"event": "tool_result", "tool": "inspect", "tool_call_id": "c1", "ok": True, "result": {"width": 8}},
    {"event": "agent_message", "message": "The recorded width is eight."},
    {"event": "turn_finished", "terminal_state": "COMPLETED"},
], tools=None)
submission = prepare_submission(bundle, requirements)

# Explicit network operations; KUMA_API_KEY supplies the same existing credential.
workspace = KumaClient().trajectory(timeout=180)
policy = workspace.save_requirements(requirements)
trace = workspace.upload(submission, agent_version="build-42", case_id="dimensions", tags=["smoke"])
report = workspace.evaluate(trace["id"], idempotency_key="dimensions-build42-review01")
```

```python
# atif_document is already loaded JSON; requirements is the actual execution policy.
trace = workspace.upload_atif(atif_document, requirements, agent_version="build-42")
review = workspace.evaluate(trace["id"], idempotency_key="build42-process-review01")
```

### Legacy analysis method and budget reference

| Method | Inputs and result |
| --- | --- |
| `evaluate(trace_id, idempotency_key=..., limits=None)` | Owned trace ID and explicit 8–200 character logical request key (`A–Z a–z 0–9 . _ : -`, first character alphanumeric). Optional integer budgets: `decisions` 1–12 (default 6 provider calls), `seconds` 1–900 (default 120 wall-clock seconds), `source_characters` 1000–4194304 (default 4194304 unique source characters), `chunk_characters` 1000–350000 (default 240000 primary source characters per call, including task/capture anchors). Legacy `tool_calls` 1–24/default 12 and `evidence_characters` 1000–120000/default 40000 continue to bound optional read tools; the process driver uses direct source windows. Deployment timeout/lease constraints can reduce accepted seconds. Returns a completed report or explicit stopped artifact. |
| `run_experiment(name, dataset_id, idempotency_key=..., limits=None)` | Nonblank name ≤200, owned frozen dataset, explicit run key and optional per-trace budgets. Sequentially reviews ≤100 traces; deterministic child keys recover previous outcomes on explicit resume. Returns `{experiment, reviews, errors}`. Experiment is null when no review artifact exists; errors contain only trace ID and safe category. No Agent execution or ranking. |

### Consume an experiment result

The single-dataset batch limit is 100 traces, processed serially, not concurrently.
It requires a compatible server; upgrading the SDK alone does not enable more
than 50 traces on an older server. A batch is not an aggregate multi-report summary:
this limit neither defines nor increases a separate aggregate-report limit.
Each trace keeps its stable child request key. Explicit reruns preserve prior
outcomes under the server's idempotency contract; the SDK does not retry failed
reviews automatically or promise zero fees for a new key. Cancellation stops
further requests without undoing completed remote work.

On normal return, `run_experiment` always returns a dictionary with exactly
`experiment`, `reviews`, and `errors`; never test `result is None`.
Only `result["experiment"]` can be None. It is None when no evaluation returned
a review artifact, in which case no experiment write is attempted.

| Outcome | experiment | reviews | errors |
| --- | --- | --- | --- |
| Every evaluation returns an artifact | Saved receipt dict | All returned artifacts | Empty list |
| Some evaluations raise KumaError | Saved receipt dict | Returned artifacts in dataset order | Failed trace IDs and safe codes, in dataset order |
| Every evaluation raises KumaError | None | Empty list | One trace_id/code entry for each failure |

A stopped review is still an artifact in `reviews`, not an entry in `errors`.
Neither a saved experiment nor an empty error list proves Agent success.
Initial dataset read/validation errors propagate before any evaluation. Final
experiment-save errors also propagate, after reviews may already have completed
and incurred fees; there is no returned wrapper on those failures. Invalid
name/key, unsafe child-key seed and cancellation are not converted into per-item
errors. Only `KumaError` raised by individual `evaluate` calls is accumulated.
Explicit recovery must keep the same name, dataset, limits and run key.

The offline [consumer example](../examples/consume_experiment.py) demonstrates
all-completed, partial-failure (including stopped), and all-failed wrappers:

```sh
python examples/consume_experiment.py
```

It uses clearly synthetic display-only data, not fake evidence of service calls.
For a real call, catch `KumaError` around `workspace.run_experiment(...)`;
handle a propagated failure separately from a returned wrapper. Inspect safe
error codes rather than logging raw exceptions, credentials or full report bodies.
See the [API reference](api-reference.md#trajectoryclientrun_experiment) for the
complete argument, exception and side-effect contract.

#### Durable experiment recovery

Pass `progress_path` to retain local progress when final archive creation, a
callback, or the calling process fails. Without it, existing calls, child keys,
wire requests and return values are unchanged. This is a local checkpoint, not
a server-side job or a background worker. Work remains sequential, up to 100 traces.

```python
from pathlib import Path
from kuma import KumaClient

workspace = KumaClient().trajectory()
# Replace with the owned dataset ID returned by datasets.create.
dataset_id = "<owned dataset ID>"
result = workspace.run_experiment(
    "Regression checks", dataset_id,
    idempotency_key="regression-checks-20261130",
    progress_path=Path.cwd().resolve() / "experiment-progress.json",
    on_progress=lambda progress: print(progress["revision"]),
)
```

Pass a canonical real local parent directory, resolving a trusted existing parent
before appending the checkpoint filename. For example, a controlled temporary
directory may use `Path(directory).resolve() / "progress.json"`; this handles
platform aliases such as macOS `/var` pointing to `/private/var`. Do not resolve
an untrusted checkpoint or follow caller-supplied links to bypass validation.
The parent directory must already exist on a local filesystem. Links, reparse
points, mount crossings, malformed/future checkpoints and existing unrelated
files are rejected, never replaced. Short cross-process locks and revision
compare-and-swap protect local transitions; no lock is held across HTTP or
callbacks. Concurrent coordinators can encounter a conflict and must reload;
their same-key requests still rely on server idempotency. This is not protection
against a hostile filesystem administrator or a promise beyond filesystem
power-loss guarantees. On Windows, keep the parent directory's inherited ACL
private; on POSIX the checkpoint and lock must be owner-only regular files.

The checkpoint stores only IDs, generated request keys, binding hashes, revision,
states and closed error codes. It does not contain the experiment name, limits,
credential, trace/report bodies or raw content. Binding covers the normalized
service origin/path, actual credential fingerprint, original parameters and
dataset content/order. Credential rotation or policy changes cause an explicit
conflict: do not edit the checkpoint to bypass server ownership.

Repeat the call with the same path and parameters to resume. Saved completed or
stopped artifacts are fetched with the original privacy/media settings and their
trace/hash validated; deleted or inconsistent artifacts stop recovery rather
than triggering another Judge. Unknown network outcomes retain `prepared` and
can only replay the original key. Previously recorded explicit rejections are
not automatically retried. Review IDs survive a failed final archive operation.

To request a new attempt for a selected failed/stopped item, additionally pass
`retry_failed={trace_id: "attempt-20261130-2"}`. This can incur another fee. Reusing
that token resumes its attempt, including GET-only recovery after completion.
A different token for a completed success, or any new token for an uncertain
prepared request, is rejected before another review is sent. Successful items
are never resubmitted as a side effect of retrying another item.
An explicit terminal rejection is not evidence of zero model work: for example,
final artifact storage can fail after model execution. Selecting a new attempt
does not refund prior provider work or guarantee no additional cost.

Callbacks receive a detached snapshot only after it is durably saved, outside
the file lock. An ordinary callback exception becomes
`experiment_progress_callback_failed` without exception text or a chained
secret. Cancellation propagates unchanged. Both retain the latest saved state;
neither cancels remote Judge work that already started. Filesystem failures stop
further requests. Do not put secrets in attempt tokens or callback logs.

#### Process report and delivery coverage

This section describes legacy `evaluate()`/`reviews.run`, which genuinely returns
`kuma.quality_agent_report.v4`; saved v3 reports remain readable. Native
start/status uses v5 as described above and is not relabeled as this legacy format.
The result also contains `coverage`, identical to `report.coverage` for completed v4 reports.
Stopped attempts retain coverage and actual usage with `report=null`; they are not completed
reports and do not settle the fixed fee. The source budget counts Unicode characters, not bytes
or tokens. A separate two-MiB serialized model-input ceiling applies to every call.

Every source is partitioned into exact ranges with at most 800 characters of overlap, with the
task/capture anchors repeated in each primary batch. A small earlier exact excerpt may provide
continuity; no generated summary replaces source text. At most two calls per segment (including
one repair) share the original decision/time budget. If planned segments exceed available calls,
review stops before a paid call. Any unaccepted segment prevents a completed report. No source
is silently clipped to satisfy a budget. Choosing smaller chunks may require more calls.

`coverage` has schema `kuma.process_coverage.v1`:

| Field | Meaning |
| --- | --- |
| `sources` | Map keyed by source ID. Each has nonnegative `characters`, merged `delivered_ranges` and complementary `uncovered_ranges` as half-open `[start,end]` character intervals, plus boolean `fully_delivered`. Offsets refer to that exact source text. |
| `total_source_characters`, `delivered_source_characters` | Unique source-character counts; overlap and repeated anchors count once. |
| `source_delivery_complete` | All source ranges were sent in answered provider calls. This does not prove the model attended to each detail. |
| `all_segments_accepted` | Every planned fragment passed schema, citation and controller checks. |
| `segments` | Ordered records with zero-based `id`, status `not_started`/`completed`/`rejected`/`provider_failed`, planned `source_ranges` (`id`,`offset`,`end`) and `calls` (0–2 answered calls). Provider errors may lack returned token usage. |
| `semantic_recall_certified`, `delivery_is_attention` | Always false. Delivery and accepted output do not certify correctness, attention or complete issue recall. |

The report includes `segments` with each original `raw_assessment`, cumulative `finding_start`
and `finding_count`. Local ledger entries carry `segment_id`; annotations also retain
`segment_finding_index` and use global finding indices. Up to 12 findings per accepted segment
are retained (at most 144), without silently dropping findings after the first twelve. Overall
outcome stays unknown and all numeric dimension scores remain null. Incident counts use explicit
operation identities when available; classification counts are findings, not independent failures.

#### Evidence-limited final wording and raw audit

If a final process classification is `unknown`, its final title, explanation and rationale say
that the available evidence cannot confirm the action. An Agent self-report without a matching
successful result is not presented as completed work. Original citations, locations and
`proposed_classification` remain available. Each report segment additionally contains
`unconfirmed_model_output` with exactly `status="unconfirmed"` and `process_draft` (the complete
original accepted model draft). The latter, `raw_assessment`, adjustments and audit are raw
provenance; they may include claims the controller withheld. Display final findings/rationales
as conclusions and label original audit text as unconfirmed. No semantic precision/recall or
independent reproduction is certified. Older saved v3 reports retain their historical semantics.

Formal persistence uses Core's existing private SQL database with bounded storage admission; no
Langfuse account/key is required. Capacity failure preserves data and does not settle a Judge fee;
public error projection uses existing availability categories, with no automatic paid retry.

### Legacy analysis action data

| Actions | Exact data |
| --- | --- |
| `reviews.run` | `{trace_id, limits?}`; normally call `evaluate`. |
