# Yuki Learning Lifecycle

## Current architecture

The local specialist runtime composes an owner-scoped `OwnerLearningService`
with `TaskRuntime`. The local operator identity is a local-only trust boundary.
Learning consent defaults off; the service stores bounded task outcomes and
explicit pairwise preferences, not prompts, responses, transcripts, files,
artifacts or credentials.

Task completion and failure are durably committed to `WorkflowRunStore`
before the best-effort experience-ledger write. Stable source-event IDs make
retries idempotent. A learning-store failure cannot reverse a committed task.

## Explicit feedback

`TaskRuntime.submit_feedback` accepts one rating (1–5) and a correction flag
for a task owned by the authenticated actor, and only after the task reaches a
terminal succeeded/failed state. `WorkflowRunStore.append_task_feedback`
checks the owner, terminal state, expected version and duplicate-feedback
condition inside one SQLite transaction. It persists only the rating and
correction flag in a `task.feedback` event.

When local-learning consent is enabled, the rating is also written to the
owner's learning ledger. If that write fails, the durable task event remains
available for reconciliation. A correction is recorded as
`user_corrected`; otherwise ratings map to success/partial/failure bands.
The generic authenticated feedback API validates the same rating/outcome
mapping but is not itself proof of task completion.

## Consent and erasure

- Local-learning consent is explicit and owner-scoped.
- Model-training/export eligibility is a separate opt-in and does not train
  model weights.
- Revocation persists the disabled consent state before clearing experience
  and preference records.
- Owner-local lifecycle locks serialize consent changes and learning writes.
- When a shared owner-work fence is configured, learning writes also use that
  fence and fail closed if its guard is unavailable.
- Account erasure remains a broader multi-store workflow. The generic launcher
  must not enable background learning reconciliation until the exact runtime-
  owned erasure fence, trusted owner enumeration and maintenance authorization
  are composed.

## Strategy adaptation

The service can store task-family, strategy-ID and outcome signals. Task
creation may attach validated task-family and strategy labels to the immutable
`task.created` event; conflicting labels on an idempotent task submission are
rejected. Completion/failure and reconciliation use those persisted labels to
record strategy-specific outcomes. The service can compute an advisory
recommendation after a minimum evidence threshold.
Pairwise comparisons add a win to the preferred strategy and a loss to the
rejected strategy. Outcome-based strategy performance uses success/partial/
failure counts with a conservative uncertainty penalty. Both are deterministic
aggregate heuristics, not causal estimates or calibrated guarantees. The
authenticated API exposes separate pairwise and outcome-based recommendation
reads; neither applies the suggestion automatically. Recommendations never dispatch handlers,
bypass approvals, alter permissions or change model weights.

## Durable reconciliation

`TaskRuntime.reconcile_learning_events` processes a bounded page for one
owner. It requires a dedicated host-maintenance authorization callback that
returns exact `True`; exceptions fail closed. The callback is independent of
interactive task authorization. It processes terminal task events and feedback
events, records source-event IDs, and advances a per-owner compare-and-swap
cursor only after the page has been handled. If a ledger write raises, the
cursor is not advanced.

The following primitives are present:

- Owner-filtered durable workflow-event pagination.
- Per-owner SQLite replay cursors with compare-and-swap advancement.
- Experience and preference ledger source-event idempotency.
- Bounded `LearningReconciliationWorker` with an explicit owner-authorizer.
- Explicitly started `LearningReconciliationSupervisor` with bounded batches,
  retry backoff, health counters and graceful shutdown.
- SQLite `MaintenanceLease` with monotonically increasing fencing generation.
- Regression coverage for replay, idempotency, owner isolation, authorization,
  learning-store outage recovery, lease and supervisor lifecycle.

These are not yet an automatically running hosted service. The generic
launcher does not yet provide the complete trusted owner enumerator,
independent maintenance authorizer and exact shared erasure-fence composition
needed to activate the supervisor. The supervisor must remain disabled until
those dependencies and the ASGI startup/shutdown ownership are verified.

The SQLite lease is a single-host coordination primitive. It is not distributed
consensus and is not an atomic fence for writes to a separate learning
database. Do not treat it as multi-host high availability.

## Training boundary

No online foundation-model training, reward-model fitting, dataset export or
production-weight update occurs in this lifecycle. Ordinary conversation and
task use can improve future responses through explicit memory, retrieval,
consented structured signals, recommendation and evaluation without retraining
the foundation model.

A future training pipeline requires a separately reviewed export process,
provenance, privacy screening, retention/deletion propagation, immutable data
splits, reproducible runs, evaluation gates, human promotion approval, model
cards and rollback. Neither local-learning nor model-training consent alone
authorizes a model deployment.

## Production gates

1. Run the learning, task-runtime, workflow-store, worker, supervisor and lease
   suites on the exact proposed commit across the supported OS matrix.
2. Prove owner enumeration and both authorization gates using deployment-owned
   identity, not request data.
3. Prove the exact same runtime-owned owner-erasure fence is shared by every
   learning adapter and that active erasure fences stop reconciliation.
4. Integrate supervisor lifecycle only through trusted host startup/shutdown;
   keep it disabled in generic launcher construction.
5. Exercise restart, lease takeover, cancellation, ledger outage, cursor CAS
   conflict, consent-revocation races and cross-owner isolation.
6. Complete clean-install, upgrade, backup/restore, retention and account-
   erasure acceptance tests before production release.
