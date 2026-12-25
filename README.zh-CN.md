<p align="center">
  <img src="docs/assets/kuma-banner.svg" width="760" alt="KUMA geometric wordmark banner">
</p>

<h1 align="center">KUMA</h1>

<p align="center">
  <strong>看这条轨迹哪里有问题。</strong><br>
  开源的 Agent assess-and-improve 工具：观测轨迹、评测、给出改进建议（标注 + 性能反馈）。
</p>

<p align="center">
  <a href="https://github.com/DefuzeX-AI/KUMA-DefuzeX/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/DefuzeX-AI/KUMA-DefuzeX/ci.yml?branch=main&style=flat-square&label=ci" alt="CI"></a>
  <a href="https://pypi.org/project/kuma-defuzex/"><img src="https://img.shields.io/pypi/v/kuma-defuzex?style=flat-square&label=pypi" alt="PyPI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache%202.0-blue?style=flat-square" alt="License"></a>
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp;|&nbsp; <a href="README.zh-CN.md">简体中文</a>
</p>

用 `capture` 包住你已经在调用的 Agent，再决定要不要评审这条轨迹。本地采集免费，无需
Kuma Key；远程评审需要相应权限并可能产生 Judge 费用，采集不会自动开始付费分析。
CaseGen 与 Official Case/Run Judge 是独立路径、单独计费——不是轨迹观测与评审的必经步骤。
KUMA 不负责运行被测 Agent。它在可观测之上：用标注与性能反馈帮助你改进下一轮运行。
它不是安全套件，也不是 Langfuse 的替代品。

## Python Agent 加一个装饰器

```python
import kuma

@kuma.agent
def answer(question: str) -> str:
    return question.upper()

print(answer("hello"))
atif = answer.last_atif()
```

仅在本地记录，无需密钥，不自动上传。原生 OpenAI 调用请安装
`pip install "kuma-defuzex[capture-genai-openai]"`，保留原有
`from openai import OpenAI`。见[接入指南](docs/custom-agent.zh-CN.md#one-decorator-agent)。
其他语言或需要显式记录多轮时，使用 [AgentTrace 与跨语言 JSON 事件规范](docs/custom-agent.zh-CN.md#framework-free-agent-events)。

## 集成一览

| 要包住或上传的内容 | 从这里开始 |
| --- | --- |
| LangGraph、LangChain、OpenAI 或 Anthropic | [GenAI 接入](docs/genai-capture.md) |
| 仅 OpenAI 客户端 | [OpenAI 采集](docs/openai-capture.md) |
| 采集内的 Python 工具（`@kuma.tool`，0.11.1+） | [自定义 Agent 指南](docs/custom-agent.zh-CN.md) |
| Java / 外部进程 Agent | [Java 示例](examples/java_agent/README.md) |
| 已有 ATIF 轨迹 | [轨迹平台](docs/trajectory-platform.md) |

## 安装

需要 Python 3.10 或更高版本。

```bash
python -m pip install --upgrade kuma-defuzex
```

安装包名为 `kuma-defuzex`。导入和 `kuma` 命令都使用 `kuma`。
Minor 升级只提醒、不自动安装；旧 API 与 key 保持兼容。版本说明见
[发布说明](docs/releases.md)（0.11.2 修复工具参数、异步结果和追踪关联，0.11.1 增加 `@kuma.tool` 与可选的 `tool_result`
`arguments`）。

0.11.8 在正式 SDK 上传轨迹及隐式上传前执行同一套本地 `check-trace` 检查。
capture 上传必须采用标准 ATIF。发现无效字段或证据缺口即阻止上传，请修复真实采集并复查。
见[接入指南](docs/custom-agent.zh-CN.md)。

0.11.7 会检查每个原生事件，即使工具记录合法，也会报告缺失或无法验证的对话证据。
见[显式原生消息规范](docs/custom-agent.zh-CN.md#记录范围与原生消息)。
本地正式准入与记录证据范围仍然分开。

0.11.6 的 `kuma check-trace FILE --json` 复用 SDK 正式本地准备与上传预检，
保留输入元数据，报告已检查范围及拒绝步骤。本地通过不代表远端允许上传。
只读，无需密钥、不联网、不上传、不调用 Judge。见
[离线检查与 Codex 工作流](docs/custom-agent.zh-CN.md#检查已记录的接入质量)。

0.11.4 改进 capture→ATIF 的任务与文本显示。自定义 Agent 请参考
[标准映射及可复制给 Codex 的任务](docs/custom-agent.zh-CN.md#自定义-agent-的标准映射)。

0.11.3 在不提高本地 5 MiB 上限的前提下优先保留模型和工具证据。
请参阅[预算与评审包限制](docs/observation.md#budgeting-large-graphs-0113)。

## 快速开始

**安装自检。** 这里只跑自带的规则打分示例——不是轨迹采集或评审。不需要账号、
API Key、Docker 或网络：

```bash
kuma quickstart
```

```text
Local check: PASS
Score: 100/100
Reason: Output exactly matched the published rule.
```

自检通过后，请用下面的步骤采集你自己的 Agent 轨迹。

## 采集一条轨迹

<img src="docs/assets/kuma-calls-light.svg" width="1440" alt="采集一次运行，检查轨迹，发起远程评审得到标注结论，再把改进思路用到下一轮。">

**怎么工作。** 采集记下你的 Agent 已经做过的事。你先检查本地轨迹，再按需上传做远程评审。
评审返回标注结论与具体改进思路——不是一堆原始 span 仪表盘。把这些发现回灌到下一轮运行。
仅采集不会产生 Judge 费用；评审是显式的第二步。

安装与框架匹配的采集扩展，然后装饰你已经在调用的函数。下面的 `my_agent` 是你已初始化的
Agent，任务文本换成本次实际输入。

```bash
python -m pip install "kuma-defuzex[capture-langgraph]"
```

```python
from kuma import capture

task = "本次运行当时收到的原始任务。"

@capture(task, framework="langgraph", persist="local")
def run():
    return my_agent.invoke({"messages": [("user", task)]})
```

需要打印采集 id 时，用同一个 API 的上下文管理器：

```python
with capture(task, framework="langgraph", persist="local") as recorded:
    answer = my_agent.invoke({"messages": [("user", task)]})
print(recorded.capture_id)
```

两种写法选一种即可。其他框架见[集成一览](#集成一览)。

如果 LangGraph 的状态包含大表格或图片，请在评审前检查导出的轨迹是否保留了模型调用。
默认采集可能因大小限制丢失内容，详见 [#189](https://github.com/DefuzeX-AI/KUMA-DefuzeX/issues/189)
和[可选的 GenAI 采集方式](docs/genai-capture.md)。

结束后将已观察到的内容以明文保存到工作区外的本地文件。新采集不再隐式运行
内置凭据／PII 脱敏；用 `mask_spans` 选择替换或删除 span 字段，用 `@block`
排除函数及其动态子调用的采集。本地采集、保存、导出和 ATIF 派生无需登录。

上传前可以先导出并检查本地明文。将下面的 ID 换成上一步打印的值。

```sh
python -m kuma captures export cap_REPLACE_WITH_PRINTED_ID --output capture.json
```

## 评审刚才的轨迹

评审本地采集时，设置具有 `sdk:observe` 和 `judge:run` 权限的 `KUMA_API_KEY`。
浏览器上传授权不包含评审权限。以下两种方式**二选一**，都会明确允许本次操作发送原文，
请先确认内容可以上传。

```sh
python -m kuma review cap_REPLACE_WITH_PRINTED_ID --no-redact-sensitive --output review.json
```

也可以在同一 Python 进程中，退出采集代码块后继续执行。

```python
from kuma import KumaClient

client = KumaClient(timeout=30)
review = client.review(recorded.capture_id, redact_sensitive=False)
```

仅完成且校验通过的评审才会结算 Judge 费用。评审完成不代表 Agent 通过。已经上传的轨迹可用
trace ID。超时后保持原输入、请求键、预算、原文和媒体选项不变。传入已有的原生 L1 操作 UUID
只查询状态。`--retry` 会选择另一次可单独计费的评审。详见[评审指南](docs/trajectory-platform.md)
和[采集隐私设置](docs/capture-lifecycle.md#explicit-original-content)。

**未通过时长什么样**（脱敏示意；字段名见
[Judge 评估](docs/judge-assessment.md)）：

```text
status: issue
explanation: Tool inspect_object returned width only; the task also required
  height and depth, and no later step supplied them.
step turn-1: Missing required dimensions in the observed tool result.
```

通过的报告会省略 explanation 字段。以结构化 issues 与 evidence gaps 为准；本地 explanation
只是摘要，不是额外 finding。

## 可选：生成 Case

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/kuma-workflow-dark.svg">
  <img src="docs/assets/kuma-workflow-light.svg" width="1440" alt="可选的 Case 生成：生成 Case，逐个 Input 执行 Agent 并采集证据，再由 Judge 评估完整运行。只观察的模式不使用 Case 或 Judge。">
</picture>

需要 KUMA 生成的 Input、而不是 Agent 当时已经在做的任务时，再用这条路径。难度和文件跟踪见
[SDK 指南](docs/sdk-guide.md)。

上面的轨迹评审与 Official Case/Run Judge 分开计费。连接自定义 Agent 做 Case/Run
（含离线示例与 `@kuma.tool`）：
[自定义 Agent 指南](docs/custom-agent.zh-CN.md)
（[English](docs/custom-agent.md)）。离线示例无需 Key 或模型。Official Case/Run Judge
会在提交前于 stderr 报出每项 Evidence 字节与 1–4 Credits 及批次合计——见
[档位与重放规则](docs/custom-agent.zh-CN.md#official-judge-fees)。
旧版 SDK 的新官方 Judge 请求同样按服务端档位计价，但不会显示提交前预估。

## 下一步

| 要做的事 | 从这里开始 |
| --- | --- |
| 本地采集与授权 | [采集指南](docs/capture-lifecycle.md) · [浏览器登录](docs/browser-login.md) · [本地观察](docs/observation.md) |
| 接入 LangGraph、LangChain、OpenAI 或 Anthropic | [GenAI 接入](docs/genai-capture.md) |
| 仅接入 OpenAI 客户端 | [OpenAI 采集](docs/openai-capture.md) |
| 用 `@kuma.tool` 记录 Python 工具 | [自定义 Agent 指南](docs/custom-agent.zh-CN.md) |
| 接入 Java Agent 并记录轨迹 | [Java 示例](examples/java_agent/README.md) |
| 上传并评审已有轨迹 | [轨迹平台](docs/trajectory-platform.md) |
| 读 Judge 报告 | [Judge 评估](docs/judge-assessment.md) |
| 看 API | [Python API 参考](docs/api-reference.zh-CN.md) |
| 让 KUMA 生成 Case | [SDK 指南](docs/sdk-guide.md) |
| 看版本变化 | [发布说明](docs/releases.md) |
| 在 Docker 里跑 mini-SWE-agent | [全栈示例](examples/full_stack/README.zh-CN.md)。可能消耗服务 Credit 和模型预算。 |

## 项目

漏洞请通过[安全策略](SECURITY.md)报告。
贡献流程见[贡献说明](CONTRIBUTING.zh-CN.md)。
[Apache License 2.0](LICENSE)。

## 兼容与历史参考

以下旧分析流程继续兼容；新接入请优先使用上面的采集 → 评审入口。

0.3.10 版本新增可选的 Java／外部进程 Trace 采集，通过本地 OTLP 接入，并提供免费的两轮 Java 示例。原有 Run 和 Judge 流程保持兼容。详见[发布说明](docs/releases.md)。

### 轨迹 Judge：只需一个 Kuma Key

从 0.4.0 起，直接提交已有轨迹和原始任务要求，不用生成 Case 或重新运行 Agent。
设置 `KUMA_API_KEY`，同一个 Key 需要 `sdk:observe`、`judge:run` 权限；
不需要 DeepSeek、OpenRouter 或数据库 Key。
上传 ATIF 前，根轨迹与每个嵌套轨迹都必须声明非空的 `agent.name` 与 `agent.version`
（各至多 200 字符）。上传标签 `agent_version` 不能替代这些字段。从本地采集派生 ATIF
时可用 `capture_to_atif`。

```python
from kuma import KumaClient

workspace = KumaClient().trajectory()
trace = workspace.upload_atif(atif_document, requirements)
review = workspace.evaluate(trace["id"], idempotency_key="my-run-001-review-01")
```

[完整接入步骤、任务/工具模板与可运行示例](https://github.com/DefuzeX-AI/KUMA-DefuzeX/blob/main/docs/trajectory-platform.md)。
仅完成并校验通过的评审结算既有 Judge 固定费用；超时后使用相同输入和请求 Key 恢复。
正常重试不自动扣分，缺证据就说无法确认，并保留具体步骤位置和实际评审覆盖。
读取/导出另需 `sdk:read` 权限，旧 Key 不会被静默增加权限。
