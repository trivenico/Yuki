# Durable execution evidence recovery

## Lifecycle

Gate-first coding execution can stage its bounded stdout/stderr payload in the
same SQLite database file used by `WorkflowRunStore` before the task transitions
to `succeeded`. The staging record is immutable for an owner/task pair and
contains the byte length and SHA-256 digest. Recovery reads are authorized for
the task owner and are permitted only after the authoritative workflow state is
`succeeded`; stored bytes are re-hashed before release.

`ExecutionEvidenceStager.list_recoverable_tasks()` provides a bounded, owner-scoped
candidate list using a separate `agent:evidence:recover:list` permission. It
returns only tasks whose authoritative state is `succeeded`; candidate scanning
is capped independently from the returned batch.

`ExecutionEvidenceRecovery` promotes the staged bytes through
`ReviewEvidencePersister.persist_content()`, validates that the resulting
evidence receipt is bound to the exact task and staged digest, then attaches
the immutable reference to the completed task journal. A retry accepts only
the exact already-attached reference/digest/metadata tuple. A conflicting
attachment fails closed. Recovery never re-runs the coding task.

## Integration requirements and limitations

- `ExecutionEvidenceStager` and `ReviewEvidenceStore` must use durable,
  access-controlled storage with appropriate backup and retention policies.
- `GateFirstCodingWorker` now requires an evidence stager at construction and
  validates both staging and recovery methods. The trusted composition must
  still configure owner-scoped stage, recover, and recovery-list permissions.
- `GateFirstCodingRecoverySupervisor` runs a finite batch for one explicitly
  supplied owner and reports per-task successes/failures. It does not create a
  background thread or schedule itself; an application scheduler or operator
  must invoke `run_cycle()` using a trusted owner identity.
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
