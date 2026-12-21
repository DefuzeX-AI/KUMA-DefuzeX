# Observe an Agent locally without evaluation

Optional [cloud storage](cloud-observations.md) requires a separate explicit
call. `observe()` and `export()` never upload automatically.

The current source candidate retains content by default and exposes `mask_spans`
and `@block`. These unpublished changes are not in official0.7.5; its historical
protected defaults must not be confused with the source behavior described below.

For pinned, executable OpenAI/LangChain/LangGraph examples with network disabled,
see [instrumented examples](instrumentation-examples.md).

`kuma.observe()` records supported spans from an **already instrumented** Agent.
It does not run your Agent, create a Case, call Judge, read credentials, contact
KUMA, upload data or spend service credit. This local API works without an account.
It is distinct from `create_run`, which implements a Case-to-Judgment evaluation.

## Runnable local example

This API is available in KUMA **0.3.0 or later**. A published installation supports
`kuma.observe`. To run the repository example below, use a source checkout and
run these commands **from its repository root**, where `pyproject.toml` and
`examples/local_observation.py` exist:

```bash
python -m pip install -e ".[otel]"
python examples/local_observation.py
```

The example file is part of the source checkout, not an installed-wheel command.
It performs arithmetic and creates actual local OTel tool spans. It uses
no model or network. In an existing Agent, use its provider and instrumentation:

```python
import kuma

# Your Agent has already configured the global OTel TracerProvider.
with kuma.observe(external_run_id="job-42") as observed:
    result = my_agent.run("your task")

print(observed.render_text())
export = observed.export()  # Detached JSON, retaining the stored privacy marker.
observed.save("observation.json", root=".")  # explicit; new file only
```

Replace `my_agent.run` with your actual Agent call. `observe` does not install a
provider, auto-instrument frameworks, configure exporters or change sampling.
Without compatible instrumentation, the Agent still runs and the report says
`capture_status="failed"` with `trace_capture_failed`. Empty capture is **unknown**,
not proof that no tools were used. Supported OpenInference mappings are described
in [OpenInference capture](openinference.md); this is not a claim that all Agent
frameworks or every instrumentation version are supported.

## Arguments and results

| Argument | Default | Meaning |
| --- | --- | --- |
| `tracer_provider` | `None` | Existing provider with `add_span_processor`; `None` resolves the global provider at context entry. Unavailable/incompatible providers degrade capture without blocking the Agent. |
| `external_run_id` | `None` | Optional caller-owned correlation ID, 1-128 ASCII characters: initial letter/digit, then letters/digits/`.`/`_`/`:`/`-`. Not an authorization token; sensitive IDs are rejected. |
| `external_invocation_id` | `None` | Optional invocation ID with the same constraints, independent of the run label. |
| `limits` | `TraceEvidenceLimits()` | Existing bounded Trace policy. Observation requires at least 2048 total bytes; additionally caps the entire export at 5 MiB and 10000 retained spans. Default retained-span cap is 200. |
| `mask_spans` | `None` | Optional synchronous sparse span hook, finalized once before export/save; see [mask contract](capture-lifecycle.md#user-selected-local-content-rules). No hook means no content masking. |
| `redact_sensitive` | `None` | None or False retains content under mask/block and structural limits. True is rejected before collection. Local derivation inherits the saved marker; no remote consent is granted. |

`observe` returns a one-shot `ObservationSession` supporting `with` and `async with`.
After exit:

- `export()` returns a detached JSON graph. Mutating it cannot alter the session.
- `render_text()` returns a concise timeline of span name, operation, duration and
  OTel status, plus completeness and gap reasons. It does not print body content.
- `save(path, root=...)` returns the published absolute `Path`. Both arguments are
  required. Relative `path` is relative to `root`, not process cwd. The root and
  destination parent must already exist; paths must stay within root. Links,
  reparse points, mount escapes and overwriting existing files are rejected.
  Publication is atomic, with owned descriptors and temporary files cleaned up.
  This call is explicit and separate from context exit; save failures therefore
  cannot replace an Agent exception. No automatic directories or files are made.

Invalid IDs raise `ValidationError(code="observation_invalid")`. Invalid limits,
re-entry, unfinished export or unsafe/failed save raise `ConfigurationError`.
Local errors do not expose raw OS messages or host paths through exception chains.

## Capture lifecycle and privacy

Capture includes spans **started and ended inside** the context. Spans started
before entry are not adopted; spans still open at exit are counted as
`trace_span_outside_window`. Nested contexts own only their own starts. Async
tasks inherit Python ContextVars; plain new threads must explicitly propagate
context if they should belong to an observation. Concurrent observations are
isolated. Cross-thread endings of registered spans retain their original owner.

Exit never calls the provider's flush or shutdown: user exporters may perform
network I/O and remain wholly user-owned. One inert reusable processor remains
attached per provider because OTel has no public detach operation; session
registrations are removed at exit. KUMA installs no background worker or exporter.

New observation collection does not run the built-in credential/PII redactor.
Only the caller's span mask and `@block` transform/exclude observed content;
finite JSON, body/aggregate limits and source identities remain enforced. Raw span
attributes can be richer; resource/event and classic/protected/cloud rules remain
separate. No file scan, hidden reasoning or unobserved tool execution is invented.
Review retained content before sharing it. Under pressure the largest whole
optional state/model/tool fields are omitted before dropping span identities;
large tool results do not evict many small model messages. No body is partially truncated.
Sampling, filtered attributes, unavailable bodies and incomplete topology remain
visible in `reasons`, `capture_summary`, `dropped_count` and `truncated`.

Agent exceptions propagate unchanged. The export retains only a categorical
execution status, not exception messages, reprs or tracebacks. A normal context
exit means `execution_status="completed"`, **not** a passing evaluation. An ordinary
exception means `failed`; interruption/cancellation means `aborted`.
`duration_ms` is client monotonic context elapsed time (including user waits), not
model compute time or server queue latency. Values beyond 24 hours are `null`.
`evaluation_status` is always `not_performed`; no cost or usage zeros are fabricated.

## Local export schema

The closed `kuma.observation.v1` object contains:

| Field | Type / meaning |
| --- | --- |
| `schema_version` | Literal `kuma.observation.v1`. |
| `observation_id` | Locally generated `obs_` plus 32 lowercase hexadecimal characters; no Case or account identity. |
| `external_run_id`, `external_invocation_id` | Validated caller labels or `null`. |
| `execution_status` | `completed`, `failed`, `aborted`, or `unknown`; not a Judge verdict. |
| `evaluation_status` | Literal `not_performed`. |
| `duration_ms` | Integer 0..86400000 or `null`, context elapsed time. |
| `sdk_version` | Version of the collecting SDK. |
| `spans` | Existing normalized Trace spans, ordered by start time and identity; supported optional `model_content` uses `kuma.model_content.v1`. |
| `capture_status` | `complete`, `partial`, or `failed`, consistent with losses; empty capture is failed/unavailable. |
| `capture_summary` | Existing `defuzex.trace_capture_summary.v1` counts and topology facts. This API observes spans, not native log records; log counters are zero. |
| `reasons` | Sorted existing stable Trace gap/reduction reasons. |
| `dropped_count` | Nonnegative bounded aggregate loss count. |
| `truncated` | Whether span-side truncation/loss was observed; body field statuses independently describe omissions/redaction. |
| `content_privacy` | Literal `raw` on new retained-content observations; absent on historical protected objects. Local default export/save inherits this marker without re-filtering. |

Canonical export uses sorted keys, compact JSON, ASCII escaping and finite values.
Cloud history is a separate explicit protected feature; it does not gain raw
permission from this local marker or mask. This local API never uploads on exit.

## Budgeting large graphs (0.11.3)

Local observations enforce the smaller of `limits.max_total_bytes` and 5 MiB,
including the complete canonical JSON envelope and raw marker. Requesting 64 MiB
does not increase this ceiling. Large non-boundary attributes (such as repeated
chain state) compete with whole model input/output and tool argument/result fields
by actual canonical size. State is released first when it can free enough room;
otherwise the largest whole model/tool body is omitted and the remaining deficit
is reconsidered before sacrificing another body. This preserves
small messages, arguments, identity, error status and usage where possible. Omitted
model fields or tool_content_status.arguments/result use existing `size_limit`,
with their existing model/tool size-limit reason; original aliases are also removed.
Existing reasons and dropped-field counts expose omissions; missing parents
remain explicit topology gaps. Small observations are unchanged. Masking runs
after collection and cannot recover discarded content; oversized masks fail closed.

Actual model/tool loss emits a fixed nonfatal RuntimeWarning; warning-as-error
does not replace application execution. Compare retained counts, field statuses
and `capture_status`/`reasons` with actual calls. Uninstrumented activity cannot be
inferred. Historical missing content cannot be restored. The optional GenAI backend
can avoid repeated framework state but is not switched on automatically and does
not guarantee capture for every client.

Local 5 MiB is distinct from the existing 4 MiB prepared review bundle. For graphs
intended for review, start with `TraceEvidenceLimits(max_total_bytes=3 * 1024 * 1024)`
to reserve preparation overhead, keep bulky tables outside state, and mask
unnecessary attributes. This is headroom, not a guarantee for arbitrary content;
preparation still validates its independent limit locally. No server limit,
upload consent, provider request or shared Run budget changes.

## Offline verification

From the SDK source checkout with test dependencies installed:

```bash
PYTHONPATH=src KUMA_DISABLE_UPDATE_CHECK=1 python -m unittest tests.test_observation -v
PYTHONPATH=src KUMA_DISABLE_UPDATE_CHECK=1 python examples/local_observation.py
```

Tests use real OTel span lifecycles and temporary local files, forbidding outbound
socket connections during observation. Windows event-loop wakeup sockets are
initialized before this assertion; no Backend/Core/model service is contacted.

The existing public capture job installs `examples/requirements-instrumentation.txt`
and sets `KUMA_RUN_INSTRUMENTATION_TESTS=1`; `python tools/verify_capture.py ObservationBudgetTests`
runs the budget controls there. Base-only installations run the local core controls
and explicitly skip OTel-dependent cases, without adding an SDK dependency.
