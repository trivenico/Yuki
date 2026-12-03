# Tenant-owned delegation recovery

## Scope

`TenantAgentCoordinator.recover_plan()` is a bounded reconciliation entry point for a single plan bound to a trusted `TaskOwnerContext`. It is intended to be called by an operator-configured recovery service after process startup and during periodic reconciliation.

The method:

1. Requires the coordinator's trusted `agent:reconcile` authorization.
2. Refreshes plan metadata from authoritative tenant-owned task records.
3. Runs the configured independent evaluator for succeeded tasks whose plan subtask is still awaiting verification.
4. Relies on immutable, evidence-bound verification receipts as the only authority for dependency release.
5. Re-runs deterministic, tenant-scoped task materialization to close a crash window after task/receipt persistence but before plan binding or downstream task creation.

The plan store bounds a plan to at most 20 subtasks, so one recovery call has a fixed upper bound on task inspections and evaluator invocations.

## Explicit non-goals

Recovery does **not**:

- claim or execute tasks;
- approve tasks or synthesize an owner approval session;
- retry failed, cancelled, or interrupted work;
- replay a partially completed Toolbox/MCP side-effect batch;
- recover expired leases implicitly;
- change task permissions, worker registrations, or trusted policy.

Expired leases must be handled separately through `TenantWorkflowRunStore.recover_expired()`, with an explicit host authorization callback granting `task:lease:recover` for each exact task. An interrupted task remains interrupted/failed in plan metadata and requires a new owner-authorized plan decision; recovery never replays it.

## Crash consistency

- **Task created, plan binding absent:** deterministic tenant-scoped task idempotency returns the existing task; the coordinator binds it on the next materialization pass.
- **Verification receipt committed, dependent task absent:** the receipt and subtask success state are persisted atomically. `recover_plan()` re-runs materialization, and only dependencies with persisted accepted receipts can unlock.
- **Crash during evaluation before receipt:** no receipt exists. A later recovery may evaluate the same immutable task evidence again. The evaluator must be deterministic for its declared evaluator version; changing decision logic requires a new evaluator version.
- **Concurrent recovery calls:** plan/task compare-and-set operations and tenant idempotency prevent duplicate task creation. A conflict is surfaced for a later retry rather than bypassed.
- **Partial external side effects:** no automatic replay is attempted. Side effects require their own idempotency/reconciliation contract.

## Deployment requirements

The host must supply the trusted owner context, authorization callbacks, capability routing, and independent evaluator. The recovery entry point must run inside the same tenant-scoped service composition as task execution. Do not enumerate plans across tenants by constructing owner contexts from database rows or model/task payloads.

Recovery is a reconciliation primitive, not a substitute for monitoring, alerting, durable service supervision, or explicit operator handling of interrupted work.
