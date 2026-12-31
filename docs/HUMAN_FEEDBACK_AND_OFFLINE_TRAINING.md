# Human Feedback and Offline Preference Learning

## Implemented capabilities

Yuki has an owner-scoped learning foundation:

- `learning.preference_store.PreferenceStore` records bounded pairwise choices between strategy identifiers. It does not accept prompts, responses, conversation text, files, owner IDs, or credentials.
- `learning.service.OwnerLearningService` composes local-learning consent, separate model-training eligibility, structured experience, preference summaries, and improvement proposals.
- The preference ledger is locally stored, cross-process locked, atomically written, bounded, and designed to expose aggregate summaries rather than raw records.
- `api.learning.AuthenticatedLearningAPI` derives the owner from the authenticated session and exposes:
  - `GET/PUT /v1/learning/consent` for explicit local-learning and model-training consent.
  - `POST /v1/learning/feedback` for bounded, idempotent task feedback tied to the consent epoch.
  - `GET/POST /v1/learning/preferences` for aggregate preference summaries and explicitly confirmed pairwise feedback.
  - `GET /v1/learning/insights` for owner-scoped insights.
  - `GET /v1/learning/proposals` and `POST /v1/learning/proposals/generate` for recommendation-only improvement proposals.
  - `DELETE /v1/learning` with the exact body `{"confirm": true}` to erase only the authenticated account owner learning signals and revoke learning consent. The response explicitly reports `account_erasure: false`.

Preference feedback is data for evaluation and adaptation of strategy selection; it does not itself train a model or change model weights. Proposal generation is recommendation-only and does not apply changes automatically.

## Consent and training boundaries

Local adaptation consent and model-training eligibility are separate. Model-training eligibility is not permission to export data, train a model, or deploy updated weights. No online model-weight updates are performed by this learning subsystem.

A future offline training pipeline must separately implement authenticated export authorization, explicit reviewed export, retention and deletion propagation, dataset provenance, PII/secret screening, train/validation separation, reproducible experiments, model cards, immutable evaluation suites, promotion gates, human approval, and rollback.

## Known lifecycle gaps

The authenticated learning-erasure endpoint coordinates with the service owner-scoped cleanup and consent revocation. Its response covers only learning signals; it is not a complete account-erasure workflow. Crash recovery and durable audit across the wider account lifecycle still require acceptance testing.

Account deletion, conversation/memory/credential erasure coordination, retention expiry, backup deletion propagation, and restore-time deletion enforcement are not established by this endpoint. Do not describe learning-data deletion as complete account-wide erasure.

## Production acceptance

1. Verify the authenticated learning-data deletion operation under the owner-erasure fence, with durable audit and crash-recovery tests.
2. Prove consent revocation and deletion remain safe across crashes and concurrent feedback writes.
3. Add retention expiry and deletion propagation to backups and restored copies.
4. Keep model export and training disabled until separate authorization, provenance, privacy review, reproducible offline evaluation, human approval, and rollback are implemented.
5. Measure learning benefit against a no-feedback baseline, including transfer, calibration, regressions, reproducibility, and owner-isolation tests.
6. Keep skill/code self-improvement proposal-only until an authenticated owner approves the exact proposal digest and scope; test and deployment approvals remain separate.
