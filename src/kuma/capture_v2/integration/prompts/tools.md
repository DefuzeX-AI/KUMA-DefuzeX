## Tool inventory and requirements

Inspect the actual tool registrations and dispatch code, including delegated agents and tools unused on this run. Never infer the complete inventory from observed calls. A definition cannot prove execution.
1. For known tools, declare "tools": "tools.json" in the manifest and write the local kuma.tools.v1 catalog below. For dynamic registrations use observer.tool_register(definition) once per key. Use matching agent_scope and namespace on definitions and tool_start for scoped tools. Preserve real dispatch names and call IDs.
2. The local registry does not populate requirements.tools. For a complete, verified list available to this task, pass `tools=policies` when constructing kuma.capture, or preserve the caller's requirements= document. Never pass both. Use the same source declarations for both representations. Do not copy registry-only fields or private metadata into requirements.
3. Each v1 policy must contain exactly these fields. Replace the variables below with facts from source or user declarations. Use None for unknown schemas, [] for undeclared rules, and describe actual availability, including any scope or phase restrictions.

```python
policy = {
    "name": name, "description": description, "availability": availability,
    "input_schema": input_schema, "output_schema": output_schema,
    "use_when": [], "avoid_when": [], "prerequisites": [],
    "effects": [], "expected_errors": [],
}
```

Policy names must be unique. For identical names across scopes, combine only if a single truthful policy covers them. If the set or required facts cannot be established, ask the user and leave tools=None (unknown) pending clarification. Use tools=[] only for an agent known to have no tools. Do not rewrite existing requirements or saved evidence.

### Local tool catalog schema
