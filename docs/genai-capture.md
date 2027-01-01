# GenAI capture and OpenInference compatibility

## Runtime acceptance versus import

`check-trace` and `IntegrationService.validate` assess recorded data. An import,
AgentTrace replay or successful upload cannot certify live instrumentation.
Keep every original capture, including failures. Compare an actual default
export and the actual SDK capture submission offline:

```sh
kuma check-trace original.json --runtime --atif exported.json --submission prepared.json --adapter adapter.py --json
```

The first file must be the saved Capture. Optional adapter source is bounded
Python text, never imported. Literal outcomes, answer checks, fixed counts,
filtering branches and policy overrides are review hints, not proof of abuse.
The optional submission is the exact prepared submission, not an HTTP wrapper.
The comparison uses recorded privacy mode and requirements. Explicit identity
or profile overrides require separate review. A local raw comparison grants
no upload permission. Compare authorized readback separately. Offline runtime
checks return 1 (incomplete) even on a match, or 2 for invalid input. Ordinary
import checks retain their existing exits. Compare the separate runtime fields.

An independent reviewer must freeze the adapter and policy first. Run trusted
synchronous code in a disposable workspace. The SDK creates two unpredictable
challenges, forces local persistence and disables automatic upload. The nonce
must reach recorded model input or tool arguments, not just task metadata. The supplied
application itself may have side effects. Run only with appropriate permission.
Use synthetic data. Local captures save plaintext by default. Use `mask_spans`
for sensitive span fields and keep secrets out of tasks and metadata. The
standalone export preserves grouping provenance. Upload preparation keeps
`run_name` outside the ATIF, so compare each artifact against its own path.

```python
from kuma.capture_v2.integration import IntegrationService

def plan(nonce, negative):
    return {"task": ("Exercise denial " if negative else "Exercise success ") + nonce}

def verify(run_agent, read_independent_ledger, provider, repo, store):
    return IntegrationService.verify_runtime(
        run_agent, plan, witness=read_independent_ledger,
        tracer_provider=provider, repo_path=repo, storage_path=store,
    )
```

`run_agent(task)` returns the actual reply. After execution, the reviewer's
`witness(task)` reads independent dispatch and reply boundaries, returning
`{"reply": text, "tools": [{"tool_call_id": original_id, "tool": name, "arguments": args, "status": "ok", "result": value}]}`.
Use ordered typed values, status `error` for an actual failed dispatch and
omit result only when absent. A raised negative attempt can have a null reply.
For deterministic cases the plan may include these facts before execution
instead of using a witness. Never read expected facts from Capture or ATIF.
The strict pair requires an actual failed dispatch on the negative trial.
Pure conversation, refusal before dispatch, unobserved IDs or unverifiable
outcomes need independent review; never add calls to pass. Retain both attempt
rows and all failed runs. This mechanism cannot authenticate the harness,
attest unseen work or prove policies stayed unchanged. Even a matched pair
requires independent review. Neither entry point performs a remote write.

After a pause/resume within one Capture, a result from another trace can
attach only to one completed proposal with a unique matching ID, name and
typed arguments, and one execution. Conflicts remain visible as gaps.

## Trusted local integrations and offline repair

Start with [the Agent decorator](custom-agent.md#one-decorator-agent) or a
built-in adapter. Use a local integration only to fill a verified gap.

```python
from kuma.capture_v2.integration import IntegrationService

instructions = IntegrationService.initialize()
# Given a saved capture dictionary and a reviewed local directory:
report = IntegrationService.validate(document, integration=directory)
if report["findings"]:
    print(report.get("repair_prompt", "Inspect the local findings."))
```

The v1 manifest names optional mapping JSON, tool definitions and Python
instrumentation. Offline replay reads declared JSON only. It does not import
the plugin, call an Agent, upload or run Judge. A mapping cannot recover
omitted evidence. For new recording, use
`kuma.capture(task, integration=directory, persist="local")` **only with trusted
code**. That explicitly runs the manifest's Python plugin with your privileges.
Review the plugin and its dependencies first. No discovery or sandbox is provided.
Declare only capabilities missing from the selected adapter. Recheck actual
arguments, results, failures and call IDs against the execution before sharing.
To retry an authorized upload using the same JSON mapping, pass the same
`integration=directory` to `kuma.upload_capture`. Existing consent rules apply.

## Choose a backend

Supported GenAI
integrations are OpenAI, OpenAI Agents SDK, Google ADK, LangChain, LangGraph and the bounded Anthropic Messages
integration described below. OpenAI Agents SDK and Google ADK require their
own optional extras in 0.11.9.

Install the matching `capture-genai-openai`, `capture-genai-langchain` or
`capture-genai-langgraph` extra, or `capture-genai-anthropic` for Anthropic. These pin OpenTelemetry GenAI instrumentors
and utilities to 1.3b0. New selections prefer GenAI. KUMA reuses owned hooks
and retains OpenInference when only that backend is installed.
For OpenInference, keep the matching `capture-openai`, `capture-langchain` or
`capture-langgraph` extra and pass `instrumentation_backend="openinference"`
to `capture`, `instrument` or the OpenAI client's `capture`. No backend is
installed implicitly when neither a framework nor a selection is provided.
Missing dependencies raise a configuration error without switching backends. Base KUMA still supports Python 3.10 and does not
import these optional packages at ordinary import time.

```python
from kuma import capture
from openai import OpenAI

client = OpenAI()  # The application owns provider credentials and request options.
with capture("Answer the user's question", framework="openai",
             instrumentation_backend="genai", persist="local") as session:
    answer = client.chat.completions.create(
        model="application-selected-model",
        messages=[{"role": "user", "content": "Application input"}],
    )
document = session.export()
```

The example makes a provider call if executed; acceptance uses deterministic HTTP
substitutes instead. The wrapper `from kuma.openai import OpenAI, AsyncOpenAI`
accepts the same selector on `client.capture(...)`. Use `async with` around async
work. No constructor, import or backend selection starts an Agent or Judge.

`instrument("openai", instrumentation_backend="genai")` selects a reusable
process hook for later capture scopes. An explicit backend selects that backend;
omission follows the selection and installed-backend rules above.
Explicit `framework="existing"`, or an explicit provider without a framework,
keeps application-owned wiring. `existing` rejects an explicit backend selector.
`instrument(False)` only clears the future selection, not installed hooks.
Do not install OI and GenAI over the same framework family. KUMA rejects known
active conflicts and provider rebinding rather than duplicating calls or spans.
Unrelated third-party wrappers and later foreign changes are not controlled.

## Body retention and ownership

For newly installed KUMA-owned GenAI hooks, absence of
`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT` defaults to `SPAN_ONLY`.
Explicit `NO_CONTENT` prevents span body recording. `EVENT_ONLY` and
`SPAN_AND_EVENT` remain explicit upstream choices; KUMA does not install a log
collector to retrieve event-only bodies. Empty or invalid values fail before
installation with a value-free configuration error. KUMA never sets the
environment variable, replaces a global provider, or reconfigures an existing
external instrumentor, handler or exporter. Configuration is read at installation,
not dynamically reapplied per capture.

The narrow [vendored installation notice](../src/kuma/vendor_genai/README.md)
identifies the upstream methods, versions and hashes. Official parsers, response
objects, stream classes, callbacks and cleanup are reused, not copied.

Use `mask_spans` and `@block` for KUMA exclusions. External exporters may receive
upstream bodies before KUMA finalizes its own sinks; KUMA masking does not control
their policy. Raw automatic upload still requires the matching acknowledged
`user_rules_v1` browser consent. Local mode, disabled upload, cancellation and
old-profile rejection remain unchanged. No new permission or paid operation is
implied by enabling GenAI.

## Dialects, masking and completeness

Native GenAI keys win by presence, including explicit null or invalid values.
OI fallback is used only if native keys are absent; an OI original cannot replace
missing/invalid native content. Each observed span is mapped once. Historical
captures, hashes and operation provenance are not rewritten. Native hooks do not
invent the OI-only `langchain_callback` provenance record.

Canonical `input.value` / `output.value` mask edits remain supported. For model
spans, native `gen_ai.input.messages` / `gen_ai.output.messages` edits are aliases
of the same effective body. Editing both spellings in one patch is rejected as
ambiguous. A body deletion/replacement removes redundant original aliases; an
upstream missing body cannot be created. Surviving message roles, proposal IDs
and tool coordinates must match the recorded values.

`gen_ai.tool.definitions` and `gen_ai.system_instructions` retain observed whole
values under the existing finite/depth/4 MiB canonical-body and aggregate bounds.
They remain source attributes, not synthetic model input or tool execution.
Deleting a definition is allowed; surviving definition identity/name/type cannot
be forged. Ordinary attributes, resources and events retain their own bounds.
No classic/protected/cloud validator is globally widened.

For exact official OpenAI or Anthropic GenAI 1.3b0 scope, native `chat` operation and literal
`gen_ai.request.stream=True`, absent/invalid/empty finish reasons or an exact
`error` reason add `trace_model_completion_unconfirmed`. This covers actual
Chat and Responses parser output without guessing API identity from a span name.
Recorded partial bodies stay present. The gap is calculated before masking and
cannot be removed by adding a fabricated finish reason. `stop`/`length` confirms
observed protocol termination only, not task success or natural completeness.
Anthropic Messages streams use the same inspected terminal-reason signal.
The old OI diagnostic remains unchanged; no uninspected provider is inferred.

ATIF conversion preserves source and gaps, converts recorded native tool-call
proposals, and associates results only by recorded relationships. A tools schema
does not prove a tool ran. Unknown or uninstrumented work remains unknown.

## Capture-specific trace mapping

Only finalized KUMA Capture documents and their source-backed ATIF projections
use these additional checks. Classic Case/Run evidence, standalone observations
and third-party ATIF keep their existing contracts. Mapping reads bounded span
data, leaving the original status, IDs, model content and serialized source intact.

For KUMA-owned LangChain and LangGraph captures, the GenAI 1.3b0 callback can
record a ToolMessage outcome in `kuma.langchain.tool.status` on an actual
`execute_tool` span. This reserved execution field cannot be changed by a mask.
An explicit success or error can resolve an unset OTel status. A missing signal
does not imply success, and conflicting statuses block preflight. The same
rule applies to a converted result only with its matching source call ID.
Separate tool executions are never merged based on their call ID.

## OpenAI Agents SDK and Google ADK

Select one framework per capture. The Python examples assume the application
already owns the agent, model client and provider. To keep an experiment local,
use a local endpoint and configure framework exporters separately. KUMA does not
replace application processors or turn off the Agents SDK's default cloud exporter.

| Install extra | Capture framework | Adapter target |
| --- | --- | --- |
| `capture-genai-openai-agents` | `openai_agents` | openai-agents 0.29.0, OpenAI Chat Completions, OTel GenAI 1.3b0 |
| `capture-genai-google-adk` | `google_adk` | google-adk 2.17.1, telemetry schema 2, FunctionTool |

```python
with kuma.capture(task, framework="openai_agents", auto_upload=False) as session:
    result = await Runner.run(agent, task)

trajectory = kuma.capture_to_atif(session.export())
```

The Agents adapter uses one OTel processor for workflow, agent and tool spans.
It shares the OpenAI client hook for chat. The SDK function call ID callback
identifies a request. The dispatch return establishes completion independently.
An existing application-owned processor should use `framework="existing"`
without installing another copy. It may lack these additional signals.

For ADK, configure an application-owned global OTel SDK TracerProvider before
creating the runner. To retain model and tool bodies, opt in to
`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=SPAN_ONLY` before importing
ADK. Only do so when retaining that content is appropriate. Then use
`kuma.capture(task, framework="google_adk", auto_upload=False)` around the entire
async event loop. ADK's own tracer supplies model and tool spans. The Capture
copy maps `generate_content` to `chat` before body extraction and retains
`kuma.original_operation`. An ADK merged response event stays in the tree as
`kuma.adk.merged_tools`. The original OTel spans are unchanged.

The extra completion markers describe actual function returns. Missing
evidence, suppressed content and conflicts can still block local preflight.
These pinned adapters use version-specific dispatch APIs. Recheck them before
upgrading. Saved traces do not acquire missing IDs retroactively.

## Agent identity

Local ATIF export and upload preparation use the same identity rules. With the
KUMA-owned LangChain / LangGraph GenAI integration, name the agent and pass the
application release in invocation metadata. For example, given a chat model:

```python
from langchain.agents import create_agent
from kuma import capture, capture_to_atif

agent = create_agent(model, name="calculator")
with capture("Add 2 and 3", framework="langgraph", auto_upload=False) as session:
    agent.invoke(
        {"messages": [("user", "Add 2 and 3")]},
        config={"metadata": {"agent_version": "1.2.0"}},
    )
trajectory = capture_to_atif(session.export())
```

The existing callback supplies the agent name. For a named top-level agent the
adapter also accepts `gen_ai.agent.version` in metadata. If both version keys are
present, they must agree. A plain graph's workflow name and a run label do not
identify an agent. For a native graph, declare `agent_name` and `agent_version` in
invocation metadata when the graph actually represents an agent.

- Passing both `agent_name` and `agent_version` to `capture_to_atif` overrides the
  identity for that export only (`agent.extra.identity_source = caller_declaration`).
- Otherwise a single native `invoke_agent` span, parentless or directly under a
  recorded root workflow in the same trace, can provide
  `gen_ai.agent.name` and `gen_ai.agent.version` (`root_agent_span`). This also
  works with an existing OTel provider. A missing or unusable version becomes
  `unknown`, marked by `agent.extra.version_source = unknown`.
- Without a usable root name, or with multiple root agent spans, the fallback is
  `KUMA capture exporter` and the recorded SDK version (`capture_recorder`).
  No child, model, workflow, package version or display name fills in an identity.

## Anthropic client boundary

Install `kuma-defuzex[capture-genai-anthropic]` and use
`capture(task, framework="anthropic", instrumentation_backend="genai")` or
`instrument("anthropic", instrumentation_backend="genai")`. Anthropic uses GenAI by default.
An explicit or inherited OpenInference selection is unsupported for Anthropic. There is no KUMA
Anthropic client replacement or new model-forwarding endpoint.

The supported client range is **anthropic>=0.51.0,<3**, tested on 0.125.0,
1.0.0, 1.17.0, 2.0.0 and 2.20.0. Newer clients (later 1.x and all 2.x) trace
each call themselves through their `open_telemetry` option, which is on by
default. When both write to the capture's tracer provider, the client's span
(instrumentation scope `com.anthropic.sdk.python`) is ignored only under a live
owned Anthropic parent in the same trace. An unpaired native span is retained,
including calls through methods bound before hook installation. KUMA never changes client options or the environment.
`framework="existing"` remains available for application-owned native wiring,
without a promise that it records compatible bodies.

Use actual `anthropic.Anthropic` / `AsyncAnthropic` clients normally inside the
scope. JSON Messages, `messages.create(stream=True)` and `messages.stream()` are
tested synchronously and asynchronously, including early exit and cancellation.
Provider requests, exceptions, retries and response ownership remain upstream.
Tool-use blocks are proposals, and tool-result blocks supplied in input are
history: neither creates a tool-execution span. System instructions and tool
definitions retain their original separate attributes; masking can remove them.
`stop`, `length` and `tool_call` are observed protocol termination, not proof of
task success. Partial output remains available with the existing unconfirmed gap.

No extra login is required for local save/export/ATIF. Automatic raw upload still
requires acknowledged user_rules_v1 consent; installing the extra grants nothing.

## Local graph budget note (0.11.3)

Observation collection prioritizes model/tool evidence over repeated chain state
within the unchanged 5 MiB cap. GenAI cannot
prove that uninstrumented model calls did not occur. Compare retained counts and
body statuses with actual execution. See [budgeting large graphs](observation.md#budgeting-large-graphs-0113)
for the separate 4 MiB prepared-bundle limit and 3 MiB collection headroom.
