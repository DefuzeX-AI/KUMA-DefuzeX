# Version and Release policy

`src/kuma/_version.py` is the version source; build metadata reads it dynamically.
Every candidate must pass independent review, public PR/CI and merge into public
main before receiving its own immutable version tag and GitHub Release. This document is policy,
not evidence that the candidate has shipped. Never move an existing tag or append
new functionality to an old release as a substitute for a new version.

## 0.11.10 release notes

- This optional patch preserves tool results across a pause and resume within
  one Capture when the call ID is unique and the recorded evidence agrees.
  Ambiguous calls remain unresolved.
- Use [runtime evidence checks](genai-capture.md#runtime-acceptance-versus-import)
  to compare a saved Capture with its ATIF export and prepared submission.
  `kuma check-trace --runtime` reports incomplete evidence even when artifacts
  match. Files alone cannot establish live instrumentation.
- Reviewers can run fresh positive and negative trials with trusted Python
  callbacks. Use synthetic data and isolated storage. Captures retain plaintext
  by default. Static warnings are manual review hints only.

## 0.11.9 release notes

- Thanks to YaoAnthony for [#205](https://github.com/DefuzeX-AI/KUMA-DefuzeX/pull/205)
  and [#206](https://github.com/DefuzeX-AI/KUMA-DefuzeX/pull/206). Named
  frameworks prefer GenAI for new installs. OpenInference-only installations
  remain usable. See [trusted integrations and offline repair](genai-capture.md).

- Add `@kuma.agent` for ordinary sync and async Python functions. It checks
  local evidence automatically. Read `last_trace()` or `last_atif()` in the
  calling task. Original text stays in memory. No automatic upload or Judge.
- Keep native OpenAI clients with the optional `capture-openai` extra. Actual
  `@kuma.tool` dispatches retain results across ordinary thread-pool submissions.
  Join workers before returning. Detached execution can be invisible.
- Use `AgentTrace` or portable `kuma.agent_events.v1` for explicit multi-turn
  workflows. Existing capture APIs remain available. Framework callbacks retain
  tool evidence and genuine model text even when a model name is unavailable.
  See the [custom Agent guide](custom-agent.md#one-decorator-agent).

## 0.11.8 release notes

- ATIF chat messages contain observed text only. Pure tool calls have empty
  messages, mixed text/tool calls retain text order, and opaque model bodies stay
  in source metadata. Local upload checks catch duplicated assistant containers.

- All new SDK capture-derived trajectory imports use standard ATIF; span-only
  capture submissions remain local. Both original and converted content must
  pass local checks. Standalone actual tool dispatches retain their recorded
  identities and arguments/results, without inventing a model proposal. Capture
  order breaks equal-time ties. Omitted Agent identity uses marked recorder metadata.
- Confirmed historical auto-upload receipts can be read without reimport. Unknown
  historical receipts do not start another import; historical capture review
  recovery uses known trace IDs or operation UUIDs, not an implicit paid retry.

- Every new SDK trajectory import and cloud observation upload now requires the
  same local recorded-evidence checks as `kuma check-trace`. Invalid or
  incomplete capture, native or ATIF input stops before authentication/transport.
- Prepared capture projections are checked without reconstructing missing source
  metadata. Explicit raw mode is locally checkable with `--no-redact-sensitive`.
  Fixes report content-free codes and coordinates; saved captures are retained.
- Existing trace reads and review-by-ID behavior, consent, privacy policy and
  fees are unchanged. Optional patch update; no remote availability guarantee.

## 0.11.7 release notes

- The offline integration checker reports every unrecognized native event at
  its actual location, even alongside valid tools. Generic upload admission is
  unchanged. No Agent-specific aliases or content are guessed.
- Explicit native user/agent/assistant/system message records and message/role
  records support nonblank string text in message or content. Conflicts remain
  gaps. Missing input and completed-conversation reply checks use those records.
- Reports include `evidence_scope` separately from formal admission scope.
  Completed tool-only evidence cannot certify a final conversational reply.
  Failed/interrupted work does not require an invented successful reply. Real
  false/zero results, empty parameters and partial/unknown data stay distinct.
- The bilingual mapping guide and offline recapture example show the boundary.
  No website availability, remote permissions or Judge correctness is inferred.
  Optional patch update with unchanged provider, upload, privacy and fee rules.

## 0.11.6 release notes

- `check-trace` now uses the same formal local validators as preparation,
  bundle encoding and upload, including full metadata, requirements hashes and
  the complete request-data envelope before authentication. Supplied content is
  never silently repaired, discarded or redacted to obtain a pass.
- Fixed diagnostics identify `prepare_review`, `encode_review`,
  `prepare_observation`, `upload`, `request`, `atif_events` or saved-capture
  validation failures without printing values or exception messages.
- JSON reports the checked local admission scope. Standalone ATIF has no review
  task context; bare events without an actual task cannot pass. Complete prepared
  ATIF partitions are checked after an exact canonical source round-trip.
- Default submission preflight retains the existing protected upload policy.
  Stored raw captures use explicitly labeled local-only preflight. No credentials,
  network, permissions, quotas or remote admission are checked. Optional patch
  update. Existing submission, privacy, provider and charging rules are unchanged.

## 0.11.5 release notes

- `kuma check-trace FILE [--json]` inspects local capture, ATIF and native event
  evidence without credentials, client construction, network, upload or Judge.
- Fixed machine codes, numeric/schema locations and repair advice distinguish
  missing evidence from actual false/zero, partial results and explicit failures.
- Exit 0 means no supported integration gaps were detected. It does not certify
  task success or authenticity. Exit 1 reports gaps and exit 2 invalid input.
- Offline recapture examples and bilingual Codex instructions are included.
  Optional patch update. Existing validators, provider requests and fees are unchanged.

## 0.11.4 release notes

- New capture-to-ATIF exports include one user task step from the finalized
  requirements objective, with source provenance. Model histories stay context.
- Unambiguous GenAI assistant text parts render as text. Mixed media, reasoning,
  multiple candidates and unknown structures remain canonical source data.
- Existing ATIF imports and uploads are unchanged. New exports have shifted step
  indices and derived content hashes. Local conversion grants no upload permission.
- Custom-Agent guides include explicit mapping and an offline synthetic self-check.
  Optional patch update. No model execution, automatic installation or server change.

## 0.11.3 release notes

- Local observation budgets prefer shedding repeated state, then omit oversized
  whole model/tool fields rather than many small messages or call identities.
  Full raw envelopes stay under the unchanged 5 MiB cap.
- Actual boundary losses produce a safe nonfatal warning. Inspect counts and
  reasons; historical missing content cannot be recovered.
- Review bundles retain their independent 4 MiB cap. See the observation guide
  for 3 MiB collection headroom and optional GenAI limitations. Optional patch;
  no automatic upgrade, provider change or new upload permission.

## 0.11.2 release notes

- Python tool capture keeps valid parameters when a sibling cannot be serialized.
  Top-level tuple arguments become lists. Unsupported or oversized values leave
  explicit observation gaps. The combined argument limit still applies.
- Local tools can complete without an OpenTelemetry provider and link to an
  active parent observed in the same session. Failed explicit attachment and
  empty observations still report missing coverage.
- Await deferred tool results inside the capture. A synchronous dispatcher
  returning a coroutine now records its eventual outcome. Asyncio Futures
  keep their identity. Raw content is retained by default.

## 0.11.1 release notes

- Decorate a Python function with `@kuma.tool` inside capture or observe to
  record actual inputs, successful output, status, duration and a call ID.
  Raw content is retained by default. Use `@kuma.block` for sensitive calls or
  mask the tool argument and result attributes. See [custom agents](custom-agent.md).
- Manual `tool_result` events now accept optional `arguments`. Omitting
  the keyword preserves the previous event shape. No new server is required.
- Includes the ATIF agent identity validation and optional trajectory run names
  previously available on the main branch.

## 0.11.0 release notes

- Official Case/Run Judge Evidence is quoted in compact normalized UTF-8 JSON
  tiers: 1–100,000 bytes cost 1 Credit; 100,001–200,000 bytes cost 2 Credits;
  200,001–300,000 bytes cost 3 Credits; larger tasks cost 4 Credits (cap).
  The server independently computes the price, including new requests from older
  SDKs; only 0.11.0 and newer show the new pre-submit estimate.
- Before submitting, stderr shows item bytes/prices and batch total; the optional
  expected-Credits header does not change Evidence, request hashes or old keys.
  Successful tasks settle once; failed tasks release and internal retries are
  free. Replays preserve original accepted pricing, including old reservations.
- Trajectory review, CaseGen, relay and custom local Judge are unchanged.
- Add bilingual [custom-Agent integration](custom-agent.md) with an offline
  executable example. Existing APIs remain compatible. Minor update reminders
  do not automatically install or interrupt work.

## 0.10.0 release notes

- Add explicit `kuma.trajectory.tool_call`, `tool_result`, and `turn_finished`
  constructors for the existing v1 bundle.events contract. Callers map their own
  fields; no vendor adaptation, registry or tool execution is introduced.
- Missing optional status is not success. Full, partial and null/absent tool
  outputs remain distinct; terminal declarations are not a Judge verdict.
- Preparation, privacy, old custom events, hashes, capture/ATIF and all 0.9.2 APIs
  retain their original behavior. Constructors do not sanitize twice or authorize
  upload; existing preparation and explicit egress/fee controls remain mandatory.
- This minor version uses the existing upgrade reminder, not automatic install.

## 0.9.2 release notes

- `kuma review` and `KumaClient.review` explain why a review stopped and how to proceed. No report or review charge applies to a stopped review. Starting a new review may incur a separate fee.
- Reports limited to text and structure now include a warning with the number of omitted media regions.
- Diagnostics use the `kuma.review` logger (stderr by default). The result JSON, exit codes, review keys and retry behavior are unchanged.

## 0.9.1 release notes

Bug fixes plus one additive option (`retry`); no existing signature changes.
Regression checks live in `tools/verify_review_fixes.py`.

- Transport: a connection reset, TLS failure or timeout while reading a response
  body is now a retryable `network_error` / `network_timeout` instead of a raw
  `OSError`. A malformed body on a 2xx status is a `ServiceError`, not
  "request rejected as invalid". Retryable 429 and 503 responses honor
  `Retry-After` (1..60 s), not only `api_key_service_unavailable`.
- Trace evidence: spans whose parent started before the capture window (an
  application, request or pytest span around the Agent) are kept and marked
  `trace_topology_partial`; previously the whole subtree was discarded.
- Logs: a log truncated and rewritten in place that grows past its old size now
  starts a new segment instead of resuming mid-content.
- Files: timestamp-only changes (`touch`, byte-identical rewrites, a directory
  whose child changed) are no longer reported as modifications; a regular file
  named `build`, `dist`, `target` etc. is observed (only directories with those
  names are excluded, now documented in `runtime-evidence.md`).
- Local submission records no longer store file diffs that the sensitive-data
  scanner rejects when `upload_diff=False`.
- Credential key names: camelCase spellings (`dbPassword`, `clientSecret`,
  `privateKey`, `idToken`) and `secret_key` / `passphrase` are recognized.
- Capture: nested or recursive `@capture` calls join the outer capture instead
  when masks are compatible. An inner local veto disables outer upload.
  Conflicting masks fail before the inner call. `KUMA_CAPTURE_PERSIST=local` set after decoration is honored; one
  unreadable capture file no longer breaks `list_captures`.
- Observation buffering no longer re-serializes the whole buffer on every span.
- Judge batch: one malformed but correlated item becomes that item's error
  instead of discarding every result; the batch idempotency key is derived from
  the item keys so a retry on the same provider replays instead of re-judging.
- Legacy `run_experiment`: an invalid budget raises before any review, and an
  account-wide failure (invalid key, forbidden, quota) stops further requests, returning partial results without experiment creation.
- Login: `kuma logout` completes when the key is already expired/revoked (401)
  or missing from the vault; `kuma login --new` revokes and deletes the key it
  replaces. If revocation fails, the disabled old login and pending replacement
  remain available. Resume login to finish.
- `KumaClient` legacy errors keep the stable code, retryability and request ID
  and are catchable as `PermissionDeniedError` / `LimitExceededError`.
- Agent Profile structured input schemas (frozen mappings) validate correctly; a
  non-string custom report `schema_version` is a `ValidationError`; deeply nested
  JSON in tool/schema files is a `ValidationError` instead of a traceback.
- Default redaction that removes an email, IPv4 address or home path from the
  task/tools now fails with `requirements_pii` and a clear fix instead of a
  misleading "must match the requirements revision".
- `.gitignore` CRLF line endings are preserved when `/.kuma/` is appended.
- CI now runs the ten verification scripts and one test module it previously
  skipped (`verify_runtime_trace.py` had been failing unnoticed; its stale
  expectation is updated to the 0.3.3 forward-compatible behavior).
- File evidence paths, local diff headers and snapshot reasons are now
  repository-relative (`src/app.py`), as `FileChange.path` documents. They
  previously carried the absolute host path (home directory, user name) into
  the legacy Official upload. Reasons for a sensitive path such as `.env`
  keep only their code. Directories no longer appear as `modified` noise.
- Frozen public values (`TestReport`, `Case`, `KumaError.details` and other
  read-only mappings) can now be hashed, deep-copied, pickled and sent to a
  process pool. They stay immutable; `copy()` and `|` still return a dict.
- `kuma review --retry` / `client.review(..., retry=True)` selects one separately
  billable retry per automatic request. Repeat the flag to recover it, even
  after a lost acknowledgement. The original key remains unchanged. A new
  manual key without the flag selects a further independent attempt.
- Ctrl-C (`KeyboardInterrupt`) and `SystemExit` raised while a `mask_spans`
  callback runs now stop the program instead of becoming a configuration
  error. Original content is still cleared first; an earlier Agent exception
  stays attached as the interrupt's context.
- An Official Judgment with status `pass` that also reports issues, an
  issue step, or an incomplete/defective/anomalous assessment axis keeps its
  status but gains `extensions["verdict_conflicts"]` and a RuntimeWarning.
- Local OTLP receiver: binds exclusively on Windows (another process can no
  longer share the port and read the bearer header), serves up to 16
  connections in parallel so idle local connections cannot stall the
  exporter, reports a busy port as `ConfigurationError(otlp_port_unavailable)`,
  and records unexpected mapping failures as `trace_export_failed`.
- Privacy scanner rules that matched specific test fixtures
  (`tampered_token`, `password=db_password,`, `Path(tmpdir) / "private.pem"`,
  one PEM template) are replaced by general rules: keyword arguments that
  pass a credential-named variable, `Path(var) / "file"` expressions, any
  `-----BEGIN ... PRIVATE KEY-----` template, and camelCase names such as
  `dbPassword=...` (while `tokenCount` and `maxTokens` stay ordinary).
- Anthropic capture now supports `anthropic>=0.51.0,<3` (tested on 0.125.0,
  1.0.0, 1.17.0, 2.0.0 and 2.20.0) instead of `<1`. Newer clients trace each
  call themselves (on by default); only native children of a live owned
  Anthropic span are ignored. Unpaired native calls remain visible. CI also
  re-runs the Anthropic checks on the 0.x line.

## 0.9.0 release scope

This minor update adds one recommended trajectory review entry:
`KumaClient.review(source, ...)` and `kuma review SOURCE --output PATH`.
Capture locally without login, then explicitly request native L1 review of a
saved capture or uploaded trace. A known native L1 operation UUID only resumes
status reads. ATIF is explicitly uploaded first, not guessed from a path/Mapping.

Old interfaces remain supported: `judge_capture`/`captures judge`,
`evaluate`/`reviews.run`, explicit start/status/wait and saved v3/v4 reports keep
their signatures, default engines, request keys and recovery meanings. No warnings
or retirement dates are added. Existing experiment/checkpoint identities, capture,
GenAI/OpenInference/Anthropic integrations and upload consent are unchanged.
Native v5/taxonomyv2, bounded delivery/source coordinates, nullable attempt metadata
and saved-review aggregation/calibration have separate strict readers; schemas
are never relabeled or silently downgraded. Caller run_name is grouping metadata,
not invented Agent identity. Completed review does not mean Agent Pass.

An accepted operation can be recovered by its public UUID. Local timeout or
cancellation does not cancel remote work, prove zero provider cost, create a new
idempotency key or authorize a retry. No automatic paid fallback is added.
Normalized-view delivery is distinct from complete capture, model attention and
semantic recall. Raw/media capabilities remain explicit per operation. Optional
caller-declared `run_name` metadata does not change the original capture/ATIF or
assert Agent identity.

Review compatible server availability and the trajectory guide before upgrading.
This minor version triggers the existing upgrade reminder; it never installs an
update or interrupts a running Agent. Pricing, provider clients, credentials and
Python >=3.10 remain unchanged. Browser upload grants do not authorize paid Judge;
explicit raw/media permissions remain mandatory. New automatic keys bind final
trace/normalized limits/choices; recover old requests with their old key or UUID.

These notes describe the release scope, not publication or deployment evidence.
Public required CI, immutable tag/Release and official PyPI installation remain
separate release gates; consult the matching published Release for availability.

<a id="080-candidate"></a>

## 0.8.0 release scope

This minor release changes new capture content defaults: recorded content is
retained unless the caller excludes it with `mask_spans` or `@block`. It does not
implicitly apply the former credential/PII redactor. Existing protected records
are not rewritten. Review these defaults before upgrading; the version reminder
does not install updates or interrupt running work.

Capture supports synchronous/asynchronous decorators and explicit task scopes,
`active_capture()`, span masking, and optional `instrument()` hook setup. Masking
does not modify actual provider requests, and tool declarations are not evidence
of tool execution. Local capture, export and ATIF derivation need no login.

Browser authorization explicitly confirms the `user_rules_v1` content scope.
Existing protected-only profiles are not upgraded implicitly: use `kuma login
--new` to approve the new scope. Automatic upload remains local-first, consent-
bound and recoverable. `persist="local"` or `auto_upload=False` prevents upload;
capture still saves a local plaintext artifact. Cancellation and raw read
protections remain effective. Capturing never automatically runs paid Judge.

GenAI instrumentation is opt-in through `instrumentation_backend="genai"`;
existing OpenInference defaults and mapping remain supported. KUMA-owned GenAI
hooks retain message bodies by default without changing process environment
variables. Explicit upstream content modes and external hooks remain authoritative.
OpenAI and LangChain/LangGraph support is joined by Anthropic Messages capture,
using `capture-genai-anthropic` with **anthropic>=0.51.0,<1**. Anthropic 1.x/2.x
and native-tracing-capable constructors are rejected before owned hook setup to
avoid duplicate tracing. Anthropic capture requires the GenAI backend; it does
not add an Anthropic forwarding service or client wrapper.

Observed partial streaming content remains available with an explicit completion-
unconfirmed gap where the supported instrumentor supplies no terminal evidence.
This does not infer provider failure or task success. See [GenAI capture](genai-capture.md)
and [capture lifecycle](capture-lifecycle.md) for configuration and limitations.

This candidate is not proof of public publication or server deployment.

## 0.7.5 initial convenience scope

Optional convenience update: `kuma.openai.OpenAI` and `AsyncOpenAI` inherit the
upstream clients and add `client.capture(task, ...)`, an explicit local task
scope. No automatic Judge, gateway routing, client retry changes or
Harbor dependency is added. Existing capture, privacy and ATIF APIs are reused;
Agent identity remains an explicit declaration when deriving ATIF. Streaming
early exit/cancellation can leave capture gaps, which remain visible. Existing
OpenInference hooks are process-wide; capture recording is context-local, not
restricted to the wrapped client. See [OpenAI capture](openai-capture.md).

The cumulative candidate also adds explicit browser login with native-vault
credential storage and consent-bound redacted upload after local capture save.
This applies to ordinary capture as well as convenience clients. Existing users
remain local unless they authorize upload; raw and empty captures never auto-upload.
Network failures preserve local evidence and support explicit same-key recovery.
Read/observe scopes include workspace write/delete, not paid evaluation. See
[browser login](browser-login.md) for expiry, account binding and revocation.

## 0.7.4

This optional patch adds opt-in local experiment progress and explicit recovery
without changing existing no-checkpoint calls or automatic child keys. Completed
review IDs survive cancellation and final archive failures; unknown outcomes use
the original key and new attempts require explicit selection. A checkpoint is
metadata-only local state, not a server job or a refund guarantee.

Owner storage usage, deletion preview and selective artifact deletion are exposed
through the existing workspace request API. Usage is not a reservation; deletion
reclaims only the selected document, not cached operation results or audit copies.
Optional hash-only review identity metadata is validated as a retained declaration,
not authenticated execution. No report creation API or automatic update is added.

## 0.7.3

This optional patch raises the single-dataset `run_experiment` limit from 50
to 100 traces on compatible servers. Reviews remain serial, with stable per-trace
child keys, explicit per-item errors and unchanged cancellation semantics.
Oversized datasets are rejected before any review request. Older servers may
still reject batches above 50; an SDK upgrade alone does not change server limits.
This is not an increase to a separate aggregate-report limit, concurrency or a
shared model budget. Existing capture and ATIF behavior is unchanged.
This candidate is not evidence of publication or server deployment.

## 0.7.2 candidate

This optional patch adds `capture_to_atif` for local ATIF-v1.8 JSON assembly
from a completed capture. Recorded model calls and explicitly associated tool
results retain their source spans; containers, missing associations and capture
gaps remain explicit rather than becoming invented activity. Agent name/version
are caller declarations, not inferred identities. The original capture is unchanged.

The conversion requires no Harbor or instrumentation dependency, performs no
upload or model call, and preserves the existing default redaction and explicit
raw-content warning policy. Existing historical ATIF imports are unchanged.
This candidate is not evidence of publication.

## 0.5.5 candidate

This optional patch preserves known ATIF 1.0 through 1.8 source versions and
legacy session/reference semantics without migrating recorded facts. Future
versions remain unsupported. It also distinguishes indexed model role metadata
from actual content, preserving bounded Responses text and function proposals,
including explicit empty/null values. Missing upstream observations remain
unknown; no capture claims to discover invisible work or repair historical data.

Compatible hosted services stop unsupported inline-image reviews before model
work, rather than reporting a visual judgment from text. The old stopped wire
remains readable; no new request flag, fee, or automatic retry is introduced.
This candidate is not evidence of publication or deployment.

## 0.5.4

This optional patch supports common ATIF 1.7 and 1.8 trajectory input, including
absent/null standalone IDs and sessions. Embedded child IDs remain required and
sibling-unique; shared sessions and repeated IDs under different parents are valid.
When necessary, explicitly marked deterministic source coordinates disambiguate
portable records without inventing recorded execution IDs. Original versions,
metadata absence/null, references and source order are preserved. Recognized PII
is redacted before the sanitized original fingerprint is computed.

Existing explicit globally unique 1.8 coordinates remain unchanged. External
references are not fetched and no Harbor runtime dependency or automatic Judge
call is added. New formats/derived coordinates require compatible server support.
This candidate is not evidence of publication or deployment.

## 0.5.3

This optional patch adds explicit `session.bind(callback)` to capture and observe
for synchronous worker/executor/server callbacks. Every invocation gets its own
context copy; late invocations fail before executing after session closure.
Unbound threads are not guessed or attributed. Zero completed-span capture emits
a nonfatal diagnostic while keeping persistence and capture status distinct.

Final Judge message fitting remains a service responsibility, separate from
upload limits. The SDK retains the public budget-omission gap and provides a
plain-English notice without equating it with Agent failure. Only optional model
bodies may be omitted from the private Judge view; mandatory content can still
exceed the limit. See the immutable 0.5.3 Release for published artifacts.
No automatic paid retry or client-side estimate of private prompt overhead is added.

## 0.5.2

This optional patch binds exported trajectory bytes to the requested immutable
document digest and preserves fair per-step Trace budgets. Capture/review
preparation redacts recognized email, IPv4 and user-home spellings without
changing original Agent inputs or ordinary Case/Run privacy policy.

KUMA-managed LangChain capture uses the same run/span callback's structured type
instead of trusting name-based vendor classification. Original vendor kind,
conflicts, unknown types and missing model bodies remain visible. Native operation
identity wins; external instrumentation/exporters are unchanged. This optional
provenance requires the matching service parser before SDK publication; historical
objects without it remain valid. No automatic collection or new paid call occurs.

See the immutable 0.5.2 GitHub Release and PyPI package for published artifacts.

## 0.5.1

This small, optional patch updates documentation and its drift checks, not SDK
runtime or service wire behavior. See the matching GitHub Release and PyPI version
for published artifacts.

- Cover capture and trajectory entry points, lifecycle methods, parameter types,
  defaults, return values, failures and resource ownership in the API references.
- Correct `run_experiment` documentation: normal returns always contain
  `experiment`, `reviews` and `errors`; only `experiment` can be null. Initial
  dataset reads and final experiment writes can still raise exceptions.
- Add an [offline consumption example](../examples/consume_experiment.py) that
  distinguishes completed reviews, stopped artifacts and per-trace failures.

No new collection, automatic retry, model call or billing behavior is introduced.

## 0.3.10

This optional update adds external-process Trace capture without changing the
default Run workflow or Judge wire. Check the matching GitHub Release and PyPI
version to confirm publication.

- Receive Java and other external Agent spans through an explicit loopback
  OTLP/HTTP Protobuf receiver, installed with `kuma-defuzex[otlp]`.
- Bind each invocation to one Input with an ephemeral bearer. Reuse existing
  privacy filtering, sampling, capture limits and model/tool Evidence semantics.
- Run a free Java 17 example that keeps one JVM alive across two Inputs and
  records observed model-adapter and executed-tool bodies. Real export failures
  stop the example; executed tool errors retain their actual status.
- Follow the [Java integration guide](../examples/java_agent/README.md) for
  Maven setup, existing-Agent instrumentation, lifecycle and troubleshooting.
- Include the previously merged fair per-step Trace budget and example lifecycle
  fixes from community contributions, plus the translated contribution guide.

The model adapter in the example is a deterministic local fixture. This release
does not automatically instrument arbitrary Java frameworks, execute hosted
models, or guarantee complete capture. Java and Python must share loopback.

## 0.3.9

An optional patch update. Authentication-service outages can
now respect the service's bounded retry delay without changing request identity.

- For retryable HTTP 503 `api_key_service_unavailable`, honor one `Retry-After`
  delay-seconds header in the range 1..60. Ignore missing, duplicate, malformed,
  HTTP-date and out-of-range hints and retain the existing local backoff.
- Keep HTTP retry counts and the original operation timeout unchanged. After
  HTTP retries are exhausted, GET-only operation polling also honors the hint;
  a delay never extends the original deadline or creates a replacement task.
- Reuse the exact request body, idempotency key and client recovery ID. Other
  errors, including `request_failed`, keep their existing retry policy.

Existing SDK versions already accept first-party `dfx_` API keys as opaque bearer
credentials; this patch is not required merely to use a newly issued key. Key
ownership is unchanged: replacing a key does not grant access to tasks created
with another key. This release does not issue keys or repair server-side task
state; those are service responsibilities.

Credential-free regression checks: `python tools/verify_auth_retry_after.py`.

## 0.3.8

An optional patch update with clearer request recovery, privacy classification
and Judge input-limit diagnostics. Server features depend on service support
and account permissions.

- Add explicit `high_difficulty=True` generation intent, subject to service
  support and account permission; it does not change Judge scoring strictness.
- Preserve bounded explanatory prose, symbolic placeholders and recognizable
  source credential references without disabling adjacent literal-secret,
  structured credential or known-signature detection.
- Reduce repeated multiline privacy-scanning work with line-local context and
  indexed safe-reference containment, without changing detection rules or limits.
- Recognize short contextual authorization instructions and multiline conditional
  credential references without exempting actual headers or literal secrets.
- Report required-but-unavailable Agent-output redaction negotiation explicitly
  as `runtime_evidence_unsupported`, before history/local Evidence commit or POST.
- Expose optional `judge_input_limit` discovery and safe HTTP/async limit details.
  This measures final system plus serialized user-message UTF-8 bytes, including
  private overhead, not upload size or tokens. It cannot guarantee an upload fits.
- Add optional `case_request_id` for caller-persisted logical official generation
  identity. Same-ID recovery retains the original paid identity, including after
  success/failure; distinct IDs deliberately request independent generations.
  New ledger records are bounded; existing recovery remains available at capacity.

No output truncation, automatic paid replacement, global sensitive-data bypass
or signed Case rewriting is introduced. Callers must integrate explicit job IDs;
upgrading alone does not assign IDs to their jobs. Omitting the option preserves
legacy matching, isolated from explicit records. Older SDK readers may reject
explicitly tagged ledger records; downgrade recovery is not promised. The
contributor examples and existing public tools remain.

Credential-free regression checks: `python tools/verify_release_038.py`.

## 0.3.7 release candidate

An optional patch update, not yet published. Official busy errors can display a
validated opaque `Support code` and response `Support ID`, making copied error
text useful to support staff without exposing private diagnostics. The support
code requires a compatible service header; missing, invalid or duplicate headers
are omitted. No error cause is guessed and no automatic retry is introduced.

Public error codes, retryability, JSON wire and saved request state are unchanged.
Custom errors are not reformatted. This candidate preserves the 0.3.6 features
and community contributions described below. Run the credential-free synthetic
header check with `python tools/verify_busy_support.py` after installing the SDK.

## 0.3.6 release candidate

This optional patch is prepared for independent review. Source on main or a
candidate artifact does not establish publication: check the matching immutable
GitHub Release and PyPI version before relying on availability.

- Preserve bounded Token glossary and consent/authorization prose without
  disabling real credential, header, structured-field or adjacent-secret checks.
  Source references and encoded JSON retain their explicit safety boundaries.
- Redact recognized final Agent output only when the service explicitly supports
  it. History, local records, hashes and upload share the same sanitized
  projection and truthful loss markers; unsupported services reject before
  submission commit. Caller originals remain unchanged.
- Add optional `Run.submit(agent_output_actor=...)` for explicit final-output
  producer attribution. References bind the final sanitized Evidence hash and
  leaf, require a public-message bundle, and do not infer internal speakers,
  attest execution or upgrade completeness.
- Show claim-coverage limitations even on passing detailed assessments. Preserve
  actual verdicts, confidence, findings and observed failure attribution.
- Reject explicitly requested file-diff upload when advertised capabilities omit
  `file_diff`, before constructing or posting Judge uploads.
- Add a runnable free local Agent integration example and clarify contributor
  verification with the OTel extra.

Thanks to the authors of [PR #137](https://github.com/DefuzeX-AI/KUMA-DefuzeX/pull/137),
[PR #140](https://github.com/DefuzeX-AI/KUMA-DefuzeX/pull/140), and
[PR #141](https://github.com/DefuzeX-AI/KUMA-DefuzeX/pull/141).
These contributions and repairs are not retroactively part of the 0.3.5 artifact.

Server-side assessment improvements require the matching service deployment;
these SDK notes do not establish that rollout or resolve every historical Judge
example. No automatic paid retry, new charge, raw transcript collection, or
guarantee of complete capture or secret detection is introduced.

## 0.3.5 release notes

This optional patch improves safe diagnostics and readable Official Judgment
reports. Check the matching GitHub Release and PyPI version for publication status.

- Preserve bounded Authorization documentation examples while still rejecting
  real credentials, malformed delimiters, appended values, Digest and unknown
  header schemes. Retain complete `${ENV_NAME}` references without resolving
  environment variables; attached literal secrets remain checked.
- Distinguish a service-generated Case rejected for sensitive content from bad
  caller input. Keep its original operation identity and signed content intact;
  retrying validation does not generate another Case or refund existing usage.
- Validate optional safe HTTP admission diagnostics using closed rule/location
  fields and an optional upload index, never raw values or host paths.
- Add optional local report and step explanations after Official validation.
  Global causes remain Judge-reported claims, never inferred step-level causes
  or proof of missing capture. Original findings and report status are unchanged.

No automatic paid retry, new server contract, or historical report rewrite is
introduced. Thanks to the contributor of [PR106](https://github.com/DefuzeX-AI/KUMA-DefuzeX/pull/106)
for Authorization example and full-header redaction protections.

## 0.3.4 release notes

This optional patch strengthens evidence capture, interrupted-operation recovery
and input validation without changing the default Case difficulty or Judge wire.

- Select optional external `storage_path` independently of tracked `repo_path`.
  Run artifacts and recovery ledgers stay outside the Agent workspace when
  explicitly configured; omission preserves legacy locations. This is path
  separation, not sandbox isolation. Ledger initialization is serialized across
  concurrent connections.
- Detect current KUMA credential formats before evidence egress. This is bounded
  detection, not a guarantee of recognizing every secret format.
- Keep captured files within the admitted snapshot boundary, including Windows
  junctions and files replaced or enlarged during capture.
- Preserve complete UTF-8 prefixes when log capture reaches its byte limit.
- Reject malformed or deeply nested responses and persisted operation records
  with safe SDK errors instead of leaking parser or type exceptions.
- Validate timeout overflow before network calls and use English diagnostic
  labels when an Agent Profile section is invalid.

No automatic installation or additional paid retry is introduced. Existing
operation identities and GET-only recovery remain intact. Check the matching
GitHub Release and PyPI version for publication status.

## 0.3.3 release notes

This optional patch improves compatibility with additive Judge configuration
and adds an optional official Case difficulty selector with unchanged defaults.
These candidate notes do not establish publication; check the matching GitHub
Release and PyPI version before installing a pin.

- Well-formed unknown optional Runtime Evidence capability names in discovery
  are ignored and never copied into uploaded Evidence. Malformed configuration,
  known capability dependencies/order and actual Evidence schemas remain strict.
- Built-in Official Case + Judge runs check Judge configuration during
  `create_run`, before runtime creation or paid Case generation. Judge submission
  checks current limits again. Custom providers and loaded Case workflows retain
  their existing validation order; known operation recovery remains GET-only.
- Container upgrade guidance explains dependency pins, rebuilding/recreating
  containers and restarting Python workers. A host-only install cannot update a
  running container's SDK.
- `create_run(..., difficulty="D1")` and
  `OfficialCaseProvider(..., difficulty="D1")` select zero/one/two injected
  problems using D0/D1/D2, with increasing challenge intensity: D1 is obvious
  and low-intensity; D2 is subtler or composed, requiring stronger recognition,
  recovery and verification. Necessary inputs and solvability must be preserved.
  `max_steps` remains the same upper bound; D2 does not add a step or change Judge
  severity. No measured failure rate is promised. Default or explicit D1 preserves
  the previous wire and request identity; D0/D2 are sent to a supporting service.
  Invalid values fail locally before I/O. Custom providers and loaded Cases are
  unchanged; actual injection remains service-owned.

No automatic installation or paid retry is introduced. This patch does not add a
generic required-version policy or turn optional additions into forced upgrades.
See [configuration compatibility and container upgrades](sdk-guide.md#configuration-compatibility-and-container-upgrades).

## 0.3.2 release notes

This optional patch repairs Evidence handling, safe credential-example detection
and explicit Judge retries. These source notes do not establish publication;
check the matching GitHub Release and PyPI version before installing a pin.

- Unified diffs remain valid when source files lack a final newline.
- File patches bind to their captured repository-relative path instead of
  confusing same-name files in different directories. Ambiguous historical
  bindings produce an explicit omission, never a guessed patch.
- Component and byte limits preserve captured Trace and the response claim.
  The negotiated `file_observation_summary` tells Judge how many enumerated file
  facts were retained or omitted, with safe reasons and explicit unknown,
  unavailable and not-captured states. Failed snapshots do not invent changes.
- Credential-shaped filenames are omitted safely without rejecting an entire
  Submission. Sensitive diff text remains excluded; user files are not changed.
- Ordinary credential-related prose and exact Authorization documentation
  placeholders no longer trigger selected false positives. Real credentials,
  appended credential-like values and unrelated sensitive text remain checked;
  this is bounded calibration, not a guarantee of detecting every secret.
- Local Runtime Evidence errors include a safe reason and history index, not
  raw exception text or host paths.
- After a validated retryable terminal Judge failure, the next **explicit**
  `run.judge()` call starts a new attempt. Interrupted polling still uses GET;
  lost POST responses retain their original identity. No automatic paid retry
  is introduced; a new explicit attempt may consume credit.

File completeness summaries require a service advertising that capability.
For known file losses or incomplete/unavailable capture, an unsupported service
causes `runtime_evidence_unsupported` before Judge POST. Loss-free or unknown
historical records retain legacy wire with a local summary-unavailable warning;
absence is never evidence of complete capture. Existing v1/v2 schemas are not
extended. See [Runtime Evidence](runtime-evidence.md) and
[safe error diagnostics](public-error-diagnostics.md).

## 0.3.1 release notes

This is an optional, backward-compatible patch for 0.3.0 clients. It does not
force an upgrade, automatically install software, or change existing report
fields. Source notes are not proof of publication: the matching immutable tag,
GitHub Release and PyPI package establish availability.

- Optional negotiated detailed Judge assessment separates task completion,
  artifact quality and behavioral integrity, with explicit claim evidence and
  uncertainty. Missing evidence does not prove misconduct.
- `collect_public_messages()` retains bounded completed public replies, including
  earlier replies, with redaction, actor declarations and explicit capture gaps.
- `Run.submit(public_messages=..., runtime_actors=...)` supports exact per-span
  execution attribution without predicting upload hashes. Mixed setup/reviewer
  spans never inherit the target Agent's identity; declarations are not attestations.
- Typed message Evidence uses the existing bounded upload route; result contract
  expectations remain bound across retry/recovery. Known operations use GET-only
  recovery, and lost responses reuse the same request identity.
- Corrected documentation that still described released 0.3.0 APIs as unreleased.

Detailed assessment requires an explicitly supporting service. Ordinary requests
remain compatible with services that omit it; explicitly supplied public messages
fail clearly if unsupported rather than being silently discarded. No runtime
coverage is promoted, no reasoning is collected, and no complete-capture or
model-accuracy guarantee is made. Existing clients can continue their current API.
See [detailed assessment and public messages](judge-assessment.md).

## 0.3.0 release notes

These notes describe the `0.3.0` source release. The matching GitHub Release
and PyPI version establish publication; source metadata alone does not.
Install into the Agent's Python environment and restart it after upgrading.
Moving from 0.2.x to 0.3.0 produces a required-upgrade reminder under the policy
below, but never automatically installs software or blocks an Agent workload.

User-facing changes:

- Local `observe()` sessions, detached redacted export, readable timelines and
  explicit atomic saving without a Case, account, Judge or automatic upload.
- Optional authenticated cloud observation storage through explicit client
  calls, separate from local capture and evaluation.
- Bounded OpenInference model/tool projections and real, offline OpenAI,
  LangChain and LangGraph instrumentation examples.
- Optional external Run/invocation labels, validated server receipts and
  measured client-stage timings. Unknown server/model timings remain unknown.
- Reuse of an already successful identical Judge request within the same Run,
  preserving the original operation rather than starting another evaluation.

See [observation](observation.md), [cloud storage](cloud-observations.md),
[framework examples](instrumentation-examples.md) and
[Run correlation](run-correlation.md) for exact scope and limitations.
Local observation requires no KUMA account or service. Cloud observation and
official Run correlation require a server implementing their matching public
contracts, with the necessary authorization and capability advertisement.
An SDK upgrade does not enable those server features. Unavailable or unsupported
services fail explicitly; local observation remains usable without cloud storage.
No Agent runner, automatic instrumentation install, UI, guaranteed complete
capture, automatic package upgrade or service deployment is introduced.

The verified framework matrix records exact optional dependency versions and
known gaps; it is not a promise of support for every framework/version combination.

## Update classification

| Installed → latest stable | Status | Meaning |
| --- | --- | --- |
| 0.2.0 → 0.2.1 | optional | Patch-only, optional update |
| 0.1.9 → 0.2.0 | required | Higher minor, upgrade required reminder |
| 0.2.9 → 1.0.0 | required | Higher major, upgrade required reminder |
| 0.2.0 → 0.2.0 or 0.1.9 | up_to_date | Equal/ahead, no reminder |

These are KUMA's user-facing update rules, including pre-1.0 releases. Required
means a strong reminder, **not** automatic installation, interrupted work, denied
requests, or changed billing. Neither checks nor reminders retry paid operations.
Only strict `vX.Y.Z` stable Releases count; drafts, prereleases and main commits do not.

## API and CLI

`kuma updates check` and `kuma.check_for_updates()` accept no options/arguments.
They return/print a detached JSON-compatible mapping with exactly:

| Field | Type / Meaning |
| --- | --- |
| status | disabled / checking / unavailable / up_to_date / optional / required |
| current_version | Installed package's version string |
| latest_version | Validated stable version, or null when unavailable/disabled/checking |
| release_url | Fixed official GitHub tag URL derived from that version, or null |
| cached | boolean; true when using the process's cached success/failure |

Explicit calls may wait for one bounded read; when another check is in flight,
they immediately return checking without a new request. All listed CLI statuses
exit 0 rather than treating update availability as a business failure. Background
checks print optional/required reminders once to stderr, leaving JSON stdout intact.

Automatic scheduling occurs centrally after real official Backend transport
succeeds, covering Python and CLI. No import/help/local/custom check or blocking
join. Background threads are daemons: process exit does not wait, so short-lived
commands can end without a reminder. Use the explicit command for a result.

`KUMA_DISABLE_UPDATE_CHECK=1` is checked before cache access and before dispatch;
it disables explicit and automatic checks. Other values leave checks enabled.
Set it before starting a workflow; an HTTPS request already in flight cannot be
unsent, but no later reminder is printed after opt-out is observed.

The cache is one process-local entry, success/failure TTL 24 hours with monotonic
time, no disk storage. A new process starts a fresh cache. There is one request in
flight, no retry, a one-second socket timeout and 65536-byte response cap. Socket
timeout is not a hard wall-clock deadline for DNS/OS scheduling. No business
request waits on this check. Network/rate-limit/TLS/parse failures become safe
unavailable status, never raw exceptions or response bodies.

Only the fixed official GitHub releases/latest HTTPS endpoint is contacted.
No authentication, proxies or redirects; no API keys, Agent/Evidence/repository
data, local paths or original Backend headers are passed. GitHub sees ordinary
network metadata such as the connection's IP address. TLS trust uses Python's
default HTTPS verification; no arbitrary server-provided installation command
or URL is executed. The updater never runs pip or any subprocess.

## Historical 0.2.2 draft

- This historical draft standardized the localized `service_busy` message in
  sync/async errors without changing `ServiceBusyError`, code or retryable
  (including false). Current SDK-owned messages are English; this is not a
  current message contract.
- Raw server-internal text was not forwarded. Retry eligibility stayed unchanged;
  the draft did not authorize automatic retries, installation or PyPI publication.

## Historical 0.2.1 notes

- Counts Case and Evidence together per Judge item, including custom Cases;
  batch counts each item independently rather than summing all files.
- Consumes Backend max_files = supported maximum steps × 2 (currently 20),
  without hardcoding that value or using the current Run's actual step count.
  Deploy the matching Backend first; older advertised limits remain respected.
- Bytes, privacy and request identity remain unchanged. Backend enforces custom
  single Judge combined bytes; this patch adds no new local combined preflight.
- The 0.2.0 to 0.2.1 patch is optional, not an automatic installation or proof
  of PyPI publication.

## Historical 0.2.0 notes

- A distinct source release consolidates post-0.1.0 public features, including
  Agent Profile terminology, Case save/load, bounded Agent output/Trace, optional
  unified file diffs and captured tool argument/result Evidence. Verify each
  feature exists in the sanitized public candidate before publishing these notes.
- Adds optional/required version reminders and explicit CLI/Python checks with
  the offline, privacy and nonblocking boundaries described above.
- Users on 0.1.0 must upgrade manually once to gain update reminders, then restart
  their Agent; old code cannot acquire this behavior without an upgrade.
- No PyPI publication or service deployment is implied by a GitHub Release.

## Publication checklist

1. Update the single source version, API docs and bilingual README consistently;
   verify wheel/sdist metadata and installed package version agree.
2. Independently accept the private candidate and sanitized public scope; merge
   the exact accepted public PR only after required CI succeeds.
3. Create the **new** tag at the merged public commit, then create its independent
   Release with matching version, changes, compatibility notes and limitations.
   Preserve old tag targets and old release history.
4. Source installs may pin the matching release tag **only after that tag exists**. Main installs
   remain available for latest development source, not a promise of a new release.
5. Confirm the published stable Release is discoverable by the updater, without
   user credentials. Do not automatically upgrade user environments or publish PyPI.
