# Browser login and consented capture upload

Install `kuma-defuzex[login]`, then run `kuma login`. The system browser displays
the signed-in account and matching code. Approve only a login you initiated and
choose whether future task captures may upload under the disclosed content policy.
The current source's `user_rules_v1` flow discloses that only local masking and
`@block` exclude content, with no implicit credential/PII filter. It is not yet in
official0.7.5; legacy consent remains protected-only. Email/OAuth sign-in alone
does not approve the SDK. `--no-browser` displays the trusted URL/code instead.

```python
import kuma

kuma.login()  # explicit authorization, never triggered by import or capture
with kuma.capture("Inspect the local synthetic task") as session:
    run_your_agent()  # application-owned, instrumented by the caller
print(session.persistence_status, session.upload_status, session.upload_error)
```

The same path serves ordinary capture and `client.capture(task)` from `kuma.openai`.
A replacement import is not required. Login does not instrument arbitrary code,
invent Agent identity, infer tool execution from proposals or make unknown activity
complete. Low-level `observe()` stays local; it does not infer a task.

## Credential and consent boundaries

The supported native vault is required: Windows Credential Manager, macOS Keychain
or Linux Secret Service. No plaintext fallback. Locked/unavailable vaults require
explicit recovery; an invalid active profile cannot select another account silently.
Managed metadata must belong to the current OS user and deny other users write
access. Unsafe pre-existing managed paths are rejected, not repaired into consent;
legacy credentials and ancestor permissions are not changed.
Existing manual credentials are preserved. Precedence is explicit client key,
`KUMA_API_KEY`, selected browser credential, then legacy stored credential. An explicit
stored-file override remains isolated. A stored browser credential cannot be selected
for a different service origin/path. Provider URLs never become login destinations.

The dedicated key has `sdk:read` and `sdk:observe`, including workspace read,
upload/write and deletion authority, but no paid Judge/CaseGen/model scope.
Normal15-day expiry, revocation and password-reset rules apply. There is no permanent
refresh or automatic browser renewal. `kuma login` resumes pending delivery;
`kuma login --new` (Python: `login(resume=False)`) starts fresh authorization.
Default `login()` may reuse an active local profile without a server check; it does
not prove the key remains valid after expiry, revocation or account reset. Use
`--new` / `resume=False` for these cases, rather than repeatedly reusing the old key.
A new grant removes only its abandoned, unissued pending proof when that entry is
not referenced by the selected account; unrelated vault entries remain untouched.
Proof/key remain in the vault;
nonsecret versioned profiles contain only identity/consent metadata. Credential and
consent are durably stored before acknowledgment; upload remains off until ack succeeds.

## Local first, one bounded upload

After matching approved consent, capture exit first finalizes and saves the local
task-bound document, then prepares and imports an existing trajectory submission.
It does not upload observation-only data, invent an ATIF Agent declaration, run
Judge, spend model credit or delete the original capture. Task/rules, source hashes,
status and gaps survive. The website can display the trace; subsequent Judge is a
separate explicit operation requiring its own scope and fee. Login never backfills.

`auto_upload=None` follows acknowledged consent; False disables the current capture;
True still requires consent. `kuma uploads disable` stops new dispatch and
`kuma uploads enable` can re-enable only previously approved consent. Different
explicit/environment credentials block automatic upload rather than borrowing consent.

New raw captures can automatically upload only after explicit browser approval of
`content_policy=user_rules_v1` and auto-upload. New grants bind that scope through
start, decision, exchange and ACK; pending and active local profiles retain it.
Old v1 grants/profiles stay protected-only, never upgraded by a local toggle. Use
`kuma login --new` once to authorize the disclosed new scope; no automatic browser
or per-capture confirmation is added. Rules are local and are not sent to the server.
Remote raw APIs remain separate, explicit and warned. Previously removed data
cannot be restored. Local masks are user transformations, not verified secret detection.

### Explicit local mode

Use `capture(task, persist="local")` (or `client.capture(task, persist="local")`)
to save locally without automatic KUMA upload, even with enabled browser consent
and `auto_upload=True`. Set `KUMA_CAPTURE_PERSIST=local` for the same process-wide
opt-out. Either local selector wins: an API `upload_or_local` cannot override an
environment `local`, and vice versa. Independent user exporters are unaffected.

The only other accepted value is `upload_or_local`: save first, then apply existing
consent, account/origin and privacy checks. It never grants consent, promises upload,
or overrides `auto_upload=False`. A manual/environment API key is not consent.
`persist=None` and an unset environment variable preserve existing behavior.
Both values are validated once at capture construction; invalid values, including
an empty environment value or `upload`, raise ConfigurationError before capture.
Changing the environment after construction does not change that task's policy.
This controls automatic exit upload, not a later explicit recovery command.

```python
import kuma

with kuma.capture("Inspect the local task", persist="local") as session:
    pass  # Run your Agent here; an empty capture remains explicitly incomplete.
print(session.persistence_status, session.upload_status)  # saved, disabled
```

The explicit local mode and environment opt-out were informed by Moshi Wei's
[PR #179](https://github.com/DefuzeX-AI/KUMA-DefuzeX/pull/179). The existing
acknowledged-consent pipeline remains the implementation; no alternate upload
pipeline or automatic authorization from API keys is introduced.

## Failure and recovery

Capture completeness, persistence_status and upload_status are independent. Saved
does not mean uploaded; uploaded does not mean the Agent passed. Network,401,507,
invalid receipt or sidecar failure preserves local data and the original Agent
result/error. Sidecars contain only hashes, stable request/identity binding, status,
safe errors and receipt IDs, never evidence or credentials.

```sh
kuma captures upload cap_REPLACE_WITH_SAVED_ID --repo-path /real/local/workspace
kuma uploads disable
kuma logout
```

Explicit resume uses identical content/key/account/service. Changed projection or
identity conflicts instead of creating a new request. One bounded attempt, no
daemon, endless retry or automatic paid retry. Cancellation after dispatch is an
unknown outcome, not proof of remote cancellation. Old writers cannot overwrite
newer local outcomes. Raw recovery requires the matching acknowledged
`user_rules_v1` profile and its bound sidecar/identity; legacy protected-only
consent cannot authorize it. Login does not automatically queue historical raw captures.

Use `async with` inside async applications: finalization stays on the owning context
and blocking HTTP is offloaded. Already-cancelling Agents save locally and defer
network. Sync `with` on an active event loop also defers upload. Close streams/join
bound workers inside the task scope; detached activity is not guessed.

Logout disables consent before attempting revocation and removes only this managed
credential. `--local-only` does not claim remote revocation. Website logout does
not revoke the SDK key. Existing local/remote captures and already dispatched
requests are not erased or recalled by disabling consent.
