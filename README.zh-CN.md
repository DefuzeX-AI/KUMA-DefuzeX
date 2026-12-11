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


## 可以做什么

- 采集真实执行、保留本地文件，再显式分析同一条轨迹。
- 按需运行可重复的 Case-to-Judgment 评测。
- 使用官方服务或自定义 Case 和 Judge Provider，包括全本地流程。
- 从结果、文件变更、日志和可选 OpenTelemetry Trace 中采集结构化 Evidence。
- 选择带版本的 Strategy Group，并通过 Agent Profile 描述被测 Agent。

## 安装

需要 Python 3.10 或更高版本：

```bash
python -m pip install --upgrade kuma-defuzex
```

安装包名为 `kuma-defuzex`，Python 导入和命令行名称均为 `kuma`。

## 采集正常执行过程（0.8.0）

安装适合 Agent 的采集扩展，在正常调用外包一层即可：

```python
from kuma import capture

task = "本次运行当时收到的原始任务。"
with capture(task, framework="langgraph", persist="local") as recorded:
    answer = my_agent.invoke({"messages": [("user", task)]})
print(recorded.capture_id)
```

结束后将已观察到的内容以明文保存到工作区外的本地文件。新采集不再隐式运行
内置凭据／PII 脱敏；用 `mask_spans` 选择替换或删除 span 字段，用 `@block`
排除函数及其动态子调用的采集。它们不修改实际 provider 请求，也不等于跨调用
返回值的污点追踪。本地采集、保存、导出和 ATIF 派生无需登录。
另开进程，使用打印出的 ID：

```sh
python -m kuma captures export cap_REPLACE_WITH_PRINTED_ID --output capture.json
python -m kuma review cap_REPLACE_WITH_PRINTED_ID --no-redact-sensitive --output review.json
```

远程 Judge 仍需显式允许原文以及具备相应权限的凭据，并可能产生既有评审费用。
自动上传另需浏览器明确批准 `user_rules_v1` 内容范围；旧 protected-only 授权
不会自动扩权，使用 `kuma login --new` 重新确认一次后可复用。
`persist="local"` 或 `auto_upload=False` 阻止自动上传，**不会关闭本地明文保存**。
采集本身不自动调用付费 Judge；已脱敏的历史内容不能恢复为原文。
无需手写 ATIF 或另填要求 JSON。
超时后保持相同轨迹、规则和请求 Key 恢复，不会自动重跑 Agent。
详见[完整接入说明](https://github.com/DefuzeX-AI/KUMA-DefuzeX/blob/main/docs/capture-lifecycle.md)，包括支持范围、工具规则和缺证据的情况。

GenAI 通过 `instrumentation_backend="genai"` 显式启用，旧 OpenInference
默认及映射仍保留。Anthropic Messages 本轮仅支持 `anthropic>=0.51.0,<1`
与 GenAI 后端；1.x／2.x 或带原生 tracing 构造参数的客户端会在自有 hook
安装前安全拒绝，不会静默修改环境或客户端。详见
[GenAI 接入范围](docs/genai-capture.md)和[浏览器授权](docs/browser-login.md)。
0.8.0 是包含采集内容默认变化的次版本更新；升级前请阅读上述边界，
正式发布以 PyPI 和对应 GitHub Release 为准，候选或 main 不等于发行。

## 评审刚才的轨迹（0.9.0）

使用具有 `sdk:observe`、`judge:run` 的 KUMA 凭据；浏览器上传授权本身不包含
付费 Judge 权限。统一入口接受本地 capture ID、已有 trace ID，或仅恢复读取的
原生 L1 operation UUID：

```python
from kuma import KumaClient

review = KumaClient(timeout=30).review(recorded.capture_id, redact_sensitive=False)
# Already uploaded: review = client.review(trace_id, redact_sensitive=False)
# Known native UUID: client.review(operation_id, redact_sensitive=False)
```

此调用显式允许本次操作发送原文；仅完成且校验通过的评审结算既有 Judge 费用。
completed 不等于 Agent 成功。超时后保留原 source、规范化预算、原文/媒体选择及
请求 Key；已知 UUID 的恢复不会再 start。不会自动付费 Judge、回退旧引擎、
换新 Key、取消远端任务或重跑 Agent。

0.9.0 是次版本更新：现有升级提醒不会自动安装或中断任务。旧接口、签名、
默认引擎及 Key 规则仍兼容。详见[统一评审入口](docs/trajectory-platform.md)。

## 快速开始

无需账号、API Key、Docker 或网络即可运行确定性的本地检查：

```bash
kuma quickstart
```

成功时，输出开头为：

```text
Local check: PASS
Score: 100/100
Reason: Output exactly matched the published rule.
```

这只验证内置的本地示例，不代表你的 Agent 已通过评测，也不会调用托管 Judge。
要评测自己的 Agent，请继续阅读 [SDK 指南](docs/sdk-guide.md)。

官方 Case 可用 `create_run(..., difficulty="D1")` 选择问题数量和挑战强度：D0 不注入；D1（默认）注入一个明显、低强度的问题；D2 注入两个更隐蔽或组合的问题，要求更强的识别、恢复和验证能力。必须保留必要输入和可解性；`max_steps` 仍是原有上限，D2 不表示额外增加一步。不改变 Judge 评分严格程度，也不承诺实际失败率；具体挑战由服务端构建。

## 下一步

- [运行官方评测](docs/sdk-guide.md)，完成完整的 Case 与 Judge 流程。
- [在本地观察 Agent](docs/observation.md)，无需 Case、Judge 或自动上传。
- [接入 Java Agent](examples/java_agent/README.md)，使用官方 Java OpenTelemetry
  导出器采集实际模型和工具调用。
- [运行全栈示例](examples/full_stack/README.zh-CN.md)，在 Docker 中组合 KUMA
  与 mini-SWE-agent；该流程可能消耗服务 Credit 和模型预算。

## 文档

[SDK 指南](docs/sdk-guide.md) · [Python API 参考](docs/api-reference.md) ·
[版本与发布](docs/releases.md) · [详细 Judge 评估](docs/judge-assessment.md)

## 项目链接

[安全策略](SECURITY.md) · [贡献说明](CONTRIBUTING.md) · [Apache License 2.0](LICENSE)

## 可选 CaseGen

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/kuma-workflow-dark.svg">
  <img src="docs/assets/kuma-workflow-light.svg" width="1440" alt="KUMA 工作流：生成 Case，逐个 Input 执行 Agent 并采集证据，最后由 Judge 评估完整运行。可选的本地观察不使用 Case 或 Judge。">
</picture>

可选 CaseGen 工作流；采集并评审已经运行的 Agent 不必先生成 Case。

## 兼容与历史参考

以下旧分析流程继续兼容；新接入请使用上面的统一入口。

0.3.10 版本新增可选的 Java／外部进程 Trace 采集，通过本地 OTLP 接入，并提供免费的两轮 Java 示例。原有 Run 和 Judge 流程保持兼容。详见[发布说明](docs/releases.md)。

### 轨迹 Judge：只需一个 Kuma Key

从 0.4.0 起，直接提交已有轨迹和原始任务要求，不用生成 Case 或重新运行 Agent。
设置 `KUMA_API_KEY`，同一个 Key 需要 `sdk:observe`、`judge:run` 权限；
不需要 DeepSeek、OpenRouter 或数据库 Key。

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
