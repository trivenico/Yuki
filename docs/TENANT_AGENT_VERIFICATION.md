# Tenant-scoped agent verification

The tenant delegation coordinator separates worker completion from plan success.

## Trust boundary

- A worker may complete a tenant-owned task, but its `succeeded` state is not a verification decision.
- The coordinator reads the task through `TenantWorkflowRunStore` using the same trusted `TaskOwnerContext` as the plan.
- It gathers a bounded, paginated event stream and binds the task result, state, attempts, version, ownership context, plan/subtask IDs, and events into a canonical SHA-256 evidence digest.
- Only an operator-supplied evaluator callback may decide acceptance. It is not selected by task input or model output and must return literal `True` or `False`.
- The coordinator rereads the task and event stream after evaluation. Any task version/state or evidence digest change aborts receipt issuance.
- The plan store atomically writes an immutable receipt and moves the subtask to `succeeded` or `failed`. Generic reconciliation cannot set `succeeded`.
- A receipt records tenant/principal, plan/subtask/task IDs, task version, evaluator identity/version, evidence digest, decision, and timestamp. SQLite triggers reject receipt updates/deletes.
- Replaying the exact same receipt is idempotent. A different evidence digest or evaluator version produces a distinct receipt identity.

## Dependency release

Only subtasks whose dependencies are all in the receipt-backed `succeeded` state are materialized. Materialized tasks remain `requires_approval=True`; owner approval is still required before a worker can claim them. A rejected evaluation records a negative receipt and fails the subtask without releasing dependents.

## Operational requirements and limitations

- Evaluator implementation, identity, version, and authorization policy are trusted host configuration. Do not expose evaluator selection or code loading to plans, workers, or models.
- The receipt is an immutable, locally persisted audit record, not a cryptographic signature or remote attestation. Protect the SQLite database, host, backups, and evaluator deployment accordingly.
- Evidence is bounded to at most 5,000 task events per evaluation. Oversized evidence fails closed and needs an explicit future archival/streaming design.
- Task creation and plan binding span two SQLite databases. Deterministic idempotency makes retries recoverable, but they are not a cross-database atomic transaction.
- This mechanism does not make external side effects reversible. Evaluators should inspect authoritative artifacts and event evidence; they should not blindly replay side-effecting tools.
