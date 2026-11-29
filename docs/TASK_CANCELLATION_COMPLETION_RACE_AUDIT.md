# Task Cancellation/Completion Race Can Fail a Worker Cycle

- **Severity:** Low
- **Area:** Specialist worker cancellation handling
- **Status:** Confirmed by source inspection
- **Scope:** `automation/specialist_worker.py`, `automation/worker_supervisor.py`, `automation/workflow_store.py`

## Finding

`SpecialistTaskWorker.run_once()` runs the handler, reads the task state, and if it is still running and owned by the worker, calls `TaskRuntime.complete()`. Cancellation is allowed from the running state and commits a terminal state/event transactionally.

There is a race between the worker's state read and its completion transaction:

1. The handler returns.
2. The worker reads the task as running and owned by itself.
3. An operator commits cancellation.
4. `complete()` attempts the terminal transition and raises because the task is now cancelled.
5. The worker's broad exception handler re-reads the task, sees it is no longer running/owned, and re-raises the exception.

In parallel mode, `run_concurrently()` calls `future.result()` without handling per-task exceptions. That propagated cancellation race therefore aborts the supervisor's cycle rather than treating the cancelled task as an expected terminal result. Other futures may already have processed tasks; their results can be lost from the cycle report, and the cycle is reported as an error despite cancellation succeeding.

This is a narrow timing race. It does not undo cancellation or allow a cancelled task to be completed.

## Recommended remediation

After a completion/failure exception, re-read the task and treat a confirmed `cancelled` state as a normal terminal result (as the existing post-handler check already does when cancellation is observed earlier). In parallel execution, consider collecting and reporting per-task failures without letting one expected terminal race discard the whole batch's results. Add a deterministic concurrency regression test that synchronizes cancellation between the worker's final state read and the completion transaction.

## Evidence and limitations

- The transition table permits `running -> cancelled`.
- The worker's cancellation check precedes the separate completion call.
- Its exception handler re-raises when the current state is no longer running/owned.
- Parallel execution propagates worker exceptions via `future.result()`.

Source-review finding only. No tests, CI, or runtime experiments were executed for this audit pass.
