# Independent Review Decision Ledger

## Purpose

`automation/independent_review_decisions.py` stores one immutable structured decision for each approved independent-review task. It is separate from proposal approval, task execution, artifact integrity verification, and mission reconciliation.

## Trusted integration contract

The caller must be a trusted reviewer-worker adapter. It supplies only the reviewer identity, review ID, and criterion assessments. A server-side `review_scope` callback must resolve the owner, reviewer identity, materialized reviewer task ID, approved manifest digest, and exact criterion/evidence/digest manifest from authoritative stores. No scope values are accepted from model output.

The store requires:
- dedicated `agent:review:decide` authorization for the registered reviewer identity;
- exact match between caller and the live reviewer assigned to the review;
- authoritative reviewer TaskRuntime state `succeeded`;
- one assessment for every approved criterion, with no extras;
- the exact owner-approved acceptance statement repeated in each assessment;
- evidence references that include the approved reference for each criterion;
- bounded rationale text and a bounded criterion count.

The overall outcome is derived from criterion outcomes, not supplied by the model:
- `failed` if any criterion failed;
- otherwise `evidence_insufficient` if any criterion lacks adequate evidence;
- otherwise `inconclusive` if any criterion remains unresolved;
- otherwise `verified`.

A SHA-256 decision digest binds owner, review, reviewer, task, approved manifest digest (which includes each acceptance statement), outcome, and canonical assessments. The store independently compares each submitted assessment statement with the approved criterion statement. Repeating the exact decision is idempotent; a different decision for the same review conflicts. There is no update or delete API.

## Important limitation

This is an append-only record of a reviewer assessment, not proof that the assessment is semantically correct. Evidence bytes remain untrusted input. The store does not call an LLM, dispatch a worker, or mutate the original mission's verification state. A later reconciliation service must independently revalidate the stored decision and apply a separately authorized mission transition.

## Validation

Tests cover exact criteria coverage, evidence binding, reviewer identity, task terminal state, derived outcome, idempotent replay, immutable conflicts, and metadata-only audit. Tests were added but have not been run locally.
