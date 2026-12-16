# Yuki Learning Lifecycle

## Runtime composition

The local worker runtime composes `OwnerLearningService` with the durable task
runtime. Completed and failed specialist tasks report only their outcome and
owner scope after the durable workflow transition commits. Learning failures
are isolated from task completion: a ledger error cannot reverse or misreport
a completed task.

The service joins the existing `LearningConsentStore`, owner-scoped `ExperienceStore`,
and owner-scoped pairwise `PreferenceStore`. Consent defaults off. It stores no prompt,
response, conversation transcript, task artifact, or credential.

## Consent and deletion

- Local-learning consent is explicit and owner-scoped.
- Model-training consent is a separate opt-in and cannot be enabled without
  local-learning consent.
- Revoking either consent scope erases that owner's experience and preference ledgers. Consent is
  persisted as revoked before deletion, so new writes are denied even if
  deletion subsequently fails and requires operator remediation.
- `python main.py learning status` returns aggregate counts for the local operator.
- `python main.py learning enable` enables local task-outcome learning only.
- `python main.py learning training-enable` is a separate opt-in for future reviewed offline training eligibility.
- `python main.py learning training-disable` or `disable` revokes consent and erases existing records.
- `learning delete` is a separate destructive operation requiring confirmation.

## Evidence-based strategy adaptation

The owner-scoped learning service can record bounded task-family, strategy-ID,
and outcome signals after a task has committed. With local-learning consent,
`strategy_recommendation()` computes aggregate success/partial/failure
rates and returns an advisory choice only after a configurable minimum sample
count (default 5). It never dispatches or applies the strategy, changes task
permissions, stores task content, or modifies model weights. Recommendations
are owner-isolated and disappear when consent is revoked and the ledgers are
erased. Task submission can now attach a bounded task-family and strategy ID to the
immutable `task.created` event. Completion/failure records that label only
after the durable task transition commits; the task payload, prompt, result and
artifacts are never copied into the learning ledger. Reusing an idempotency key
with conflicting learning labels is rejected. Existing tasks without explicit
labels continue to record only the generic `task_runtime_v1` signal.

## Training boundary

This runtime does not train models, export datasets, fit reward models, or
modify production weights. Training eligibility is a consent label only.
Any future offline training workflow must add reviewed export, provenance,
PII/secret screening, retention and deletion propagation, immutable train/test
splits, reproducible runs, evaluation gates, human promotion approval, model
cards, and rollback.

## Current limitations

The current specialist task outcome integration categorizes outcomes under
`workflow` and `task_runtime_v1`; task-family and strategy attribution should be
added only when a trusted, bounded task contract supplies those identifiers.
Hosted API learning integration remains a separate authenticated-owner
composition task. Local CLI consent currently applies to the local operator
scope only. Preference comparisons are available through the owner-scoped
service API but are not yet collected by a chat feedback UI.
