# Successor review decision ledger

`SuccessorReviewDecisionStore` records a single immutable decision for each
successor review. The trusted `review_scope` callback must resolve the review
from the authenticated worker and authoritative proposal/task records. It
supplies the exact owner, reviewer, reviewer task, mission/subtask, executor,
successor manifest, predecessor review ID and digest, predecessor outcome,
and predecessor/successor evidence-reference sets.

At decision time the store independently checks:

- the reviewer is authorized for `agent:review:decide` and is not the executor
- the reviewer task is authoritatively `succeeded`
- the predecessor digest still matches and its outcome remains eligible for
  correction (`failed`, `inconclusive`, or `evidence_insufficient`)
- successor evidence references match the approved successor scope and do not
  overlap predecessor evidence
- every approved criterion has exactly one assessment with the exact
  owner-approved acceptance statement and its approved evidence reference
- the aggregate outcome is deterministically derived from criterion outcomes

The decision digest binds the owner, review, reviewer and task, mission scope,
predecessor review ID and decision digest, manifest digest, outcome and
criterion assessments. SQLite triggers prohibit UPDATE and DELETE. Exact
replays are idempotent; conflicting replays are rejected.

This ledger does not update the active review pointer, reconcile mission state,
approve tasks, or dispatch workers. Those remain separate owner-authorized
operations. The trusted scope callback is responsible for proving that the
review task was materialized for this exact approved successor and that the
authenticated worker identity maps to the assigned reviewer.
