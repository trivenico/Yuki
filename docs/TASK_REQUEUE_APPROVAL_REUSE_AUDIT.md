# Task requeue approval reuse audit

**Review date:** 2026-11-29  
**Repository:** `trivenico/Yuki`  
**Branch:** `research/reference-projects-integration-assessment`  
**Reviewed head:** `47facfe0b70e6592f93ec4327f84c51bb35ecf0c`  
**Scope:** Approval lifecycle across workflow state transitions, task retry, and worker claim. Source review only; no tests were run.

## Finding — Medium (P2): in-place requeue can reuse an earlier approval

### Evidence

- `automation/workflow_store.py` defines `failed → queued` and `waiting_approval → queued` as allowed transitions in `_TRANSITIONS`.
- `WorkflowRunStore.transition()` changes state, result/error, lease fields, and version, but does not clear `approved_by`, `approved_at`, `approval_digest`, `approved_session_hash`, or `approved_expires_at` when moving a task back to `queued`.
- `claim_next()` accepts a queued approval-required run when those existing approval fields are complete, the digest matches, the approval has not expired, and the session hash is not in the workflow revocation table.
- `automation/task_retry.py` correctly creates a distinct retry row with fresh approval fields. However, the existing in-place transitions provide another route back to the claimable queue and bypass that fresh-approval property.

### Impact

If an approval-required task is approved, claimed, and then moved to `failed` (or enters `waiting_approval` after having approval metadata), a caller that uses the existing store transition API to return it to `queued` can preserve the original approval. While that approval remains within its ten-minute lifetime and its session has not been revoked, a subsequent worker claim can execute the task again without a new approval event.

This weakens the intended single-use/attempt-scoped approval boundary. It does not bypass approval expiry or the workflow store's explicit session-revocation marker, but it can authorize an additional attempt under the original approval.

### Recommendation

- Reject in-place transitions from `failed` or `waiting_approval` to `queued` for approval-required work; require the existing fresh-run retry flow instead.
- If a requeue transition is retained for other task classes, clear all approval metadata atomically as part of that transition and require a new approval before claim.
- Add regression coverage: approve and claim an approval-required task, move it to `failed`, requeue it, and assert that `claim_next()` returns no task until a new approval is recorded. Cover `waiting_approval → queued` as well.
- Keep approval binding tied to an execution attempt or immutable attempt record so future state transitions cannot silently restore an earlier capability.

### Scope and confidence

This finding concerns the existing store state machine and its persisted approval fields. The higher-level `TaskRuntime.retry_failed()` path does not reuse approvals; it creates a new run. The issue is present in the lower-level `WorkflowRunStore.transition()` API, which already permits the in-place requeue transitions.

**Verification:** Source inspected at the reviewed head. Tests/CI not run. No code changes, merge, or deployment performed.
