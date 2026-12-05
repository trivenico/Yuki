# Independent review reconciliation

Independent review is a separate semantic gate after specialist execution and
deterministic evidence-integrity verification.

## State model

- `verification_status` remains the deterministic evidence-integrity result.
  A digest match establishes artifact identity only.
- `semantic_review_status` is persisted separately from the immutable
  reviewer decision and can be `pending`, `verified`, `failed`,
  `inconclusive`, or `evidence_insufficient`.
- A criterion-bearing subtask is complete only when the authoritative source
  task succeeded, deterministic integrity verification is `verified`, and
  the independent semantic review is `verified`.
- Downstream subtasks cannot be dispatched until both gates are verified.
  Failed, inconclusive, or insufficient semantic review outcomes block
  downstream work rather than silently falling back to hash verification.

## Reconciliation boundary

`IndependentReviewReconciler` loads the owner-scoped proposal and immutable
decision from their respective stores. It does not accept a caller-supplied
outcome or manifest. The coordinator then revalidates:

- owner, review, reviewer, executor, and approved manifest binding;
- current mission acceptance statements and evidence references;
- source and reviewer TaskRuntime tasks are both authoritatively succeeded;
- reviewer is still enabled, distinct from the executor, and review-capable;
- every criterion is assessed exactly once against the exact approved statement
  and its declared evidence reference;
- aggregate outcome matches the criterion-level statuses.

The coordinator persists one immutable semantic decision per mission subtask.
An exact replay is idempotent; a different decision conflicts. There is no
superseding/re-review workflow in this increment, so non-verified outcomes
require owner intervention and must not be retried by silently overwriting the
record.

## Scope and limitations

This increment adds the trusted Python reconciliation boundary and mission
state gate. It does not dispatch work, approve tasks, create new review tasks,
automatically revise failed work, train a model, or change production
permissions. An authenticated API/UI action and a deliberate superseding-review
workflow remain follow-up work.