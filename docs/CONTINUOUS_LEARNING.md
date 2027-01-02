# Yuki continuous learning: current contract and production path

## Purpose

Yuki can improve its task selection and strategy recommendations from evaluated outcomes without silently retraining its foundation model. The current implementation is a privacy-minimizing experience ledger plus an optional TaskRuntime integration. It is not AGI/ASI, online model training, or autonomous policy modification.

## Current implementation

### Experience ledger

learning.experience_store.ExperienceStore stores structured task signals, not conversation transcripts. A record contains only:
- task category;
- outcome (success, partial, failure, or user_corrected);
- bounded strategy identifier;
- optional 1–5 user rating;
- explicit model-training eligibility flag;
- timestamp; and
- optional source event ID for idempotent ingestion.

The store currently enforces a 10,000-record limit and a 5 MB serialized-file limit. It validates the schema, migrates supported schema-v1 records to v2 in memory, rejects duplicate source event IDs, rejects symlinks and hard-linked/non-regular files, and uses Yuki's cross-process file lock and atomic JSON writer. On POSIX it checks file ownership and applies private file permissions. Platform-specific profile-directory/ACL protections still need independent Windows acceptance evidence.

The store exposes aggregate summaries and per-task-category strategy performance. The latter uses a conservative heuristic score with an uncertainty penalty; it is a ranking signal, not a calibrated statistical confidence interval and never grants tool permissions.

### Task outcome integration

`automation.task_runtime.TaskRuntime` uses the newer owner-scoped `learning_service` and trusted `learning_owner_resolver` dependencies. The host resolves the learning owner from the immutable owner ID on the persisted workflow row; the worker/service actor completing a task is never treated as the data owner. Before a terminal transition, the runtime snapshots the owner's consent epoch and local-learning eligibility. After the authoritative task transition commits, it records a minimal success/failure signal using a stable source event ID and the captured consent epoch. The learning service rejects stale consent epochs, so a concurrent revocation cannot authorize a later write. Missing service/resolver, unresolved owner, disabled consent, malformed consent state or ledger failure all fail closed; a learning failure never reverses the committed task result.

The canonical web launcher composes one `OwnerLearningService` with the same durable `OwnerErasureFence` used by conversation and encrypted owner memory. It injects the service into `TaskRuntime` and mounts `AuthenticatedLearningAPI` under `/v1/learning`. The API exposes owner-scoped consent status and explicit consent updates, structured feedback, preference feedback, summaries/insights and owner-scoped erasure. Consent remains off by default; mounting the service does not itself opt an owner in. Training consent is stored separately from local-learning consent and is never inferred from task success.

Terminal task outcomes are recorded after the authoritative task transition as a best-effort side effect, fenced to the consent epoch observed before the transition. The authorized reconciliation path can replay durable task events idempotently when configured and explicitly invoked; this is not a transactional outbox spanning the task database and learning ledger. Learning-store failures never reverse the task result. The current desktop/CLI user-facing consent settings experience and a guaranteed cross-store delivery protocol remain production work.

Do not accept consent flags, owner IDs or service actor identities from untrusted clients. The API derives owner identity from the authenticated session; task learning derives it from the immutable owner recorded in the durable task row.

## Data and safety rules

- Do not copy prompts, responses, conversation transcripts, files, artifacts, credentials, or sensitive personal data into the experience ledger.
- Do not infer consent from usage, silence, successful task completion, or provider configuration.
- Local adaptation consent is not model-training consent.
- A training-eligible marker is not a training dataset and does not authorize a training run.
- Model-generated lessons and strategies are untrusted proposals. They cannot grant permissions, change security policy, add tools, or approve their own deployment.
- Keep user data owner-scoped, exportable and deletable. Preserve an auditable consent history when wiring a settings UI.
- A learning-store failure must never falsify or roll back the authoritative task result.

## Production completion work

1. Add explicit owner-facing settings for local adaptation and model-training consent, including current status, scope, revocation and deletion.
2. Compose the ledger through the canonical runtime only after a trusted, owner-scoped consent provider exists; keep the default off.
3. Add cross-platform tests for private storage, ACLs, symlink/hard-link races, crash-safe atomic writes, concurrent writers, schema migration and deletion.
4. Add a durable outbox/reconciliation contract if task outcome recording must be guaranteed across process crashes. The current best-effort hook deliberately does not promise transactional delivery across the task database and JSON ledger.
5. Build evaluated, human-reviewable strategy proposals with provenance, minimum sample sizes, held-out regression suites, rollback and explicit activation. Never let a strategy score self-authorize.
6. Treat fine-tuning as a separate opt-in pipeline with provenance, licensing, redaction, privacy review, leakage-resistant splits, resource quotas, cancellation, candidate isolation and owner-approved promotion.

## Honest capability boundary

Everyday use can improve retrieval, preference handling and evidence-based strategy selection when the user explicitly opts in and the host safely records outcomes. It does not automatically update foundation-model weights. Faster execution should come from measured profiling and suitable native acceleration (for example Rust, CUDA, Triton or JAX) only where a real bottleneck and supported hardware justify the added maintenance cost.

AGI and ASI remain research ambitions, not current Yuki capabilities or delivery guarantees. Production readiness requires passing the repository's exact-commit CI matrix, security review, operational recovery tests and supported-platform release checks.

## Historical PR reconciliation — 2 January 2027

PR #1388 proposes an earlier `TaskRuntime(experience_store=..., learning_consent=...)` callback and writes directly to `ExperienceStore`. It is based on `learning/opt-in-experience-ledger-v1`, not canonical main, and its changed `automation/task_runtime.py` constructor does not preserve the current `learning_service`, `learning_owner_resolver`, worker service actor, approval-session validation or consent-epoch contract. The current mainline also has owner-scoped consent and erasure APIs and a shared `OwnerErasureFence`. Do not merge or port PR #1388 wholesale: doing so would regress the newer owner/worker identity separation and consent-revocation fencing. The useful minimal-signal and fail-closed ideas are already represented by the current implementation and tests. Reconcile any genuinely new tests or documentation individually against current main.

PR #1388 currently compares as diverged from canonical main (9 commits ahead, 2,843 behind at the reviewed base). GitHub reports it mergeable, but that flag does not resolve its semantic API incompatibility. No PR was merged or created in this review.
