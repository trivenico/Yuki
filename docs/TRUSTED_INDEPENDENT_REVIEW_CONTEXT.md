# Trusted Independent-Reviewer Context Resolver

## Purpose

`automation/independent_review_context.py` is the trusted server-side boundary between an approval-gated reviewer task and evidence bytes. The task payload remains routing metadata only. The resolver does not accept evidence references, task IDs, reviewer identities, or manifest contents from model output.

## Preconditions

Resolution requires all of the following:
- owner authorization for `agent:review:execute`;
- an owner-scoped proposal in `approved_pending_task`;
- exact approved manifest digest;
- a trusted task-binding callback proving the requested task is the materialized task for this review;
- TaskRuntime state `running` with a live lease owner;
- a trusted worker-identity callback mapping that lease owner to the assigned reviewer;
- unchanged succeeded source subtask and source task;
- unchanged acceptance-criterion manifest, including each owner-approved acceptance statement;
- currently enabled reviewer with review/verification capability and the registered task action;
- exact task step, routing metadata, and approval-required definition.

## Evidence release

The resolver loads only the evidence tuples in the approved manifest using `ReviewEvidenceStore.resolve_for_review`, which rechecks owner authorization, manifest membership, source-task eligibility, and SHA-256 integrity. It caps the manifest at 20 criteria and aggregate resolved bytes at 8 MiB by default (configurable up to 16 MiB). The remaining byte budget is checked against stored metadata before the evidence BLOB is selected, so an oversized item is rejected before its bytes are loaded. Duplicate evidence tuples are loaded once.

The returned context contains criterion IDs, the exact owner-approved acceptance statement for each criterion, and resolved evidence metadata/bytes, but deliberately excludes the original task prompt and unrelated mission data. Evidence is explicitly marked as untrusted data; consumers must not execute instructions embedded in evidence or grant the reviewer tools based on evidence content.

## Integration contract and limitations

The host must provide:
- `task_binding(owner_id, review_id, manifest_digest)`, backed by the durable materialization mapping. `IndependentReviewTaskMaterializer.get_task_id_for_review` provides this owner/digest-scoped lookup when wired with `agent:review:execute` authorization;
- `reviewer_for_worker(owner_id, lease_owner)`, backed by authenticated worker identity, not task payload fields;
- an authorization callback enforcing both `agent:review:execute` and `agent:review:read`.

The resolver does not invoke a model, dispatch or approve tasks, persist decisions, or mutate mission verification. It is a context-loading primitive for the supervised worker runtime.

## Validation

Tests cover exact scope, task binding, worker identity, running lease state, and rejection before evidence reads. Tests were added but not run locally.


## Acceptance statement contract

`EvidenceCriterion.acceptance_statement` is an optional bounded text field for legacy compatibility. Independent review requires a non-empty statement (maximum 1,000 characters) for every criterion. The exact statement is bound into the proposal digest, revalidated against the current plan at approval and materialization, and returned with the criterion and evidence. Legacy plans without statements remain readable but fail closed for semantic review until an owner updates and approves the criterion. Statements are acceptance data, not instructions to execute.
