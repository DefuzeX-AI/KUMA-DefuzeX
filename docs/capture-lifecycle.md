# Capture normal Agent execution, export, then Judge

## Unreleased identity and run grouping follow-up

`capture(task, run_name="nightly-1", persist="local")` supports with, async with
and decorators. OpenAI/AsyncOpenAI `client.capture` accepts the same option.
New run names are exact safe UTF-8 strings of 1..200 characters without surrounding
whitespace; None omits the field. Unlike transient `name`, `run_name` is saved in
the capture and forwarded on consented automatic upload, explicit upload/recovery,
`KumaClient.review(cap_id)` and the compatible `judge_capture` helper. It is not
recorded Agent identity. Nested decorated helpers may omit it or repeat the outer
value, but cannot silently change the outer task's grouping name.

Named recovery binds the exact label with source content before HTTP; changing it
cannot reuse an existing sidecar/body/key. Unnamed archive bytes and default keys
remain unchanged. Existing explicit `trajectory.upload(..., run_name=...)` and
`upload_atif` retain their previously supported safe 200-character metadata
contract; the new strict capture/list checks do not narrow those older uploads.
Use `workspace.request("traces.list", {"run_name": "nightly-1"})` for exact,
case-sensitive matching, not prefix/substring matching. Explicit None/blank names,
surrounding whitespace and combining a name with `ungrouped=True` reject locally.

`atif_events`, `prepare_atif` and `upload_atif` require explicit nonblank
`agent.name` and `agent.version` (each at most 200 characters) on every root and
nested child. Outer upload `agent_version` is a different summary label, not a
replacement. No model/title/parent identity is inferred. Already stored artifacts
are not rewritten. New source-only behavior awaits review/publication; released
0.11.0 does not yet provide this complete follow-up. Capture/upload consent,
mask/block, raw/media gates and provider requests remain unchanged.

## Recommended capture-to-review workflow

**KUMA 0.9.0 adds KumaClient.review and the review command; 0.8.x does not
include them.** Capture locally without credentials, then explicitly
review that saved trajectory. No automatic paid Judge runs after capture.

```python
from kuma import KumaClient, capture

with capture(task, framework="langgraph", persist="local") as recorded:
    answer = my_agent.invoke({"messages": [("user", task)]})
review = KumaClient(timeout=30).review(recorded.capture_id, redact_sensitive=False)
```

```sh
python -m kuma review cap_REPLACE_WITH_PRINTED_ID --no-redact-sensitive --output review.json
```

Local capture/export retain plaintext after user mask/block exclusions; they do
not require login or authorize remote egress. The explicit review call needs the
existing upload/Judge scopes and original-content choice. Browser upload consent
alone cannot authorize Judge. Remote protection/media flags remain True/True by
default; neither a local setting nor the source ID bypasses them.

The same method reviews an already stored trace ID or resumes a known public
native L1 operation UUID, not a classic Case/Judge UUID. Recovery performs only
status reads. ATIF/Mapping/path inputs
are not guessed; explicitly upload ATIF first and pass its trace ID. See the
[single review contract](api-reference.md#kumaclientreview) and
[source/recovery guide](trajectory-platform.md) for parameters and shortest examples.
Legacy helper/CLI details and version migrations are collected at the end.

Capture was introduced in KUMA 0.5.0. Official 0.8.0 includes content-preserving
defaults, mask/block interfaces and versioned upload consent; historical 0.7.5
used protected collection defaults. Private native L1 review methods are not
part of the published 0.8.0 SDK; see the [review entry-point matrix](trajectory-platform.md#choose-a-review-entry-point).

Opt in once around your normal Agent call. KUMA wires the selected supported
instrumentation, records actual ended calls and saves a local capture. Content is
retained unless your `mask_spans` callback transforms it or `@block` excludes it;
there is no implicit credential/PII redaction. A later SDK command exports or
explicitly reviews that capture. Basic use needs no ATIF or requirements file.

## Local ATIF assembly

Version 0.11.4 prepends one source-bound user task from the finalized capture
objective. Later steps represent actual recorded model outputs. Input history is
context and never becomes additional user turns. Text-only GenAI assistant parts
render as text. Media, reasoning, multiple candidates and unknown structures stay
canonical JSON with original source spans. Existing ATIF imports are unchanged.
See the [custom-Agent mapping and offline check](custom-agent.md#map-your-agent-without-a-custom-adapter).

### Decorate one complete invocation or exclude a dynamic scope

```python
from kuma import block, capture

@block
def private_step():
    return run_private_tool()  # Still executes; KUMA does not record this scope.

@capture(task="My task", framework="openai", auto_upload=False)
async def run():
    private_step()
    return await run_agent()
```

Each decorated invocation receives a fresh capture ID, local document and independent
upload state. Sync functions use the existing synchronous exit; coroutine functions
stay captured through the actual await and use async exit. Exceptions/cancellation
propagate with the existing local-first and original-Agent-error priority. For direct
per-call export, bind or status access, keep using `with capture(...) as session`;
there is deliberately no racy shared `last_session`. `client.capture(...)` supports
the same decorator semantics. Generator/async-generator functions and non-function
callables are rejected at decoration, before execution. No task/arguments/Agent
identity is inferred from a function name. Decoration does not execute or upload.

`@block` excludes intercepted span starts in its context and dynamic subcalls,
including awaits. Late span endings cannot restore excluded content. The fixed
root gap `user_blocked` and existing observed/dropped counters describe only actual
intercepted span starts; a block emitting no span records the gap but adds zero.
No-span captures retain the existing failed/unknown interpretation, not success.
No excluded function name, input/output or body is retained by KUMA or recoverable
through local export, ATIF, automatic/explicit upload. This does **not** control
application-owned exporters or track returned values into later independent calls.
The exclusion belongs to capture/observe; a separately configured classic Run
Trace collector is not controlled by this decorator.

Nested block and concurrent tasks remain isolated. For an ordinary executor,
create `session.bind(worker)` **inside the blocked scope**, or decorate the actual
worker with `@block` before binding it. A worker bound earlier while unblocked
keeps that earlier context: submitting it from a later blocked parent does not
carry the parent's exclusion across the thread boundary. Same-thread invocation
does preserve the caller's active exclusion. No executor is patched and no causal
propagation is inferred. Calling an already-decorated function inside block bypasses capture
and executes/awaits the original function without new persistence or upload.
Both decorator orders preserve the business result/exception; capture outside block
can save its own task metadata and a gap with no excluded body. Constructing or
explicitly entering a new with/async-with task capture inside block is unsupported
and rejected before task retention/persistence. Observation
scopes inside block retain only safe metadata/gaps. Protocol/type/size/association
boundaries remain: decorators do not make malformed attributes valid. Rich raw
span attributes are distinct from the unchanged resource/event/classic/protected
rules. `instrument` selects process-wide hooks through existing locking and
ownership; it creates no ambient collector and does not uninstall hooks.

The decorator ergonomics build on Moshiii's proposal in
[KUMA PR182](https://github.com/DefuzeX-AI/KUMA-DefuzeX/pull/182), implemented through
the canonical session lifecycle rather than its draft collector implementation.
Cloud readers must support `user_blocked` before new gap-bearing data can upload;
the SDK does not hide rejection or silently remove the gap for an old server.

### User-selected local content rules

`capture`, `observe` and `OpenAI/AsyncOpenAI.capture` accept `mask_spans`.
This replaces the unpublished `CapturePrivacyPolicy`/`privacy_policy` interface;
there are not two filtering pipelines. No hook means content is retained, except
for `@block` and structural/size boundaries. No built-in secret/PII filter is added.
The callback is span-only: callers supply appropriate task/requirements themselves.

```python
from kuma import capture, capture_to_atif
from kuma.mask import MaskSpansResult, SpanPatch

def remove_model_input(*, params):
    return MaskSpansResult({
        span_id: SpanPatch(delete_attributes=("input.value",))
        for span_id, span in params.spans.items()
        if "input.value" in span.attributes
    })

with capture("My task", mask_spans=remove_model_input, auto_upload=False) as recorded:
    run_agent()  # Existing instrumentation observes the caller-owned execution.
source = recorded.export()
atif = capture_to_atif(
    source, agent_name="MyAgent", agent_version="1"
)
```

The synchronous callback receives recursively read-only detached snapshots once,
after collection stops and before any finalized export/save/upload. It returns
None/no-op or sparse patches: delete keys first, then set bounded replacement values.
Use effective `input.value`/`output.value` for canonical model bodies. Redundant
aliases cannot restore a removed body. Missing bodies cannot be fabricated; actual
roles/call IDs, operation/usage and topology cannot be forged. Names/resources are
read-only. `trace_mask_applied` records an actual transformation, not verified
secret detection; existing losses remain. A callback cannot see blocked content.

Callback failure or invalid patches prevent unmasked export/save/upload. On normal
completion a fixed error is raised; the original Agent error wins otherwise.
Async finalization offloads synchronous callback work, but cancelled tasks never
publish its later result. Arbitrary Python callbacks are not sandboxed or forcibly
terminated; coroutine/generator callbacks are rejected. External exporters remain
independent. Callback code is not serialized; recovery reuses the saved bytes/key.

Default attribute capacity is128; explicit limits such as129 remain supported.

For observed Chat streaming input with literal `stream=true` and a
`chat.completion.chunk` output, absent/blank terminal choice reasons add
`trace_model_completion_unconfirmed`. Partial recorded output remains present;
the gap is computed before masking and cannot be erased by supplying a terminal
field in a patch. A terminal reason such as `length` confirms a protocol ending,
not task success or a naturally complete answer. This rule does not infer stream
completion from span names/status or apply to Responses or nested business JSON.
Raw capture retains ordinary scalar/short scalar-array attributes instead of a
keyword allowlist. Known body keys use whole ASCII-canonical finite JSON up to4MiB,
not truncated prefixes. Existing aggregate Observation5MiB/Core bundle4MiB limits
still win. Resource/event and protected/cloud/classic contracts do not widen.

Collection accepts `redact_sensitive=None` (default) or False. Explicit True is
rejected before retention with a migration error: use a span masking callback,
not a silently ignored protection request. A value-free warning precedes capture.
New data keeps the existing raw marker: built-in protected admission is not asserted.
Local export/save/ATIF/preparation inherit the stored marker when the flag is omitted;
they do not re-filter retained content. True rejects a raw artifact. Historical
protected captures keep their bytes/hashes, and removed content cannot be restored.

**Local rules are not upload consent.** A new browser authorization must explicitly
approve `content_policy=user_rules_v1` and automatic upload. Old grants, manual keys
and environment keys do not grant this permission. After durable acknowledgment,
the matching profile is reused without per-capture confirmation. Use `kuma login
--new` to approve the new scope; the SDK never opens it automatically. Local saving
remains available without credentials. Local/off overrides and revocation still
prevent dispatch. Rule configuration is not stored in artifacts or diagnostics;
recovery reuses saved content, not new rules. Explicit remote low-level upload/Judge
retain their own raw flag and fee contracts. Logs remain protected; external
exporters are independent. See [browser consent](browser-login.md).
Task/profile fields, resource metadata and span names are not filtered by this
hook. Do not rely on a span patch to sanitize them; choose appropriate inputs.

### Optional process hooks and active task lookup

`kuma.instrument("openai")` installs/reuses the existing optional hook under its
ownership lock; it does not create a task, archive or upload. Subsequent
`capture(task=...)` may reuse that selection. Explicit provider/framework options
win. `framework=None` (omitted) uses the selected integration or existing wiring;
explicit `framework="existing"` bypasses that selection, as does an explicit provider.
`instrument(False)` clears future selection only; it does not uninstall hooks.
`instrument(True)` reads KUMA_CAPTURE_FRAMEWORK; `instrument()` additionally
requires KUMA_INSTRUMENT enabled. Missing/invalid selection fails safely and leaves
the prior successful selection intact. Application exporters are never replaced.

`active_capture()` returns the current active task session, or None outside it,
inside block, or after its window closes. `session.name` is an optional transient
label, defaulting to a decorator's function name, never a recorded span/Agent ID or
archive field. Capture roots cannot nest; use ordinary child OTel spans inside one
root. Separate concurrent roots remain context-local. Existing session export,
bind and persistence/upload status APIs remain usable; no proxy handle replaces them.
The interface names follow Moshiii's PR182; KUMA retains its independently tested
lifecycle, exclusion and consent implementation rather than the draft implementation.

The SDK uses `capture_to_atif` on finalized captures before new trajectory
imports. It also remains available for local export. Supply both identity fields
to override the recorded identity for that conversion. With neither field, the
SDK uses a single named root agent span or falls back to marked recorder metadata.
See [Agent identity](genai-capture.md#agent-identity) for the selection rules.
The existing observation store is separate. Equal start timestamps preserve
the recorded capture order. When different instrumentation clocks disagree by
at most a microsecond plus epoch-float rounding, a completed span can retain its place ahead of a later
registration. The original timestamps remain unchanged. Presentation order
does not establish causality across concurrent work. Earlier SDKs sorted
ties by IDs, so original order cannot be recovered from those historical captures.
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

The original capture is never changed. Re-exporting an older capture with a named
root agent can produce a different ATIF trajectory ID because identity participates
in its digest. No synthetic reasoning, token/cost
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
- Step order uses start times and recorded order for ties and clock rounding, a presentation
  order only. It does not linearize parallel causality or invent subagents.
- Explicit text stays text, including literal JSON answers. Tool-only steps have
  empty messages; mixed supported text/tool-call outputs preserve recorded text
  order and put calls/results only in structured fields. Unknown, multi-candidate,
  null, media and reasoning bodies remain source-only with an empty message and
  original typed metadata. The upload gate rejects unresolved projection gaps
  rather than treating serialized protocol JSON as a conversational reply.
  Standard AIMessage response/usage metadata and empty invalid-call lists do not
  obstruct recorded text. Nonempty invalid-call lists remain unresolved. Actual
  ToolMessage result IDs are recognized; conflicting explicit IDs fail local checks.
  KUMA-owned framework callbacks preserve actual structured tool inputs and
  completion outcomes. A standalone dispatch without a provider call ID uses a
  local execution ID derived from its recorded trace/span IDs, never a guessed
  proposal ID. Verified ToolMessage text becomes the displayed result while the
  underlying structured evidence remains in `extra`. The exact same decorated
  callable dispatched by an owned supported tool hook is recorded once; distinct
  calls, unknown custom dispatchers, and nested tool execution are not merged.
  A missing request-model name does not suppress genuine recorded model content.
- Empty captures without projectable activity fail safely rather than invent an
  empty step. Actual standalone tool dispatches retain their call IDs and observed
  results; they are not model proposals. Completed captures without a real final
  reply fail the upload gate. Historical role/name-only message metadata remains unmapped
  even if an older capture labeled it present; explicit null/empty content is distinct.
  Four-MiB/depth-32 preparation limits apply to the complete
  projection; extra metadata can make a large capture exceed those limits. No truncation.
- Previously removed content cannot be restored. Local export and conversion
  inherit the capture marker; raw data does not need repeated flags. Explicit
  remote low-level operations retain their separate choice and authorization.
  Each outer local operation warns about plaintext. Logs/errors never include bodies.

The root derived trajectory coordinate binds the selected (protected or explicitly
raw) capture plus Agent declaration; `source_sha256` binds the selected capture JSON,
not unavailable original secrets. Changing declarations changes the derived coordinate.
Uninstrumented activity remains unknown; a valid ATIF document is not a completeness
or behavioral-success claim.

## Normal use

Install the extra matching your Agent, for example:

```sh
python -m pip install -e ".[capture-genai-langgraph]"
```

GenAI is the default for a named framework without a prior selection. To keep
OpenInference, install `[capture-langgraph]` and pass
`instrumentation_backend="openinference"` with `framework="langgraph"`.

Run the command from this source checkout, or install the matching extra from
the released package. Keep your Agent's normal
model/tool configuration. Wrap its ordinary invocation:

```python
from kuma import capture

task = "Find the opening hours and cite the page you used."
with capture(task, framework="langgraph") as recorded:
    answer = my_agent.invoke({"messages": [("user", task)]})

print(recorded.capture_id)
print(recorded.persistence_status)
```

`my_agent` is your existing configured Agent. KUMA does not replace its model,
tools, runtime or input. No Kuma credential is needed for this local phase. Set
the original task at the start, before observing the outcome. Unknown tools remain
unknown; KUMA does not invent tool rules, reference answers or task success.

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
python -m kuma captures judge cap_REPLACE_WITH_PRINTED_ID --output review.json --no-redact-sensitive
```

The key needs `sdk:observe` and `judge:run`. No DeepSeek, OpenRouter or storage
credential is required. Agent runtime model/tool credentials are independent.
The raw flag is an explicit choice for this remote Judge operation; new captures
are raw-marked even after a user mask. Historical protected captures may omit it.
Local list/export never upload. Ordinary capture stays local unless an explicitly
approved [browser login profile](browser-login.md) enables automatic upload within
its consent scope. `auto_upload=False` disables it per scope. New retained-content
captures require `user_rules_v1` consent; legacy profiles remain protected-only. No capture
automatically invokes Judge. Explicit `judge` uploads
the saved observation and bound task, then invokes the existing fixed-fee service.
Only a completed validated review settles the configured Judge fee. It never
regenerates Cases or reruns your Agent.

If the outcome is unknown after timeout, run the same capture/arguments again. The
default logical key hashes the immutable capture ID and exact prepared submission.
Changing only the output filename does not request a new review. Changing rules or
explicitly selecting a new `--idempotency-key` does. Existing service idempotency
protects the same logical request; KUMA does not retry model calls automatically.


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
not reassigned to a new session. Independent observations retain explicit ownership;
nested capture task roots are rejected. The calling context is restored after return
or failure.

When a compatible provider produces no completed spans in the session, KUMA emits
a non-fatal English `RuntimeWarning` pointing to instrumentation and worker
binding. Even warning-as-error settings cannot replace the Agent outcome. The
existing `capture_status`/`reasons` remain authoritative; unknown unbound activity
has no inferred count or ownership. `persistence_status="saved"` only means the
document was saved, not that any spans were captured. Inspect `kuma captures list`
or the exported observation before Judge; zero retained spans are rejected locally.

## Capture boundaries

The table records the historical 0.5.0 OpenInference integration matrix, not the complete current
wrapper test inventory. Later sync/async Chat/Responses and stream evidence is
documented in [OpenAI capture](openai-capture.md). Current omitted framework=None
uses instrument's selection, falling back to existing wiring; explicit existing
overrides selection.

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

`capture(task, ...)` returns a one-shot `CaptureSession`; construction validates
local options and entry performs setup. The [API reference](api-reference.md#capture)
owns the complete current signature, including name, mask_spans, raw-policy and
upload/persist options; the table below explains the original task/storage inputs.

| Argument | Meaning |
| --- | --- |
| `task` | Required original task text, nonblank1..12000 characters, retained without built-in filtering or span masking; caller input is not mutated. Choose appropriate task content yourself. |
| `framework` | None defaults to instrument's selection or existing wiring. Explicit `existing`, `openai`, `langchain` or `langgraph` overrides selection. Unsupported/missing selected integration fails before the Agent block; no runtime dependency installation. |
| `tracer_provider` | Optional application SDK-compatible OTel provider; preserved. None resolves the global/established selected hook as described above. |
| `repo_path` | Existing Agent workspace, default current directory. Used only to enforce external storage selection; no recursive Agent workspace scan. |
| `storage_path` | Existing external artifact parent, relative to repo_path or absolute, disjoint from workspace. None defaults to `~/.kuma-captures`; only this opt-in API creates its default root and `.kuma/captures`. No workspace fallback. |
| `tools` | Optional complete v1 tool policies from the [task/tool contract](trajectory-platform.md). None means unknown; [] explicitly declares no tools. Observed tool names do not become invented policies. |
| `requirements` | Optional advanced complete v1 profile retaining the exact original task as objective; mutually exclusive with a supplied tools list. No file is required for basic use. The span mask does not rewrite these caller declarations. |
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



## Installed CLI contract

All commands accept `--repo-path` (default `.`) and `--storage-path` (default external
user storage). Use the original path arguments when selecting a custom store or
working from another directory. There is no daemon, remote collector or database.

| Command | Arguments and behavior |
| --- | --- |
| `captures list` | Optional `--limit` integer1..100, default20. Prints only local summaries. An absent/unreadable store fails clearly without creating one. |
| `captures export ID` | Required local ID and `--output` new path. Writes complete `kuma.capture.v1` JSON atomically; no overwrite, network or fee. |
| `captures upload ID` | Explicit upload/resume under matching acknowledged browser consent, using the saved raw/protected marker and stable sidecar. No Judge; status/trace ID only. |

These capture utilities remain current. Use the recommended `review` command
above for new analysis; the supported older `captures judge` contract is in the
final compatibility section. Local list/export requires no login or network.


## Durable data, privacy and evidence gaps

`kuma.capture.v1` has schema_version, capture_id, requirements, observation
and instrumentation, plus `content_privacy="raw"` for raw captures. Historical
protected captures omit that marker. capture_id is `cap_` plus32 lowercase hex characters. The
requirements field uses the existing v1 task/tool contract. observation is the
closed [observation contract](observation.md), retaining original span/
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
permissions may still access it. This collection path does not run a built-in
secret/PII scan; only your mask and block choices transform/exclude content, while
size/topology rules may omit unavailable evidence with gaps. Raw remote processing
requires separate explicit intent or matching new browser consent. User-owned exporters preserve their independent egress
behavior. No capture content or raw native errors are printed in CLI summaries.
Context loss, hidden/unrecorded bodies, filtered fields and sampling are not proof
that an Agent avoided tools or succeeded. Review the recorded scope and gaps.

<a id="explicit-original-content"></a>

## Local retention versus explicit remote original content

Capture/observe/wrapper accept None (default) or False and retain content
subject to mask/block and structural limits; True raises a migration error before
retention. Local export/save/ATIF/prepare inherit the stored marker when omitted.

### Privacy and upload authority by operation

| Operation | Content choice | Remote authority |
| --- | --- | --- |
| `capture`, `observe`, wrapper capture | Omit `redact_sensitive` in new collection examples; None/False retains content subject to mask/block. True raises a migration error. | Capture saves plaintext locally; observe is nonpersistent. Neither grants upload or Judge permission. |
| Capture-aware local save/export/ATIF/prepare | Omitted flag inherits the stored marker; no second built-in scan or restoration of missing content. | No upload or Judge. |
| `upload_capture(cap_id)` / `captures upload` | Checks the stored document before dispatch; returns upload status, trace ID and safe `upload_findings` if local quality blocks upload. | Matching acknowledged browser consent is required; raw needs `user_rules_v1`. A manual key alone is insufficient. |
| `workspace.upload(submission)` / remote read or Judge | Strict bool default True; explicit False permits original content for that operation only. | Existing scopes/owner checks apply. Explicit upload is not browser auto-upload consent; Judge is a separate paid request. |

`persist="local"` (or the same environment opt-out) is a hard veto on automatic
upload for that capture, even with `auto_upload=True`; it does not stop local
saving or later explicit operations. `upload_or_local` preserves the existing
consent decision and cannot override `auto_upload=False`. These are compatibility
controls, not interchangeable guarantees of successful upload.

Remote low-level workspace operations and `judge_capture` keep their independent
strict-Boolean policy: default True protects/rejects raw input, and False explicitly
permits originals for that operation. For example:

```python
from kuma import capture, judge_capture

with capture(task, framework="langgraph", auto_upload=False) as recorded:
    answer = my_agent.invoke({"messages": [("user", task)]})

document = recorded.export()  # Inherits the raw marker; no second filter.
review = judge_capture(recorded.capture_id, redact_sensitive=False)
```

The final line explicitly uploads and requests paid Judge. Original content can be
saved as local plaintext, retained in private Core and sent to the configured model
provider, including repair attempts. Only share content you are authorized to share.
Remote `redact_sensitive` accepts only a Boolean, defaults to True, and applies
only to that remote operation. Each independent remote raw read/export/upload/Judge
needs False; local capture-derived operations instead inherit their saved marker.
It is not a global setting or a tool exemption. Auth, owner, private-field,
size, finite-JSON and charging boundaries stay unchanged.

Each outer raw operation emits `kuma.RawContentWarning` before SDK retention,
persistence or transport, without source values or secrets. Internal substeps do not
duplicate it and no interactive confirmation is needed. Standard warning filters
apply: warnings-as-errors stops before effects. An original Agent exception remains
primary on exit. The SDK does not change the user's external exporters.

Local raw wrappers carry `content_privacy: "raw"`. Local default readers inherit
that marker; explicit protected reads and remote default reads refuse raw data,
rather than silently changing retained bytes or hashes. Already-redacted or upstream-
dropped data cannot be recovered; there is no raw shadow backup, and existing gaps
remain truthful. Logs, exceptions and CLI summaries stay protected in both modes.

```sh
kuma captures list
kuma captures export cap_REPLACE_WITH_RECORDED_ID --output capture.json
kuma captures judge cap_REPLACE_WITH_RECORDED_ID --output review.json --no-redact-sensitive
```

Warnings go to stderr; exported captures and saved reviews may contain originals.
Media handling is independent (`--reject-media` selects legacy media rejection).
Remote automatic keys include explicit raw policy; remote default and explicit True keep old keys.
A manual direct key cannot be recovered under a changed policy. Experiment parent
seeds produce new child keys when policy changes, which may request new paid reviews.
There is no automatic less-protective retry.

## Capture privacy and operation provenance

Historical protected capture preparation used recognized email/IP/home-path and
credential redaction. Current capture-derived local processing does not apply it
implicitly, including after masking. A changed retained model/tool body uses the
existing `redacted` status to indicate user transformation, not verified secret
detection; missing data keeps honest gaps. Original Agent/provider requests and
user exporters are unchanged. Separate protected remote and classic Case/Run
Evidence paths retain their own scanners and admission rules; this change does
not remove those shared protections or reinterpret historical protected bytes.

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

## Compatibility and historical reference

The following supported helper/CLI contracts and dated migration notes are kept
for existing callers, with original anchors and parameters. They are not the
recommended new review workflow, and no removal date or warning is introduced.
Current raw/media/owner/size and charging restrictions above remain binding.

### Review scope and recovery in 0.6.0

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

### Legacy capture review helper

`judge_capture(identifier, *, repo_path=".", storage_path=None, client=None,
requirements=None, idempotency_key=None, accept_media_omission=True,
redact_sensitive=True, engine="legacy", limits=None, wait_timeout=None)` explicitly returns a completed/stopped
public review and retains the validated response locally. identifier is a local
capture ID; client is an optional KumaClient, default ordinary Kuma credentials.
requirements optionally adds known rules while retaining the original task.
idempotency_key is optional8..200 ASCII letters/digits/`._:-`, first character
alphanumeric; None derives the stable key. Empty evidence, malformed key, invalid
rules and currently unwritable result storage are rejected before upload/Judge.
The returned rules hash must match the submitted task/rules. Auth/scopes, credit,
timeout and service failures retain existing `KumaError` behavior, no hidden retries.

The additive compatibility engine/limits/wait parameters are available in0.9.0,
not0.8.x. Existing calls default to genuine legacy v4 with
unchanged automatic keys. `engine="l1"` selects the existing native start/wait
workflow and returns genuine v5; it does not change capture or upload consent.
Only L1 permits `limits` (the existing five strict budgets) and `wait_timeout`;
legacy rejects either non-None option before upload. Omitted wait uses660 local
seconds including queue time; a client timeout still bounds each HTTP request.
The [entry-point matrix](trajectory-platform.md#choose-a-review-entry-point)
explains the separate engine versions and published availability.

For0.9.0 compatibility callers (an explicit paid request, with deliberate original
content permission):

```python
review = judge_capture(
    recorded.capture_id, engine="l1", limits={"seconds": 600},
    wait_timeout=660, redact_sensitive=False,
)
```

L1 automatic keys include the engine and normalized default-filled limits as well
as immutable capture/submission/privacy/media choices. Manual keys stay verbatim:
allocate a distinct logical key for another engine, and never select a fresh key
merely to recover. An explicit repeated helper call uploads identical source and
re-enters the same durable start key; it does not automatically resend on error.
After known acceptance, timeout `details["operation_id"]` retains the public UUID;
existing `workspace.review_status` / `wait_review` can recover without starting
work. The CLI prints only that safe UUID on stderr when available. Unknown start
acceptance has no fabricated UUID: explicitly reuse the same input/key/modes.
Cancellation stops waiting, not the server. A failed local result save does not
undo a completed review. There is no new sidecar or implicit paid retry.

### Legacy capture Judge CLI

Shared local path options remain in [Installed CLI contract](#installed-cli-contract).

| Command | Arguments and behavior |
| --- | --- |
| `captures judge ID` | Required local ID and `--output` new path. Optional `--idempotency-key`, `--requirements` advanced UTF-8 JSON file ≤256KiB, `--base-url` public Kuma Backend URL (or KUMA_BASE_URL/default hosted URL), and `--timeout` positive finite per-request seconds, default180. Never a model-provider URL. |

In0.9.0, `captures judge` adds compatibility options `--engine {legacy,l1}`
(default legacy), `--limits FILE` (L1-only unique-key UTF-8 JSON object, ≤4096bytes,
validated against existing budgets) and `--wait-timeout SECONDS` (L1-only positive
finite total local wait; unset selects660). No upload-only browser grant is
promoted to `judge:run`; both Judge engines require that existing permission.
`--no-redact-sensitive` remains explicit original-content intent. No automatic
paid Judge is introduced.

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

### Historical protected collection defaults

Historical official0.7.0 through0.7.5 collection used protected defaults and an
explicit raw opt-out. That is **not** the collection default released in 0.8.0:
capture/observe/wrapper accept None (default) or False and retain content
subject to mask/block and structural limits; True raises a migration error before
retention. Local export/save/ATIF/prepare inherit the stored marker when omitted.
