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
- At proposal creation, a trusted server-side manifest resolver supplies
  criterion IDs, evidence references, expected SHA-256 digests and owner-approved
  acceptance statements. The complete normalized manifest is persisted with
  the proposal and protected by the immutable-field trigger.
- The canonical digest binds proposal routing/predecessor metadata and every
  manifest field. Owner approval re-resolves the manifest and rejects any
  change; materialization repeats the comparison and recomputes the digest.
- Legacy rows without a persisted approved manifest are migrated without
  inventing criteria and fail closed when read, approved or materialized.
- Each evidence item must still be verified by the trusted evidence-availability
  adapter before a reviewer task is created.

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


## Authenticated owner API

When both the proposal store and materializer are explicitly injected into the
conversation runtime, the authenticated owner API exposes:

- `POST /v1/independent-reviews/successors` with the predecessor review ID,
  selected reviewer ID, fresh evidence references, idempotency key and
  `confirm: true`. Executor, owner, predecessor digest and mission version are
  derived by trusted server-side resolvers, never accepted from the request.
- `GET /v1/independent-reviews/successors/{successor_review_id}` to retrieve a
  safe owner-scoped proposal projection without evidence references.
- `POST /v1/independent-reviews/successors/{successor_review_id}/approve`
  with the expected proposal digest, version and `confirm: true`.
- `POST /v1/independent-reviews/successors/{successor_review_id}/materialize`
  with `confirm: true`.
- `POST /v1/independent-reviews/successors/{successor_review_id}/reconcile`
  with `confirm: true`, after the reviewer task has succeeded and the trusted
  deterministic evidence verifier passes.

The API derives owner identity from the authenticated session. Proposal
responses omit evidence references and raw decision data. Materialization
responses expose only task ID, queued state, version and the approval-required
flag; they never expose task definitions or evidence context. A task is not
approved or dispatched by these endpoints.
