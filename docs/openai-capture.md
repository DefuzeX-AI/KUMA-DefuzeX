# OpenAI clients with a local task capture

Install `pip install "kuma-defuzex[capture-genai-openai]"`, change the import, and
surround one Agent task with an explicit scope:

```python
from kuma.openai import OpenAI
from kuma import capture_to_atif

with OpenAI() as client:  # Original OPENAI_API_KEY/base_url/model behavior.
    with client.capture("Summarize the supplied text") as session:
        result = client.responses.create(model="your-model", input="Your text")
    document = session.export()
    atif = capture_to_atif(document, agent_name="Summarizer", agent_version="1")
```

The provider call is yours and may incur its normal cost. KUMA never runs Judge
automatically. Capture saves locally first; an explicitly approved browser profile
can then enable upload for this and ordinary capture under its explicitly approved
content policy. Without that consent
it remains local-only; pass auto_upload=False to disable this scope. See
[browser login](browser-login.md). Inspect upload_status/error separately from
`session.persistence_status`, `persistence_error`, and exported observation
`capture_status`/`reasons`. ATIF conversion is separate, local and requires your
explicit Agent declaration; it does not certify identity or execution success.
An empty/unprojectable capture is rejected rather than supplied with fake steps.
Original capture remains available. See the [API reference](api-reference.md#optional-openai-clients)
for storage paths, budgets, rules and every capture parameter.

## Async and streams

```python
from kuma.openai import AsyncOpenAI

async def run():
    async with AsyncOpenAI() as client:
        async with client.capture("Answer the question") as session:
            stream = await client.chat.completions.create(
                model="your-model",
                messages=[{"role": "user", "content": "Your question"}],
                stream=True,
            )
            async with stream:
                async for chunk in stream:
                    pass  # Consume original OpenAI chunks normally.
        return session.export()
```

Chat Completions and Responses `create`, sync/async, streaming and non-streaming,
are tested with real OpenAI clients/parsers and deterministic HTTP substitutes.
Use upstream stream context managers or close/aclose in finally. KUMA does not
consume or close streams for you, replace response types, or add request retries.
Keep stream consumption inside the capture. Early close/cancellation can leave
an upstream span unfinished or retain only part of its output. Capture status
describes observed collection losses, not proof that a model finished its answer;
an ended span with a recorded body need not contain a completion marker.
Explicit Chat streaming chunks without terminal choice evidence now carry
`trace_model_completion_unconfirmed`, retaining the partial body. This diagnostic
is computed before user masking and does not claim provider failure.
An exception or cancellation propagates
unchanged; no automatic Judge or paid replay follows. Other upstream endpoints
may still be callable through inheritance, but their capture is not promised.

## Scope, tools and coexistence

Importing/constructing the client is inert with respect to KUMA capture. Without
an explicit capture, requests behave upstream and no KUMA file is created.
`client.capture` is a convenience for existing `capture(framework="openai")`;
its context is the task boundary, not the client's entire lifetime. Do not infer
one task from timestamps or mix unrelated concurrent tasks into the same scope.
Context-propagated child tasks belong to their enclosing task; bind synchronous
worker callbacks with `session.bind` and join them before exit.

For the legacy integration install `kuma-defuzex[capture-openai]` and set
`instrumentation_backend="openinference"` on `client.capture(...)`.

The selected hook is process-wide; KUMA's observation is local to
the execution context. Calls from both native and wrapped OpenAI clients in that
scope are eligible. Wrapping a client does not create another collector. An
already active `kuma.capture` or `observe` can be used instead of this helper.
Existing external instrumentation is never rebound; pass its actual compatible
`tracer_provider` when necessary. Closing a capture does not uninstall hooks,
replace the global provider, shut down your provider, or change external exporters.
External exporters can transmit data under their own policy independently of KUMA.

Tool definitions/function-call proposals do not prove execution. Instrument actual
tool calls separately through the existing supported OTel/tool integration. ATIF
uses recorded model output and explicit call IDs/parentage; ambiguous tool links
remain unmapped with original source coordinates and limitations. Repeated input
history is context, not additional steps. No task outcome, tool fact, reasoning,
token total or missing model output is invented.

## Privacy and recovery

The optional `mask_spans` hook transforms KUMA's retained span data, never the
request sent to your chosen provider. KUMA does not copy constructor credentials/headers into its capture.
Sensitive data intentionally present in prompts is still sent to the provider by
your original call. Existing size/depth limits and transparent loss accounting
apply; bounded capture is not a guarantee that every visible activity survives.

`client.capture(task, name="local label", mask_spans=hook)` uses the same session
and finalizer as ordinary capture. The optional name is transient, not task or
Agent identity. The synchronous hook receives immutable snapshots once collection
stops; async capture runs it off the event loop and cancellation vetoes publication.
See [masking and lifecycle](capture-lifecycle.md#user-selected-local-content-rules)
for sparse patches, integrity checks and fail-closed behavior.

`client.capture(task)` retains content except for the optional hook and `@block`,
with a warning before retention/local plaintext persistence. Export and local ATIF
inherit the stored marker without repeated flags. Built-in collection redaction is
retired; explicit True raises a migration error. Previously removed data cannot be
recovered. Automatic raw upload requires new `user_rules_v1` browser consent;
old consent and manual keys do not suffice. No automatic Judge is added.
Agent failures win over save failures; inspect
the persistence fields and recover `session.export()` when available. Raw/media
read and upload restrictions remain the existing separate APIs' responsibility.

This is not a full replacement for the `openai` package. Import upstream exceptions,
types and other integrations from `openai` itself. There is no Harbor dependency,
separate package, global module facade, forced gateway or change to minimum Python.

Run [the offline example](../examples/openai_capture.py) to exercise the real SDK
with HTTP substitutes, local persistence and ATIF without a provider account.
