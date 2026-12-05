# Approval Maintenance Fence: Control-Plane Availability Audit

**Review target:** `core/approval_flow.py`, `core/maintenance_fence.py`, `core/approval_composition.py`, `core/auth.py`, approval SQLite stores, and `tests/test_shared_maintenance_fence_stores.py`.

**Disposition:** P2 availability / lock-contention risk in the canonical approval path. This is not an authorization bypass or evidence of remote unauthenticated exploitation.

## Finding

The canonical approval coordinator acquires its shared `MaintenanceFence` around the complete `approve()` operation. The lease remains held while it:

1. consumes the pending approval;
2. invokes the confirmation callback;
3. appends approval and dispatch-start audit events;
4. calls the guarded executor and registered handler;
5. appends the terminal execution event.

The handler is an external side-effect boundary and may perform network I/O or wait on another service. Its duration is not bounded by the maintenance fence itself.

The trusted approval composition injects the same fence into `BuiltInAuthService` and all three approval stores. The shared-fence integration test also demonstrates that the broader control-plane store composition uses this same fence for authentication, conversations, device pairing, inference jobs, and income-opportunity persistence.

`BuiltInAuthService._connect()` holds the fence for the entire database operation. In `authenticate()`, password PBKDF2 work is performed while the database connection—and therefore the fence—is held. Session resolution, revocation, account disabling, and other auth operations also acquire the same fence through `_connect()`.

The fence is exclusive across processes. Its default acquisition timeout is 10 seconds. A concurrent operation cannot enter while an approved handler owns the fence; it waits, then raises `MaintenanceBusyError` if the lease is not released within its timeout. This creates a profile-wide availability coupling between one approved action and otherwise unrelated control-plane operations.

## Impact and conditions

A slow or stuck handler can block:

- login/authentication and session resolution;
- session revocation and account-disable operations;
- approval request/consume/recovery operations;
- other participating SQLite control-plane stores.

If an approved handler waits indefinitely, the lock remains held indefinitely. Contending callers eventually time out; callers that do not translate `MaintenanceBusyError` into a controlled retry/service-unavailable response may surface request failures. A privileged owner-approved action can therefore cause broad control-plane degradation simply by taking a long time. The practical impact depends on which host operations share this fence and their error handling.

This is primarily a reliability/availability weakness arising from an intentionally simple serialization contract. The same coarse lock currently prevents the in-flight reconciliation race documented in the companion audit. Removing the outer lock without replacing that safety property would reintroduce the race.

## Positive controls

- The lock is an exclusive cross-process OS lock, not merely a process-local mutex.
- The canonical approval composition requires one shared fence across auth and approval stores.
- The coordinator and stores validate fence identity to prevent accidental mixed-lock composition.
- The fence has a bounded acquisition timeout and reports contention rather than silently proceeding.
- Approval dispatch records a durable start marker before invoking the handler and treats exceptions as uncertain outcomes; it does not automatically retry.

## Recommended remediation

Do not simply shorten the lock scope around the handler until reconciliation has a separate safe ownership protocol. Instead:

1. **Separate control-plane storage coordination from external execution.** Keep the profile-wide maintenance fence for short, local SQLite state transitions and maintenance/migration operations. Do not hold it while awaiting arbitrary handler I/O.
2. **Introduce durable per-attempt ownership.** Persist an attempt ID, owner/worker identity, lease expiry, monotonically increasing fencing generation, and explicit states such as claimed, dispatching, outcome-unknown, and terminal.
3. **Fence recovery against active execution.** Reconciliation must atomically claim only an expired attempt whose previous owner has been fenced; a live handler must not be reconcilable merely because an `execution_started` event exists.
4. **Protect the side-effect boundary.** Pass a stable idempotency key and fencing generation to handlers/targets where supported. Targets should reject stale generations and deduplicate retries. Where a target cannot enforce either, retain an explicit ambiguous-outcome/manual-reconciliation policy.
5. **Bound and isolate handler execution.** Apply per-handler deadlines and cancellation where supported, but do not assume cancelling a local task stops a remote side effect. Consider a separate worker process/queue so a stuck handler cannot retain the web host's global control-plane lock.
6. **Translate contention deliberately.** Ensure host/API boundaries map `MaintenanceBusyError` to a bounded, observable retryable response rather than an unhandled server error. Add metrics for lock wait duration, hold duration, timeout count, and current holder/operation (without logging secrets).
7. **Add deterministic concurrency tests.** Block a test handler after dispatch-start; prove an unrelated auth/control-plane operation currently times out under the coarse lock. For the redesigned protocol, prove that unrelated control-plane operations proceed while reconciliation still refuses to resolve a live attempt, and that stale workers cannot commit side effects after lease takeover.

## Validation limits

This is a source-level audit. No code change was made and no tests were run locally in this pass. The availability consequence follows from the shared exclusive lock scope and the observed store integrations; no production outage or externally triggered exploit was demonstrated.
