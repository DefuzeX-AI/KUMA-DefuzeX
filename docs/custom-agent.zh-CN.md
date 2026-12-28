# 把自定义 Agent 的日志接入 KUMA SDK

[English](custom-agent.md) · [API 参考](api-reference.zh-CN.md) · [评审与恢复](trajectory-platform.md)

<a id="one-decorator-agent"></a>

## 一个装饰器接入 Agent

普通同步或异步 Python 函数接收真实用户文本并返回最终文本时，直接加
`@kuma.agent`，实际工具函数可加 `@kuma.tool`。不修改业务调用，运行
`python examples/agent_decorator.py` 可离线验证。

原返回值和异常不变。`last_trace()` 返回当前调用上下文最后一次录制的独立 JSON
（尚未调用时为 None），`last_atif()` 检查并导出标准 ATIF。异步任务内分别读取。
返回前会自动检查证据，缺失时提示安全错误码、位置和修法。装饰器不写文件、不联网、
不登录、不上传、不付费。原始内容保留在内存，保存会产生明文。
`document = answer.last_atif()` 默认生成受保护副本，不改变原始记录。保护仅覆盖可识别的敏感模式，
请检查后再调用 `client.trajectory().upload_atif(document, requirements)`。
旧原文导出可用 `agent_events_to_atif(document["extra"]["kuma_agent_events"])` 重新生成副本。
仅在有权使用原文时，显式调用 `last_atif(redact_sensitive=False)`，
用 `kuma check-trace FILE --no-redact-sensitive` 本地检查，上传时另传 `redact_sensitive=False`。

确认工具成功且返回空字符串时可用 `trace.tool_result(cid, ok=True, result="", result_empty=True)`。
自动采集保留实际返回证据。手写事件仅在确认实际返回空白字符串时，
保留原字符串并在结果事件声明 `ok: true` 和 `result_empty: true`（ATIF 两项均在
`observation.results[i].extra`）。漏采不能标为空返回。false、0 和真实失败仍按原义记录。

默认复用可用的原生 OpenAI 采集。安装 `pip install "kuma-defuzex[capture-genai-openai]"`，
保留原生 `from openai import OpenAI`。纯 Python 或已有采集可用
`@kuma.agent(framework="existing")`。缺依赖会提示安装，不假定模型调用已采集。
默认使用实际传入的 `question` 或唯一业务参数，否则指定
`input_parameter="prompt"`。输入不明确或返回类型不支持会提示，不猜测。
现有 span 遮罩和 block 生效，显式输入及最终返回不是 span 属性。普通嵌套函数的调用
归外层记录，应导出外层；独立遮罩或采集配置将隔离并提示外层缺口。不把未关联的模型提议当成已执行工具。

Agent 内普通 `ThreadPoolExecutor.submit`（含继承该方法的子类）、`map` 和 asyncio
线程池会传递录制与屏蔽状态。KUMA 临时包装标准提交方法，重叠调用全部结束后恢复，
不额外复制应用上下文。返回前请等待任务完成。确认未启动就取消的任务不会虚构执行，
直接提交但未等完的工具会提示缺口。裸线程、预先绑定的提交方法、进程、子解释器和其他执行器
不在保证范围。同进程自定义线程可在提交时为每个任务单独传递 `copy_context().run`。
仅凭对话无法发现所有漏采。

仅安装 OpenInference 的旧环境仍然可用。缺失证据时，可用
`from kuma.capture_v2.integration import IntegrationService`，调用
`IntegrationService.validate(document, integration=directory)` 离线复查，仅重放 JSON。
只有显式指定 `capture(..., integration=directory)` 实时采集时才加载清单声明的 Python
代码。它以你的权限运行，请先审查并只用可信目录。见[接入及修复指南](genai-capture.md)。

<a id="framework-free-agent-events"></a>

## 不依赖框架的自研 Agent 接入

```python
import kuma

trace = kuma.AgentTrace(agent_name="inventory", agent_version="1")
trace.user("Check stock")
call_id = trace.tool_call("lookup", {"sku": "A"})
# Execute your existing tool here; record the actual result.
trace.tool_result(call_id, result=17, ok=True)
trace.assistant("17 left")
atif = trace.to_atif()
```

上例为合成数据。运行 `python examples/custom_agent_events.py` 可实际离线执行工具并验证。
无需框架、OpenTelemetry、密钥、联网或自动上传。纯对话只需 `user()`、`assistant()`。
`task` 可省略，以第一条真实用户消息为任务范围；显式提供则原样保留。Agent 名称和版本
必须非空且各不超过 200 字符。可保留 `sample`、`tools`、`limitations`、`session_id`、
`trajectory_id`、`extra`；`system()` 记录真实系统信息，`record(event)` 可接入已有原生事件。
工具实际开始时记录 `tool_call()`，返回真实已提供的 ID 或本地新 ID；实际结束时用同一个
ID 调用 `tool_result()`。异常可用 `ok=False`、安全 `error_code`，不伪造结果。零、false、
空 JSON 等真实结果可记录。`finish()` 可选，只写实际观察到的终态。连续 user 在 Agent
尚未行动时可作为同轮补充；回复或显式终态后新 user 开始新轮。工具须在所属轮完成，
显式 `turn_id` 须一致；同轮多个工具可反序返回，必须按 ID 关联。

其他语言直接生成 UTF-8 JSON：

```json
{
  "schema_version": "kuma.agent_events.v1",
  "agent": {"name": "inventory", "version": "1"},
  "events": [
    {"event": "user_message", "message": "Check stock"},
    {"event": "tool_call", "tool": "lookup", "arguments": {"sku": "A"}, "tool_call_id": "call-1"},
    {"event": "tool_result", "tool": "lookup", "tool_call_id": "call-1", "ok": true, "result": 17},
    {"event": "assistant_message", "message": "17 left"}
  ]
}
```

JSON 中调用 ID 必填。可按实际补充 `task` 及上述元数据。`trace.export()` 返回原始本地 JSON，
保存前请确认明文安全。运行 `kuma check-trace trace.json --json` 可获得安全错误码、位置和修复建议；
`kuma.agent_events_to_atif(document)` 与 `trace.to_atif()` 复用同一检查及正式 ATIF 准入。
工具结果通过 ID 回到相应调用步，原事件顺序和真实结构保留在来源元数据中。
适用现有 4 MiB／深度 32 限制，包含派生 ATIF 来源数据。默认保护性检查拒绝需脱敏的原值；
显式 `redact_sensitive=False` 仅允许原文本地准备并警告，不授予上传同意。

需上传时，按[现有评审指南](trajectory-platform.md)填写同一真实任务的 v1 requirements，
显式调用 `client.trajectory().upload_atif(atif, requirements)`。只有确实需要评审时才使用返回的
trace ID 调用 `client.review(...)`。录制及转换不会上传或扣费。

### 可直接交给 Codex 的任务

> 检查我的真实 Agent 主循环及工具分发器。在任务或会话边界创建 `kuma.AgentTrace`，将实际用户和
> 助手消息接到 `user()`、`assistant()`，在真实工具分发时记录名称和实际参数，通过 `tool_call()`
> 返回的 ID 将真实结果或失败传给 `tool_result()`。模型提议不等于实际执行。保留实际重试、
> 错误与上下文，不补造未观察到的回复或终态，不改业务逻辑，不泄露凭据。运行离线确定性成功和
> 失败样例，安全合成数据执行 `kuma check-trace ... --json`，转换 ATIF 并断言真实用户、回复、
> 工具及结果的对应 ID。汇报准确命令、发现和剩余缺口。禁止自动上传、调用付费模型或 Judge。

## 已有 capture 和历史日志兼容路径

以下示例适用于已有自动采集或历史日志。新 `AgentTrace` 接入不必叠加 `@kuma.tool`。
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

若已有标准多轮 ATIF-v1.8，可继续直接使用。实际用户轮次用 `source="user"`，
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

## 检查已记录的接入质量

本地运行 `kuma check-trace trace.json --json`。FILE 是最多 8 MiB 的已有本地普通
UTF-8 JSON 文件，`--json` 输出稳定的 `kuma.trace_check.v1` 报告，不加则输出安全文本。
两种模式都不输出原文、ID、文件名或异常正文。命令不修改输入，不读密钥、不联网、
不检查更新、不上传、不调用 Judge，也不替输入脱敏或证明可以安全分享。

支持 SDK saved capture、标准 ATIF-v1.0 至 v1.8、原生 `{task, events}`、原生
review bundle/submission。裸 events 数组或只有 events、没有真实 task 的对象
返回退出码 2 和 context_required，不自动补任务。
NDJSON、压缩包、URL、任意厂商对象和单独 observe 导出需先明确映射。
完整 prepare_atif 分区可在 atif_events 原文精确往返后检查；不完整的 atif.step
封装请改用原始 ATIF，不要补造 terminal 冒充工具轨迹。

额外质量检查前先复用正式 SDK 函数。task/events 使用 prepare_review，完整 bundle
使用 encode_review；saved capture 使用 validate_capture、prepare_observation，
再走与 upload 相同的数据构造和 request 本地预检。完整 submission 同样检查
元数据、requirements 哈希、隐私、完整请求封装的深度和大小。不得丢字段、修补或
偷偷脱敏后判通过。单独 ATIF 只检查 atif_events 源格式，缺少真实评审任务和
requirements 时，不承诺完整准备或上传通过。

admission_scope 表示已检查范围。只有完整的受保护 capture/submission 通过默认
upload/request 本地预检，default_upload_preflight_checked 才为 true。已有 raw
标记的 capture 只标 capture_raw_local_only，raw ATIF 只标 atif_raw_source_only，
不代表默认受保护上传通过。不检查密钥、远端权限、额度或服务端准入。

退出码 0 表示在支持范围内没有发现接入缺口，1 表示证据缺口，2 表示文件不可读、
无效或格式不支持。通过不证明任务成功、真实性、采集完整或推理正确。
纯对话不要求工具。明确记录的工具失败是有效证据，仅任务加终态则没有实质证据。

### 记录范围与原生消息

新的 capture 轨迹上传必须采用标准 ATIF，SDK 先验原始采集，再验转换后的
ATIF 提交包，禁止静默回退 span。可声明 Agent 名称和版本，或两者均省略，
使用明确标记的 KUMA 记录器身份；不猜 Agent 身份。prepare_observation 仍可
本地检查，但其 span-only 提交不能上传。旧 capture 的评审请使用已有 trace ID
或 operation UUID 恢复；确实要重新提交时，显式 capture_to_atif 后使用
upload_atif，再主动请求新的评审。历史自动上传已确认 receipt 只读恢复，
未知结果不自动重传。独立 observation 存储不变成 ATIF 轨迹导入。

正式准入通过不等于已验证对话展示。evidence_scope 区分 native_tool_execution、
native_messages_and_tools、atif_conversation_and_tools 和 capture_model_tool_boundaries。
它表示本地检查到的记录字段，不承诺某个网站版本的展示或 Judge 结果。

原生消息只识别 user_message、agent_message、assistant_message、system_message；
或 event 为 message，role 明确为 user、agent、assistant、system。实际正文应为
message 或 content 的非空字符串，两字段同时存在必须完全相等。具名消息与显式
role 也必须相符。不猜其他别名，不把对象、数字或布尔值转换成对话文字。

```python
native = {"task": "Actual recorded request", "events": [
    {"event": "user_message", "message": "Actual recorded request"},
    {"event": "agent_message", "content": "Actual recorded reply"},
    {"event": "turn_finished", "terminal_state": "COMPLETED"},
]}
```

这只是合成对话声明。若实际调用工具，应保留真实输入与回复之间的工具参数、结果及
相同调用 ID。每个未识别事件都会在数字位置报告 events_uninterpreted，即使同时有
合法工具记录。自 0.11.8 起，SDK 上传前复用此检查；有无效输入或证据缺口时阻止新上传。不推断
为何没采到，也不把线上故障归因给用户。保留原文，显式映射真实字段。
修复采集后重新执行 `kuma check-trace FILE --json`。显式原文提交可加
`--no-redact-sensitive` 检查相同隐私模式，此选项不代表同意上传。
Python 错误的 `ValidationError.details["findings"]` 提供固定 code、location、fix。
自动或显式上传本地 capture 被阻止时，仍保留本地文件并提供 `upload_findings`，
即使关闭警告也可读取。已存轨迹 ID 的读取或评审不重新上传。
显式 block 的内容仍排除；其他真实必需字段缺失仍报错。转换后的 capture 记录复用
原摘要和 span 校验，不补造已省略的原始元数据。

角色或正文错误分别报 message_role_invalid、message_content_invalid；缺用户消息
报 task_missing；COMPLETED 对话在最新用户消息后没有回复时报 reply_missing。
每个 `turn_finished` 结束一轮。后一轮的回复不能补齐前一轮缺失的回复。
续接任务可沿用最初的用户输入。末轮缺少终态时，检查器指向该轮首个事件。

只有工具记录的已完成 events/capture 报 reply_unverified，工具结果不能证明最终
对话回复。纯工具任务保留这个范围限制，不补造文字。失败或中断不要求伪造成功回复。
缺参数、缺结果、部分或未知结果、缺终态分别报告。空参数对象及实际 false、0 结果
仍合法；纯对话不强求工具。不由此推断任务正确性或远端可用性。

JSON 包含 schema_version、format、status、exit_code、findings 和 limitations。
每条 finding 只有固定 code、由标准键和数字组成的 location、静态 fix 建议。
位置对应实际文件根，最多 100 条。常见机器码有 task_missing、reply_missing、
tool_arguments_missing、tool_result_missing、tool_result_null、tool_result_partial、
tool_id_duplicate、tool_result_orphan、tool_status_unknown、capture_gap。
完整稳定代码表见英文同节，代码含义不因语言改变。
正式拒绝码按步骤区分 capture_validation_rejected、prepare_observation_rejected、
prepare_review_rejected、encode_review_rejected、upload_rejected、request_rejected、
atif_events_rejected。使用对应正式函数和真实上下文定位修复，不输出动态异常。
native_event_fields_invalid 是通用事件封装获准后发现的工具或终态字段质量缺口。

false、0 和空参数对象不是缺失。null、未记录和部分结果分开报告。
ATIF 工具结果可在 result.extra.ok 明确记录实际严格布尔结果，也兼容原有
extra.abb.tool_execution.ok 和 KUMA source_span.status。缺失或冲突保持未知，
不从文字猜结果。旧 GenAI 容器字符串只提示检查原 capture 后重导出，不改原文。

运行[离线修采集再重采示例](../examples/check_trace.py)：`python examples/check_trace.py`。
示例发现缺结果，修正记录代码后重新执行合成本地算术并检查新记录，还验证明确失败。
不要改造用户文件或补写历史证据，修采集后再重采、复查。

### 复制给 Codex 的任务

本任务适用于已有 capture 或历史日志；新自研 Agent 请使用上方 AgentTrace 任务。

```text
先读本文并检查我的真实仓库。
先对原始本地文件运行 `kuma check-trace FILE --json`，按机器码、位置和建议修采集，
再重采并复查。保留原失败证据，不改造历史文件让检查通过。
先读 admission_scope，用对应正式函数修复。缺任务或 requirements 时提供真实上下文，
不要只为绕过默认上传隐私准入而改用 raw。
还要读取 evidence_scope，按该格式检查每个未知事件、真实用户输入、最终回复、
工具参数和结果关联。只用上述显式原生消息或标准 ATIF，不猜别名、不造缺失文字，
保留失败、中断及纯工具任务的范围限制。
选择已有 KUMA capture 导出、直接标准 ATIF 多轮日志或适合非对话证据的原生 events。
列出实际用户输入、Agent 输出、工具参数、真实结果
和稳定调用 ID 对应的源字段。只做最小映射或必要采集补点，保持业务行为、原值类型、
错误和隐私选择。不要猜别名、造缺失调用/结果/身份、把历史当新提问、泄密、改供应商
请求、上传或付费 Judge。用合成数据跑本地成功与失败样例，断言用户/回复文本、顺序、
源数据不变、工具 ID 关联及错误 ID 负例，再本地 prepare。报告命令、真实结果、修改
路径和缺口。缺数据时说明下次该记录什么，不补造历史。
```

## 1. 本地试跑，不需要密钥

使用 Python 3.10 或更高版本，运行 `python -m pip install kuma-defuzex==0.11.9`。把下面代码保存为 `example.py`，运行 `python example.py`。示例使用虚构数据，只打印计数。

```python
from kuma.trajectory import prepare_review, tool_call, tool_result, turn_finished
from kuma.trajectory_capture import prepare_submission
from kuma.trajectory_requirements import requirements_template


def adapt(row):
    if row["kind"] in ("user_message", "agent_message"):
        return {"event": row["kind"], "message": row["text"]}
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
    {"kind": "user_message", "text": "Measure item A."},
    {"kind": "request", "id": "c1", "name": "measure", "params": {"item": "A"}},
    {"kind": "response", "id": "c1", "name": "measure", "success": True,
     "params": {"item": "A"}, "body": {"item": "A", "width_mm": 80}},
    {"kind": "agent_message", "text": "Item A is 80 mm wide."},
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

预期输出为 `events 5 results 1 excerpts 0 failures 0`。这只说明记录能正确组装。改成自己的任务时，替换 `rows`、`adapt` 和任务目标、验收标准。不要照抄示例的测量值。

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
