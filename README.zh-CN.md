<p align="center">
  <img src="docs/assets/kuma-banner.svg" width="760" alt="KUMA geometric wordmark banner">
</p>

<h1 align="center">KUMA</h1>

<p align="center">
  <strong>KUMA Python SDK</strong><br>
  面向 Agent 的知识与证据驱动通用评测
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp;|&nbsp; <a href="README.zh-CN.md">简体中文</a>
</p>

KUMA 先在本地采集 Agent 的正常执行，再由你显式上传并分析同一条轨迹。
本地采集无需 Kuma Key；远程分析需要相应权限并可能产生 Judge 费用，采集不会
自动开始付费分析。CaseGen 和 Run 仍是可选流程。KUMA 不负责运行被测 Agent，
也不公开私有评测逻辑。

**0.11.0 快速入门：** [本地接入自定义 Agent](docs/custom-agent.zh-CN.md) （[English](docs/custom-agent.md)）。离线示例无需密钥或模型。官方 Case/Run Judge（不是轨迹 review）提交前向 stderr 显示每项 Evidence 字节、1–4 Credits 和批量总价。详见[档位与重放边界](docs/custom-agent.zh-CN.md#official-judge-fees)。Minor 升级只提醒不自动安装，旧 API 和 key 保持兼容。旧版 SDK 的新官方 Judge 请求同样按服务端档位计价，但不会显示提交前预估。

## 安装

需要 Python 3.10 或更高版本。

```bash
python -m pip install --upgrade kuma-defuzex
```

安装包名为 `kuma-defuzex`。导入和 `kuma` 命令都使用 `kuma`。

## 快速开始

用自带示例确认安装成功。不需要账号、API Key、Docker 或网络：

```bash
kuma quickstart
```

```text
Local check: PASS
Score: 100/100
Reason: Output exactly matched the published rule.
```

这只检查自带示例。要记录你自己的 Agent，请采集一条轨迹。

## 采集一条轨迹

<img src="docs/assets/kuma-calls-light.svg" width="1440" alt="在本地记录一次执行，检查轨迹，再按需发起远程评审。">

以 LangGraph 为例，先安装采集扩展。下面的 `my_agent` 是你已初始化的 Agent，任务文本换成本次实际输入。

```bash
python -m pip install "kuma-defuzex[capture-langgraph]"
```

```python
from kuma import capture

task = "本次运行当时收到的原始任务。"
with capture(task, framework="langgraph", persist="local") as recorded:
    answer = my_agent.invoke({"messages": [("user", task)]})
print(recorded.capture_id)
```

如果 LangGraph 的状态包含大表格或图片，请在评审前检查导出的轨迹是否保留了模型调用。默认采集可能因大小限制丢失内容，详见 [#189](https://github.com/DefuzeX-AI/KUMA-DefuzeX/issues/189) 和[可选的 GenAI 采集方式](docs/genai-capture.md)。

也可以给现有函数加上 `@capture(task, framework="langgraph", persist="local")` 装饰器。两种写法选一种即可。

结束后将已观察到的内容以明文保存到工作区外的本地文件。新采集不再隐式运行
内置凭据／PII 脱敏；用 `mask_spans` 选择替换或删除 span 字段，用 `@block`
排除函数及其动态子调用的采集。它们不修改实际 provider 请求，也不等于跨调用
返回值的污点追踪。本地采集、保存、导出和 ATIF 派生无需登录。

上传前可以先导出并检查本地明文。将下面的 ID 换成上一步打印的值。

```sh
python -m kuma captures export cap_REPLACE_WITH_PRINTED_ID --output capture.json
```

## 评审刚才的轨迹

评审本地采集时，设置具有 `sdk:observe` 和 `judge:run` 权限的 `KUMA_API_KEY`。浏览器上传授权不包含评审权限。以下两种方式**二选一**，都会明确允许本次操作发送原文，请先确认内容可以上传。

```sh
python -m kuma review cap_REPLACE_WITH_PRINTED_ID --no-redact-sensitive --output review.json
```

也可以在同一 Python 进程中，退出采集代码块后继续执行。

```python
from kuma import KumaClient

client = KumaClient(timeout=30)
review = client.review(recorded.capture_id, redact_sensitive=False)
```

仅完成且校验通过的评审才会结算 Judge 费用。评审完成不代表 Agent 通过。已经上传的轨迹可用 trace ID。超时后保持原输入、请求键、预算、原文和媒体选项不变。传入已有的原生 L1 操作 UUID 只查询状态。`--retry` 会选择另一次可单独计费的评审。详见[评审指南](docs/trajectory-platform.md)和[采集隐私设置](docs/capture-lifecycle.md#explicit-original-content)。

## 可选：生成 Case

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/kuma-workflow-dark.svg">
  <img src="docs/assets/kuma-workflow-light.svg" width="1440" alt="可选的 Case 生成：生成 Case，逐个 Input 执行 Agent 并采集证据，再由 Judge 评估完整运行。只观察的模式不使用 Case 或 Judge。">
</picture>

需要可重复的测试任务时，可以用 KUMA 生成 Case，再由你的代码将每个 Input 交给 Agent 执行。难度和文件跟踪见 [SDK 指南](docs/sdk-guide.md)。

## 下一步

| 要做的事 | 从这里开始 |
| --- | --- |
| 本地采集与授权 | [采集指南](docs/capture-lifecycle.md) · [浏览器登录](docs/browser-login.md) · [本地观察](docs/observation.md) |
| 接入 LangGraph、LangChain、OpenAI 或 Anthropic | [GenAI 接入](docs/genai-capture.md) |
| 仅接入 OpenAI 客户端 | [OpenAI 采集](docs/openai-capture.md) |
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

以下旧分析流程继续兼容；新接入请使用上面的统一入口。

0.3.10 版本新增可选的 Java／外部进程 Trace 采集，通过本地 OTLP 接入，并提供免费的两轮 Java 示例。原有 Run 和 Judge 流程保持兼容。详见[发布说明](docs/releases.md)。

### 轨迹 Judge：只需一个 Kuma Key

从 0.4.0 起，直接提交已有轨迹和原始任务要求，不用生成 Case 或重新运行 Agent。
设置 `KUMA_API_KEY`，同一个 Key 需要 `sdk:observe`、`judge:run` 权限；
不需要 DeepSeek、OpenRouter 或数据库 Key。

上传 ATIF 前，请在根轨迹和每条嵌套子轨迹中填写非空的 `agent.name` 和 `agent.version`，每项最多 200 个字符。上传时的 `agent_version` 标签不能替代这两个字段。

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
