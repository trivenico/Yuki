# Task Enqueue Creation Event Is Not Atomic With Durable Run Creation

- **Severity:** Medium
- **Area:** Task lifecycle journal / enqueue concurrency
- **Status:** Confirmed by source inspection
- **Scope:** `automation/task_runtime.py`, `automation/workflow_store.py`

## Finding

`TaskRuntime.enqueue()` creates a durable queued run with `store.create()`, then separately checks for task events and appends `task.created` using the version returned by the initial create:

```python
run = self.store.create(...)
existing = self.store.list_task_events(run.run_id, limit=1)
if not existing:
    self.store.append_task_event(
        run.run_id, kind="task.created", ...,
        expected_version=run.version,
    )
```

The run becomes visible to workers as soon as `create()` commits. There is no transaction spanning run creation and creation-event insertion, and the event insertion uses a later compare-and-swap against the original version.

A worker can therefore claim the new queued run between those operations. `claim_next()` changes its state and increments its version. The enqueue path then attempts to append `task.created` with the stale version and raises `WorkflowConflict`. The run has already been created and may be executing, but its creation event is absent.

This is not repaired by an idempotent enqueue retry: when no event exists, the retry again attempts to append using the run's current version only if its own create response reflects that version; if the worker has already advanced the run, the retry's event insertion can still race. More importantly, once a later event such as `task.progress` or `task.completed` exists, the `existing` check suppresses creation-event insertion entirely. Thus the missing `task.created` event can become permanent.

The same split also permits concurrent idempotent enqueue callers to both observe no event and race to append it; one can receive a conflict even though the shared run was created and another caller may have successfully journaled it.

## Impact

The durable task event stream can lack its required creation/provenance event for a task that is already claimed or completed. Consumers relying on event history for lifecycle reconstruction, audit, or retry provenance can observe an incomplete timeline. The enqueue caller can also receive an error after the task has already been durably created and made eligible for execution, creating an ambiguous API outcome.

## Recommended remediation

1. Add a store-level atomic create-with-event operation that inserts the run and its `task.created` event in one `BEGIN IMMEDIATE` transaction.
2. Make idempotent retries return the already-created run without depending on a separately observed event list.
3. Add concurrency regression coverage that interleaves creation with claim/progress/completion and asserts every persisted run has exactly one creation event; also cover concurrent idempotent enqueue callers.

## Evidence and limitations

- `TaskRuntime.enqueue()` performs `create()`, `list_task_events()`, and `append_task_event()` as separate store calls.
- `WorkflowRunStore.create()` commits the queued row before returning.
- `WorkflowRunStore.claim_next()` can claim queued rows independently and increments the run version.
- `append_task_event()` requires an exact expected version and therefore can reject the stale enqueue append.
- Existing task runtime tests assert the ordinary sequential enqueue path records `task.created`; they do not cover the enqueue/claim race.

Source-review finding only. No tests, CI, or runtime experiments were executed for this audit pass.
