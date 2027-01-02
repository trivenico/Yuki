# Inference ↔ resource-reservation lifecycle

## Current-main verification — 27 December 2026

Source-code baseline reviewed for this section: `1fdc6bebf39532762d82c77fb127290e98568368` (historical baseline; later mainline revalidation is recorded below).

The production API still returns HTTP 503 `reservation_bound_admission_unavailable` for reservation-enforced job creation and retry. This is intentional: the create route returns before `InferenceJobService.create_job()`, and the retry route returns before `retry_job()`. `tests/test_inference_api.py` explicitly asserts these behaviors.

The existing encrypted `inference_reservation_operations` journal is deliberately claim-bound. In particular, `begin_reservation_operation()` requires a live worker claim for reserve/bind/renew operations. The regression tests `test_preclaim_reserve_bind_and_renew_require_a_live_worker_claim` and `test_queued_job_cannot_use_a_fabricated_worker_lease_for_reservation` protect this boundary. Do not remove or weaken that check to implement owner-facing admission: a queued job has no worker claim yet, and a fabricated or stale worker lease must never authorize reservation mutation.

### Required distinct owner-admission contract

Implement a separate owner-session-authorized admission path, rather than repurposing the worker-claim journal:

1. Validate the authenticated owner session, active paired device, server-owned model/resource policy, request bounds and owner quota. Resource quantities must not be trusted from an arbitrary client payload.
2. Persist the immutable admission intent and stable owner-scoped idempotency identity in the jobs database before mutating the separate reservation ledger. The intent must bind owner, device, model, request digest and job identity.
3. Generate the reservation secret once, persist it only as authenticated ciphertext bound to the admission identity, and reuse the same secret and provider idempotency key during recovery.
4. Call the reservation ledger outside the jobs transaction; persist the exact reservation ID and fencing generation as an encrypted/validated provider outcome; bind that exact generation to the still-queued job.
5. Make cancellation and device revocation serialize against late reservation outcomes. If the job is no longer admissible, enqueue compensation for the exact reservation ID and fence; never release by device identity alone.
6. Recover every ambiguous cross-database boundary through provider idempotency lookup or an authoritative ledger read. A timeout/lost response is an unknown outcome, not proof that no reservation exists. Never blindly create a second reservation or replay inference.

Required tests include duplicate identical submissions, conflicting idempotency reuse, owner/device isolation, server-owned resource policy, crash injection before and after each ledger mutation and database commit, lost responses, restart recovery, capacity races, exact-generation binding, cancellation/revocation races, late outcomes, and idempotent exact-fence compensation. The worker claim journal and its tests must remain unchanged in their authorization meaning.

### Current exact-SHA CI observation

For `1fdc6bebf39532762d82c77fb127290e98568368`, the push workflow query returned 17 queued runs and the combined commit-status endpoint returned no status entries. This is not a passing CI result. No local test suite was executed during this review.

Keep the 503 admission guard until the distinct owner-admission saga, recovery path, focused fault-injection/concurrency tests and exact-head supported-platform CI are complete.


## Mainline revalidation — 27 December 2026

This section supersedes older baseline statements below where they describe the current implementation. Rechecked against canonical `main` at `71ee5a520758764ede34b784c9585abbe44169a0`.

Implemented on current `main`:

- The launcher constructs one shared pairing service, encrypted inference-job service and device reservation service; the exact reservation service is injected into inference jobs and device-agent revocation handling.
- Queued jobs can be bound only to an exact active owner/device/job reservation ID and fencing generation. Reservation-enforced `claim_next()` rejects unbound jobs and stale generations.
- Job lease renewal is performed under the reservation ledger's fenced renewal callback when a reservation is bound. Completion validates the active reservation fence.
- The operation journal stores encrypted reservation credentials and completion payloads with operation-specific authenticated associated data; plaintext legacy journal schemas are rejected.
- Cancellation, terminal completion, expired-lease handling and device revocation persist fenced release/recovery work. Startup reconciliation runs before worker/API traffic is accepted and fails closed when required recovery is deferred.

Still blocking production inference admission:

1. There is no separate owner-session-authorized pre-claim coordinator. The current reserve/bind operation journal requires a live worker claim, so it cannot safely authorize the initial reservation for a queued job.
2. The coordinator must persist an immutable encrypted intent before ledger mutation, use a stable provider idempotency key and secret across recovery, persist the exact reservation outcome, and bind that exact generation to the still-queued job.
3. Every ambiguous cross-database boundary must be reconciled without guessing, blindly replaying a provider mutation, or releasing by device alone. Cancellation and revocation must win safely against late reservation outcomes.
4. Add fault-injection, concurrency, cross-owner/device isolation, cancellation/revocation race, expiry and restart-recovery tests, then pass exact-head supported-platform CI.

The authenticated `POST /v1/inference/jobs` route deliberately returns HTTP 503 `reservation_bound_admission_unavailable` when the production reservation service is configured. Keep this guard until the coordinator and acceptance evidence are complete. Do not weaken worker claim-token, reservation-generation, encryption, device-revocation or no-uncertain-replay fences. `main.py` remains a lightweight lazy dispatcher.


**Status:** integration contract; implementation is not yet complete.  
**Canonical branch:** `main`  
**Related work:** PR #1088 and issue #576.

## Why this boundary exists

The current inference-job service stores jobs in the pairing/jobs SQLite database. The resource reservation service stores capacity and reservation leases in a separate SQLite database. A transaction cannot atomically commit across these two stores. A direct call to `reserve()` from `claim_next()` would therefore create crash windows in which a reservation exists without a bound job, or a job is runnable without a live reservation.

The mainline implementation has since advanced beyond this original baseline. `InferenceJobService` now accepts the shared reservation service, binds queued jobs to an exact active reservation ID/fencing generation, validates that binding before claims, renews the reservation alongside the job lease, and persists encrypted operation intents/outcomes. Cancellation, terminal completion, expired-lease handling and device revocation have durable release/reconciliation fences. The remaining blocker is narrower but still release-critical: the authenticated owner-facing pre-claim coordinator that creates the job, journals reserve intent, reserves capacity with stable idempotency, records the encrypted exact outcome, binds the generation and recovers every cross-store crash boundary. Production API admission therefore remains fail-closed with HTTP 503 `reservation_bound_admission_unavailable`.

## Non-negotiable invariants

1. Keep the current encrypted inference payload implementation and strict production factory. Do not replace `core/inference_jobs.py` wholesale with the historical PR implementation.
2. No job may be dispatched until its reservation is durably bound to the job and its current fencing generation is validated.
3. Job identity, owner, device, task identity, reservation ID, reservation fencing token, and operation ID must agree at every transition.
4. A stale job lease or reservation fence must reject renewal, completion, cancellation compensation, and late provider results.
5. A provider call must have a bounded wall-clock deadline. Heartbeat/renewal failure must cancel or interrupt work where possible; a late result is discarded even if the provider cannot be interrupted.
6. Cancellation and terminal completion must enqueue idempotent reservation-release work in the same transaction that changes the job state. Release is retried from a durable outbox.
7. Reservation credentials are secrets: persist only authenticated ciphertext (with job/owner/operation/field-bound AAD) or an equivalent host-secret reference. Never log, serialize publicly, or store plaintext credentials.
8. Do not automatically replay an expired/uncertain provider attempt. Require an explicit owner-authorized new attempt.
9. Device revocation invalidates reservations and job claims under the documented lock order: pairing/jobs database → reservation ledger.
10. Recovery is repeatable and bounded. Reconciliation must never resurrect expired, revoked, cancelled, or superseded work.

## Durable saga shape

Add a job-database operation journal and outbox. Suggested logical records:

- `inference_reservation_operations`: operation_id, job_id, owner_id, device_id, task_id, operation_kind, idempotency_key, state, reservation_id, reservation_fence, encrypted_secret_key_id, encrypted_secret, attempt_count, next_attempt_at, last_error_code, created_at, updated_at.
- `inference_job_reservation_bindings`: job_id (unique), reservation_id (unique while active), reservation_fence, binding_generation, bound_at, released_at.
- `inference_reservation_outbox`: outbox_id, operation_id, job_id, action, idempotency_key, state, attempt_count, next_attempt_at, created_at, updated_at.

Use constrained state transitions (for example: intent → reserving → bound → releasing → released; terminal failure states are explicit). The exact schema must be migration-safe and protected by the existing private-SQLite setup.

### Creation / reservation

1. Validate owner, active device, model allowlist, resource request and owner quota.
2. Create the queued job and a unique reservation operation intent in one jobs-database transaction.
3. Derive a stable reservation idempotency key from the operation ID; generate a high-entropy reservation secret.
4. Call the reservation service outside the jobs transaction. It already supports owner-authenticated reservation, idempotency keys, and monotonically increasing fencing tokens.
5. Persist the returned reservation ID/fence and encrypted reservation secret, then mark the operation bound in a second jobs transaction.
6. If the process crashes between steps 4 and 5, recovery retries the same idempotency key and same secret. It must not create a second reservation.
7. If binding is impossible because the job was cancelled or revoked, enqueue compensating release and never dispatch the job.

### Claim, heartbeat and completion

- Claim only jobs with a current bound reservation.
- Validate the reservation under `with_active_reservation(owner, device, task, reservation_id, fence, callback)` while holding the jobs/pairing transaction first. Never reverse the lock order.
- Renew job and reservation leases as one guarded worker heartbeat cycle. If either renewal fails, mark the attempt lost, stop the provider where supported, and discard any later output.
- Completion must validate both fences and persist the encrypted result plus a release outbox record atomically in the jobs database. Then release the reservation idempotently.
- Cancellation must atomically revoke the job lease and enqueue release. A worker returning after cancellation cannot publish a result.
- Device revocation must invalidate reservations before the pairing revocation transaction commits, and recovery must terminalize affected jobs.

### Recovery

A bounded startup/maintenance reconciler must:
- resume pending reserve/bind operations using their original idempotency keys;
- release reservations for cancelled/terminal jobs;
- retry pending release outbox records;
- expire stale reservations and terminalize jobs whose reservation fence is no longer active;
- detect orphan reservations and unbound jobs;
- record stable error codes and attempt counts without storing provider exception text or secrets.

Do not infer that a provider stopped merely because a lease expired. Do not automatically replay an uncertain inference attempt.

## Required test matrix before enabling the integration

- crash after intent commit, after reservation creation, after binding, and after outbox creation;
- same idempotency key/same secret retry; conflicting parameters or secret rejected;
- cancellation racing reserve, claim, heartbeat, provider return, completion, and release;
- device revocation racing every lifecycle transition;
- job lease renewal succeeds but reservation renewal fails, and vice versa;
- reservation expires during provider execution; late result rejected;
- duplicate outbox delivery and repeated release;
- process restart with each nonterminal journal state;
- stale fencing generation cannot renew, complete, or release a newer reservation;
- encrypted reservation secret AAD rejects cross-job, cross-owner, and cross-operation substitution;
- lock-order and concurrent SQLite contention tests;
- migration from existing encrypted and legacy plaintext job rows;
- worker timeout/deadline tests and bounded reconciliation batch tests.

## Rollout gate

Keep reservation-aware inference disabled until the complete saga, recovery worker, race/crash tests, migration tests, and exact-head CI are green. The current mainline is not production-ready on this boundary. Preserve the existing non-reservation inference behavior only where policy explicitly permits it; never silently claim a reservation was acquired.


### Encrypted operation-journal AAD contract

The current cipher module now defines
`inference_reservation_operation_aad(operation_id, owner_id, job_id, operation_kind, field_name)`.
The canonical context is domain-separated with
`yuki-inference-reservation-operation-v1` and binds all five record dimensions.
The currently permitted operation kinds are `reserve`, `bind`, `renew`,
`complete`, `cancel`, `release`, and `reconcile`; sensitive fields are
`reservation_secret` and `completion_result`. Operation and job IDs must be
32-character lowercase hexadecimal identifiers. This helper is a cryptographic
binding primitive only: it does not create a journal, perform persistence, or
enable reservation dispatch. The journal must call it for every encrypt/decrypt
and still enforce the exact current job/reservation fence before decryption or
reconciliation.


### Mainline journal schema foundation — 2026-12-22

Mainline now creates a bounded `inference_reservation_operations` table in the
same SQLite database as pairing and inference jobs. It records immutable owner,
job, device, idempotency and operation identity; resource amounts; state;
reservation/fencing metadata; key IDs and ciphertext for reservation secrets
and completion results; and bounded terminal metadata.

The schema intentionally has no plaintext `reservation_secret` or
`result_text` columns. Key-ID/ciphertext pairs must be both present or both
absent, operation kinds and states are constrained, IDs are bounded to the
canonical 32-character lowercase hexadecimal form, and resource quantities
are range-checked. The owner/idempotency tuple is unique. A state index supports
bounded recovery scans.

If an existing journal table contains legacy plaintext secret/result columns,
startup fails closed with
`plaintext_reservation_operation_journal_requires_explicit_migration`.
An incompatible partial schema also fails closed; there is no silent data
discard or implicit plaintext-to-ciphertext conversion because the historical
operation AAD/key provenance is not yet established.

This is a schema-only foundation. Reservation operation methods, ciphertext
serialization, explicit migration tooling, saga reconciliation, shared service
composition and dual-fence worker execution are not yet implemented. The
reservation dispatch path remains disabled until those pieces and exact-head
acceptance tests are complete.

### Encrypted operation-intent API foundation — 2026-12-22

`InferenceJobService.begin_reservation_operation` now records an owner/job/device-bound pending intent in the same SQLite database as inference jobs. The operation's reservation secret and/or completion result are encrypted through the injected payload cipher with the operation AAD helper; only key IDs and ciphertext are persisted. Repeating an owner/idempotency key with the same immutable inputs returns the original operation, while changed inputs fail with `reservation_operation_idempotency_conflict`. Owner-scoped lookup and a bounded pending-operation scan are available for the next recovery layer.

This is intentionally not yet a complete saga. The current API creates and reads immutable pending intents only; it does not call the reservation ledger, persist returned reservation IDs/fencing tokens, transition operation state, compensate/release reservations, reconcile crashes, or bind/renew worker leases. Production reservation dispatch remains disabled. Exact-head CI and the focused tests must pass before extending the lifecycle.

### Encrypted operation terminal transitions — 2026-12-22

`InferenceJobService.transition_reservation_operation` adds a transactional compare-and-set transition from `pending` to `completed` or `abandoned`. A successful reserve/bind/renew completion must include a reservation identifier and positive fencing token (either supplied at transition or already persisted). Completion results are encrypted with the same operation/owner/job/kind/field AAD and never written to plaintext columns. Exact terminal replays are idempotent; conflicting terminal outcomes, wrong-owner lookups and stale-state transitions fail closed.

Concurrent finalization is serialized by SQLite `BEGIN IMMEDIATE` and guarded by a conditional `UPDATE ... WHERE state='pending'`. Identical terminal outcomes can be replayed safely; competing outcomes cannot both commit, and the losing caller receives a terminal-conflict error. Regression tests cover both identical concurrent replay and conflicting concurrent completion. This protects journal state only; it does not make a separate reservation-ledger mutation atomic.

The transition is a journal persistence primitive, not a provider transaction. The caller must still use provider-side idempotency and fencing, handle the crash window between provider mutation and journal outcome persistence, and reconcile uncertain operations without blindly replaying side effects. This API does not yet perform reservation-ledger mutations, bind job claims to reservation generations, renew both leases, or enable reservation-backed dispatch.

### Abandonment safety invariant — 2026-12-22

The journal now rejects an `abandoned` transition if the caller supplies a
reservation ID, fencing token, completion result, or target job status. It
also rejects abandonment when any of those provider-outcome fields are already
persisted on the pending operation. An operation with a known or potentially
bound reservation must instead be reconciled and, where applicable, released
through an idempotent compensating operation.

The journal cannot independently prove that a provider created no resource.
Callers may abandon only after provider-side idempotency lookup or an
authoritative reconciliation result confirms absence. A timeout or lost
response is an uncertain outcome, not proof of absence. The regression test
covers rejection of an abandonment carrying reservation metadata and a
provider-confirmed-absent abandonment with no binding.

### Durable provider outcome binding — 2026-12-22

The operation journal now exposes `record_reservation_operation_outcome()`
for `reserve`, `bind`, and `renew` intents. After the provider returns a
reservation ID and positive fencing token, the caller can persist that identity
while the operation is still pending, before attempting the terminal journal
acknowledgement. An optional provider reservation secret is stored only as
authenticated ciphertext using the operation-specific AAD.

The method is owner-scoped, transactional, and idempotent for an identical
provider outcome. A conflicting reservation ID, fencing token, or secret is
rejected. It does not call the provider, make retries, or prove that the
provider action happened exactly once; the caller must use provider-side
idempotency and reconciliation.

Persisting the provider outcome before terminal acknowledgement makes a crash
after the provider response recoverable from the shared jobs database. A
pending operation with a bound reservation cannot be abandoned; it must be
reconciled and compensated by releasing the exact reservation generation.
This is still a journal primitive, not full cross-database saga orchestration.


### 23 December 2026 — provider outcome claim authentication

The provider-outcome journal write now requires the exact original job-lease
credential supplied when the reserve/bind/renew intent was created. The
operation already stores only the SHA-256 digest of that credential; the
outcome writer hashes the presented token and compares it in constant time.
This remains valid after the job lease expires because it authenticates the
historical operation's creator, not current permission to execute or publish
a result.

An owner ID and operation ID alone are therefore insufficient to manufacture
a provider reservation identity. Non-reservation operation kinds are rejected
before provider credential authorization. The original token remains a
short-lived in-memory capability and is never added to public operation
serialization or persisted in plaintext. A provider adapter must retain the
claim token for the lifetime of its in-flight operation and present it only
when persisting that operation's definitive provider outcome.

This narrows the trust boundary but does not authenticate the provider itself:
the adapter must still verify the provider response and correlate it to the
same idempotency key, owner, device, operation, reservation ID and fencing
generation. It also does not implement reconciliation, dual-lease renewal,
release execution, or reservation-backed dispatch. Those rollout blockers
remain in force.


## 23 December 2026 — dual-store execution contract clarification

A fresh source review confirms the current service boundary: DeviceResourceReservationService explicitly rejects using the pairing/jobs database as its ledger path. The two stores are independent SQLite files. The callback-under-fence methods acquire a write transaction on the reservation ledger and run the dependent callback before that ledger transaction commits; callers are required to already hold the pairing/jobs write transaction. This preserves the jobs → reservation lock order, but it does not make commits across the two files atomic.

The current LocalInferenceWorker owns only a job-lease heartbeat. It does not renew a reservation, validate a reservation fence before provider start, or validate the reservation fence immediately before result publication. The current runtime launcher creates the job and reservation services, but build_conversation_runtime accepts no reservation-aware coordinator and the worker is not lifecycle-composed there. The current job row/claim also has no authoritative reservation ID plus fencing-generation binding.

### Required integration sequence

1. Add an explicit, versioned jobs-database migration for a unique job-to-reservation binding. Existing jobs must remain unbound; never infer a binding from owner/device alone.
2. Keep the encrypted operation journal as the durable saga/outbox authority. Every reserve, bind, renew, complete, cancel and release transition needs a stable idempotency identity and a durable state before an external/ledger side effect.
3. Never hold a jobs-database write transaction across device/provider RPC. Persist intent, call the reservation service using the same idempotency key on recovery, persist the exact returned reservation ID/fence, then bind under jobs-first → reservation-second fencing.
4. Before provider start, validate the exact live job claim and exact active reservation identity/fence. Use one worker-owned heartbeat to renew both; loss of either fence cancels/terminates provider execution and invalidates output.
5. Validate both fences again immediately before result publication. A returned provider result is not authorization to publish it.
6. Completion/cancellation/revocation must persist release intent and use idempotent exact-fence release. Because stores cannot commit atomically, every crash window needs bounded restart reconciliation; uncertain provider outcomes must not be replayed.
7. Compose one lifecycle-owned coordinator from the exact job/pairing/reservation service instances in the launcher. Inject that same instance into the worker, recovery loop and authenticated cancellation path. Shutdown workers before closing stores.

### Acceptance gate additions

In addition to the existing matrix, explicitly test: crashes between jobs intent, reservation-ledger mutation, jobs binding and acknowledgement; reserve retry after a lost response; exact job/task identity mismatch; stale reservation generation at provider start and at publication; job heartbeat succeeds while reservation heartbeat fails and vice versa; cancellation and device revocation races; duplicate release; startup with partially migrated schema; worker shutdown with either heartbeat blocked; and coordinator identity mismatch in API/runtime composition.

Until this complete path and all tests are implemented, do not enable reservation-backed dispatch or claim issue #576 is resolved. No cross-file atomicity or exactly-once external provider execution should be claimed. This clarification is an implementation contract, not evidence that the lifecycle is complete.


## Follow-up verification — 27 December 2026

A subsequent read of canonical `main` reconfirmed that the owner-facing `POST /v1/inference/jobs` and retry route still return HTTP 503 `reservation_bound_admission_unavailable` whenever the production reservation service is configured. The guard is intentional: the current encrypted operation journal and worker-claim-bound reserve/bind/renew/release lifecycle do not yet constitute an owner-session-authorized pre-claim admission saga. No dispatch-enabling change is made by this verification.

The remaining implementation must establish an owner-authenticated coordinator, durable encrypted intent before reservation mutation, stable idempotency across retries, exact reservation outcome persistence, queued-job binding, and bounded reconciliation for ambiguous cross-store outcomes. It must be covered by restart, concurrency, cancellation/revocation race, owner-isolation, expiry and fault-injection tests on supported platforms. Until that evidence exists, keep the fail-closed API response and do not claim production inference admission is ready.

## Exact-main verification — 27 December 2026 (`12b4cebdcfff9e2dd1cfd1ae511701729943143b`)

Re-read the canonical `main` entrypoint and inference API at this exact repository head.

- `main.py` remains a lightweight lazy dispatcher; application composition stays in the API, desktop, CLI and domain/runtime modules.
- The inference API source blob reviewed at this head is `230ce4c6311e7c1a5001326a8b39570ccf4dbe42`.
- Both reservation-enforced job creation and retry still return HTTP 503 `reservation_bound_admission_unavailable` before calling the job service. This remains the intended fail-closed behavior until owner-authorized pre-claim admission is implemented.
- The existing worker-claim authorization and exact reservation-fencing contract must not be weakened to remove this guard.
- The push workflow query for this exact head returned 17 runs: 15 queued and 2 pending, with no completed conclusions. The combined commit-status endpoint returned no status entries. This is not passing CI evidence.
- No local test suite was executed as part of this repository-only review.

The next implementation gate remains a separate owner-session-authorized admission coordinator with immutable idempotent intent, encrypted provider outcomes, exact reservation-generation binding, bounded ambiguous-outcome recovery, and fault-injection/concurrency coverage. Keep production admission disabled until exact-head supported-platform CI and those acceptance tests pass.

## Mainline revalidation — 2 January 2027

**Canonical main reviewed:** `6fbd280e90bfd723b1de9cc0eb532c3e843ff551`.

The current implementation deliberately rejects production reservation-backed job creation and retry with HTTP 503 `reservation_bound_admission_unavailable`. The API returns before calling `create_job()` or `retry_job()`, and API regression tests assert that no unbound job is created. This guard is required because reservation-enforced `claim_next()` only considers jobs carrying a reservation ID and fencing generation.

The worker operation journal remains claim-bound. `begin_reservation_operation()` requires a live job claim for `reserve`, `bind`, and `renew`; provider outcomes are tied to the original claim credential. Do not relax this contract to admit queued jobs. The owner-facing admission protocol must be a separate capability, authenticated from the owner session and issued by the trusted host—not a client-supplied worker lease.

The current `bind_reservation()` path supports exact-generation retries: a still-queued job can be rebound idempotently only when both reservation ID and fencing token match, and the reservation ledger confirms that exact generation remains active. A different ID or generation is rejected. Regression coverage is in `tests/test_inference_jobs.py`.

### Next implementation boundary

1. Define a dedicated admission-intent record with immutable owner, device, job, model/resource-policy digest, idempotency key, and state. Do not overload the claim-bound worker journal.
2. Derive resource requirements from trusted server-side model/device policy, not untrusted client-supplied capacity values.
3. Persist intent and a stable provider idempotency identity before calling the reservation ledger. Keep reservation secrets encrypted with operation-specific AAD; never expose them through public job serialization or logs.
4. Execute provider mutation outside the jobs transaction, then persist the exact reservation ID and fencing generation. Bind only if the job is still queued, owned by the same owner, paired to the same device, and the exact ledger generation remains active.
5. Make cancellation and revocation win safely against late provider outcomes. Compensation must release only the exact owner/device/job/reservation/generation tuple.
6. Treat timeout or lost provider response as an unknown outcome. Resolve it using provider idempotency lookup or authoritative ledger inspection; never create a second reservation by assumption.
7. Add crash injection at every jobs-database and ledger boundary, duplicate/conflicting idempotency tests, capacity races, cancellation/revocation races, restart recovery, and cross-owner/device isolation. Preserve the jobs DB → reservation ledger lock order and avoid claims of distributed atomicity.

### Current verification status

The canonical branch SHA was verified from GitHub. The exact-head push workflow query returned queued workflows and no completed pass was established in this review. No local tests were run. The admission guard must remain until the separate coordinator, recovery tests, supported-platform CI, and worker lifecycle acceptance are complete.

**Decision:** do not merge PR #1088 wholesale. Its base is a feature branch, and its older operation contract predates the current mainline journal and authorization checks. Recover focused ideas only after adapting and testing them on canonical main.
