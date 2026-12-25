<p align="center">
  <img src="docs/assets/kuma-banner.svg" width="760" alt="KUMA geometric wordmark banner">
</p>

<h1 align="center">KUMA</h1>

<p align="center">
  <strong>See where the trajectory goes wrong.</strong><br>
  Open-source assess-and-improve for Agents: observe a trajectory, evaluate it,
  get improvement suggestions (annotation + performance feedback).
</p>

<p align="center">
  <a href="https://github.com/DefuzeX-AI/KUMA-DefuzeX/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/DefuzeX-AI/KUMA-DefuzeX/ci.yml?branch=main&style=flat-square&label=ci" alt="CI"></a>
  <a href="https://pypi.org/project/kuma-defuzex/"><img src="https://img.shields.io/pypi/v/kuma-defuzex?style=flat-square&label=pypi" alt="PyPI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache%202.0-blue?style=flat-square" alt="License"></a>
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp;|&nbsp; <a href="README.zh-CN.md">Simplified Chinese</a>
</p>

Wrap the Agent call you already make with `capture`, then review that trajectory
when you ask. Local capture is free and needs no Kuma Key. Hosted review needs a
suitable key and can incur a Judge charge; capture never starts it. Optional
CaseGen and Official Case/Run Judge are separate paths with their own fees—not
required for trajectory observation and review. KUMA does not run your Agent.
It sits above observability: annotation and performance feedback that help you
improve the next run. It is not a security suite and not a Langfuse replacement.

## One decorator for a Python Agent

```python
import kuma

@kuma.agent
def answer(question: str) -> str:
    return question.upper()

print(answer("hello"))
atif = answer.last_atif()
```

Local evidence only, with no key or automatic upload. For native OpenAI calls,
install `pip install "kuma-defuzex[capture-genai-openai]"` and keep the original
`from openai import OpenAI` calls. See the [Agent integration guide](docs/custom-agent.md#one-decorator-agent).
For other languages and explicit multi-turn loops, use [AgentTrace and portable JSON events](docs/custom-agent.md#framework-free-agent-events).

## Integrations

| You wrap or upload | Start here |
| --- | --- |
| LangGraph, LangChain, OpenAI, or Anthropic | [GenAI integrations](docs/genai-capture.md) |
| An OpenAI client only | [OpenAI capture](docs/openai-capture.md) |
| A Python tool inside capture (`@kuma.tool`, 0.11.1+) | [Custom Agent guide](docs/custom-agent.md) |
| A Java / external-process agent | [Java example](examples/java_agent/README.md) |
| An existing ATIF trajectory | [Trajectory platform](docs/trajectory-platform.md) |

## Install

Python 3.10 or newer.

```bash
python -m pip install --upgrade kuma-defuzex
```

The package name is `kuma-defuzex`. Imports and the `kuma` command use `kuma`.
Minor upgrade reminders never install automatically; existing APIs and keys remain
compatible. See [Releases](docs/releases.md) for 0.11.2 (tool inputs, async outcomes and parent links), 0.11.1 (`@kuma.tool` and optional
`tool_result` arguments) and earlier notes.

0.11.8 blocks new SDK trace imports when the same local `check-trace` detects
invalid input or recording gaps. Capture imports use standard ATIF. Correct the
original recording and check again before upload or review.
[Integration guide](docs/custom-agent.md).

0.11.7 checks every native event and reports missing or unverified conversation
evidence even when tool records are valid. See the
[explicit native message contract](docs/custom-agent.md#recorded-evidence-and-native-messages).
Local formal admission and recorded-evidence scope remain separate.

0.11.6 makes `kuma check-trace FILE --json` reuse the SDK's formal local
preparation and upload preflight. It preserves supplied metadata and reports
the checked scope and rejecting step. A local pass is not remote upload approval.
It reads only and needs no key, network, upload or Judge. See the
[offline check and Codex workflow](docs/custom-agent.md#check-recorded-integration).

0.11.4 improves capture-to-ATIF Chat text and task provenance. Custom Agents can
follow the [standard mapping and copy-to-Codex task](docs/custom-agent.md#map-your-agent-without-a-custom-adapter).

0.11.3 prioritizes model/tool evidence in large local graph captures under the
unchanged 5 MiB cap. See [budget and review limits](docs/observation.md#budgeting-large-graphs-0113).

## Quick start

**Install self-check.** This runs the bundled rule-scoring example only—it is not
trajectory capture or review. No account, API key, Docker, or network:

```bash
kuma quickstart
```

```text
Local check: PASS
Score: 100/100
Reason: Output exactly matched the published rule.
```

When that passes, capture a trajectory from your own Agent below.

## Capture a trajectory

<img src="docs/assets/kuma-calls-light.svg" width="1440" alt="Capture a run, inspect the trajectory, request a hosted review for an annotation verdict, then use improvement ideas on the next run.">

**How it works.** Capture records what your Agent already did. You inspect the
local trajectory, then optionally upload it for a hosted review. The review
returns an annotation verdict and concrete improvement ideas—not a dashboard of
raw spans. Feed those findings back into the next run. Capture alone never
charges Judge; review is an explicit second step.

Install the matching capture extra, then decorate the function you already call.
Use your own initialized `my_agent` and the original task for that run.

```bash
python -m pip install "kuma-defuzex[capture-langgraph]"
```

```python
from kuma import capture

task = "The actual original task for this run."

@capture(task, framework="langgraph", persist="local")
def run():
    return my_agent.invoke({"messages": [("user", task)]})
```

Use the same API as a context manager when you need the printed capture id:

```python
with capture(task, framework="langgraph", persist="local") as recorded:
    answer = my_agent.invoke({"messages": [("user", task)]})
print(recorded.capture_id)
```

Use one approach per run. Other frameworks: see [Integrations](#integrations).

For large LangGraph states with tables or images, check that the exported trace
still contains model calls before requesting a review. The default capture can
drop content at its size limit. See [#189](https://github.com/DefuzeX-AI/KUMA-DefuzeX/issues/189)
and the [optional GenAI integration](docs/genai-capture.md).

KUMA saves observed content as a local plaintext artifact outside the workspace.
Use `mask_spans` and `@block` to exclude selected content; built-in credential/PII
filtering is not implicitly applied. Local capture and export need no login.

Inspect the saved capture locally before uploading. Replace the ID with the one
printed above.

```sh
python -m kuma captures export cap_REPLACE_WITH_PRINTED_ID --output capture.json
```

## Review the captured trajectory

Set `KUMA_API_KEY` with `sdk:observe` and `judge:run` for a local capture.
Browser upload consent alone does not grant Judge access. Choose **one** of the
following. Both explicitly allow original content to be sent for this operation.
Only proceed after checking the capture.

```sh
python -m kuma review cap_REPLACE_WITH_PRINTED_ID --no-redact-sensitive --output review.json
```

Or continue in the same Python process after the capture block exits.

```python
from kuma import KumaClient

client = KumaClient(timeout=30)
review = client.review(recorded.capture_id, redact_sensitive=False)
```

A completed, validated review can incur the Judge fee. Completion alone does not
mean the Agent passed. For an uploaded trace use its trace ID. After a timeout,
keep the same source, key, limits and raw/media choices. A known native L1
operation UUID only checks status. `--retry` selects a separately billable
attempt. See the [review guide](docs/trajectory-platform.md) and
[capture privacy settings](docs/capture-lifecycle.md#explicit-original-content).

**What a non-pass looks like** (sanitized shape; field names match
[Judge assessment](docs/judge-assessment.md)):

```text
status: issue
explanation: Tool inspect_object returned width only; the task also required
  height and depth, and no later step supplied them.
step turn-1: Missing required dimensions in the observed tool result.
```

Passed reports omit the explanation fields. Always read the structured issues and
evidence gaps; a local explanation is a summary, not an extra finding.

## Optional: generate cases

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/kuma-workflow-dark.svg">
  <img src="docs/assets/kuma-workflow-light.svg" width="1440" alt="Optional case generation: generate a Case, run your Agent for each Input while capturing evidence, then evaluate the full run with Judge. Observe-only mode does not use a Case or Judge.">
</picture>

Use this when you want KUMA-generated Inputs instead of the task the Agent was
already given. Difficulty levels and file tracking are in the
[SDK guide](docs/sdk-guide.md).

Trajectory review above is separate from Official Case/Run Judge. Connecting a
custom Agent for Case/Run workflows (including the offline example and `@kuma.tool`):
[custom Agent guide](docs/custom-agent.md)
([中文](docs/custom-agent.zh-CN.md)). The offline example needs no key or model.
Official Case/Run Judge quotes per-item Evidence bytes and 1–4 Credits, plus
batch total, on stderr before submission—see
[tiers and replay rules](docs/custom-agent.md#official-judge-fees).
New official Judge requests from older SDKs use the same server tiers without a
pre-submit estimate.

## Next steps

| You want to | Start here |
| --- | --- |
| [Local capture](docs/observation.md) | [Masking and upload consent](docs/capture-lifecycle.md) · [Browser login](docs/browser-login.md) |
| Wrap LangGraph, LangChain, OpenAI, or Anthropic | [GenAI integrations](docs/genai-capture.md) |
| Wrap an OpenAI client only | [OpenAI capture](docs/openai-capture.md) |
| Record a Python tool with `@kuma.tool` | [Custom Agent guide](docs/custom-agent.md) |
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

The following older analysis workflow remains supported, not recommended for new
orchestration. Prefer Capture → Review above for new integrations.

Version 0.3.10 adds optional Java/external-process Trace capture over local OTLP,
with a free two-input Java example. Existing Run and Judge workflows are
unchanged. See [release notes](docs/releases.md).

### Trajectory Judge: one Kuma Key

From 0.4.0, review an existing trace without generating Cases or rerunning the Agent.
Set `KUMA_API_KEY` with `sdk:observe` and `judge:run`; no model or storage key is needed.
Before uploading ATIF, declare nonblank `agent.name` and `agent.version` (up to 200
characters each) on the root and every nested trajectory. The upload label
`agent_version` cannot replace these fields. `capture_to_atif` can supply them when
you derive ATIF from a local capture.

```python
from kuma import KumaClient

workspace = KumaClient().trajectory()
trace = workspace.upload_atif(atif_document, requirements)
review = workspace.evaluate(trace["id"], idempotency_key="my-run-001-review-01")
```

[Quick start, task/tool template and runnable example](https://github.com/DefuzeX-AI/KUMA-DefuzeX/blob/main/docs/trajectory-platform.md).
Only completed validated reviews settle the configured Judge fee. Reuse the same key/input
on timeout. Reports preserve source locations, unknowns, normal retries and actual coverage.
