<p align="center">
  <img src="docs/assets/kuma-banner.svg" width="760" alt="KUMA geometric wordmark banner">
</p>

<h1 align="center">KUMA</h1>

<p align="center">
  <strong>See where the trajectory goes wrong.</strong>
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp;|&nbsp; <a href="README.zh-CN.md">Simplified Chinese</a>
</p>

KUMA records a trajectory from an agent you already run. Wrap that call with
`capture`, then judge the trajectory when you ask. Generating test cases is
optional, and KUMA does not launch your agent.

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

<img src="docs/assets/kuma-calls-light.svg" width="1440" alt="An agent runs a test set and produces a trajectory. A human engineer can write an evaluation report and improvement ideas. KUMA is the bypass: send the trajectory to the DefuzeX website or keep it local, run judge, and return an annotation verdict.">

Install the capture extra for your framework, then wrap the function you already call:

```python
from kuma import capture

task = "The actual original task for this run."

@capture(task, framework="langgraph", persist="local")
def run():
    return my_agent.invoke({"messages": [("user", task)]})
```

Use the same function as a context manager when you need the capture id:

```python
with capture(task, framework="langgraph", persist="local") as recorded:
    answer = my_agent.invoke({"messages": [("user", task)]})
print(recorded.capture_id)
```

The trajectory is saved as plaintext on this machine. No login is required to capture or export.
`persist="local"` keeps it on this machine. Masking and upload consent are in the
[capture guide](docs/capture-lifecycle.md).

## Judge a trajectory

Judge the capture you just recorded:

```sh
python -m kuma captures export cap_REPLACE_WITH_PRINTED_ID --output capture.json
python -m kuma captures judge cap_REPLACE_WITH_PRINTED_ID --output review.json
```

Or judge a trajectory you already have, as an ATIF document:

```python
from kuma import KumaClient

workspace = KumaClient().trajectory()
trace = workspace.upload_atif(atif_document, requirements)
review = workspace.evaluate(trace["id"], idempotency_key="my-run-001-review-01")
```

Either judge reads the trajectory you supply. `KUMA_API_KEY` needs `sdk:observe` and `judge:run`.
A completed review can charge the configured Judge fee.
Templates: [capture guide](docs/capture-lifecycle.md) · [trajectory platform](docs/trajectory-platform.md).

## Optional: generate cases

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/kuma-workflow-dark.svg">
  <img src="docs/assets/kuma-workflow-light.svg" width="1440" alt="Optional case generation: generate a Case, run your Agent for each Input while capturing evidence, then evaluate the full run with Judge. Observe-only mode does not use a Case or Judge.">
</picture>

KUMA can also generate cases and deliver them as inputs. Use this when you want
a test case instead of the task the agent was already given. Difficulty levels
and file tracking are in the [SDK guide](docs/sdk-guide.md).

## Next steps

| You want to | Start here |
| --- | --- |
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
