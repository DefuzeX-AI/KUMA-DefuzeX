<p align="center">
  <img src="docs/assets/kuma-banner.svg" width="760" alt="KUMA geometric wordmark banner">
</p>

<h1 align="center">KUMA</h1>

<p align="center">
  <strong>看这条轨迹哪里有问题。</strong>
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp;|&nbsp; <a href="README.zh-CN.md">简体中文</a>
</p>

KUMA 用 `capture` 记下你已经在跑的 Agent 的一条轨迹，你再决定要不要判它。生成测试 Case 是可选项。KUMA 不负责启动你的 Agent。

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

<img src="docs/assets/kuma-calls-light.svg" width="1440" alt="Agent 跑测试集并生成轨迹。人类工程师可以写出评测报告和改进思路。KUMA 是旁路：轨迹送到 DefuzeX 网站或留在本地，运行 judge，返回标注结论。">

安装与框架匹配的采集扩展，然后包住你已经在调用的函数：

```python
from kuma import capture

task = "本次运行当时收到的原始任务。"

@capture(task, framework="langgraph", persist="local")
def run():
    return my_agent.invoke({"messages": [("user", task)]})
```

需要拿到这次采集的 id 时，用同一个函数的上下文管理器：

```python
with capture(task, framework="langgraph", persist="local") as recorded:
    answer = my_agent.invoke({"messages": [("user", task)]})
print(recorded.capture_id)
```

轨迹以明文保存在本机。采集和导出不需要登录。
`persist="local"` 把文件留在本机。掩码和上传同意见
[采集指南](docs/capture-lifecycle.md)。

## 判一条轨迹

判刚刚采到的这条：

```sh
python -m kuma captures export cap_REPLACE_WITH_PRINTED_ID --output capture.json
python -m kuma captures judge cap_REPLACE_WITH_PRINTED_ID --output review.json
```

或者判一条已经存在的轨迹（ATIF 文档）：

```python
from kuma import KumaClient

workspace = KumaClient().trajectory()
trace = workspace.upload_atif(atif_document, requirements)
review = workspace.evaluate(trace["id"], idempotency_key="my-run-001-review-01")
```

两条路径读的都是你提供的轨迹。`KUMA_API_KEY` 需要 `sdk:observe` 和 `judge:run`。
完成的评审可能收取已配置的 Judge 费用。
模板：[采集指南](docs/capture-lifecycle.md) · [轨迹平台](docs/trajectory-platform.md)。

## 可选：生成 Case

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/kuma-workflow-dark.svg">
  <img src="docs/assets/kuma-workflow-light.svg" width="1440" alt="可选的 Case 生成：生成 Case，逐个 Input 执行 Agent 并采集证据，再由 Judge 评估完整运行。只观察的模式不使用 Case 或 Judge。">
</picture>

KUMA 也可以生成 Case，并把它作为输入交给 Agent。需要一份测试 Case、而不是 Agent 当时已经在做的任务时，再用这条路径。难度和文件跟踪见 [SDK 指南](docs/sdk-guide.md)。

## 下一步

| 要做的事 | 从这里开始 |
| --- | --- |
| 包住 LangGraph、LangChain、OpenAI 或 Anthropic | [GenAI 接入](docs/genai-capture.md) |
| 只包 OpenAI 客户端 | [OpenAI 采集](docs/openai-capture.md) |
| 接入 Java Agent 并记录轨迹 | [Java 示例](examples/java_agent/README.md) |
| 上传并判一条已有轨迹 | [轨迹平台](docs/trajectory-platform.md) |
| 读 Judge 报告 | [Judge 评估](docs/judge-assessment.md) |
| 看 API | [Python API 参考](docs/api-reference.md) |
| 让 KUMA 生成 Case | [SDK 指南](docs/sdk-guide.md) |
| 看版本变化 | [发布说明](docs/releases.md) |
| 在 Docker 里跑 mini-SWE-agent | [全栈示例](examples/full_stack/README.zh-CN.md)。可能消耗服务 Credit 和模型预算。 |

## 项目

漏洞请通过[安全策略](SECURITY.md)报告。
贡献流程见[贡献说明](CONTRIBUTING.md)。
[Apache License 2.0](LICENSE)。
