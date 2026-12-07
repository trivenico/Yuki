# Task Progress and Artifact Events Are Not Bound to the Active Worker Lease

- **Severity:** Medium (P2, conditional on task-level permissions being broader than the worker identity)
- **Area:** Task event integrity / worker lease enforcement
- **Status:** Confirmed by source inspection
- **Affected files:** `automation/task_runtime.py`, `automation/workflow_store.py`

## Finding

`TaskRuntime.complete()` and `TaskRuntime.fail()` require the supplied `worker_id` to match the task's current `lease_owner`, and the store repeats that check inside the terminal transition transaction.

The non-terminal worker update paths do not apply the same protection:

- `record_progress()` accepts an `actor_id` and task ID, checks `task:progress`, verifies only that the task is currently `running`, then appends an event.
- `record_artifact()` accepts an `actor_id` and task ID, checks only `task:artifact`, verifies only that the task is currently `running`, then appends an event.
- `WorkflowRunStore.append_task_event()` checks task existence, version, and terminal-state rules, but does not verify the active lease owner or expiry for progress/artifact events.

Consequently, an actor authorized to write progress or artifacts for a task can append updates while another worker owns the lease. Version compare-and-swap prevents stale concurrent writes, but it does not establish that the writer is the lease holder.

## Impact

Where task permissions are granted to multiple operators, agents, or service identities, a non-owning actor can inject misleading progress messages or artifact references into another worker's task history. Consumers that treat these events as authoritative may display false progress or surface artifacts that the active worker did not produce.

This is conditional: deployments that intentionally grant `task:progress` and `task:artifact` only to the active worker's trusted identity may already constrain the path at the authorization callback. The runtime/store contract itself does not enforce that invariant.

## Recommended remediation

1. Include a worker identity in progress and artifact write APIs.
2. Enforce running state, exact lease owner, and unexpired lease atomically in the store transaction that appends the event and increments the version.
3. If human/operator annotations are also required, model them as distinct event kinds and permissions rather than using worker progress/artifact events.
4. Add tests proving a different worker or expired lease cannot append progress or artifact events, including direct store-level calls.

## Evidence and limitations

- `automation/task_runtime.py`: `record_progress()` and `record_artifact()` do not accept or verify `worker_id`; `complete()` and `fail()` do.
- `automation/workflow_store.py`: `append_task_event()` performs a versioned transaction but has no lease-owner check.
- `tests/test_task_runtime.py`: progress/artifact tests verify journaling and versioning but do not test non-owner or expired-lease rejection.

Source-review finding. Tests and CI were not run for this audit pass.
