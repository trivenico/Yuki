# Task event append terminal-kind validation audit

## Scope

Source review at PR #1346 head `8879fa10b56000c6d21d45f199f9a1c98b81c908`. Reviewed `automation/workflow_store.py`, `automation/task_runtime.py`, and `tests/test_task_runtime.py`. Tests were not executed.

## Finding: non-terminal tasks can accept terminal event kinds and poison completion

**Severity: Low (P3)**

### Evidence

- `_EVENT_KINDS` includes terminal kinds: `task.completed`, `task.failed`, `task.cancelled`, and `task.interrupted`.
- `WorkflowRunStore.append_task_event()` accepts any kind in that set. Its terminal-state guard only runs when the persisted task state is already terminal; it does not reject a terminal event kind while the task is queued or running.
- The internal `_append_task_event_in_transaction()` helper has the same gap: it checks terminal-event/state consistency only if the task row is already terminal.
- A terminal event can therefore be appended to a still-running task without changing its state. When the worker later attempts its legitimate terminal transition, `transition_with_event()` changes the row to a terminal state and calls the helper; the helper sees the earlier terminal event and rejects the second terminal event. The enclosing transaction rolls back, leaving the task running and unable to complete through that transition path.

### Impact

A caller with direct access to the workflow store can corrupt the task journal and prevent a valid later completion/failure/cancellation event from being committed. The normal `TaskRuntime` progress/artifact methods use fixed non-terminal event kinds, so this is not reachable through those specific wrappers; it is a store API invariant gap. It can also affect any future caller that forwards event kinds to the store.

### Recommended remediation

1. Reject terminal event kinds in the generic append path unless the row is already in the matching terminal state and the append is the one corresponding terminal event.
2. Prefer separating non-terminal event append from terminal transition APIs so callers cannot supply terminal kinds to the generic method.
3. Add regression tests asserting each terminal kind is rejected for queued/running tasks, and that a valid subsequent terminal transition still succeeds after rejected attempts.

### Audit limitations

Source review only; no tests, runtime experiments, or CI jobs were executed.
