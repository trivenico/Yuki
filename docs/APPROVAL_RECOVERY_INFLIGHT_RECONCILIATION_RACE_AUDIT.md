# Approval Recovery In-Flight Reconciliation Race Audit

**Review target:** `core/approval_audit.py`, `core/approval_flow.py`, `core/guarded_approval_executor.py`, and `tests/test_guarded_approval_executor.py`.

**Review basis:** static review at PR head `3c0d8be1d3d745b90a99b6e9d5d903bbfc54db0b`. No live exploit or production incident was demonstrated. No local tests were run for this pass.

## Finding: unresolved execution can be reconciled while its handler may still be running

**Severity: P2 – recovery state integrity / duplicate-side-effect risk.**

The coordinator appends `execution_started` before invoking the guarded executor/handler. `SQLiteApprovalAuditLog.list_unresolved_executions()` treats every start without a later terminal event as unresolved immediately. `reconcile_unresolved_execution()` accepts an `execution_started` event as its target and does not require a corresponding `outcome_unknown` event, an expired execution lease, a confirmed-dead worker/process, or another authoritative proof that dispatch has stopped.

The reconciliation transaction prevents two reconcilers from both winning for the same pending ID after one has appended a terminal reconciliation event. It does not serialize against the external handler itself: that handler is outside the audit database transaction. Therefore, while a slow handler is still running, an owner/recovery caller can inspect the target before its side effect becomes visible and record `reconciled_not_executed`. The handler may then complete the side effect and append its ordinary terminal event. The audit history can consequently contain a reconciliation asserting non-execution followed by a real execution terminal event. If an operator treats the reconciliation as permission to retry, the side effect may be duplicated.

This is a race between recovery and dispatch, not a bypass of pending/grant one-time consumption. The current reconciliation API explicitly says it does not dispatch, but the recorded resolution can still be premature and misleading.

## Evidence in reviewed implementation

- The coordinator writes `execution_started` before calling the guarded executor.
- The unresolved-list query selects starts having no later terminal event; it does not apply a grace period or consult worker liveness/lease state.
- Reconciliation targets a specific start event and checks for a later terminal event under `BEGIN IMMEDIATE`, which protects concurrent reconciliation calls.
- Reconciliation does not require that the latest lifecycle event for the operation is `outcome_unknown`; a bare start is sufficient.
- The handler executes outside the SQLite transaction that records the start and terminal events, so the audit transaction cannot fence a live handler.

## Recommended remediation

1. Introduce a durable execution-attempt record with an owner, unique attempt ID, worker/process identity, lease expiry, and monotonically increasing fencing token. The handler must validate the current fencing token at the side-effect boundary where the target system supports it.
2. Do not expose a just-started dispatch as reconcilable. Recovery should first establish that the execution lease expired and the owning worker/process is no longer capable of performing the side effect. A time delay alone is not proof of termination.
3. Require a durable `outcome_unknown`/recovery-claimed transition before owner reconciliation, and make the transition conditional on the attempt still being in the expected state. Keep the recovery claim and lease/fencing checks atomic.
4. Where the external side-effect system supports idempotency keys, derive a stable key from the unique execution-attempt ID and reuse it for safe retries. Otherwise, require independent target-side evidence and keep the operation blocked until ambiguity is resolved.
5. Enforce one terminal resolution per attempt, not merely per bearer/pending ID. Reject contradictory terminal sequences, including `reconciled_not_executed` followed by `executed`.
6. Add deterministic concurrency tests with a handler blocked on an event: start dispatch, attempt reconciliation while the handler is blocked, assert reconciliation is rejected; then release the handler and verify a single consistent terminal state. Add crash/lease-expiry tests proving recovery only proceeds after fencing the old worker.

## Disposition

No code change made in this pass. The safe operational rule is to treat unresolved starts as diagnostic candidates only—not as proof that execution stopped or as authorization to retry. Reconciliation must be gated on authoritative worker/attempt fencing before it can be considered reliable.
