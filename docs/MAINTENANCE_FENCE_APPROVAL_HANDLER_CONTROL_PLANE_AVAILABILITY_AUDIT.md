# Maintenance Fence Approval Handler Control-Plane Availability Audit

**Review target:** `core/maintenance_fence.py`, `core/approval_composition.py`, `core/approval_flow.py`, `core/auth.py`, and `core/guarded_approval_executor.py`.

**Review basis:** source review at PR head `95e0dce3bb395576beaf70c07906061dd387e7ed`. This is a bounded availability/design finding; no production outage or exploit was demonstrated. No local tests were run for this pass.

## Finding: profile-wide exclusive fence spans arbitrary handler duration

**Severity: P2 availability / control-plane coupling (conditional on slow or stuck handlers).**

The canonical approval composition deliberately injects one shared `MaintenanceFence` into authentication, pending approvals, audit, and one-shot grant stores. `ApprovalCoordinator.approve()` acquires its lease around the entire `_approve()` call. That scope includes:

1. consuming the pending approval;
2. invoking the caller-supplied confirmation callback;
3. writing approval and execution-start events;
4. creating/consuming the one-shot grant and validating the session;
5. invoking the registered external handler;
6. recording the terminal audit event.

The external handler is not bounded by the fence. `MaintenanceFence.timeout_seconds` defaults to 10 seconds, but that value bounds acquisition by contenders; it does not impose a maximum lease-holder duration or interrupt a handler. A blocked or indefinitely waiting handler therefore retains the profile lock until it returns or its process exits.

The same fence is required by `BuiltInAuthService._connect()`, so authentication operations such as session resolution, login, logout/revocation, and user changes contend for the lock. Other approval store operations and the read-only approval recovery scan also use it. While the handler holds the lease, those operations can wait and then fail with `MaintenanceBusyError`. A handler that never returns can keep the profile's participating control-plane operations unavailable for the lifetime of that process.

This is not a lock bypass or a data-integrity defect. It is the availability cost of the coarse-grained serialization that correctly prevents canonical approval/reconciliation overlap. The lock is released automatically when the owning process exits, but a merely hung thread does not release it.

## Positive controls

- The canonical composition requires authentication and approval stores to share the exact same fence instance.
- The fence is an exclusive cross-process OS lock and is reentrant within the owning thread.
- Store code acquires the fence before opening SQLite and retains it through commit/rollback and connection close.
- The acquisition timeout is bounded and reports `MaintenanceBusyError`; it does not silently proceed unfenced.
- The previous reconciliation race correction remains valid for canonical composition: reconciliation cannot enter while an approval handler retains the shared fence.

## Recommendations

1. Keep the current fence for the existing safety contract until a replacement is designed; do not simply remove the outer approval lease.
2. Make confirmation callbacks and handlers have explicit, independently enforced deadlines. A timeout must not be treated as proof that a remote side effect did not occur; preserve `outcome_unknown` and never automatically retry.
3. Prefer moving remote/long-running work behind a durable execution-attempt record and worker queue. Hold the profile fence only for short state transitions, not for the full remote operation.
4. If introducing per-attempt leases, define owner identity, lease expiry, monotonic fencing token, recovery ownership, and target-side idempotency/fencing as one end-to-end protocol. A local timeout or lease expiry alone cannot stop a remote handler that is already running.
5. Add deterministic tests that block a handler after `execution_started`, verify a second thread's authentication/session operation fails busy within its configured timeout, then release the handler and verify the operation succeeds. Add a separate hung-worker/process-exit recovery test.
6. Expose metrics for fence acquisition wait, hold duration, busy failures, and operation class; alert on unusually long approval-held leases without logging sensitive identities.

## Scope and validation limits

This review establishes lock scope and shared-fence participation from source. It does not establish that production handlers are currently slow or unbounded in deployment, nor quantify user-visible impact. No code change was made for this availability finding and no tests were run locally.
