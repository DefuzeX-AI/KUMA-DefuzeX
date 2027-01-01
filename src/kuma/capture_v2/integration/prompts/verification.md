## Verify locally

Runtime acceptance is separate from historical import and upload success.
Inspect the real Agent, model, SDK, registered OpenTelemetry hooks, dispatch and
result boundaries before instrumenting. Never substitute logs, reconstructed
AgentTrace, manual ATIF or synthetic spans for live capture. Do not hardcode
answers, tool outcomes, event counts or order. Preserve every original Capture
and every failed, denied, cancelled, interrupted, retried and unexecuted attempt.
Never invent missing results or IDs. Freeze code and privacy policy. Have an
independent reviewer choose previously unseen inputs after the freeze, exercise
success and failure, compare actual dispatch evidence, run IntegrationService.validate()
and compare original Capture, exported ATIF and prepared submission using
check-trace --runtime. Report provenance, completeness, export fidelity,
reusability, independent verification and authorized upload/readback separately.
Without independent evidence mark integration incomplete. Do not change permissions.

Review Python hooks before running them. Load only a trusted directory. Install the SDK otel extra for the observer. For saved data use IntegrationService.validate(document, integration="./kuma_integration") from kuma.capture_v2.integration. Replay reads JSON only.

If evidence is missing, run a fresh capture. Use the actual project directory for repo_path. Any explicit storage_path must already exist and be disjoint from repo_path (neither inside nor an ancestor). For an isolated run, create it with tempfile.mkdtemp() outside the project. Include verified tools or existing requirements in options, plus the application's tracer_provider for existing OTel spans.

```python
with kuma.capture(task, integration=directory, repo_path=project,
                  storage_path=store, auto_upload=False, **options) as session:
    reply = run_agent(task)
document = session.export()
report = IntegrationService.validate(document, integration=directory)
```

For a mapped capture inspect kuma.capture_to_atif(IntegrationService.replay(document, IntegrationService.register(directory))). For direct observer output inspect kuma.capture_to_atif(document). Verify agent identities, parent links, final reply, execution count, call IDs, typed arguments and results against the actual run. In KUMA ATIF v1.8, follow trace_id, span_id and parent_span_id through extra.kuma_capture.unmapped_spans[].source_span for agent spans, steps[].extra.kuma.source_span for model spans, and steps[].observation.results[].extra.kuma.source_span for execution spans. Compare JSON objects by value, independent of key order.
Check document["requirements"]["tools"] against declarations and ATIF extra.kuma_capture.recorded_requirements.tools. Report any unknowns, mismatches and remaining findings. Do not change validators, credentials or consent, upload data or run paid Judge.
