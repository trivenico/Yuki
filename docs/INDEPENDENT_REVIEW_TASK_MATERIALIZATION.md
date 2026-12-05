# Independent Review Task Materialization

The materializer converts an owner-approved independent-review proposal into one separate TaskRuntime task. It does not execute or dispatch that task.

## Contract

- Requires the dedicated agent:review:materialize authorization action.
- Requires proposal status approved_pending_task.
- Rechecks the owner-scoped source mission, authoritative succeeded task, executor identity, exact criterion/reference/hash/owner-approved acceptance-statement manifest, and current enabled reviewer capability.
- Calls the evidence store’s metadata-only has_for_review check for every exact (review ID, reference, digest) tuple. Availability checks do not load or copy evidence bytes.
- Uses a stable TaskRuntime idempotency key so retry after a crash cannot create a second reviewer task.
- Creates a distinct task assigned to the review specialist's registered action and sets requires_approval=true.
- Task argument contains only bounded routing metadata, the review ID, the approved manifest digest, and untrusted-evidence handling instructions. It does not contain evidence references, hashes, source task descriptions, original prompts, or evidence bytes; the future worker must load the approved manifest through a trusted review service.
- A durable mapping records review ID, owner, task ID, and approved manifest digest. Conflicting mappings fail closed.

## Deliberate non-goals

No approval of the new reviewer task, worker dispatch, evidence-byte delivery, review decision persistence, or mission verification mutation. Legacy criteria without approved statements cannot be materialized for semantic review. The task must pass through the existing explicit task-approval path before a worker can claim it. A later worker integration must resolve evidence using the approved proposal scope and must treat all evidence content as untrusted data.

## Validation

Tests cover separate queued approval-gated task creation, idempotent retries, missing evidence, unapproved proposals, and disabled reviewers. Tests are added but have not been run locally.
