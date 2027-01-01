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

automation.task_runtime.TaskRuntime accepts optional experience_store and learning_consent(actor_id) dependencies. When both are supplied, terminal task outcomes may emit a minimal signal. Consent must return an exact two-boolean tuple:
1. allow_local_learning
2. allow_model_training

Both permissions are independent. Local learning must be explicitly enabled before a record is written. Model-training eligibility is marked only when the second permission is also true. Missing, malformed, or failing consent checks fail closed. Ledger write failures do not reverse an already committed task transition.

The canonical web launcher now composes one `OwnerLearningService` with the same durable `OwnerErasureFence` used by conversation and encrypted owner memory. It injects that service into `TaskRuntime` with the immutable owner ID from the persisted task row, and the authenticated runtime mounts `AuthenticatedLearningAPI` under `/v1/learning`. The API exposes owner-scoped consent status and explicit consent updates, structured feedback, preference feedback, summaries/insights and owner-scoped erasure. Consent remains off by default; mounting the service does not itself opt an owner in.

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