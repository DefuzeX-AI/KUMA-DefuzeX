## Instrumentation

For missing evidence implement instrumentation.py with a zero-argument create_plugin() returning an object with capabilities, is_installed(), install(observer), uninstall(), and optional check_available().
Import InstrumentationCapabilities from kuma.capture_v2.integration.contracts. Declare only actual capabilities (agent, model, tool, workflow, streaming, asynchronous, native_otel). Install one hook per execution boundary. Restore only your own hooks, including after a partial install. Ignore calls when observer.active is false.
Use each start handle as a context manager around the original call or pass parent= explicitly. Keep delegated agents under their real caller, with their own agent_start/agent_end. Preserve context across async or thread boundaries.
- agent_start(name, version=...) and agent_end(handle), workflow_start(name) and workflow_end(handle).
- model_start(input_messages, model_name=..., provider=...) takes the real input history. For one assistant message dict use `observer.model_end(handle, [message])`. Pass an existing message list directly. For OpenAI-style JSON, message is response["choices"][0]["message"], including role, content and any tool_calls with real IDs, names and arguments. Preserve a tool proposal even when content is empty. Never pass the entire response or input history as output. A plain text reply can be passed as a string.
- model_chunk(handle, text) accepts text deltas. Only end a stream after terminal evidence. Use model_cancel(handle) for early closure.
- tool_start(name, call_id, arguments) before actual dispatch, tool_end(handle, result) after success. Pass actual typed dispatch arguments. If the dispatcher decodes a JSON string, record the decoded value without changing the model's original proposal. Tool-like text alone is never an execution. For a directly wrapped @kuma.tool supply function=the_exact_callable inside a with block.
- error(handle) on actual failure. Propagate original exceptions.

Direct observer calls already produce standard spans. Never add a second model hook when reusing a model SDK adapter.
