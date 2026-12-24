# Pinned GenAI installation adaptation

Only the `_instrument` methods in `openai.py`, `langchain.py`, and `anthropic.py`
under `src/kuma/capture_v2/instrumentation/adapter/`
are adapted from OpenTelemetry's Apache-2.0 licensed 1.3b0 wheels. The adjacent
LICENSE and NOTICE apply to this adapted code; they do not relicense KUMA.

| Distribution | Wheel SHA256 | Original `__init__.py` SHA256 |
| --- | --- | --- |
| opentelemetry-instrumentation-genai-openai 1.3b0 | c9d5745a278aacde6745b253272dc56f478942a9062d647cae000e099903d301 | 74c3f4d4b75b7989de0226611fb3ef80cecf154a2c6ef87eaad7096389c8dcee |
| opentelemetry-instrumentation-genai-langchain 1.3b0 | 310b7d7c0d1ae13d422f14ca27a6a88b4c867d1129425b7d35262daafb27c005 | 1e66217fdb5529650161fda12e379ef75214696d6f004c1d565c3f2d8806679c |
| opentelemetry-instrumentation-genai-anthropic 1.3b0 | 6764d772f2c38015f69f5643e3a57e452a3bebae5088977baf402501f7c89f02 | be9d2af887f88f837cdbdc1863689fb76434dc273a4bd48c662d3c275ecf6f3f |

The companion opentelemetry-util-genai 1.3b0 wheel has SHA256
`73ed59f1eeca33d6c41e6aff57b5d2c1133807bfc8832978ba3edeec7eab8cda`.

The reproducible adaptation is deliberately limited: extract each original
class's `_instrument` method; qualify its original module globals with
`upstream.`; replace `TelemetryHandler` with `OwnedTelemetryHandler`; use
`upstream.__name__` and `upstream.__version__` for original scope attribution.
The enclosing subclass has its own singleton. The LangChain adapter also
wraps three callbacks on its single owned handler instance. It records an explicit
root agent version when available. It also starts a missing
chat invocation without inventing a model name and records ToolMessage status
separately from span status. Its execution context also binds direct tool
dispatches to avoid recording the same call twice with `@kuma.tool`.
Parsing, response objects, stream handling, dependency checks and uninstall
methods remain upstream.
No installed package or process environment is rewritten.

The owned handler changes only the absent content-mode default to SPAN_ONLY.
Explicit modes remain upstream choices; empty/invalid values are rejected before
setup. External installations retain their own configuration. Instrumentation
is process-wide, so later foreign mutation is not controlled by KUMA; do not
manually install a second instrumentor over an owned integration.
