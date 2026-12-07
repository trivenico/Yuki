# Approval Recovery In-Flight Reconciliation Race Audit

**Review target:** `core/approval_audit.py`, `core/approval_flow.py`, `core/guarded_approval_executor.py`, `core/approval_composition.py`, and `core/maintenance_fence.py`.

**Review basis:** follow-up source review at PR head `826caf99ac7cd89f1a496b8de9656b6e12c83716`. No live exploit or production incident was demonstrated. No local tests were run for this pass.

## Corrected disposition

The original finding was too broad. The repository's canonical production composition **does fence the approval handler against reconciliation**:

1. `build_approval_services()` requires a trusted `MaintenanceFence` and constructs the pending store, audit log, and grant store with that exact fence.
2. `ApprovalCoordinator` verifies the stores share the same fence and wraps the entire `approve()` call in `with self._lease()`.
3. The lease remains held while `_approve()` records `execution_started`, invokes the guarded executor/handler, and records the terminal audit event.
4. `SQLiteApprovalAuditLog.reconcile_unresolved_execution()` also acquires the audit log's maintenance fence before entering its database transaction.
5. `MaintenanceFence` is an exclusive OS lock with process-local reentrancy, so a separate thread/process cannot enter reconciliation while the canonical approval call still holds the lease. It waits up to the configured timeout and then raises `MaintenanceBusyError`; it does not record a premature resolution.

Accordingly, the earlier claim that an owner can reconcile a still-running handler through the canonical production composition is **not supported**. The canonical composition's shared exclusive fence is an existing serialization safeguard. The previous report's unconditional P2 production-path framing should be superseded by this correction.

## Residual conditional risk: unfenced/direct compositions

The lower-level APIs still permit direct construction without a maintenance fence. The existing guarded-executor tests do this in several cases. In such a composition:

- `ApprovalCoordinator.approve()` has no outer fence.
- `SQLiteApprovalAuditLog.reconcile_unresolved_execution()` has no outer fence.
- The audit database transaction serializes reconcilers against one another, but it does not serialize them against the external handler.
- A reconciliation may therefore race a live handler and record a contradictory terminal assertion.

This is a configuration/API-hardening concern, not evidence that the canonical `build_approval_services()` path is vulnerable. The public production factory is already fail-closed on a missing/mismatched fence; direct construction should remain clearly classified as a lower-level/testing API.

## Existing worker leases are not the same mechanism

The workflow task lease in `WorkflowRunStore` belongs to a separate task execution system. The approval coordinator does not claim a workflow task, receive its lease owner/version, or pass a fencing token to the guarded handler. It would be unsafe to claim that workflow task leases protect approval dispatch. For the canonical approval path, it is the shared `MaintenanceFence`, not the workflow worker lease, that currently serializes reconciliation.

The fence is coarse-grained: it serializes all participating profile operations and can make a long-running handler hold the maintenance lock for its entire duration. It is not a per-attempt lease, cannot revoke an already-issued remote side effect, and does not provide target-side fencing/idempotency. A future finer-grained design should introduce durable attempt ownership and target-supported idempotency/fencing only as a coordinated replacement or extension—not as an unrelated second lock.

## Recommended follow-up

1. Preserve the canonical composition invariant: all approval stores and coordinator operations must share the same fence.
2. Add a deterministic regression test using a short-timeout shared fence: block a handler after `execution_started`, attempt reconciliation from another thread/process, assert it fails busy and emits no reconciliation event, release the handler, then verify one consistent terminal event.
3. Add an explicit test that the production composition rejects stores/coordinator with missing or mismatched fences.
4. Consider whether the coarse maintenance lock's duration is acceptable for production handlers. If replacing it, design a durable per-attempt lease/fencing protocol end-to-end and ensure the target side effect validates the token or idempotency key.
5. Keep unresolved audit entries diagnostic only; never treat their presence as proof that the handler stopped or as permission to retry.

## Scope and validation limits

This is a source-level correction based on the implementation at the stated PR head. No code change was made and no tests were run locally. The earlier report remains in history but this updated document supersedes its unconditional race characterization.
