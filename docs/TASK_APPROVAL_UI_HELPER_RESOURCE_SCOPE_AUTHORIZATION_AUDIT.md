# Task Approval UI Helper Omits Task Scope From Authorization

- **Severity:** Medium (P2, conditional on task/tenant-scoped authorization)
- **Area:** Task approval authorization boundary
- **Status:** Confirmed by source inspection
- **Affected file:** `ui/task_controls.py`

## Finding

`approve_queued_task()` receives an explicit `task_id`, but its authorization callback is typed and invoked as `authorize(actor_id, "task:approve")`. The callback is never given the task identifier or task record, so it cannot enforce resource-level authorization (for example, whether the principal may approve this particular task or tenant).

After that global permission check, the helper obtains `runtime.store.approve` and calls it directly. This bypasses `TaskRuntime.approve()`, whose authorization callback receives all three values: actor, action, and task ID.

The helper therefore has a weaker authorization contract than the runtime API. Its current tests demonstrate a global action grant, not a task-scoped grant.

## Impact

In an application where approval permission is intended to be scoped by task, project, workspace, or tenant, a principal with the broad `task:approve` capability can approve any task ID accepted by this helper, including work outside their authorized scope. Approval can authorize queued work for later worker execution, so this is an authorization-boundary issue rather than merely a UI presentation concern.

This is conditional: deployments that intentionally grant every holder of `task:approve` global approval authority are not affected by the missing resource check.

## Recommended remediation

1. Delegate to `runtime.approve(actor_id=..., task_id=..., session_id=..., expected_version=...)` so the runtime's task-scoped authorization callback is consistently applied.
2. If the UI helper needs an independent policy callback, change its contract to accept the task ID (or trusted task record) and enforce that scope before calling the store.
3. Add tests with two tasks in different authorization scopes and verify that an actor authorized for one cannot approve the other through this helper.

## Evidence and limitations

- `ui/task_controls.py`: `approve_queued_task()` accepts `task_id`, authorizes only the global `task:approve` action, then invokes `runtime.store.approve()`.
- `automation/task_runtime.py`: `TaskRuntime.approve()` calls `_allowed(actor, "task:approve", task_id)` before mutating the store.
- `tests/test_task_approval_controls.py`: tests currently use a global action-only authorization callback and do not exercise resource-scoped denial.

Source-review finding. Tests and CI were not run for this audit pass.
