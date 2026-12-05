# GenAI capture contract (snapshot S0)

KUMA capture admits OpenTelemetry spans whose GenAI identity and bodies follow
a **pinned Development snapshot** of the OpenTelemetry GenAI semantic
conventions. This is the product interpretation surface for Trace Evidence.
Framework dialects (including OpenInference) are not first-class sources.

## Pin

| Component | Intent |
| --- | --- |
| Snapshot id | `kuma.genai_capture.s0` |
| Instrumentors | `opentelemetry-instrumentation-genai-openai` / `…-genai-langchain` (see `pyproject` extras) |
| Shared util | `opentelemetry-util-genai` (transitive) |
| Upstream | [OpenTelemetry GenAI semantic conventions](https://github.com/open-telemetry/semantic-conventions-genai) (Development) |

Exact package floors are declared in `[project.optional-dependencies]`
(`capture-openai`, `capture-langchain`, `capture-langgraph`). Upgrade the pin
only with an explicit changelog and capture regression.

## Admitted fields

| Role | Keys |
| --- | --- |
| Identity | `gen_ai.operation.name` |
| Tool | `gen_ai.tool.name`, `gen_ai.tool.type`, `gen_ai.tool.call.id`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result` |
| Model meta | `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.provider.name`, `gen_ai.system` |
| Usage | `gen_ai.usage.*` (and documented `gen_ai.token.usage.*` / latency prefixes if emitted) |
| Model bodies | `gen_ai.input.messages`, `gen_ai.output.messages` on `chat` / `text_completion` |
| Topology | OTel `trace_id`, `span_id`, `parent_span_id`, name, kind, status, timing, resource, scope |

Recognized `gen_ai.operation.name` values for KUMA classification include
`chat`, `text_completion`, `generate_content`, `execute_tool`, `invoke_agent`,
`invoke_workflow`, `retrieval`, and `embeddings`. Unknown native values are
retained as identity without inventing a different operation. Span **names**
never establish operation type.

## Not admitted as GenAI sources

These keys are **not** projected into the GenAI contract:

- `openinference.span.kind`, `input.value`, `output.value`, MIME helpers
- Indexed OpenInference `llm.input_messages.*` / `llm.output_messages.*` /
  `llm.token_count.*` / `llm.model_name`
- Inferring tool/model execution from span names (`llm_call`, `tool_node`, …)

Unsupported attributes may still be retained under the default span-attribute
retention policy with normal size/privacy accounting, but they do **not** set
operation identity or `model_content` bodies.

## Content capture

Official GenAI instrumentors default to **no** prompt/completion capture.
For demos and Judge model bodies, set:

```bash
export OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=SPAN_ONLY
```

Without this (or an equivalent programmatic completion hook),
`kuma.model_content.v1` fields stay `not_recorded` even when the Agent ran.

## Model content

For model operations only, optional closed `model_content` uses
`schema_version: kuma.model_content.v1` with `input` / `output` statuses
(`present`, `redacted`, `not_recorded`, …). Bodies are taken **only** from
`gen_ai.input.messages` / `gen_ai.output.messages` when recorded.

Tool proposals inside model messages never prove that a tool executed.
Tool execution requires `gen_ai.operation.name=execute_tool` with tool fields.

## Privacy and bounds

Shared Evidence sanitizer, attribute/event limits, and optional
[`mask_spans`](capture-lifecycle.md#mask-span-attributes) apply after mapping.
See [capture lifecycle](capture-lifecycle.md) for budgets and reasons.

## Instrumentation

Use `kuma.instrument(framework="openai"|"langchain"|"langgraph")` or
`capture(..., framework=...)` with the matching capture extra installed.
`framework="existing"` reuses application-owned OTel that already emits GenAI
attributes. Capture does not execute Agents or invent missing GenAI fields.
