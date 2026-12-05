# Capture normal Agent execution, export, then Judge

New in KUMA 0.5.0. Opt in once around your normal Agent call. KUMA wires the selected
supported instrumentation, records actual ended calls and automatically saves a
redacted local capture. A later installed-SDK command exports or explicitly reviews
that capture. You do not construct ATIF, convert events or create a requirements file.

## Local ATIF assembly

Use `capture_to_atif` on a finalized capture when another tool needs ATIF JSON.
Harbor is not a dependency: conversion uses the standard library and existing KUMA
preparation/privacy checks, retaining Python 3.10+ compatibility. It targets exactly
ATIF-v1.8; existing imports of ATIF 1.0..1.8 are unchanged.

```python
from kuma import capture_to_atif
from kuma.trajectory_atif import prepare_atif

# `recorded` is your completed capture session, not an active Agent invocation.
source = recorded.export()
atif = capture_to_atif(source, agent_name="MyAgent", agent_version="2026.11")
bundle = prepare_atif(source["requirements"]["objective"], atif)
# Both calls are local. Persisting or uploading is a separate explicit action.
```

For a previously exported capture file, see
[the standalone example](../examples/capture_to_atif.py):

```bash
python examples/capture_to_atif.py capture.json --agent-name MyAgent --agent-version 2026.11 > trajectory.json
```

The original capture is never changed. Agent name/version are caller declarations,
not identities inferred from the model. No synthetic session, reasoning, token/cost
totals, completion outcome or tool success is added. `prepare_atif` and explicit
`KumaClient.trajectory().upload_atif` can consume the result under their existing limits.

- One retained model invocation becomes one step, not one step per span. Workflow
  containers and repeated input histories are not replayed as new activity.
- Only explicit tool-call IDs in the same trace associate results. Reused IDs need
  an unambiguous recorded parent-model relationship; names/timing alone never link
  tools. Multiple actual executions remain separate observations, not inferred retries.
- Source spans retain exact trace/span/parent IDs, timestamps, statuses and model/tool
  input/output in step/observation `extra.kuma.source_span`. Unassociated tools,
  containers and models without output remain in root `extra.kuma_capture.unmapped_spans`
  with stable reasons. Capture gaps/status stay in `observation_metadata`.
- Step order is deterministic start-time then trace/span identity, a presentation
  order only. It does not linearize parallel causality or invent subagents.
- Explicit text stays text. Structured/null/media outputs use labeled canonical-JSON
  text; the original typed body remains in metadata. Media references are not fetched,
  decoded or interpreted. Unsupported body layouts remain intact, but their tool
  proposals may not be projected. Consumers must consult projection reasons and
  original typed source metadata rather than treat every rendered message as prose.
- Empty captures and captures with no recorded model output fail safely rather than
  invent an empty step. Historical role/name-only message metadata remains unmapped
  even if an older capture labeled it present; explicit null/empty content is distinct.
  Four-MiB/depth-32 preparation limits apply to the complete
  projection; extra metadata can make a large capture exceed those limits. No truncation.
- Default redaction cannot restore previously removed content. Marked raw captures
  require `redact_sensitive=False` on export, conversion and any later operation;
  each outer operation warns before retaining plaintext. The example exposes the
  explicit `--no-redact-sensitive` option. Logs/errors never include the body.

The root derived trajectory coordinate binds the selected (protected or explicitly
raw) capture plus Agent declaration; `source_sha256` binds the selected capture JSON,
not unavailable original secrets. Changing declarations changes the derived coordinate.
Uninstrumented activity remains unknown; a valid ATIF document is not a completeness
or behavioral-success claim.

## Normal use

Install the extra matching your Agent, for example:

```sh
python -m pip install --upgrade "kuma-defuzex[capture-langgraph]==0.7.0"
```

Keep your Agent's normal model/tool configuration. Wrap its ordinary invocation:

```python
from kuma import capture

task = "Find the opening hours and cite the page you used."
with capture(task, framework="langgraph") as recorded:
    answer = my_agent.invoke({"messages": [("user", task)]})

print(recorded.capture_id)
print(recorded.persistence_status)
```

Or install process hooks once and decorate the entrypoint (`task` remains required):

```python
import kuma
from kuma import capture

kuma.instrument(framework="langgraph")

@capture(task=task)
def main():
    return my_agent.invoke({"messages": [("user", task)]})

answer = main()
```

`instrument()` only installs framework hooks; it does not create a capture archive.
Existing OpenTelemetry `start_as_current_span` calls inside the capture window keep
working when they use the same TracerProvider the capture is listening to.

`my_agent` is your existing configured Agent. KUMA does not replace its model,
tools, runtime or input. No Kuma credential is needed for this local phase. Set
the original task at the start, before observing the outcome. Unknown tools remain
unknown; KUMA does not invent tool rules, reference answers or task success.

Capture retains observed span attributes under size bounds by default (including
prompts, messages and tool bodies when instrumentation records them). You own
accidental secrets in that retained data. Use [`mask_spans`](#mask-span-attributes)
to delete or replace selected attributes before local save and upload.

### Mask span attributes

`mask_spans` is a Langfuse-style finalize hook: after observation export and
before persistence, KUMA passes read-only mapped span snapshots to your callback.
Return sparse patches (`delete_attributes` then `set_attributes`) for the spans
you want to change. Topology (ids, parent, name, timing, status, resource) is not
patchable. Local save, export and upload all see the already-patched observation.

```python
from kuma import capture, instrument
from kuma.mask import MaskSpansParams, MaskSpansResult, SpanPatch

instrument(framework="langgraph")

def mask_sensitive(*, params: MaskSpansParams) -> MaskSpansResult | None:
    patches = {}
    for span_id, span in params.spans.items():
        deletes = []
        sets = {}
        if "input.value" in span.attributes:
            deletes.append("input.value")
            sets["input.value"] = "[redacted]"
        if span.attributes.get("gen_ai.tool.name") == "charge_card":
            deletes.append("gen_ai.tool.call.arguments")
        if deletes or sets:
            patches[span_id] = SpanPatch(
                delete_attributes=tuple(deletes),
                set_attributes=sets,
            )
    return MaskSpansResult(span_patches=patches) if patches else None

with capture(task, framework="langgraph", mask_spans=mask_sensitive) as recorded:
    answer = my_agent.invoke({"messages": [("user", task)]})
```

Return `None` to leave the batch unchanged. Hook exceptions fail capture finalize.
Hosted `traces.import` may still reject some rich attribute payloads until Core /
Backend acceptance catches up; local capture and Local preview remain the source
of truth for full retention.

After exit, use the printed `cap_...` ID in a separate process:

```sh
python -m kuma captures list
python -m kuma captures export cap_REPLACE_WITH_PRINTED_ID --output capture.json
```

The destination must be a new file in an existing directory. Local export is atomic
and never overwrites a file. It includes the original task/rules and observation,
including partial/failed status, omissions and exact recorded source IDs.

For explicit hosted review, set your ordinary `KUMA_API_KEY`, then:

```sh
python -m kuma captures judge cap_REPLACE_WITH_PRINTED_ID --output review.json
```

The key needs `sdk:observe` and `judge:run`. No DeepSeek, OpenRouter or storage
credential is required. Agent runtime model/tool credentials are independent.
Local list/export never upload. Ordinary capture stays local unless an explicitly
approved [browser login profile](browser-login.md) enables automatic redacted upload;
auto_upload=False disables it per scope. Raw captures never auto-upload. No capture
automatically invokes Judge. Explicit `judge` uploads
the saved observation and bound task, then invokes the existing fixed-fee service.
Only a completed validated review settles the configured Judge fee. It never
regenerates Cases or reruns your Agent.

If the outcome is unknown after timeout, run the same capture/arguments again. The
default logical key hashes the immutable capture ID and exact prepared submission.
Changing only the output filename does not request a new review. Changing rules or
explicitly selecting a new `--idempotency-key` does. Existing service idempotency
protects the same logical request; KUMA does not retry model calls automatically.

## Review scope and recovery in 0.6.0

`judge_capture` and `kuma captures judge` now permit bounded text-and-structure
review by default. Recognized unsupported media is omitted only from model input;
the captured document and trace export stay unchanged. The CLI prints
`review_scope="text_and_structure"` and `media_understanding="not_performed"`
when omission occurred. A completed restricted report does not mean visual/audio
content was understood or all original source was reviewed. Inspect the report's
`coverage.media_omission` ranges and limitations.

Use Python `accept_media_omission=False` or CLI `--reject-media` for legacy
rejection and legacy automatic key derivation. The new automatic key includes the
mode; changing mode is a different logical review and may incur another fixed
Judge fee. An explicitly supplied key must keep its original mode on recovery;
a mismatch conflicts rather than silently re-evaluating. Unsafe or pure-media
inputs stop without model work or a Judge charge. This does not change capture
instrumentation or promise visibility into uninstrumented activity.

## Worker threads and existing servers

Ordinary worker threads do not inherit the capture context. Explicitly bind the
synchronous work to its owning session; the same API works with `observe()`.

```python
from concurrent.futures import ThreadPoolExecutor
from kuma import capture

with capture(task, framework="openai") as recorded:
    bound_call = recorded.bind(my_agent.invoke)
    with ThreadPoolExecutor(max_workers=2) as executor:
        answer = executor.submit(bound_call, task).result()
```

`task` and `my_agent` are your existing inputs and configured Agent. Bind once;
repeat/concurrent calls each receive an independent binding-time context copy.
Arguments, return values and original exceptions are unchanged. This is for
synchronous callbacks, not coroutine functions or deferred async work. Normal
async tasks inherit context; await them before leaving the session.

For an already-running `ThreadingHTTPServer`, hand its handler an explicit
per-request callback. The server need not be started inside the capture:

```python
# In the existing handler's do_POST, after authenticating and resolving a
# caller-owned request ID to its exact registered callback:
handler_callback = callbacks[request_id]
answer = handler_callback(agent_input)

# In the request owner's orchestration code:
with capture(task, framework="openai") as recorded:
    callbacks[request_id] = recorded.bind(my_agent.invoke)
    try:
        send_request_and_wait_for_handler(request_id, task)
    finally:
        del callbacks[request_id]
```

The application owns the synchronized callback registry, request authentication,
server lifecycle and completion wait. Never use a shared "current session"
fallback for unrelated requests. A concrete credential-free server regression is
in the SDK canonical tests; no gateway/server is created by KUMA.

Bind only while active and finish workers before exit. Calling a saved wrapper
after closure raises `ConfigurationError` before the Agent runs. A callback that
already started may continue normally, but spans outside the original window are
not reassigned to a new session. Nested sessions retain explicit ownership; the
calling context is restored after return or failure.

When a compatible provider produces no completed spans in the session, KUMA emits
a non-fatal English `RuntimeWarning` pointing to instrumentation and worker
binding. Even warning-as-error settings cannot replace the Agent outcome. The
existing `capture_status`/`reasons` remain authoritative; unknown unbound activity
has no inferred count or ownership. `persistence_status="saved"` only means the
document was saved, not that any spans were captured. Inspect `kuma captures list`
or the exported observation before Judge; zero retained spans are rejected locally.

## Capture boundaries

| Selection | Optional installation | Verified ordinary execution | Scope and gaps |
| --- | --- | --- | --- |
| `openai` | `[capture-openai]` | Official OpenAI Chat Completions client, real request/response parsing, OpenInference model span, input/output and usage | Synchronous Chat Completions only in this matrix. This is not OpenAI Agents SDK coverage; arbitrary Python tools outside instrumentation are unknown. Responses/streaming/async clients are not claimed. |
| `langchain` | `[capture-langchain]` | Actual Runnable, `@tool` invocation, chat-model callback; model/tool arguments, result, status and parents | Supported ended OpenInference/OTel spans. Uninstrumented code is not reconstructed. |
| `langgraph` | `[capture-langgraph]` | Compiled StateGraph, actual nodes/tool/model callbacks and parent relationships | Same LangChain OpenInference hook. Captures context-propagated calls; work detached into unpropagated contexts can be missing. |
| `existing` (default) | Existing application-owned OTel SDK/instrumentation, or `[otel]` when setting up your own provider | Reuses compatible provider without installing framework hooks | An uninstrumented Agent produces zero capture, visibly failed; it is never represented as a complete tool/model trace. |

The exact executed optional matrix is in
[requirements-instrumentation.txt](../examples/requirements-instrumentation.txt).
The 0.5.0 owner checks use Python 3.12 on Windows and the same pinned OpenAI3.16.2,
LangChain Core1.6.3, LangGraph1.2.11, OpenInference0.1.60/0.1.76 and OTel1.44.0
versions. Extras declare bounded dependency ranges; this matrix does not certify
every combination in those ranges. Follow the pinned matrix for reproduction.
Instrumentation configuration and privacy hiding remain governed by the
[OpenInference configuration contract](https://github.com/Arize-ai/openinference/blob/main/spec/configuration.md).

Explicit selected modes install a process-wide hook once, without setting a global
provider, installing an exporter or replacing sampling. A compatible existing
global provider is reused. Otherwise KUMA creates a private no-exporter provider.
Hooks remain installed for reuse, and KUMA never uninstalls a user hook or shuts
down their provider. Rebinding a KUMA-owned hook to a different provider is refused.
App-owned hooks remain untouched; `external_binding_unverified` records that KUMA
cannot independently infer their provider binding. Supply the actual provider or
use `existing` mode with it. Zero spans are still visibly failed.
Duplicate-hook detection covers the selected OpenInference instrumentor, not every
third-party vendor. If a different vendor already instruments the framework, choose
`existing` with that provider instead of opting into a second instrumentation hook.

The capture context supports `with` and `async with`. Async context/cancellation
is tested independently of the synchronous integration matrix above; that alone
does not certify every asynchronous model API. No arbitrary/closed-source Agent
visibility is promised. No synthetic root is counted as a model/tool call.
Start the window before the traced Agent root. The existing observation contract
requires retained parents: if capture starts inside an already active, unrecorded
parent span, descendants can be omitted with `trace_topology_partial`, potentially
leaving zero spans/failed capture. KUMA does not fabricate a replacement root or
rewrite parent IDs. Such empty capture is exportable but rejected before Judge.

## Python API

`capture(task, *, framework="existing", tracer_provider=None, repo_path=".",
storage_path=None, tools=None, requirements=None, limits=None)` returns a one-shot
`CaptureSession`; construction validates local options and entry performs setup.

| Argument | Meaning |
| --- | --- |
| `task` | Required original task text, nonblank1..12000 characters. Recognized secrets are redacted before saving, with an explicit limitation; caller input is not mutated. |
| `framework` | `existing`, `openai`, `langchain` or `langgraph`. Unsupported/missing selected integration fails clearly before the Agent block; no runtime dependency installation. |
| `tracer_provider` | Optional application SDK-compatible OTel provider; preserved. None resolves the global/established selected hook as described above. |
| `repo_path` | Existing Agent workspace, default current directory. Used only to enforce external storage selection; no recursive Agent workspace scan. |
| `storage_path` | Existing external artifact parent, relative to repo_path or absolute, disjoint from workspace. None defaults to `~/.kuma-captures`; only this opt-in API creates its default root and `.kuma/captures`. No workspace fallback. |
| `tools` | Optional complete v1 tool policies from the [task/tool contract](trajectory-platform.md). None means unknown; [] explicitly declares no tools. Observed tool names do not become invented policies. |
| `requirements` | Optional advanced complete v1 profile retaining the exact original task as objective; mutually exclusive with a supplied tools list. No file is required for basic use. Sensitive advanced policies require correction, rather than silently rewriting rules. |
| `limits` | Optional `TraceEvidenceLimits`; defaults reuse observe limits, minimum2048 bytes, hard5MiB/10000-span observation ceilings. Actual field/body/topology omissions remain visible. |

After exit, `session.capture_id` identifies the durable file. `persistence_status`
is `not_saved`, `saved` or `failed`; `persistence_error` is null or the safe
`capture_save_failed` category. `session.export()` returns detached finalized
capture JSON without I/O, including recovery data after a save failure when
finalization succeeded. Before finalization it raises `ConfigurationError`.
`CaptureSession` should be constructed through `capture()`; it is one-shot.

Normal execution completion means the Agent returned, not that its task succeeded.
Entry checks current storage write permission before the Agent block; later disk
failures remain possible.
Agent errors remain the original errors; cancellation remains cancellation. KUMA
saves failed/aborted execution with whatever evidence was actually retained. If
the disk also fails, it does not replace the original Agent exception; inspect
persistence_status/error and the in-memory export. On normal completion, save
failure raises a safe `ConfigurationError` rather than pretending persistence worked.

`list_captures(*, repo_path=".", storage_path=None, limit=20)` returns metadata-only
summaries, newest local file first. limit is integer1..100; no automatic pagination,
task/body output, authentication or network call. Each row contains capture_id,
execution_status, capture_status, span_count, operation_counts and reasons. Counts
refer only to retained actual model/tool/other spans, not inferred activity.

`export_capture(identifier, path, *, repo_path=".", storage_path=None)` atomically
exports the durable task-bound document to a new caller-selected file and returns
its absolute Path. The parent must exist; existing/link/unsafe paths are rejected.

`judge_capture(identifier, *, repo_path=".", storage_path=None, client=None,
requirements=None, idempotency_key=None)` explicitly returns a completed/stopped
public review and retains the validated response locally. identifier is a local
capture ID; client is an optional KumaClient, default ordinary Kuma credentials.
requirements optionally adds known rules while retaining the original task.
idempotency_key is optional8..200 ASCII letters/digits/`._:-`, first character
alphanumeric; None derives the stable key. Empty evidence, malformed key, invalid
rules and currently unwritable result storage are rejected before upload/Judge.
The returned rules hash must match the submitted task/rules. Auth/scopes, credit,
timeout and service failures retain existing `KumaError` behavior, no hidden retries.

## Installed CLI contract

All commands accept `--repo-path` (default `.`) and `--storage-path` (default external
user storage). Use the original path arguments when selecting a custom store or
working from another directory. There is no daemon, remote collector or database.

| Command | Arguments and behavior |
| --- | --- |
| `captures list` | Optional `--limit` integer1..100, default20. Prints only local summaries. An absent/unreadable store fails clearly without creating one. |
| `captures export ID` | Required local ID and `--output` new path. Writes complete `kuma.capture.v1` JSON atomically; no overwrite, network or fee. |
| `captures judge ID` | Required local ID and `--output` new path. Optional `--idempotency-key`, `--requirements` advanced UTF-8 JSON file ≤256KiB, `--base-url` public Kuma Backend URL (or KUMA_BASE_URL/default hosted URL), and `--timeout` positive finite per-request seconds, default180. Never a model-provider URL. |

Judge CLI preflights its output and SDK result-store write permission before paid
work. A future disk fault/collision can still occur. The validated review is kept
in external capture storage before publishing the requested output; an output
collision never replaces another file. Recover with the same capture/rules/key and
a new output path. If even local retention fails, the completed server review is
recoverable using that same logical request. No later output failure refunds an
already completed review or silently requests another one.

CLI exit0 means successful local operation or completed review; it is not a task
success verdict. Judge exit2 saves an explicit stopped report/coverage; exit1 is a
safe local/API failure. Invalid command syntax uses normal argparse exit2. Output
filenames, rule files and credentials are never automatically discovered.

## Durable data, privacy and evidence gaps

`kuma.capture.v1` has exactly schema_version, capture_id, requirements, observation
and instrumentation. capture_id is `cap_` plus32 lowercase hex characters. The
requirements field uses the existing v1 task/tool contract. observation is the
closed, redacted [observation contract](observation.md), retaining original span/
trace/parent IDs, timestamps, recorded arguments/results/status and loss accounting.
instrumentation contains only framework and status (`application_owned`,
`kuma_enabled`, `kuma_reused` or `external_binding_unverified`).

Captures are immutable no-replace UTF-8 JSON files under the external parent's
`.kuma/captures`, at most6MiB each, with bounded no-follow reads. Review snapshots
are content-addressed there, at most8MiB, and identical bytes are deduplicated.
There is no automatic historical deletion, indexing service or new billing tier.
Advanced task/tool rules remain the [existing requirements schema](trajectory-platform.md).
The hosted prepared submission still has its existing4MiB limit: a larger saved
capture is exportable, but Judge preparation refuses oversize input rather than
silently shortening it. Retained history is owned by the local user.

External directory separation is not a process sandbox; an Agent with the same OS
permissions may still access it. Recognized-secret redaction and existing whole-
field omission apply before saving/submission, not a guarantee of detecting every
unknown secret format. User-owned exporters preserve their independent egress
behavior. No capture content or raw native errors are printed in CLI summaries.
Context loss, hidden/unrecorded bodies, filtered fields and sampling are not proof
that an Agent avoided tools or succeeded. Review the recorded scope and gaps.

## Explicit original content

KUMA 0.7.0 adds a per-operation raw-content option. This minor-version feature
requires a deliberate upgrade; it does not automatically install or interrupt an
Agent. The default remains protected: recognized sensitive values are redacted,
preserving safe structure and recorded gaps. To retain original values without
recognized-secret redaction, opt out **before capture starts**:

```python
from kuma import capture, judge_capture

with capture(task, framework="langgraph", redact_sensitive=False) as recorded:
    answer = my_agent.invoke({"messages": [("user", task)]})

document = recorded.export(redact_sensitive=False)
review = judge_capture(recorded.capture_id, redact_sensitive=False)
```

The final line explicitly uploads and requests paid Judge. Original content can be
saved as local plaintext, retained in private Core and sent to the configured model
provider, including repair attempts. Only share content you are authorized to share.
`redact_sensitive` accepts only a Boolean, defaults to `True`, and applies only to
that operation. Each independent read, export, upload or Judge needs explicit `False`
again. It is not a global setting or a tool exemption. Auth, owner, private-field,
size, finite-JSON and charging boundaries stay unchanged.

Each outer raw operation emits `kuma.RawContentWarning` before SDK retention,
persistence or transport, without source values or secrets. Internal substeps do not
duplicate it and no interactive confirmation is needed. Standard warning filters
apply: warnings-as-errors stops before effects. An original Agent exception remains
primary on exit. The SDK does not change the user's external exporters.

Local raw wrappers carry `content_privacy: "raw"`. Default readers refuse them,
rather than silently changing retained bytes or hashes. Already-redacted or upstream-
dropped data cannot be recovered; there is no raw shadow backup, and existing gaps
remain truthful. Logs, exceptions and CLI summaries stay protected in both modes.

```sh
kuma captures list --no-redact-sensitive
kuma captures export cap_REPLACE_WITH_RECORDED_ID --output capture.json --no-redact-sensitive
kuma captures judge cap_REPLACE_WITH_RECORDED_ID --output review.json --no-redact-sensitive
```

Warnings go to stderr; exported captures and saved reviews may contain originals.
Media handling is independent (`--reject-media` selects legacy media rejection).
Automatic keys include explicit raw policy; default and explicit `True` keep old keys.
A manual direct key cannot be recovered under a changed policy. Experiment parent
seeds produce new child keys when policy changes, which may request new paid reviews.
There is no automatic less-protective retry.

## Capture privacy and operation provenance

By default, capture/trajectory review additionally redacts recognized email addresses, IPv4
spellings and user-home paths before local persistence and review preparation.
This matches the review service's known-PII boundary, not a promise to discover
all personal data. Original Agent inputs and user exporters are not modified;
ordinary source references and source fingerprints remain unchanged. Retained
model/tool bodies expose `redacted` status and capture reasons, rather than
pretending their original content was fully preserved. This does not change the
privacy policy of ordinary Case/Run Evidence.

For the supported KUMA-managed LangChain integration, callback `run_type` from
the exact same run/span supplies operation identity when native
`gen_ai.operation.name` is absent. `llm`, `tool`, and `chain` map to `chat`,
`execute_tool`, and `invoke_workflow`. Span names and model tool proposals never
establish model/tool execution. Existing native identity, including unknown
values, wins; external instrumentation is not patched or rebound.

Optional span `operation_source` has exactly `source="langchain_callback"`,
`run_type` (`llm|tool|chain|retriever|unknown`) and `openinference_kind`
(`LLM|TOOL|CHAIN|AGENT|RETRIEVER|unknown`). It preserves the original vendor kind;
the ended vendor span and user exporters remain unchanged. Conflicts and unknown
types are visible as `trace_operation_type_conflict` and
`trace_operation_type_unknown`. Unknown/retriever callbacks cannot promote a
span to model/tool. Missing model bodies retain `trace_model_content_not_recorded`.
These are client observation claims, not server-certified execution. Historical
objects without this optional field remain valid.

If KUMA installs a hook but cannot attach its source callback, capture setup fails
with a configuration error. Retrying repairs or rejects that same owned hook;
it is not relabeled as externally configured success. If an owned callback later
cannot resolve its span identity, the capture window reports an unknown-type gap
without inventing per-span provenance. Original callback results and exceptions
still propagate, and callback-local context is always reset.

## Reproduce without a paid model

From a source checkout install the pinned optional matrix, then:

```sh
python examples/capture_lifecycle.py --framework langgraph --repo-path /existing/agent --storage-path /existing/external
```

The example executes a real graph/tool/chat callback; only the external model is
replaced. It prints the durable ID and actual capture status, without uploading or
Judging. Use the installed CLI above for separate-process export. The source-side
`tools/verify_capture.py` verifies real frameworks plus separate-process CLI/Judge
HTTP recovery against a recorded synthetic protocol response. Set
`KUMA_RUN_INSTRUMENTATION_TESTS=1` for the optional real matrix; skipped optional
tests are not a successful integration run. The HTTP fixture is a protocol test,
not an actual quality assessment of the sample arithmetic task or live billing.
