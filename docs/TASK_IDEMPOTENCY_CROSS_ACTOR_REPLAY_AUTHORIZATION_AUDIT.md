# Task idempotency replay crosses actor authorization boundary audit

## Scope

Source review at PR #1346 head `6969781705af1b49dfe6c428a75faf1a8909f7d5`. Reviewed `automation/task_runtime.py`, `automation/workflow_store.py`, `automation/task_retry.py`, and task runtime tests. Tests were not executed.

## Finding: enqueue idempotency replay returns another actor's full task record

**Severity: Medium (P2), conditional on idempotency-key reuse or disclosure**

### Evidence

1. `TaskRuntime.enqueue()` checks only the caller's global `task:create` permission.
2. It calls `WorkflowRunStore.create()` with the caller-supplied idempotency key, workflow name, and definition.
3. `WorkflowRunStore.create()` uses a globally unique `idempotency_key` column. When a key already exists and the request digest matches, it returns the existing row without checking the requesting actor.
4. `TaskRuntime.enqueue()` then returns `_record(self.store.get(run.run_id))`, which includes the complete definition and persisted result. It does not perform a `task:read` authorization check on the existing task.
5. The schema has no creator/owner column. The initial `task.created` event records the actor, but the idempotent replay path sees an existing event and does not establish or verify actor ownership.
6. Existing idempotency tests exercise repeated creation by the same actor; they do not cover a second actor reusing a key or an actor lacking `task:read`.

### Impact

If an idempotency key is reused across principals, disclosed, or predictable, a caller with `task:create` can replay an identical request and receive the existing task's full record—including its current state, definition, and any completed result—without `task:read`. This bypasses per-task read authorization and can disclose data from another actor's task.

The impact depends on key entropy and how callers generate, scope, and protect keys. The source confirms that the store treats keys as globally scoped and actor-independent; it does not establish that deployed clients currently reuse or expose keys.

### Recommended remediation

- Scope idempotency keys to a stable authenticated principal/tenant in the uniqueness constraint and lookup, or persist an immutable owner/tenant and require a matching owner on replay.
- On an existing-key match, authorize access to that existing task before returning its record; do not rely solely on `task:create`.
- Consider returning a non-sensitive idempotency acknowledgement rather than a full `TaskRecord` on replay, requiring a separate authorized read for details.
- Add a cross-actor regression test: actor A creates and completes a task; actor B with `task:create` but without `task:read` reuses the same key and identical definition. Assert that B cannot obtain the existing result or task details.

### Audit limitations

Source review only; no tests, runtime experiments, or CI jobs were executed.
