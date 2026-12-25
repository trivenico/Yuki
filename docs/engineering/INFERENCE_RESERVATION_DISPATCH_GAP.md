# Inference reservation dispatch integration gap

**Status:** production inference admission remains fail-closed until the queued-job reservation lifecycle is completed and recovered end to end.

**Reviewed against:** `main` at `adad41fe352913e6f8ba79d6b836f3452a6d1782` (25 December 2026).

## Verified current composition

- `api/launcher.py` constructs the shared pairing, encrypted inference-job, resource-reservation, and device-agent services. The reservation service is injected into both the inference-job and device-agent services; the device agent also receives the exact inference-job service for same-database revocation fencing.
- `api/runtime.py` validates shared service identity before mounting the authenticated inference API.
- `InferenceJobService.claim_next()` only selects reservation-bound queued jobs when a reservation service is configured, then validates the exact active reservation generation through the reservation ledger before committing the worker claim.
- `InferenceJobService.bind_reservation()` can bind an already-created queued job to an active reservation, but it is not yet a complete owner-authorized admission coordinator: it does not itself establish a durable reserve intent, invoke an idempotent provider reservation, and recover every uncertain cross-store outcome.
- Cancellation persists an encrypted, idempotent release intent. `reconcile_pending_reservation_releases()` is wired into launcher startup, runtime startup, and the authenticated cancellation route; startup fails closed if bounded release recovery remains incomplete. Device revocation also has a durable reconciliation gate before worker/API traffic is accepted.
- `begin_reservation_operation()` currently requires a live worker claim for `reserve`, `bind`, and `renew`. That requirement conflicts with the safe queued-job sequence in which capacity must be reserved and bound before a worker can claim the job.
- `POST /v1/inference/jobs` therefore returns `503 reservation_bound_admission_unavailable` when the production reservation service is configured, before creating a job. This is the current fail-closed guard.

## Security and reliability consequence

The worker-claim path is reservation-fenced for jobs that already carry a reservation ID and fencing token. The remaining blocker is the admission/scheduling path that safely creates and binds that reservation before claim. The reservation ledger and inference-job store are separate SQLite databases, so a cross-database atomic commit must not be assumed.

The presence of reservation tables, operation journals, worker heartbeat, same-database device-revocation fencing, or capacity outbox recovery does **not** establish a complete production admission lifecycle.

## Required integration before enabling reservation-backed dispatch

1. Introduce a host-owned coordinator with a typed, narrow reservation adapter. It must be the only route from authenticated job admission to a device worker claim.
2. Persist an encrypted, idempotent intent before each external reservation operation. Bind owner, device, job, exact claim-token hash, reservation ID, fencing token, requested resource amounts, and operation generation.
3. Verify the exact active reservation while holding the documented lock order (pairing/jobs database first, reservation ledger second). Do not claim cross-database atomicity.
4. Renew the job lease and reservation lease as one supervised lifecycle. If either side cannot be renewed, stop publication and enter bounded reconciliation; never extend one lease and silently assume the other remains valid.
5. Fence completion against the exact owner/device/job/claim/reservation/fencing generation. Persist the provider outcome before acknowledging terminal completion.
6. Implement cancellation, device revocation, process crash/restart, uncertain provider outcome, expiry and compensation paths. Never replay uncertain provider work or release a newer reservation generation.
7. Add concurrency and fault-injection tests for admission vs revocation, paired lease expiry, duplicate idempotency keys, stale completion, crash points, and cross-owner isolation.
8. Compose the exact same pairing and reservation service instances through `api/launcher.py`, `api/runtime.py`, and the coordinator. Validate identity at construction and own shutdown/recovery lifecycle explicitly.
9. Only then enable the worker claim routes. Until then, this integration must be treated as incomplete and not described as production-ready.

## Acceptance evidence still required

- Exact-head CI green across the supported Python and operating-system matrix.
- Reservation saga and worker API tests covering all failure and recovery cases above.
- Clean installation and upgrade from an existing user profile.
- Security review of credential custody, encryption key recovery, audit integrity, concurrency and resource exhaustion.
- Operational evidence for bounded reconciliation, health reporting, shutdown and backup/restore.

No tests are claimed as passing by this audit. This document records a verified integration gap; it does not enable dispatch or change existing PR/branch state.

## Follow-up audit — reserve intent ordering and worker claim contradiction

**Reviewed against:** `main` after documentation commit `d92d08dd9f524272194202c44599a16b01b8b576` (24 December 2026).

The current `InferenceJobService.begin_reservation_operation()` rejects `reserve`, `bind`, and `renew` intents when `lease_token` is absent (`reservation_operation_requires_live_job_claim`). When a token is supplied, it requires the job to be `running` with a live matching claim.

That precondition conflicts with the safe admission sequence in `docs/INFERENCE_RESERVATION_SAGA.md`: create a queued job and durable reserve intent, acquire capacity, bind the exact reservation/fencing generation, and only then permit a worker claim. Requiring a worker claim before the reserve intent creates a circular dependency if `claim_next()` itself is to require a bound reservation.

The old draft stack (#1087/#1088) contains a reservation-bound claim implementation and extensive cancellation/recovery tests, but it is not a safe direct port:
- Its reservation service uses a `with_active_reservation()` API that is not the current mainline reservation API; mainline has callback-based `renew_active_reservation()` and `release_active_reservation()` methods with a different contract.
- Its inference job implementation predates current mainline encrypted input/result payload storage and operation-specific AAD.
- PR #1088 is stacked on a non-main branch and includes a large historical diff. Its implementation and workflow results are not evidence for current `main`.

### Required correction before coordinator integration

1. Define distinct state preconditions: owner-authorized `reserve`/`bind` intent may be created only for an eligible queued job; `renew` must require the exact live worker claim. Do not make all three operations share one lease-token requirement.
2. Bind queued reserve/bind intents to authenticated owner, device, job, operation ID, idempotency key and immutable resource request. The API/runtime must derive owner identity from the authenticated session; a caller-supplied owner ID is never authorization.
3. Permit provider-outcome acknowledgement for a queued reserve/bind operation only through a trusted host adapter, with exact operation/idempotency/owner/device/job binding and no worker-claim privilege. Keep lease-token-hash checks mandatory for renew and worker completion.
4. Keep the reservation secret and completion result encrypted with `inference_reservation_operation_aad`; never add plaintext journal columns or weaken existing job payload encryption/AAD.
5. Implement the exact reservation-ledger fencing callback using the current service API, not the historical `with_active_reservation()` name unless a reviewed compatibility adapter is introduced.
6. Add state-machine tests for queued reserve intent, idempotent reserve outcome, bind-before-claim, rejected unbound claim, live-claim-only renew, cancellation racing reserve/bind, stale outcome, and crash recovery.
7. Do not wire or enable worker claim until this lifecycle is complete and exact-head CI passes.

This is an additional verified integration blocker. It is intentionally recorded before code changes because relaxing the live-claim check without simultaneously adding owner-authorized queued-job state validation and a trusted adapter would widen the operation journal's authority.
## Follow-up audit — device revocation does not terminalize inference jobs

**Reviewed against:** `main` at `692f055cd98c1e8c4411a205a0d460eb9a0c00e5` (24 December 2026).

Current `DeviceAgentService.revoke_device()` delegates to `DevicePairingService.revoke_device()` and, when configured, calls `DeviceResourceReservationService.revoke_device_reservations()` as the pairing transaction's `before_commit` callback. It does not receive or invoke `InferenceJobService`.

`DevicePairingService.revoke_device()` only updates `paired_devices.revoked_at` and invokes the optional no-argument `before_commit` callback. There is no transaction callback for dependent inference-job state. `InferenceJobService` on main has no `revoke_device_jobs_in_transaction()` method.

Consequently, device credential revocation invalidates the credential and active reservation ledger rows, but it does not atomically terminalize that device's queued/running inference jobs, clear their lease hashes, or abandon pending reservation-operation journal rows. The job lease may remain persisted until its normal expiry path; this is not equivalent to immediate revocation fencing.

### Required revocation integration

1. Add a narrowly typed same-database transaction callback to `DevicePairingService.revoke_device()` while preserving existing callback compatibility and the pairing/jobs database -> reservation ledger lock order.
2. Inject the exact `InferenceJobService` instance into `DeviceAgentService`; validate that it shares the exact pairing service and database path.
3. In the pairing/jobs transaction, transition queued/running jobs for the revoked owner/device to terminal `failed/device_revoked`, clear lease expiry/token hashes, and abandon pending reservation operations for that device. Do not replay jobs.
4. Revoke matching reservation ledger rows under the existing fenced ledger callback. Preserve durable revocation intent/reconciliation for the cross-database crash window; a SQLite callback is not a distributed transaction.
5. Add tests for active and queued job invalidation, post-revocation renewal/completion rejection, pending journal handling, ledger callback failure rollback, restart recovery, and concurrent heartbeat/revocation.
6. Wire startup reconciliation before accepting worker traffic. Do not claim immediate cross-store revocation until the durable recovery path is implemented and tested.

The existing draft stack #1088 contains a much broader durable revocation journal design. It is useful reference material, but its branch remains unmerged and requires a careful port against the current mainline service contracts and encrypted journal schema.

## Revocation implementation refinement — preserve uncertain reservation outcomes

A transaction-only job invalidation must not blindly mark every pending reservation operation `abandoned`. A pending reserve/bind/renew row with no recorded reservation ID represents an uncertain external outcome: the reservation may have been created or renewed even if the acknowledgement was lost. Abandoning that row would erase the durable reconciliation handle and could leak capacity or permit unsafe replay.

The safe same-database revocation transition is therefore:

1. Under the pairing/jobs database write lock, terminalize every queued/running job for the exact owner/device as `failed` with `device_revoked`; clear `lease_expires_at` and `lease_token_hash`. This immediately fences worker renewal and completion.
2. Clear worker lease-token hashes from pending reservation operations for that owner/device and mark them as requiring revocation reconciliation. Do not replay them and do not discard their immutable operation/idempotency identity.
3. For operations with a known reservation ID and positive fencing token, create an idempotent, encrypted release intent bound to that exact reservation generation. Never release by device alone when a newer generation could exist.
4. For operations without a known reservation ID, retain a durable unresolved state for a trusted host reconciler. The reconciler must query authoritative ledger/provider state and either bind the exact discovered generation for release or record authoritative absence. It must not use worker credentials or accept a late worker acknowledgement.
5. Keep the existing reservation-ledger device revocation as a separate fenced operation. Because it is a different SQLite database, pair/job state and ledger state are not one atomic transaction; startup recovery must reconcile both stores before worker traffic is admitted.

This refines the earlier checklist item that said to abandon pending journal rows: only an operation authoritatively known not to have taken effect may be abandoned. Unknown outcomes remain durable and non-replayable until reconciled. The implementation must include restart/fault-injection tests for both known and unknown reservation outcomes before claiming revocation complete.


## Mainline implementation status — 24 Dec 2026

The first same-database revocation-fencing slice is now implemented on `main`:

- `DevicePairingService.revoke_device()` accepts a typed in-transaction callback while preserving the existing zero-argument `before_commit` callback contract.
- `InferenceJobService.revoke_device_jobs_in_transaction()` marks queued/running jobs for the exact owner/device as `failed/device_revoked` and clears their persisted lease expiry and token hash.
- Pending `reserve`, `bind`, and `renew` journal rows retain their operation identity and encrypted payloads, but lose the worker lease-token hash and receive `device_revoked_reconciliation_required`. They remain pending and must not be replayed or accepted as late worker acknowledgements.
- Pending host release operations are deliberately not marked as device-revoked worker operations; trusted cleanup must remain possible.
- `DeviceAgentService` composes job fencing inside the pairing transaction, then invokes the existing reservation-ledger revocation callback. The API launcher injects the exact shared `InferenceJobService`, and the API runtime validates that identity.
- Tests were added for queued/running job fencing, rejected post-revocation renewal/completion, and rollback when the reservation-ledger callback fails.

This does **not** yet make cross-database revocation crash-atomic. The pairing/jobs database and reservation ledger are separate SQLite stores. A process crash between commits still requires a durable revocation outbox/reconciler and startup gating. The new tests have not yet been confirmed by exact-head CI; do not treat this slice as production-complete or enable inference dispatch on its strength alone.


## Admission fail-closed guard — 24 December 2026

The authenticated inference API rejects `POST /v1/inference/jobs` with
`503 reservation_bound_admission_unavailable` whenever the production
reservation service is configured. It does so before creating a job. This
prevents the API from returning a successful queued-job response for work that
the reservation-aware `claim_next()` correctly refuses to claim.

The legacy service configuration without a reservation service remains
available for isolated compatibility tests; it is not the standard production
launcher configuration.

This is a safety guard, not a completed scheduler. The next implementation
must add owner-authorized queued-job reserve/bind intents, encrypted provider
outcome recording, cross-database revocation recovery and startup gating before
re-enabling production job admission. The guard does not enable worker
dispatch or claim production readiness.
