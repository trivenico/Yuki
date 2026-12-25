# Authenticated learning API

The private web launcher composes an owner-scoped `OwnerLearningService` under
its private profile root and mounts `AuthenticatedLearningAPI` around the
conversation API. Every learning route resolves the owner from the authenticated
session; request bodies cannot supply or override owner identity.

Routes:

- `GET /v1/learning/consent`: inspect the session owner's consent flags.
- `PUT /v1/learning/consent`: explicitly set local-learning and separate
  model-training consent; `confirm: true` is required.
- `POST /v1/learning/feedback`: record bounded task-family, 1–5 rating, correction flag and optional bounded source-event ID.
  Replayed source-event IDs are idempotent and conflicting replays are rejected.
  It accepts no free text or caller-selected outcome.
- `GET /v1/learning/preferences`: inspect owner-scoped pairwise strategy signals.
- `POST /v1/learning/preferences`: record an explicitly confirmed pairwise
  strategy preference.
- `GET /v1/learning/insights`: retrieve deterministic advisory summaries.
- `GET /v1/learning/recommendations/{task_type}`: retrieve an evidence-thresholded
  recommendation. Recommendations are not auto-applied.

Consent defaults off. Model-training consent is separate and does not start
training. Revoking local-learning consent uses the existing service lifecycle
lock and erases that owner's learning ledgers. All API responses are marked
`no-store`; request sizes and identifiers are bounded.

This API does not yet provide a browser feedback UI, a distributed reconciliation
scheduler, a dataset export pipeline, or any foundation-model weight updates.
Those remain separately reviewed capabilities.
