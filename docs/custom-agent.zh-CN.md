# 把自定义 Agent 的日志接入 KUMA SDK

[English](custom-agent.md) · [API 参考](api-reference.zh-CN.md) · [评审与恢复](trajectory-platform.md)

能改 Python 工具函数时，只加一次 `@kuma.tool`。已有采集上下文就直接复用。外部执行器或历史日志用下方手动映射，同一次调用只记录一次。

```python
import kuma

@kuma.tool
def measure(item, unit="mm"):
    return {"width": 80, "unit": unit}

with kuma.observe() as session:
    measure("A")

attrs = session.export()["spans"][0]["attributes"]
print(attrs["gen_ai.tool.call.arguments"])
print(attrs["gen_ai.tool.call.result"])
```

同步和异步函数都会记录调用 ID、执行前的 JSON 参数和默认值、耗时、状态及成功返回值。失败会继续抛出原异常，不记录异常文本。流式工具请在消费完成后手动记录。默认保留原文，敏感工具用 `@kuma.block` 排除，或用 `mask_spans` 处理下列两个字段。旧轨迹缺失的参数无法补回。

已经有自己的工具调度器、JSON 日志或数据库？从一次任务的真实记录里按时间顺序取出事件，写一个小函数把自己的字段映射给 KUMA。无需改写 Agent，也不用重新执行工具。下面以检查零件 A 的宽度为例。

使用 0.11.2 时，请在采集结束前等待工具执行完成。本地工具无需安装 OpenTelemetry。请查看 `session.export()["reasons"]` 判断参数是否完整。单个参数不支持或超长时，仍可保留其他参数。参数总大小仍有限制。元组参数会转成列表，嵌套的业务对象按整体保留或省略。以前跟随无效值一起丢失的其他参数，现在可能以明文保留，分享前请先脱敏。

## 自定义 Agent 的标准映射

已有完整 capture 时，调用 `capture_to_atif` 并明确声明 Agent 名称和版本。
0.11.4 只从已授权 capture 的任务 objective 生成一次 user 首步。
模型输入历史仍是上下文，不会猜成新提问。明确的 assistant 文本片段可直接显示，
媒体、推理、多候选保留原结构。助手输出的普通 JSON 字符串仍是原文本。
转换不运行 Agent、不上传，也不改变源 span。

完全自定义或真实多轮日志可直接生成 ATIF-v1.8。实际用户轮次用 `source="user"`，
实际回复用 `source="agent"`，每步给出有序唯一整数 `step_id` 和原 `message`。
明确提供非空 `agent.name`、`agent.version`。把实际调度 ID 映射为
`tool_calls[].tool_call_id`，工具名为 `function_name`，JSON 参数为 `arguments`，
真实结果的 `observation.results[].source_call_id` 必须引用同一 ID。
保留失败与缺失，不把工具提议复制成执行结果。原生 tool_call/tool_result events
是另一条评审包路径，不会自动生成对话轮次。

运行[离线成功与失败自检](../examples/custom_agent_atif.py)：
`python examples/custom_agent_atif.py`。示例明确使用合成数据。
`prepare_atif` 检查格式、大小和隐私准入，不证明工具执行或所有语义关联。
示例另外断言输入、回复及工具 ID，并验证错误 ID 的负例。

### 复制给 Codex 的任务

```text
先读本文并检查我的真实仓库。选择已有 KUMA capture 导出、直接标准 ATIF 多轮日志，
或适合非对话证据的原生 events。列出实际用户输入、Agent 输出、工具参数、真实结果
和稳定调用 ID 对应的源字段。只做最小映射或必要采集补点，保持业务行为、原值类型、
错误和隐私选择。不要猜别名、造缺失调用/结果/身份、把历史当新提问、泄密、改供应商
请求、上传或付费 Judge。用合成数据跑本地成功与失败样例，断言用户/回复文本、顺序、
源数据不变、工具 ID 关联及错误 ID 负例，再本地 prepare。报告命令、真实结果、修改
路径和缺口。缺数据时说明下次该记录什么，不补造历史。
```

## 1. 本地试跑，不需要密钥

使用 Python 3.10 或更高版本，运行 `python -m pip install kuma-defuzex==0.11.4`。把下面代码保存为 `example.py`，运行 `python example.py`。示例使用虚构数据，只打印计数。

```python
from kuma.trajectory import prepare_review, tool_call, tool_result, turn_finished
from kuma.trajectory_capture import prepare_submission
from kuma.trajectory_requirements import requirements_template


def adapt(row):
    ids = {"tool_call_id": row["id"]} if "id" in row else {}
    if row["kind"] == "request":
        return tool_call(row["name"], row["params"], **ids)
    if row["kind"] == "response":
        fields = dict(ids)
        if "params" in row:
            fields["arguments"] = row["params"]
        if "success" in row:
            fields["ok"] = row["success"]
        if "error_code" in row:
            fields["error_code"] = row["error_code"]
        if "body" in row and "preview" in row:
            raise ValueError("Choose the actual output or its preview")
        if "body" in row:
            fields["result"] = row["body"]
        elif "preview" in row:
            fields["output_excerpt"] = row["preview"]
        return tool_result(row["name"], **fields)
    if row["kind"] == "end":
        return turn_finished(row["state"])
    raise ValueError("Map this event explicitly before continuing")


rows = [
    {"kind": "request", "id": "c1", "name": "measure", "params": {"item": "A"}},
    {"kind": "response", "id": "c1", "name": "measure", "success": True,
     "params": {"item": "A"}, "body": {"item": "A", "width_mm": 80}},
    {"kind": "end", "state": "COMPLETED"},
]

profile = requirements_template()
profile.update(name="Width check", version="1", objective="Measure item A.")
profile["success_criteria"] = [{
    "id": "width",
    "description": "The measured width of A must be 80 mm.",
    "priority": "required",
    "evidence_expected": ["Measurement identifying A and its width in mm"],
}]
events = [adapt(row) for row in rows]
bundle = prepare_review(profile["objective"], events, tools=profile["tools"])
submission = prepare_submission(bundle, profile)
saved = submission["bundle"]["events"]
outputs = [e for e in saved if e["event"] == "tool_result"]
print("events", len(saved),
      "results", sum(e.get("result") is not None for e in outputs),
      "excerpts", sum("output_excerpt" in e for e in outputs),
      "failures", sum(e.get("ok") is False for e in outputs))
```

预期输出为 `events 3 results 1 excerpts 0 failures 0`。这只说明记录能正确组装。改成自己的任务时，替换 `rows`、`adapt` 和任务目标、验收标准。不要照抄示例的测量值。

## 2. 只映射实际发生的事

| 自己记录的内容 | SDK 写法 | 注意事项 |
|---|---|---|
| 计划调用的工具和参数 | `tool_call(name, params)` | 参数是 JSON 对象。只记录调用不能证明执行成功。 |
| 实际执行参数 | `tool_result(name, arguments=params, output_excerpt=preview)` | 执行前保存去掉敏感信息的参数快照。未知就省略，只有确实无参数才传 {}。 |
| 完整返回值 | `tool_result(name, result=body)` | 保留原始类型，0 和 false 都有意义。不要用空对象代替没采集到的结果。 |
| 截断文本或摘要 | `tool_result(name, output_excerpt=preview)` | 只填非空文本。不可与 result 同传。 |
| 只有异常 | `tool_result(name, ok=False, error_code="TIMEOUT")` | 不知道执行状态就省略 ok。不要把字符串 "false" 转成布尔真。 |
| 本轮运行结束 | `turn_finished("COMPLETED")` 或 `turn_finished("FAILED")` | 轮次终态和任务验收是两个问题。 |

例如，把示例里的 `"body": {"item": "A", "width_mm": 80}` 替换成 `"preview": "测量结束"`，会得到 `results 0 excerpts 1`。此时无法判断宽度。若工具实际给出了实测值，记录它的完整返回；若另有独立校验工具，把它的实际调用和结果也按顺序记录。只有结果就只传结果。工具调用、重试、标识符都不要补造。仅当原系统有对应值时，才在相关事件上填写一致的 `tool_call_id`、`request_id`、`turn_id`。

已有字典事件仍可传给 `prepare_review`。自定义的 `scene_delta` 等字段可保留为上下文，SDK 不会自动推断它们代表测量、成功或失败。日志若包含密钥、个人信息或商业数据，先在本地按自己的规则移除。构造函数只复制和校验数据，不负责脱敏。上传前检查实际的 `submission`，不要把原文写进调试日志。

## 3. 可选上传与评审，会产生费用

从环境变量 `KUMA_API_KEY` 提供有权限的密钥。上传需要 `sdk:observe`，评审需要 `judge:run`。只上传可停在打印 trace ID 那一行。确认允许将数据提交给评审模型并接受费用后，才将下面的完整代码追加到示例。

```python
from kuma import KumaClient

client = KumaClient()
trace_id = client.trajectory().upload(submission)["id"]
print("trace_id", trace_id)
review = client.review(trace_id)
if review["review_status"] == "completed":
    print(review["report"]["task_outcome"])
    print(review["report"]["coverage"]["notes"])
else:
    print(review["review_status"], review.get("reason"))
```

保存 trace ID。已上传时直接使用它，无需重复上传。若已拿到操作 UUID，用 `client.review(operation_id, expected_trace_id=trace_id)` 查询原操作。不要为了查询进度使用 `retry=True`，新评审可能再次计费。

报告生成成功只表示评审完成。若出现 `unknown`，先读理由和 `coverage.notes`，再检查证据是否标明了实际目标、最终状态和对应的验收标准。仅有工具执行成功、摘要或轮次结束时，不保证能判断任务达成。

<a id="official-judge-fees"></a>

## 4. 官方 Case/Run Judge 分档费用（0.11.0）

上面的原生轨迹教程调用 `client.review`，不是官方 Case/Run Judge。
本轮新档位仅适用于官方 Judge（包括自定义 Case 使用官方 Judge）、单项异步操作和
同步批量中的每一项；不用于轨迹 review、CaseGen、转发或自定义本地 Judge。

| 每任务紧凑 Core Evidence 数组 UTF-8 字节 | Credits |
| --- | --- |
| 1–100,000 | 1 |
| 100,001–200,000 | 2 |
| 200,001–300,000 | 3 |
| 300,001 及以上 | 4（封顶） |

对实际规范化后的 `name/content/media_type/source` 对象数组，按
`ensure_ascii=False, separators=(',', ':')` 序列化后计 UTF-8 字节。
包含 JSON 转义及数组/对象符号，不是只数日志正文或字符；不含 Case、metadata、
multipart 边界。Runtime v2/capabilities 沿用 Core v1 source 标记。
不要修改证据来虚报低价。

SDK 0.11 在提交官方 Judge POST 前向 stderr 显示每项字节数、条件价格及总价，
不污染供机器读取的 stdout。发送 `X-Kuma-Judge-Expected-Credits`：单项为 ASCII
1..4，批量按 item 顺序用无空格逗号连接。服务端独立核算，客户端头不是定价权，
也不进入幂等 hash。成功只扣一次，失败释放预留，内部重试不另收费。
同 key 重放保持原已受理价格（含旧预留）；查询状态/恢复已知操作不重新收费，
显示提交估价也不表示重放产生新账单。

提交前必须有可写的 stderr。Pythonw 或 notebook 的 stderr 缺失/已关闭时，
SDK 会返回固定 ValidationError，不发送 Judge POST；请先提供可用的 stderr，
不要把本地报错当作已经提交。

0.11.0 是有升级提醒的 minor 更新，不会自动安装。旧 API、证据、key、恢复及
权限不变。旧版 SDK 的新官方 Judge 请求同样由服务端分档计价，但不会显示新增的
提交前预估。之前已经受理的请求保持原预留及重放价格。
