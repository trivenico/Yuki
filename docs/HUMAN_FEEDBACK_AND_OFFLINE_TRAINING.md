# Human Feedback and Offline Preference Learning

## Purpose

Yuki can adapt its recommendations from explicit, content-free feedback without
continually retraining a foundation model. The current implementation is a
local learning and evaluation ledger, not online model training.

## Captured signals

- Task outcome: bounded task-family, outcome and strategy identifiers.
- Human rating: integer rating from 1 to 5 and an optional correction flag.
- Pairwise preference: preferred and rejected strategy identifiers plus a
  bounded comparison criterion.
- Stable source-event IDs: retries of the same event are idempotent; reuse of
  an ID for different signal content is rejected.

The learning stores do not accept prompts, responses, conversation transcripts,
files, task artifacts, credentials or arbitrary free-text comments. APIs derive
the owner from the authenticated session, never from a caller-supplied owner ID.

## Consent model

- Local learning is disabled by default and requires explicit owner consent.
- Model-training/export eligibility is a separate opt-in and cannot be enabled
  unless local learning is enabled.
- Revoking either previously enabled consent scope revokes consent before
  attempting to delete that owner's experience and preference ledgers.
- Deletion of collected learning signals is separately available through the
  authenticated learning deletion endpoint and requires explicit confirmation.
- Account erasure is a distinct lifecycle and must include all other stores,
  backups and external providers; deleting these two ledgers alone is not
  account-wide erasure.

## Authenticated API

- `GET /v1/learning/consent`: current consent for the authenticated owner.
- `PUT /v1/learning/consent`: explicitly set consent using the exact request
  shape and `confirm: true`.
- `POST /v1/learning/feedback`: submit a bounded task-family outcome and
  rating. Ratings 4–5 map to success, 3 to partial and 1–2 to failure. An
  optional source-event ID makes retries idempotent.
- `GET /v1/learning/preferences`: aggregate-only preference summary.
- `POST /v1/learning/preferences`: record a pairwise strategy comparison.
  Requires `confirm: true`, local-learning consent and bounded strategy IDs.
- `GET /v1/learning/recommendations/{task_type}`: aggregate, recommendation-
  only pairwise-preference suggestion.
- `GET /v1/learning/strategy-recommendations/{task_type}`: outcome-based
  strategy ranking from consented task-family/strategy signals. Both endpoints
  are advisory only; neither dispatches a strategy or changes task permissions.
- `GET /v1/learning/summary` and `GET /v1/learning/insights`: owner-scoped
  aggregate experience summaries.
- `DELETE /v1/learning`: delete the authenticated owner's collected learning
  signals after explicit confirmation.

The generic feedback API is not proof that a task completed. For feedback tied
to a durable specialist task, use the owner-authorized TaskRuntime
`submit_feedback` method: it accepts feedback only for a succeeded or failed
task, appends one atomic `task.feedback` event, and rejects duplicates.

## Replay and recovery

Task completion, failure and terminal-task feedback are persisted in the
workflow event journal. A best-effort learning-ledger write follows the durable
task transition. If that write fails, the event remains the recovery source.
The bounded reconciliation worker pages events for one owner at a time, uses a
durable compare-and-swap cursor, and relies on source-event idempotency to make
retries safe. Reconciliation requires a separate trusted host-maintenance
authorization callback; normal task permissions do not grant it.

The worker and supervisor are explicit opt-in primitives. They are not started
by import or generic launcher construction. Production activation still
requires trusted owner enumeration, independent authorization, exact shared
owner-erasure fence identity, host lifecycle ownership and operator-visible
health. The SQLite lease is single-host coordination, not distributed
consensus or a cross-database atomic fence.

## What this does not do

This implementation is not RLHF, reward-model training, supervised fine-tuning,
preference optimization, online learning of model weights or an AGI/ASI system.
The model's weights do not change as a result of ordinary conversations or
task feedback. Learning means consented storage, retrieval, aggregate analysis,
recommendation and measured evaluation.

Any future offline training/export pipeline must be separately designed and
reviewed. It needs owner authorization, export review, data provenance, PII and
secret screening, retention and deletion propagation, immutable train/test
splits, reproducible experiments, held-out evaluations, model cards, human
promotion approval, rollback and a security review. A consent flag is not
permission to bypass those controls.
