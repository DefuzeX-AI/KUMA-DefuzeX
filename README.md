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

**0.11.0 quick start:** [Connect your custom Agent locally](docs/custom-agent.md) ([中文](docs/custom-agent.zh-CN.md)). The offline example needs no key or model. Official Case/Run Judge (not trajectory review) quotes per-item Evidence bytes and 1–4 Credits, plus batch total, on stderr before submission. See [tiers and replay rules](docs/custom-agent.md#official-judge-fees). Minor upgrade reminders never install automatically; existing APIs and keys remain compatible. New official Judge requests from older SDKs use the same server tiers without a pre-submit estimate.

## Install

Python 3.10 or newer.

```bash
python -m pip install --upgrade kuma-defuzex
```

The package name is `kuma-defuzex`. Imports and the `kuma` command use `kuma`.

## Quick start

Confirm the install with the bundled example. No account, API key, Docker, or network:

```bash
kuma quickstart
```

```text
Local check: PASS
Score: 100/100
Reason: Output exactly matched the published rule.
```

This checks the bundled example. To record your own agent, capture a trajectory.

## Capture a trajectory

<img src="docs/assets/kuma-calls-light.svg" width="1440" alt="Capture a run locally, inspect the trajectory and optionally request a hosted review.">

For LangGraph, install the integration and wrap the call you already make. Use your own initialized `my_agent` and its original task.

```bash
python -m pip install "kuma-defuzex[capture-langgraph]"
```

```python
from kuma import capture

task = "The actual original task for this run."
with capture(task, framework="langgraph", persist="local") as recorded:
    answer = my_agent.invoke({"messages": [("user", task)]})
print(recorded.capture_id)
```

For large LangGraph states with tables or images, check that the exported trace still contains model calls before requesting a review. The default capture can drop content at its size limit. See [#189](https://github.com/DefuzeX-AI/KUMA-DefuzeX/issues/189) and the [optional GenAI integration](docs/genai-capture.md).

Alternatively, decorate the function you already call with `@capture(task, framework="langgraph", persist="local")`. Use one approach per run.

KUMA saves observed content as a local plaintext artifact outside the workspace.
Use `mask_spans` and `@block` to exclude selected content; built-in credential/PII
filtering is not implicitly applied. Local capture and export need no login.

Inspect the saved capture locally before uploading. Replace the ID with the one printed above.

```sh
python -m kuma captures export cap_REPLACE_WITH_PRINTED_ID --output capture.json
```

## Review the captured trajectory

Set `KUMA_API_KEY` with `sdk:observe` and `judge:run` for a local capture. Browser upload consent alone does not grant Judge access. Choose **one** of the following alternatives. Both explicitly allow original content to be sent for this operation. Only proceed after checking the capture.

```sh
python -m kuma review cap_REPLACE_WITH_PRINTED_ID --no-redact-sensitive --output review.json
```

Or continue in the same Python process after the capture block exits.

```python
from kuma import KumaClient

client = KumaClient(timeout=30)
review = client.review(recorded.capture_id, redact_sensitive=False)
```

A completed, validated review can incur the Judge fee. Completion alone does not mean the Agent passed. For an uploaded trace use its trace ID. After a timeout, keep the same source, key, limits and raw/media choices. A known native L1 operation UUID only checks status. `--retry` selects a separately billable attempt. See the [review guide](docs/trajectory-platform.md) and [capture privacy settings](docs/capture-lifecycle.md#explicit-original-content).

## Optional: generate cases

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/kuma-workflow-dark.svg">
  <img src="docs/assets/kuma-workflow-light.svg" width="1440" alt="Optional case generation: generate a Case, run your Agent for each Input while capturing evidence, then evaluate the full run with Judge. Observe-only mode does not use a Case or Judge.">
</picture>

For repeatable tests, generate a Case with KUMA and pass each Input to your Agent. Difficulty levels
and file tracking are in the [SDK guide](docs/sdk-guide.md).

## Next steps

| You want to | Start here |
| --- | --- |
| [Local capture](docs/observation.md) | [Masking and upload consent](docs/capture-lifecycle.md) · [Browser login](docs/browser-login.md) |
| Wrap LangGraph, LangChain, OpenAI, or Anthropic | [GenAI integrations](docs/genai-capture.md) |
| Wrap an OpenAI client only | [OpenAI capture](docs/openai-capture.md) |
| Connect a Java agent and record its trajectory | [Java example](examples/java_agent/README.md) |
| Upload and judge a trajectory you already have | [Trajectory platform](docs/trajectory-platform.md) |
| Read a Judge report | [Judge assessment](docs/judge-assessment.md) |
| Read the API | [Python API reference](docs/api-reference.md) |
| Let KUMA generate cases | [SDK guide](docs/sdk-guide.md) |
| See what changed | [Releases](docs/releases.md) |
| Run mini-SWE-agent in Docker | [Full-stack example](examples/full_stack/README.md). This can spend service credit and model budget. |

## Project

Report vulnerabilities through [Security](SECURITY.md).
Contribution workflow: [Contributing](CONTRIBUTING.md).
[Apache License 2.0](LICENSE).

## Compatibility and historical reference

The following older analysis workflow remains supported, not recommended for new orchestration.

Version 0.3.10 adds optional Java/external-process Trace capture over local OTLP,
with a free two-input Java example. Existing Run and Judge workflows are
unchanged. See [release notes](docs/releases.md).

### Trajectory Judge: one Kuma Key

From 0.4.0, review an existing trace without generating Cases or rerunning the Agent.
Set `KUMA_API_KEY` with `sdk:observe` and `judge:run`; no model or storage key is needed.

Before uploading ATIF, declare nonblank `agent.name` and `agent.version` (up to 200 characters each) on the root and every nested trajectory. The upload label `agent_version` cannot replace these fields.

```python
from kuma import KumaClient

workspace = KumaClient().trajectory()
trace = workspace.upload_atif(atif_document, requirements)
review = workspace.evaluate(trace["id"], idempotency_key="my-run-001-review-01")
```

[Quick start, task/tool template and runnable example](https://github.com/DefuzeX-AI/KUMA-DefuzeX/blob/main/docs/trajectory-platform.md).
Only completed validated reviews settle the configured Judge fee. Reuse the same key/input
on timeout. Reports preserve source locations, unknowns, normal retries and actual coverage.
