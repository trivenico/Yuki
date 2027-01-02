# Inference Admission Coordinator

Status: design contract; admission remains disabled until implementation and acceptance evidence are complete.

This document specifies the missing host-side admission protocol for reservation-bound inference jobs. It is intentionally separate from the worker-lease reservation journal. It does not authorize weakening worker-claim fencing.

## Current mainline contracts

The current implementation has three useful boundaries:

- `DeviceResourceReservationService.reserve(...)` derives the owner from an authenticated owner session, checks that the paired device is online, and accepts a stable idempotency key and reservation secret.
- `InferenceJobService.bind_reservation(...)` binds a queued, unbound job to an active reservation ID and its exact fencing generation.
- `InferenceJobService.claim_next(...)` only returns reservation-bound jobs and checks that the reservation generation is still active.

The existing `inference_reservation_operations` journal is scoped to a live worker lease. Its `reservation_operation_requires_live_job_claim` guard is intentional and must remain. It protects worker-side renewals and provider operations from fabricated or stale claims.

The current API therefore fails closed for reservation-bound admission and retry with HTTP 503 `reservation_bound_admission_unavailable`. Keep that behavior until the protocol below is implemented and accepted.

## Required trust boundary

The coordinator runs in the trusted host/API process, never in an untrusted device worker.

- Resolve the principal from the authenticated owner session on the server. Ignore caller-supplied owner identifiers.
- The current `DeviceResourceReservationService.reserve()` accepts a browser session token. That token is short-lived request authentication, not a durable recovery credential: never persist it or place it in the admission journal.
- Add a separate host-only admission authorization capability for recovery. It must be minted only after owner-session authentication and device ownership checks; be scoped to one owner, device, job, operation ID, immutable request digest, and allowed reserve/release operations; expire; be integrity-protected; be revocable; and be unusable as a worker credential or general owner session.
- The reservation service must expose an internal host entry point that validates this capability (or a trusted principal object that cannot be constructed by request data). Do not fake a browser session token, bypass `resolve_session()` with caller-supplied owner IDs, or store a reusable owner session token to make restart recovery work.
- Verify that the owner currently owns the paired device and that the device is eligible for admission.
- Recheck device revocation/online state at each state transition that depends on it.
- Keep owner session credentials, reservation secrets, worker credentials, and lease tokens in separate domains.
- Never let an admission intent mint, impersonate, or pre-populate a worker lease.
- Bind every transition to owner ID, job ID, device ID, admission operation ID, idempotency key, and the exact reservation fencing generation where known.

## Durable state machine

Persist the admission intent before contacting the reservation provider. Suggested states:

1. `prepared`: authenticated request validated; durable operation ID, job identity, idempotency key, request digest and encrypted reservation secret committed.
2. `reserve_requested`: provider call may have started. This state is ambiguous after a crash; retry only with the same provider idempotency key and same request digest.
3. `reserved`: exact provider reservation ID and fencing generation durably recorded. Never infer either from a task ID or a later query without verifying provider ownership.
4. `job_created`: queued job durably created and bound to the exact reservation ID/generation.
5. `completed`: admission transaction is terminal and safe for worker claim.
6. `release_requested`: cancellation, revocation, timeout, or failed binding requires release. Preserve the exact reservation identity and idempotency material.
7. `released`: provider confirms release; only then may the operation be acknowledged as fully reconciled.
8. `blocked_unknown`: provider outcome cannot be proven. Keep the operation visible and fail closed; do not create a claimable job or acknowledge release.

Use compare-and-swap state transitions and monotonic operation versions. Persist a bounded, non-secret error code and audit event for every transition. Never store raw reservation secrets, browser session tokens, host capability signing keys, or worker lease tokens in logs or plaintext columns. Persist only the encrypted operation-scoped capability payload or a protected capability reference; keep signing material in the host secret/key store.

## Admission protocol

1. Authenticate owner session and validate model, device, resource request, input bounds and owner job quota.
2. Allocate a server-generated job ID and admission operation ID. Derive a stable provider idempotency key scoped to the owner and operation; store a digest of the immutable reservation request.
3. Generate a high-entropy reservation secret. Encrypt it with authenticated associated data binding owner ID, operation ID, device ID, and purpose.
4. Commit `prepared` before any provider call.
5. Call the reservation service through its host-only admission entry point using the narrowly scoped admission capability, exact device/task identity, stable idempotency key, requested resources, and secret. The first call is authorized by the current owner session; subsequent recovery is authorized only by the still-valid, operation-bound host capability and fresh device/revocation checks.
6. On timeout or process restart, query/retry only through provider-supported idempotency semantics using the same capability, idempotency key, immutable request digest, and secret. Never issue a second independent reservation for the same operation. If the capability expires, do not silently mint a broader replacement; require a newly authenticated owner action or an explicitly reviewed host recovery grant bound to the same operation.
7. Persist the returned reservation ID and fencing generation before attempting job binding.
8. In the job database, create the queued job and bind it to that exact active reservation under a transaction/verified provider lock. The job must not become claimable until both identity and fence are present.
9. Mark the operation `completed` only after durable job binding is verified.
10. Return the job identifier only after the durable completion point. A retry with the same client idempotency key must return the same logical operation/job, not allocate another reservation.

If the reservation ledger and job database cannot participate in one atomic transaction, the coordinator is a saga: each external side effect has a durable intent, idempotent retry, explicit compensation, and reconciliation path. Do not pretend cross-database atomicity exists.

## Cancellation, revocation, and recovery

- Cancellation before reserve: atomically mark the operation cancelled; no provider call may start after observing that terminal state.
- Cancellation while reserve outcome is unknown: transition to `blocked_unknown` or `release_requested` with the same idempotency key; reconcile before acknowledging completion.
- Cancellation after reservation: enqueue an idempotent release for the exact reservation ID and fence. A queued job must not be claimable once cancellation wins.
- Device revocation: fence new admissions immediately; cancel or quarantine affected queued work and reconcile known reservations. Recheck revocation while binding and claiming.
- Crash after provider reserve but before persisting its outcome: use the same operation-bound host capability, provider idempotency key, secret, and immutable request to query/retry only if the provider guarantees idempotent recovery. If the capability expires or the provider cannot prove the outcome, keep admission blocked and require fresh owner authentication or explicitly authorized operator recovery; never allocate a duplicate.
- Crash after persisting reservation but before job binding: resume binding or release the exact reservation. Do not create a second reservation.
- Crash after binding but before marking completed: verify the job's owner/device/reservation/fence tuple, then finish the operation idempotently.
- Release timeout: keep the release intent pending and retry safely. Never mark released based only on a timeout.
- Reservation expiry: fail the queued job closed and reconcile terminal release state; expiry is not evidence that a running provider call stopped.

## Required tests before enabling the endpoint

### Authorization and isolation
- Unauthenticated session, wrong owner, wrong device, revoked device, offline device, and caller-supplied owner spoofing.
- Cross-owner operation/job/idempotency-key access denial.
- Secret encryption, associated-data mismatch, log redaction, and owner erasure behavior.

### Idempotency and concurrency
- Duplicate HTTP requests with the same idempotency key return one logical job and one reservation.
- Concurrent requests at the owner quota boundary cannot over-admit.
- Concurrent cancel/revoke/bind/claim operations have one deterministic winner.
- A stale operation version or fencing generation cannot mutate current state.

### Crash and fault injection
Inject process termination or provider/database failure after every durable write and every external call in the protocol. In particular cover:
- before provider reserve;
- after provider accepted reserve but before response;
- after response but before outcome persistence;
- after reservation persistence but before job creation/bind;
- after bind but before operation completion;
- during release and during release acknowledgement.

For each case, restart reconciliation must converge to exactly one of: a correctly bound claimable job, a confirmed released reservation, or an explicitly blocked unknown operation. It must never silently leak capacity, double reserve, double dispatch, or report success without durable evidence.

### Worker fencing and capacity
- Queued jobs without both reservation ID and positive fence are never claimable.
- Worker claim, heartbeat, completion, cancellation and release continue to validate the exact reservation generation.
- Concurrent admission cannot exceed memory, CPU millicores, or GPU memory capacity.
- A stale worker lease cannot reserve, bind, renew, complete, or release another generation.

### Operational acceptance
- Metrics for pending/unknown/release-pending operations, age, retry count, provider latency, and reconciliation outcomes without secrets or PII.
- Bounded retry/backoff, jitter, scheduler ownership/leadership, shutdown drain, and restart recovery.
- Documented operator runbook for blocked unknown outcomes and safe manual reconciliation.
- Exact-head CI on supported Linux and Windows targets, database migration tests, concurrency tests, fault-injection tests, and independent security review.

## Enablement gate

Keep API create/retry returning HTTP 503 `reservation_bound_admission_unavailable` until every required test category above is implemented, exact-head CI is green, and the production release gate accepts the evidence. A design document or passing unit tests alone is not sufficient to enable admission.


## Exact-main revalidation — 2 January 2027

Reviewed against `main` at `7e835d9b7d2f141501ce7c35c1123732f125ba9e`.

The current source still enforces the intended fail-closed boundary:

- `AuthenticatedInferenceAPI` requires the exact shared pairing and reservation service instances, and rejects production composition without an encrypted reservation journal.
- `POST /v1/inference/jobs` returns `503 reservation_bound_admission_unavailable` before creating a job whenever reservation enforcement is enabled.
- `POST /v1/inference/jobs/{id}/retry` has the same guard.
- `InferenceJobService.begin_reservation_operation()` requires a live job claim for `reserve`, `bind`, and `renew`. This is deliberately not relaxed here: it prevents an untrusted or fabricated worker lease from authorizing provider-side reservation mutations, but it also means the method cannot serve as the pre-claim owner-admission journal.
- `ModelResourcePolicyRegistry` provides immutable, digest-bound, host-owned model resource requirements and rejects unknown model IDs. It is not yet composed into the owner-facing inference admission route.
- The reservation ledger and job database remain separate SQLite stores. Existing worker-side claim fencing and release reconciliation do not make a cross-store admission transaction atomic.

No safe source-level shortcut was identified in this pass. In particular, do not change the live-claim guard, remove either 503 response, accept resource quantities from request data, or persist browser-session tokens for restart recovery.

**Next implementation slice:** add a separate host-owned admission journal/state machine with a typed, narrowly scoped host authorization capability; derive resources only from the immutable model policy; persist encrypted intent before the reservation-ledger mutation; then record and bind the exact reservation ID/fencing generation. Keep worker renewals claim-bound. Add crash-point, lost-response, idempotency, cancellation/revocation race and cross-owner tests before wiring the endpoint.

**Verification:** repository source and tests were inspected through GitHub. No local test execution is claimed. Exact-head CI must be checked independently before enabling the endpoint.


## Exact-main source revalidation — 2 January 2027 (main `e9bd2879ac6868898a05ff14ab8b51823436dc45`)

Re-read the current implementation and tests in `api/inference.py`, `api/launcher.py`, `core/inference_jobs.py`, `core/model_resource_policy.py`, `core/device_resource_reservations.py`, `tests/test_inference_api.py`, and `tests/test_inference_jobs.py`.

Confirmed current composition:

- `api/launcher.py` constructs and owns the shared pairing service, reservation ledger, encrypted inference-job service and device agent. It performs startup recovery for device revocations and pending reservation releases.
- The launcher does **not** instantiate or inject `ModelResourcePolicyRegistry` or a host-side admission coordinator.
- `AuthenticatedInferenceAPI` validates the exact shared pairing/reservation/job service identities and requires the encrypted reservation journal. It has no pre-claim admission dependency.
- Authenticated `POST /v1/inference/jobs` returns HTTP 503 `reservation_bound_admission_unavailable` before calling `create_job` whenever the production reservation service is configured. The retry route has an equivalent fail-closed guard. Regression tests explicitly assert no job is created and no retry is performed.
- `InferenceJobService.create_job()` currently accepts model ID, device ID and input text; resource requirements must therefore be derived by trusted host policy, never supplied as caller-controlled quantities.
- `begin_reservation_operation()` remains claim-bound for reserve/bind/renew. Do not weaken this worker-lease fence to implement owner admission.

### Reconciliation branch check

Compared `feat/atomic-device-resource-reservations` and `feat/authorized-resource-reservations-v2` against current `main`. Both are heavily divergent (30/21 commits ahead respectively, 3,688 behind at this inspection) and their changes reintroduce old device, pairing, API and reservation files. They are not safe merge or cherry-pick candidates. Current main already contains their core reservation/device foundations; the missing work is the distinct pre-claim saga, not their historical implementation.

### Current implementation sequence

1. Add a typed host-only admission authorization capability scoped to owner, device, job, operation ID, immutable request digest, allowed operations and expiry. It must not be constructible from request data or usable as a browser session/worker lease.
2. Add a separate encrypted admission journal/state machine; keep worker reservation operations claim-bound.
3. Compose the immutable model resource policy registry in the host launcher and derive requirements from exact approved model IDs.
4. Implement provider-idempotent reserve, durable outcome recording, exact reservation-generation binding and cross-database reconciliation.
5. Integrate the coordinator into authenticated create/retry only after fault-injection and concurrency tests cover lost provider responses, duplicate requests, cancellation/revocation races, crash points, owner isolation and recovery.
6. Keep both API 503 guards until exact-head supported-platform CI and the full acceptance suite pass.

No admission code path or security fence was changed in this revalidation. No local tests were run. Exact-head CI must be verified separately before enablement.


## Exact-main revalidation — 2 January 2027 (main `d205888a85c3885c0770d41a7b88d04e3d8ebccf`)

Rechecked the current source and tests in `api/inference.py`, `core/inference_jobs.py`, `core/device_resource_reservations.py`, `core/model_resource_policy.py`, `api/launcher.py`, `tests/test_inference_api.py`, and `tests/test_inference_jobs.py`.

Confirmed:

- The production launcher composes the shared pairing, reservation and encrypted inference-job services, including startup reconciliation for known pending releases/revocations.
- The launcher does not yet compose a host-side pre-claim admission coordinator or the immutable model resource policy registry into the authenticated admission path.
- Authenticated `POST /v1/inference/jobs` returns HTTP 503 `reservation_bound_admission_unavailable` before job creation while reservation enforcement is configured. The corresponding retry guard remains fail-closed.
- `InferenceJobService.begin_reservation_operation()` remains tied to a live worker claim. This protects worker-side reserve/bind/renew operations and must not be repurposed as owner admission.
- Model resource requirements must come from host-owned policy, not request-supplied resource quantities. The separate job/pairing and reservation SQLite stores require an explicit recoverable saga; they are not one atomic transaction.

Historical PR comparison against this main SHA:

- PR #1077: 48 commits ahead, 3,780 behind; 33 changed files.
- PR #1087: 60 commits ahead, 3,067 behind; 12 changed files.
- PR #1088: 289 commits ahead, 3,067 behind; 13 changed files.

All three comparisons are divergent and modify overlapping device, pairing, reservation, inference API and job-service contracts. They are not safe wholesale merge candidates. Reuse individual invariants only after porting them to current interfaces and adding current-main acceptance tests.

The current exact-main push workflow snapshot showed 17 runs queued, with no completed conclusions available. No passing CI result is inferred. No local tests were run in this review.

**Decision:** keep create/retry disabled with the existing 503. The next safe engineering slice is a distinct host-owned admission capability and encrypted journal, immutable model-policy lookup, idempotent reserve, exact-generation binding, and crash/revocation/cancellation recovery. Do not weaken worker claim, reservation, or revocation fences. Revisit endpoint enablement only after fault-injection/concurrency coverage and exact-head supported-platform CI pass.
