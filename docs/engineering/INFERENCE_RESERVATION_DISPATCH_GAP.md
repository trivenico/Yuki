# Inference reservation dispatch integration gap

**Status:** dispatch must remain gated until the reservation lifecycle is integrated end to end.

**Reviewed against:** `main` at `33cec14f58bd9d7418472e0a532052492644e27e` (24 December 2026).

## Verified current composition

- `api/launcher.py` creates a shared `DevicePairingService`, encrypted `InferenceJobService`, `DeviceResourceReservationService`, and `DeviceAgentService`.
- The launcher injects the reservation service into `DeviceAgentService`, but it does not inject it into `InferenceJobService` or a reservation-aware inference dispatch coordinator.
- `api/runtime.py` validates that pairing and inference jobs share the same pairing service, then mounts `AuthenticatedInferenceAPI`. It does not accept a reservation coordinator.
- `api/inference.py` currently handles `POST /v1/inference/claim` and `POST /v1/inference/worker/jobs/claim` by calling `InferenceJobService.claim_next(device_token)` directly.
- `core/inference_jobs.py` atomically authenticates the paired device and claims a queued job in the pairing/jobs database. It also has an encrypted reservation-operation intent/outcome journal, but the basic claim/renew/complete methods do not validate or mutate a matching reservation-ledger generation.
- `automation/local_inference_worker.py` renews the exact job lease. It has no reservation lease adapter and cannot prove that the associated capacity reservation remains active.

## Security and reliability consequence

A paired device can currently obtain a job claim through the HTTP worker-claim route without the claim being fenced by a matching resource reservation. The reservation ledger and inference job store are separate SQLite databases, so a cross-database atomic commit must not be assumed.

This means the presence of reservation tables, operation journals, device heartbeat, or capacity outbox recovery does **not** establish reservation-backed dispatch. The launcher composition is incomplete for that guarantee.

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
