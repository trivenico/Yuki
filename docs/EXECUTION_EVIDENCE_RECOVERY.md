# Durable execution evidence recovery

## Lifecycle

Gate-first coding execution can stage its bounded stdout/stderr payload in the
same SQLite database file used by `WorkflowRunStore` before the task transitions
to `succeeded`. The staging record is immutable for an owner/task pair and
contains the byte length and SHA-256 digest. Recovery reads are authorized for
the task owner and are permitted only after the authoritative workflow state is
`succeeded`; stored bytes are re-hashed before release.

`ExecutionEvidenceRecovery` promotes the staged bytes through
`ReviewEvidencePersister.persist_content()`, validates that the resulting
evidence receipt is bound to the exact task and staged digest, then attaches
the immutable reference to the completed task journal. A retry accepts only
the exact already-attached reference/digest/metadata tuple. A conflicting
attachment fails closed. Recovery never re-runs the coding task.

## Integration requirements and limitations

- `ExecutionEvidenceStager` and `ReviewEvidenceStore` must use durable,
  access-controlled storage with appropriate backup and retention policies.
- The worker's `evidence_stager` argument is currently optional for backward
  compatibility. Production composition must supply it; otherwise the
  pre-success staging guarantee does not apply.
- `ExecutionEvidenceRecovery` is a callable recovery service, not a scheduled
  background worker. The application must invoke it from a trusted recovery
  job or operator workflow with the exact owner and task identity.
- The worker/recovery service actor must be authorized for task reads and
  completed-evidence attachment. The task owner must be authorized to stage,
  recover, and register evidence. Review evidence reads require a separate
  review-scoped permission and approved-manifest membership.
- Staged bytes are retained after promotion. Define and enforce a retention
  policy only after the evidence vault's retention and audit requirements are
  established; do not delete staging records merely because promotion returned.
- The evidence payload is bounded to 2 MiB. Output exceeding the worker's
  configured execution-output limits must be rejected rather than truncated
  silently or treated as complete evidence.

This is a persistence and recovery primitive, not a claim that a production
reconciliation scheduler, retention worker, or fully wired application
composition is already deployed.
