# Inference reservation recovery: mainline reconciliation

**Audit date:** 2026-12-22  
**Canonical target:** `main`  
**Status:** implementation remains gated; no reservation-backed inference dispatch is enabled by this note.

## Verified mainline contracts

- `core/inference_jobs.py` stores inference input/result using the authenticated encrypted-payload contract. Associated data binds version, job ID, owner ID, and field name. Legacy plaintext migration is part of the current service.
- `core/inference_runtime.py` constructs the encrypted job service with the OS-keyring-backed key provider. Key initialization is an explicit operator action.
- The current job service and pairing authority share one SQLite database. The resource reservation ledger is a separate SQLite database; there is no distributed transaction.
- Job lease expiry is terminal and uncertain provider work is not automatically replayed.
- The current local worker renews the inference-job lease; it does not yet renew a reservation in lockstep.
- The current launcher does not inject one shared reservation service into the encrypted inference-job factory.

## Historical stack audit

The reservation work is valuable, but the old branches are not safe to merge wholesale:

- `feat/inference-job-reservation-binding-20261121` is a dependent branch with a non-main base and is substantially behind/diverged from current main.
- `feat/inference-reservation-lease-fencing-20261121` is also a dependent, diverged branch.
- `fix/inference-cancel-releases-reservation-20261121` is the head of draft PR #1088, whose base is `feat/inference-job-reservation-binding-20261121`, not `main`.
- The audited #1088 branch version of `core/inference_jobs.py` contains the reservation operation journal and recovery logic, but it does **not** contain main's authenticated-encryption/AAD storage contract. Replacing the mainline file with that version would regress confidentiality and migration guarantees.
- The #1088 branch also carries dependent changes to pairing, reservation ledger, API, and tests. Cherry-picking the whole stack without reconciling current main would risk losing intervening security fixes.

This is a source-recovery target, not a merge recommendation. Keep #1087/#1088 open and draft until a main-based integration preserves both contracts and exact-head CI passes.

## Required integration sequence

1. Port the durable operation-journal schema and state machine into the current encrypted `InferenceJobService` without replacing its payload encryption, AAD, migration, or public-field allowlist.
2. Persist reserve/bind/cancel/complete/renew/expiry/revocation intent in the pairing/jobs database before mutating the separate reservation ledger. Never journal raw reservation secrets, device credentials, or lease tokens.
3. Preserve one lock order everywhere: pairing/jobs database write transaction, then reservation-ledger transaction. Do not claim cross-database atomicity.
4. Bind every job transition to the exact owner, device, job/task, reservation ID, and fencing generation. A mismatch must fail closed and must not release a newer or unrelated reservation.
5. Reconcile stale operations idempotently at startup before accepting worker traffic and in bounded authenticated worker-poll batches. A deferred or failed critical revocation recovery must keep dispatch closed.
6. Renew job and reservation leases under the same fenced operation; if either side loses its race, do not report a successful renewal.
7. Journal terminal completion before reservation release. Recover the exact terminal result only after validating the original lease-token hash and full reservation/fence tuple.
8. Device revocation must invalidate jobs and reservations with durable recovery. Expired or uncertain provider calls remain terminal and are never replayed automatically.
9. Wire one exact reservation-service instance through launcher, encrypted runtime factory, API, device-agent revocation, and local worker.
10. Add crash-boundary, concurrency, revocation, mismatch, encryption-regression, and cross-platform tests. Run exact-head CI plus clean-install/security acceptance before enabling dispatch.

## Explicit non-goals

- No wholesale merge of #1087/#1088 or any divergent branch.
- No remote inference dispatch, automatic retry, or deployment enablement from this work.
- No replacement of the encrypted inference payload contract.
- No claim of production readiness until the acceptance gates above pass.
