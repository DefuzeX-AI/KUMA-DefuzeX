# OpenInference capture (removed)

KUMA capture no longer treats OpenInference as a first-class attribute source.

Use the pinned GenAI contract instead:

- [GenAI capture contract (snapshot S0)](genai-capture-contract.md)

Install the official OpenTelemetry GenAI instrumentors via the `capture-openai`,
`capture-langchain`, or `capture-langgraph` extras. Set
`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=SPAN_ONLY` when you need
prompt/completion bodies on spans.
