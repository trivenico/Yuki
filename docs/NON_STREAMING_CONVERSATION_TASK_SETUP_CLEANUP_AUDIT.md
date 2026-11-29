# Non-Streaming Conversation Task Setup Cleanup Audit

**Date:** 2026-11-29  
**Scope:** `api/conversations.py` non-streaming conversation message endpoint  
**Disposition:** Fixed on PR #1346; CI verification pending.

## Finding

The endpoint acquired the generation admission slot and registered an active-generation cancellation event before creating its worker and disconnect-watcher tasks. Those task-creation calls were outside the `try/finally` cleanup scope. If task scheduling failed during setup, the request could exit with a leaked active-generation reservation and a permanently occupied generation slot, blocking subsequent conversation generations.

The same setup boundary could also leave a worker running if disconnect-watcher creation failed after the worker had started.

## Remediation

- Move worker and disconnect-watcher creation inside the cleanup scope.
- Initialize task handles before setup and clean up only tasks that were successfully created.
- If setup fails after worker creation, signal cooperative cancellation and await the worker before releasing generation admission.
- Always remove only the matching active-generation reservation and release the slot in `finally`.
- Preserve existing disconnect and request-cancellation behavior.

## Regression coverage

Added a test that simulates worker-task scheduling failure and asserts that the endpoint returns an internal error without retaining the active-generation entry or admission slot.

## Verification

The fix and regression test were pushed to PR #1346. No local test execution is claimed. CI status must be assessed on the current PR head.

## Residual considerations

The admission guard is process-local and remains subject to the previously documented multi-worker deployment limitation. This finding concerns cleanup on local task setup failure; it does not change that deployment model.
