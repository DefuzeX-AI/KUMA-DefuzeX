<p align="center">
  <img src="docs/assets/kuma-banner.svg" width="760" alt="KUMA geometric wordmark banner">
</p>

<h1 align="center">KUMA</h1>

<p align="center">
  <strong>KUMA Python SDK</strong><br>
  Knowledge-grounded Universal Measurement for Agents
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp;|&nbsp; <a href="README.zh-CN.md">Simplified Chinese</a>
</p>

KUMA captures your Agent's normal execution locally, then lets you explicitly
upload and review that trajectory. Local capture needs no Kuma Key. Remote review
requires a suitable key and can incur a Judge charge; capture does not start it
automatically. Optional CaseGen and Run workflows remain available. KUMA does not
run your Agent or expose private evaluation logic.


## What you can do

- Capture real execution, retain it locally, and explicitly review the same trace.
- Optionally run repeatable Case-to-Judgment evaluations.
- Use official services or custom Case and Judge Providers, including fully
  local workflows.
- Capture structured Evidence from results, file changes, logs, and optional
  OpenTelemetry traces.
- Select a versioned Strategy Group and describe the Agent with an Agent Profile.

## Install

Requires Python 3.10 or newer:

```bash
python -m pip install --upgrade kuma-defuzex
```

The package is `kuma-defuzex`; Python imports and the CLI use `kuma`.

## Capture normal execution (0.8.0)

Install the capture extra matching your Agent, then wrap its normal invocation:

```python
from kuma import capture

task = "The actual original task for this run."
with capture(task, framework="langgraph", persist="local") as recorded:
    answer = my_agent.invoke({"messages": [("user", task)]})
print(recorded.capture_id)
```

KUMA saves observed content as a local plaintext artifact outside the workspace.
Use `mask_spans` and `@block` to exclude selected content; built-in credential/PII
filtering is not implicitly applied. Local capture and export need no login.
In another process:

```sh
python -m kuma captures export cap_REPLACE_WITH_PRINTED_ID --output capture.json
python -m kuma review cap_REPLACE_WITH_PRINTED_ID --no-redact-sensitive --output review.json
```

Only explicit Judge needs `KUMA_API_KEY` and can settle the existing Judge fee.
No hand-built ATIF or requirements file is needed for this flow. Preserve the same
capture/rules/key after timeout. See the [capture guide](https://github.com/DefuzeX-AI/KUMA-DefuzeX/blob/main/docs/capture-lifecycle.md)
for installation, supported integrations, task/tool rules, storage and honest gaps.

Remote Judge still requires explicit original-content authorization. Browser
`user_rules_v1` consent separately permits automatic upload; existing protected-only
profiles must be reauthorized with `kuma login --new`. `persist="local"` prevents
upload but does not disable local saving. Read the
[privacy boundary](docs/capture-lifecycle.md#explicit-original-content).
Previously redacted data cannot be recovered.

## Review the captured trajectory (0.9.0)

Set a KUMA credential with `sdk:observe` and `judge:run`. Browser upload consent
alone is not Judge permission. One explicit entry accepts a local capture ID,
an owned stored trace ID, or a known native L1 operation UUID (status-only recovery):

```python
from kuma import KumaClient

review = KumaClient(timeout=30).review(recorded.capture_id, redact_sensitive=False)
# Already uploaded: review = client.review(trace_id, redact_sensitive=False)
# Known native UUID: client.review(operation_id, redact_sensitive=False)
```

The call deliberately permits originals for this operation and may settle the
configured Judge fee only for a completed validated review. Completed is not Agent
Pass. Keep the same source, normalized budgets, raw/media modes and logical key
after timeout; known UUID recovery never starts another review. No automatic paid
Judge, fallback, new key, remote cancel or Agent rerun is introduced.

0.9.0 is a minor update: the existing upgrade reminder does not install anything
or interrupt work. Old APIs/signatures/default engines/keys remain supported.
See [the single review contract](docs/trajectory-platform.md).

## Quick start

Run a deterministic local check without an account, API key, Docker, or network:

```bash
kuma quickstart
```

Successful output starts with:

```text
Local check: PASS
Score: 100/100
Reason: Output exactly matched the published rule.
```

This checks the bundled local example, not your Agent or the hosted Judge.
To evaluate your Agent, follow the [SDK guide](docs/sdk-guide.md).

For official Case generation, `create_run(..., difficulty="D1")` selects challenge
count and intensity: D0 injects zero problems; D1 injects one obvious, low-intensity
problem; D2 injects two subtler or composed problems requiring stronger recognition,
recovery and verification. Necessary inputs and solvability must be preserved.
`max_steps` remains the same upper bound; D2 does not add a step or change Judge
severity. No measured failure rate is promised; the service builds the challenge.

File tracking stays within `repo_path` and skips descendant junctions or other
reparse points, reporting incomplete capture. An explicitly configured external
`storage_path` remains supported and does not expand the file tracking boundary.

## Next steps

- [Use OpenAI convenience clients](docs/openai-capture.md) with explicit task capture; no automatic Judge.
- [Browser login and capture upload](docs/browser-login.md): optional native-vault authorization, explicit content-scope consent and recovery.
- [GenAI integrations](docs/genai-capture.md): opt-in OpenAI, LangChain/LangGraph and bounded Anthropic support; existing OpenInference remains available.
- [Run an official evaluation](docs/sdk-guide.md) with the full Case and Judge workflow.
- [Observe an Agent locally](docs/observation.md) without a Case, Judge, or
  automatic upload.
- [Connect a Java Agent](examples/java_agent/README.md) and capture observed model
  and tool calls with the official Java OpenTelemetry exporter.
- [Try the full-stack example](examples/full_stack/README.md) with KUMA and
  mini-SWE-agent in Docker. It may use service credit and model budget.

## Documentation

[SDK guide](docs/sdk-guide.md) · [Python API reference](docs/api-reference.md) ·
[Versions and releases](docs/releases.md) · [Detailed Judge assessment](docs/judge-assessment.md)

## Project

[Security](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Apache License 2.0](LICENSE)

## Optional CaseGen

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/kuma-workflow-dark.svg">
  <img src="docs/assets/kuma-workflow-light.svg" width="1440" alt="KUMA workflow: generate a Case, run your Agent for each Input while capturing evidence, then evaluate the full run with Judge. Optional local observation does not use Case or Judge.">
</picture>

Optional CaseGen workflow; not required to capture and review an Agent you already run.

## Compatibility and historical reference

The following older analysis workflow remains supported, not recommended for new orchestration.

Version 0.3.10 adds optional Java/external-process Trace capture over local OTLP,
with a free two-input Java example. Existing Run and Judge workflows are
unchanged. See [release notes](docs/releases.md).

### Trajectory Judge: one Kuma Key

From 0.4.0, review an existing trace without generating Cases or rerunning the Agent.
Set `KUMA_API_KEY` with `sdk:observe` and `judge:run`; no model or storage key is needed.

```python
from kuma import KumaClient

workspace = KumaClient().trajectory()
trace = workspace.upload_atif(atif_document, requirements)
review = workspace.evaluate(trace["id"], idempotency_key="my-run-001-review-01")
```

[Quick start, task/tool template and runnable example](https://github.com/DefuzeX-AI/KUMA-DefuzeX/blob/main/docs/trajectory-platform.md).
Only completed validated reviews settle the configured Judge fee. Reuse the same key/input
on timeout. Reports preserve source locations, unknowns, normal retries and actual coverage.
