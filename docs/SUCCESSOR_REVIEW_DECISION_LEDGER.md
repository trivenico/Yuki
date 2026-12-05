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


## Owner reconciliation and active-pointer transition

`SuccessorReviewReconciler` loads the owner-scoped approved proposal and
immutable decision from their stores. Before touching mission state it calls a
trusted deterministic evidence verifier. That verifier must resolve the
approved evidence through the owner-scoped evidence store, verify exact
content digests, and bind the manifest to the proposal's mission version.

The coordinator then rechecks:

- the mission's monotonic `mission_version` still equals the version bound by
  the proposal
- source and reviewer tasks are authoritatively succeeded
- the reviewer remains enabled, review-capable and distinct from the executor
- all current acceptance criteria are assessed exactly once with exact
  owner-approved statements
- assessment evidence references exactly cover the approved fresh evidence set
- the active pointer still names the exact predecessor review and digest, and
  the predecessor outcome remains eligible for correction

Only an outcome of `verified` can advance the active pointer. In one SQLite
transaction the coordinator appends the successor decision to immutable
history and compare-and-swaps the active pointer from the exact predecessor to
the successor. The pointer update increments the mission version. Failed,
inconclusive, evidence-insufficient, stale or unverified successors remain
recorded but cannot replace the predecessor or unblock dependent work.

The authenticated owner endpoint is
`POST /v1/independent-reviews/successors/{successor_review_id}/reconcile`
with the exact body `{"confirm": true}`. It returns only a safe reconciliation
projection and never approves a task or dispatches work.


Failed, inconclusive and evidence-insufficient successor decisions are also
appended to review history after deterministic evidence verification, but they
do not move the active pointer or increment the mission version. A subsequent
owner correction may create a new successor proposal against that failed
successor. Reconciliation verifies the bounded immutable predecessor chain (maximum
20 links) back to the still-active review before accepting the new attempt. This permits
multiple sequential correction attempts without allowing competing successors
for the same predecessor or replacing the last active decision prematurely.
