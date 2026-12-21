# Yuki owner-operation protocol

Status: design contract; implementation is not yet production-enabled.
Date: 2026-12-19

## Purpose

Yuki must serialize authenticated owner work, consent changes, memory-context reads, and destructive account erasure across processes and restarts. A process-local mutex, a SQLite-only fence, or a second PostgreSQL coordinator does not by itself provide a cross-resource transaction.

This contract is the prerequisite for enabling durable memory and consent in strict production mode. It does not authorize cloud inference, model training, or autonomous destructive actions.

## Required invariants

1. **Authenticated identity:** owner IDs come only from the authenticated principal. Request bodies, agent plans, and tool arguments cannot select an owner or override a fence generation.
2. **One admission authority:** every participating resource uses the same durable owner generation and state (open, fencing, erased). A second coordinator with an independent generation is not an equivalent fence.
3. **No new work after fencing:** transition from open to fencing closes admission before drain begins. Every operation obtains a lease carrying the current generation and purpose.
4. **Resource-boundary validation:** the resource that commits a mutation validates the lease/generation at its own commit boundary. A check performed only in an API wrapper is insufficient.
5. **Drain before deletion:** erasure waits for active operation and model-context leases to finish or expire. Timeout leaves the owner fenced; it never silently reopens admission.
6. **Consent is independent:** explicit memory CRUD consent and model-context consent are separate. Model context defaults off. Revocation closes the context gate, drains in-flight context leases, commits the consent revision, then reopens the gate in the disabled state.
7. **Crash safety:** leases have bounded expiry and renewal. A dead worker cannot hold a permanent lease. Restart resumes from durable state and never assumes a timed-out operation succeeded.
8. **Erasure is terminal:** after a matching erasure request fences and drains the owner, resource cleanup is idempotent and request-bound. Durable tombstones prevent stale workers from recreating data.
9. **Auditability:** consent transitions, fence/drain outcomes, erasure milestones, and failed reconciliation have owner-scoped correlation IDs and append-only evidence. Audit failure fails closed for privileged transitions.
10. **Least privilege:** runtime DB credentials cannot create/alter schema or grant privileges. Numbered, checksummed migrations run under a separate operator-controlled migration identity.

## State model

Owner admission: open -> fencing -> erased. There is no automatic fencing -> open transition after an erasure request. A failed or timed-out drain remains fenced for explicit, audited recovery.

Model-context gate: disabled/open -> enabled/open -> draining -> disabled/open. The context gate has its own monotonically increasing consent revision, but uses the same owner generation and admission authority. A context lease binds owner, generation, consent revision, lease ID, and expiry. Revocation prevents new context leases, waits for existing leases to drain, commits disabled consent, and only then reopens the gate.

## Operation protocol

For an ordinary owner-scoped operation:
1. Authenticate the owner.
2. Acquire a purpose-scoped lease from the single durable admission authority.
3. Pass the lease object—not a Boolean—to the resource adapter.
4. At commit, validate owner, generation, purpose, and expiry while holding the resource's own transaction/lock. Reject stale generations.
5. Complete or abort the resource operation, then release the lease.
6. Renew long-running leases; if renewal fails, cancel before committing.

For model-context retrieval, acquire a context lease that also captures the current consent revision. Validate that revision before returning context to the model. A consent change drains prior context leases, so a response cannot continue consuming context after revocation has completed.

For erasure:
1. Persist a unique request and atomically transition owner admission to fencing, incrementing the generation.
2. Reject new operation/context leases.
3. Drain active leases; a timeout leaves the owner fenced and records evidence.
4. Reconcile each resource using the same request ID and generation.
5. Delete owner-scoped memory keys before unlinking encrypted memory files; preserve idempotent tombstones and cleanup evidence.
6. Verify all resource-specific cleanup and mark the owner erased.
7. On restart, resume the same request. Never repeat an external irreversible action unless its prior outcome is known.

## Resource adapters

- **PostgreSQL:** validate the generation in the same transaction that mutates protected rows, using a row lock or equivalent serializable admission boundary. Keep schema DDL out of runtime constructors.
- **SQLite conversation store:** its current owner_work_fences table protects conversation writes in the SQLite transaction. It must either become the authoritative generation store or be upgraded to validate a generation issued by the common authority in the same SQLite transaction. Merely checking a PostgreSQL lease before entering SQLite leaves a cross-store race.
- **Encrypted filesystem memory:** acquire a durable owner lease, hold the owner file lock, validate the generation before each atomic write/rename, and ensure erasure cannot pass its drain while a writer can still commit. Reject symlinks, unmanaged files, unsafe permissions, and missing secure key providers. No plaintext fallback.
- **Learning events:** use owner-scoped consent and idempotent event IDs; learning/export consent is not implied by memory consent or ordinary chat.

## Migration and runtime composition

1. Add a numbered SQL migration to the existing migration manifest; include checksum/history tests and explicit grants for runtime roles.
2. Remove constructor-time schema creation from the PostgreSQL coordinator.
3. Define one typed protocol for acquire, renew, validate-at-commit, release, begin-fence, drain, and terminal erasure. Avoid adapters that silently fall back to local locks.
4. Select one authoritative owner-generation store and adapt every resource boundary to it. Do not run two independent fence authorities.
5. Inject the same coordinator, consent adapter, key provider, and audit writer from the canonical launcher; enforce object identity where sharing is required and close owned resources in reverse construction order.
6. Keep strict production memory unavailable until all adapters are composed and tested. Do not enable it merely because a PostgreSQL DSN exists.

## Required acceptance tests

- Two independent processes race to acquire and commit owner leases.
- Fence closes admission while active operations drain; timeout stays fenced.
- Expired/stale generations cannot mutate SQLite, PostgreSQL, or filesystem resources.
- Consent revoke races with context acquisition and an in-flight context read.
- Owner A cannot read, mutate, revoke, or erase owner B's data.
- Erasure races with CRUD, learning writes, context reads, and restart recovery.
- A crash at every erasure milestone resumes idempotently with the same request.
- Audit-store failure prevents privileged state transitions.
- Runtime role cannot execute DDL; migration role cannot log in or escalate.
- Startup/shutdown failure preserves retryable resource ownership.

## Explicit non-goals

This protocol does not provide AGI/ASI, continuous foundation-model training, or unrestricted self-modification. Everyday adaptation should use explicit, owner-scoped memory, retrieval, preference feedback, and offline evaluations. Model-weight training/export requires separate, explicit consent and a reviewable data-governance process.