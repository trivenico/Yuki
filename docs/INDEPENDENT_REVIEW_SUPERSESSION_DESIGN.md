# Independent review correction and supersession contract

## Status

Design contract for the next review-lifecycle increment. This document does not
change runtime behavior, approve a review, dispatch a task, or mutate an existing
decision. Implementation must remain behind explicit owner actions.

## Problem

The current mission ledger stores one applied semantic decision per
(plan_id, subtask_id). The reviewer decision ledger is immutable and keyed by
review_id, but the mission projection rejects a second, different decision for
the same subtask. That is safe against overwrite, but it leaves no supported
path to correct a failed or inconclusive review after the owner has corrected
the work.

## Required lifecycle

1. **Review** — an executor completes a task and the deterministic evidence
   verifier records its independent integrity result.
2. **Findings** — an independent reviewer records a structured immutable
   decision against an approved criterion/evidence manifest.
3. **Owner correction approval** — the owner reviews the findings, supplies or
   approves corrected acceptance statements/evidence, and explicitly opens a
   successor review. A model or specialist cannot approve this transition.
4. **New evidence** — corrected work is registered as new immutable evidence
   with fresh references and content digests. Existing evidence and decisions
   are never edited or relabelled.
5. **New reviewer task** — a newly approved review receives a new review_id,
   a new manifest digest, a fresh reviewer task and a distinct reviewer identity
   from the executor. The task remains approval-gated.
6. **New decision** — the reviewer records a new immutable decision bound to
   the new task, review ID, owner and manifest.
7. **Reconciliation** — the owner explicitly reconciles that decision. The
   mission's active semantic-review projection advances only if all current
   evidence-integrity, task-state, identity, manifest and predecessor checks
   pass.

## Data model requirements

### Immutable decision history

- Keep each reviewer decision keyed by its own review_id; never update or delete
  a prior decision.
- Add predecessor linkage to the successor proposal: supersedes_review_id
  and supersedes_decision_digest (both absent for an initial review).
- Bind both predecessor fields into the successor proposal digest and approval
  intent. The predecessor must belong to the same owner, plan and subtask.
- Enforce one successor per predecessor with a uniqueness constraint or an
  equivalent transactional compare-and-set. Concurrent owner requests must not
  create competing active successors.
- A successor must not be allowed to supersede a predecessor that is still
  pending, already has a successor, or whose decision digest no longer matches.
- The decision store remains append-only. A successor has a new review ID,
  reviewer task ID, manifest digest and decision digest.

### Mission projection

- Replace the current one-row-per-subtask semantic-review storage constraint
  with append-only review history keyed by (plan_id, subtask_id, review_id).
- Maintain an explicit active-review pointer per subtask, updated transactionally
  only after a valid successor decision is reconciled.
- Preserve the prior active review ID and decision digest in history; never
  rewrite the predecessor row.
- A pending successor must not erase or downgrade the last reconciled decision.
  However, downstream work must remain blocked while a correction is open if
  the active decision is non-verified.
- Only a verified successor may unblock downstream work. Failed,
  inconclusive and evidence-insufficient outcomes remain blocking and can only
  be followed by another explicit owner-approved correction.
- Deterministic evidence-integrity status remains independent of semantic review
  status. A changed evidence manifest requires fresh deterministic verification;
  a previous verification result cannot be carried forward by assumption.

### Authorization and task boundaries

- Add a dedicated owner permission for opening a correction/re-review proposal;
  do not reuse reviewer decision or reconciliation permissions as implicit
  approval.
- Owner identity comes from the authenticated session, never request fields.
- Revalidate authoritative source task success and current mission version at
  approval and reconciliation time.
- Materialization creates a queued task with requires_approval=true; it does
  not approve or dispatch it.
- No model-generated outcome, reviewer rationale, evidence text or caller-supplied
  digest can authorize state changes.
- Do not automatically retry, select a replacement reviewer, or dispatch after
  a failed decision.

## Required concurrency and security tests

- Owner A cannot read, open, approve, materialize or reconcile Owner B's review.
- A successor cannot reference a predecessor from another plan/subtask/owner.
- Predecessor review ID and digest must match the immutable stored decision.
- Two concurrent successor proposals for one predecessor yield exactly one
  winner; retries with the same idempotency key are safe.
- A stale plan version, changed acceptance statement, changed evidence digest,
  changed reviewer identity or non-succeeded task rejects approval/reconciliation.
- Reconciliation of a successor never changes the predecessor decision row.
- A failed or pending successor never unblocks dependent tasks.
- Only a reconciled verified successor, plus fresh successful deterministic
  verification, can unblock dependents.
- Replaying the same decision is idempotent; a different decision for the same
  review ID is rejected.
- No path silently dispatches, approves, retries or grants permissions.

## Migration and rollout

1. Add a schema migration that copies the current one-row semantic-review record
   into the append-only history table without changing its decision digest or
   timestamp. Verify row counts and uniqueness before switching reads.
2. Add an active-review pointer initialized to the migrated review ID. Existing
   missions without a review remain pending.
3. Read the active projection from the pointer and preserve a bounded history
   query for audit. Do not infer the active review by untrusted timestamps.
4. Introduce owner correction proposal/approval APIs and UI only after store
   invariants and migration tests pass.
5. Keep the new workflow disabled unless all required stores, authorizers,
   task bindings and audit callbacks are configured.
6. Roll out as a draft PR stack. Do not merge or deploy until exact-head CI,
   migration tests, security review and owner approval are complete.

## API response minimization

The reconciliation endpoint should return a deliberately constructed public
projection (plan ID, subtask ID, review ID, outcome/status and dispatch flags),
not serialize internal decision objects, evidence text, rationale or raw
decision JSON. Internal digests should be exposed only where an audit use case
requires them and the caller is authorized for that metadata.


## First implementation increment

The draft `automation/independent_review_successors.py` module implements the
owner-scoped successor proposal boundary. It requires a dedicated
`agent:review:reopen` authorization, explicit confirmation, a trusted
predecessor-scope resolver, and a trusted live reviewer-eligibility callback.
The proposal digest binds the predecessor review ID and immutable decision
digest, current source task ID, mission version, executor, reviewer and fresh
evidence references. SQLite enforces one successor per predecessor, while an
idempotency key makes retries safe. Approval re-resolves the predecessor and
revalidates the source task, mission version, executor, reviewer eligibility
and evidence freshness.

This increment intentionally stops at `approved_pending_task`. It does not
materialize or approve a reviewer task, dispatch work, record a decision, or
advance the active mission review pointer. Runtime wiring and reconciliation
of successor decisions remain separate gated increments.
