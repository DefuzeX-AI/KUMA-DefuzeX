## Existing telemetry

Use mapping.json only for evidence already present under different keys. Inspect local instrumentation scope, exact version and attribute types. match.operation_source defaults to gen_ai.operation.name. Each operations key is the exact recorded value. Each attributes key is a standard target, and its value names a source attribute or describes a JSON projection. Paths consist of exact keys or array indices.
For execute_tool use an independent dispatch outcome source and explicit string values mapped to success or error. Booleans use true and false keys. UNSET alone proves neither. Correlate a model proposal and its execution by the original call ID. Do not guess from order or merge retries. Missing bodies or ambiguous links require new instrumentation.
Use the following v1 contract.
