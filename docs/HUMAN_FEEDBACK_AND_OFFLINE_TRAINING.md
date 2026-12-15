# Human Feedback and Offline Preference Learning

## Current implementation

`learning.preference_store.PreferenceStore` records bounded pairwise choices
between strategy identifiers. It accepts no prompt, response, conversation,
file content, user identifier, or credential fields. Local learning requires
explicit consent. Eligibility for a future model-training export requires a
separate explicit consent flag.

The ledger is local, cross-process locked, atomically written, bounded to 5,000
records, rejects symlink/non-regular store paths, and exposes aggregate summaries
rather than raw records. `delete_all()` is the erasure primitive and must be
called by the consent-revocation workflow.

## What this does not do

This is not RLHF training, reward-model training, supervised fine-tuning,
preference optimization, or online model adaptation. It does not export data or
change model weights. A future training pipeline must independently implement
owner authorization, export review, retention/deletion propagation, dataset
provenance, PII/secret screening, train/validation separation, reproducible
experiments, model cards, evaluation gates, human approval, and rollback.

## Required production integration

1. Connect preference capture to authenticated owner consent and task outcome UI.
2. Invoke `delete_all()` on consent revocation and account/data deletion.
3. Add retention expiry and backup deletion propagation.
4. Add an explicit reviewed export job; never train directly from the live ledger.
5. Evaluate candidate models offline against immutable held-out suites before
   any deployment promotion.
6. Keep all training and model promotion actions behind human approval.


## Authenticated preference feedback API

The authenticated conversation API exposes:

- `GET /v1/learning/preferences` — aggregate-only preference counts for the
  authenticated owner.
- `POST /v1/learning/preferences` — explicit pairwise strategy feedback.
  The request requires exactly `task_type`, `preferred_strategy`,
  `rejected_strategy`, `criterion`, and `confirm: true`. Prompts, responses,
  arbitrary notes, files, and owner IDs are rejected. Owner identity comes only
  from the authenticated session. The API refuses writes until local-learning
  consent is enabled.
- Preference identifiers are validated against bounded allowlists by the
  preference ledger. A successful response confirms storage only; it does not
  trigger training or model changes.
