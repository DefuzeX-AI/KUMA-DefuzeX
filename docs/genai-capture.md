# Optional GenAI capture and OpenInference compatibility

Supported GenAI
integrations are OpenAI, LangChain, LangGraph and the bounded Anthropic Messages
integration described below. These integrations are available in the 0.11 series.

Install the matching `capture-genai-openai`, `capture-genai-langchain` or
`capture-genai-langgraph` extra, or `capture-genai-anthropic` for Anthropic. These pin OpenTelemetry GenAI instrumentors
and utilities to 1.3b0. The existing capture extras and default OpenInference
backend remain unchanged. Base KUMA still supports Python 3.10 and does not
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
omission inherits an existing selection or the legacy OpenInference default.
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

## Anthropic client boundary

Install `kuma-defuzex[capture-genai-anthropic]` and use
`capture(task, framework="anthropic", instrumentation_backend="genai")` or
`instrument("anthropic", instrumentation_backend="genai")`. An omitted backend
without an existing GenAI selection, or explicit OpenInference, is rejected for
this new framework; old framework defaults do not change. There is no KUMA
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
within the unchanged 5 MiB cap. Backend selection remains explicit; GenAI cannot
prove that uninstrumented model calls did not occur. Compare retained counts and
body statuses with actual execution. See [budgeting large graphs](observation.md#budgeting-large-graphs-0113)
for the separate 4 MiB prepared-bundle limit and 3 MiB collection headroom.
