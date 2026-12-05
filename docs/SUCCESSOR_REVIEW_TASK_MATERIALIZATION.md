# Successor review task materialization

The successor materializer is a separate, approval-gated step after an owner
approves a predecessor-bound successor proposal.

## Preconditions

- The caller is authenticated as the proposal owner and has
  `agent:review:materialize` for the successor review.
- The proposal is `approved_pending_task`.
- A trusted live-scope resolver confirms owner, plan, subtask, executor,
  source task, mission version and authoritative source-task success.
- A trusted reviewer resolver confirms the selected reviewer remains enabled,
  review-capable, distinct from the executor, and supplies the registered action.
- A trusted manifest resolver returns the exact current criteria, fresh evidence
  references, SHA-256 digests and owner-approved acceptance statements.
- Each evidence item is confirmed available through the evidence store.

## Task boundary

The materializer creates one TaskRuntime task using a stable idempotency key.
The task remains `queued` and its sole review step has
`requires_approval=true`. It is never approved, claimed or dispatched here.

The bounded task argument contains routing identifiers, predecessor review ID
and decision digest, and the successor manifest digest. It does not contain
evidence references, evidence bytes, acceptance statements, prompts or raw
decision data. The executing reviewer must resolve the exact authorized
evidence context through the trusted review-context service.

A durable owner-scoped mapping binds successor review ID and manifest digest to
the task ID. If a process crashes after enqueue and before mapping persistence,
a retry uses the same TaskRuntime idempotency key and recovers the same task.

## Explicit non-goals

This increment does not record a successor decision, change the active review
pointer, reconcile mission status, approve the task or dispatch a worker.
Those remain separate authenticated and auditable transitions.
