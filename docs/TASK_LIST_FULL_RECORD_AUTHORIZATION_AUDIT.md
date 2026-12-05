# Task listing capability exposes full task payload audit

## Scope

Source review at PR #1346 head `86e448acf69de91e8373e5c368ffcbc03b284b2b`. Reviewed `automation/task_runtime.py`, `automation/workflow_store.py`, `ui/task_views.py`, and `tests/test_task_runtime.py`. Tests were not executed.

## Finding: task:list returns definitions and results without task:read authorization

**Severity: Medium (P2)**

### Evidence

- `TaskRuntime.list_tasks()` authorizes only the global `task:list` action, then maps every returned store row through `_record()`.
- `_record()` constructs a `TaskRecord` containing the complete workflow definition (`steps`) and persisted `result`, in addition to metadata.
- `TaskRuntime.get()` and `TaskRuntime.events()` require the separate per-task `task:read` action.
- `TaskRuntime.list_task_summaries()` also requires `task:list`, but intentionally returns `TaskSummary` objects without definitions or results. This establishes an existing metadata-only listing contract alongside the full-record listing method.
- The `list_tasks()` docstring describes a separate listing capability that exposes task existence and metadata, but the returned record contains potentially sensitive task arguments and provider-generated output.
- Existing tests verify that listing requires `task:list` and that summaries omit payload fields, but do not test that full listing is protected by `task:read` or restricted to an explicitly privileged capability.

### Impact

Any principal granted `task:list` for dashboard discovery can enumerate full definitions and results for all tasks in the store, even if its authorization policy would deny `task:read` for individual task IDs. Workflow arguments may contain customer material, prompts, internal project details, or other private inputs; results may contain provider-generated content. This is a capability-scope mismatch and potential cross-user data exposure wherever `task:list` is granted more broadly than full task-content access.

The issue is conditional on deployment authorization policy: source review confirms the API does not enforce per-task read authorization on this listing path, but does not establish which production principals currently receive `task:list`.

### Recommended remediation

1. Make `list_tasks()` return redacted `TaskSummary` records, matching the documented listing boundary.
2. If full-record bulk retrieval is required, introduce a distinct, explicitly privileged capability such as `task:list:full`, or enforce `task:read` separately for every returned task.
3. Keep dashboard rendering on `list_task_summaries()` and avoid serializing `TaskRecord` objects to general dashboard clients.
4. Add a regression test with an actor authorized for `task:list` but denied `task:read`; assert that listing cannot return definitions, result payloads, or event content.

### Audit limitations

Source review only; no tests, runtime experiments, or CI jobs were executed.
