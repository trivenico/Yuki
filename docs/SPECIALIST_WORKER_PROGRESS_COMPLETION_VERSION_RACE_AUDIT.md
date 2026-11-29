# Specialist worker stale-version failure after concurrent task events

- **Severity:** Low (P3) — task reliability / lifecycle correctness
- **Status:** Confirmed by source inspection
- **Scope:** `automation/specialist_worker.py`, `automation/task_runtime.py`, `automation/workflow_store.py`

## Finding

A harmless progress or artifact event recorded while a specialist handler is running can cause the worker to fail a task whose handler completed successfully.

`TaskRuntime.record_progress()` and `record_artifact()` append events through `WorkflowRunStore.append_task_event()`. That operation increments the workflow run's `version` while leaving its state as `running` and its lease owner unchanged.

`SpecialistTaskWorker.run_once()` retains the version returned by `claim_next()`. After the handler returns, it verifies that the task is still running and owned by this worker, but it does not refresh the current version. It then calls `TaskRuntime.complete()` with `expected_version=claimed.version`.

The store correctly rejects this stale compare-and-swap version with `WorkflowConflict`. However, that exception is caught by the worker's broad handler-execution exception block. The worker reloads the task, sees that it is still running and owned by itself, and calls `TaskRuntime.fail()` using the current version. Consequently, a successful handler result is discarded and the task is marked failed with `specialist_handler_failed`.

This is reachable through the public task APIs: an authorized supervisor or service can record progress or attach an artifact while the handler is executing. Those event writes are not state changes that should invalidate the worker's authority to complete its still-owned lease.

## Impact

Concurrent progress reporting or artifact journaling can turn successful specialist execution into a durable failed task. This can mislead operators, trigger unnecessary explicit retries, and discard a valid generated result. It does not permit unauthorized execution or bypass the store's lease/version checks.

## Recommended remediation

1. Distinguish a stale version caused by benign same-owner event updates from loss of lease ownership or task-state changes.
2. Before completion, reload the task and use its current version only after verifying it remains running, owned by this worker, and has an unexpired lease; retain the store's transactional owner/lease/version checks as the final authority.
3. Alternatively, provide a store operation that completes by worker identity and current lease without requiring the caller to reuse the original claim version, while preserving atomic compare-and-swap semantics.
4. Do not convert every completion conflict into a task failure. Reconcile the authoritative state and report cancellation, ownership loss, expiry, or transient version conflict distinctly.
5. Add a deterministic test whose handler blocks, receives a concurrent progress or artifact event, then returns successfully. Assert the task succeeds and the result is persisted. Add companion tests for actual cancellation, lease expiry, and ownership change to ensure those cases still fail closed.

## Evidence and verification boundary

- `TaskRuntime.record_progress()` and `record_artifact()` append versioned task events during the running state.
- `WorkflowRunStore._append_task_event_in_transaction()` increments the run version for each appended event.
- `SpecialistTaskWorker.run_once()` completes with the original `claimed.version`; its exception path subsequently fails any task still running under the same worker ID.
- `WorkflowRunStore.transition_with_event()` rejects a stale `expected_version`.


## Additional affected operation: explicit lease renewal

The same stale-version path is also triggered by the supported lease-renewal API. `WorkflowRunStore.renew_lease()` correctly checks the current owner, unexpired lease, and expected version, then extends the lease and increments the run version. `TaskRuntime.renew_lease()` exposes this operation to an authorized worker actor. The specialist worker does not refresh its captured claim version after a renewal; if a caller renews the lease while the handler is active, the eventual completion uses the old version and enters the failure path described above.

This is not a separate root cause: renewal is another legitimate same-owner version increment that the worker currently treats as a handler failure. The remediation and regression coverage above should include a blocked handler with a successful concurrent lease renewal, followed by successful completion. This case is especially important because lease renewal is the intended mitigation for handlers that may exceed the original lease duration.

Source-only finding at PR #1346 head `3496be2f97f25ef982cd75bc3f99174c274651b1`. No tests, CI, or runtime experiments were executed for this audit pass.
