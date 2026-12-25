# Reservation-bound inference recovery audit

**Audit date:** 2026-12-22  
**Repository:** `trivenico/Yuki`  
**Audited main commit:** `a5e4189f46ec9f5854599accc40796a7fff49c85`

## Decision

Do not merge or cherry-pick PR #1087 or #1088 wholesale. Keep reservation-backed inference disabled until the lifecycle is reconciled against current `main`, its encryption contract, and the current worker lease APIs. This is a compatibility and confidentiality decision, not a rejection of the feature.

## Current mainline contracts

- `core/inference_jobs.py` stores encrypted input and result payloads when the production cipher is configured. Associated data binds the ciphertext to schema version, job ID, owner ID, and field name.
- Ciphertext metadata must be complete; inconsistent encrypted/plaintext state fails closed.
- Job claims are independently fenced by a hashed worker lease token and expiry. Expired running work is terminalized rather than automatically replayed.
- `automation/local_inference_worker.py` renews the job lease while a spawned provider operation is active. It currently does not renew a resource reservation in lockstep.
- `core/device_resource_reservations.py` has a separate SQLite ledger with owner/device/task/fencing-generation checks and an explicit lock-order contract: pairing/jobs database before reservation ledger.

## Legacy PR comparison

| Change | PR #1087 | PR #1088 |
|---|---:|---:|
| State | Open draft | Open draft |
| Commits ahead of main | 60 | 289 |
| Commits behind main | 854 | 854 |
| Changed files | 12 in branch comparison | 13 in branch comparison |
| Mainline compatibility | Requires selective port | Requires substantial reconciliation |

PR #1087 introduces reservation binding and basic lease fencing, but its branch is based on another legacy feature branch and is substantially behind current main.

PR #1088 adds a broad cross-database saga for reserve, renew, completion, cancellation, expiry, and device revocation. The PR patch for `core/inference_jobs.py` adds a plaintext `result_text` column to `inference_reservation_operations` and writes completion results into that journal. That conflicts with main's encrypted result-payload contract. Do not port this journal as-is. A recovery journal must store encrypted result material (with authenticated associated data and key metadata) or a carefully constrained non-secret reference to the already-encrypted job result; it must never introduce a second plaintext result copy.

The branch also contains valuable recovery patterns worth re-evaluating individually: durable intent before cross-database mutation, exact reservation owner/device/task/fence checks, bounded stale-operation reconciliation, idempotent cancellation, no automatic inference replay, and explicit lock ordering. These are design inputs, not evidence that the current mainline integration is complete.

## Required integration contract before enabling reservations

1. Define one current-mainline binding record for job ID, owner, device, task, reservation ID, and reservation fencing generation. Validate the full tuple on every worker transition.
2. Preserve encrypted job input/result storage. Any durable completion journal must not store plaintext prompts, results, device credentials, reservation secrets, or raw lease tokens.
3. Renew the worker lease and reservation under a single documented lock order. If either side loses its fence, reject the transition and do not publish provider output.
4. Journal cross-database intent before touching the second database. Reconciliation must be bounded, idempotent, crash-tested, and must never revive expired/released reservations or replay uncertain inference.
5. Make cancellation and device revocation invalidate the worker claim and release only the exact matching reservation generation.
6. Exercise concurrent claim, renew-vs-expire, cancel-vs-complete, revocation-vs-renew, crash-after-ledger-commit, restart recovery, cipher/key loss, and plaintext-residue regressions.
7. Keep the feature disabled until exact-head CI passes and the production runtime composition is proven. A fake ledger or in-process test adapter is not production isolation evidence.

## Latest exact-head CI snapshot

Workflow runs were queried for audited main commit `a5e4189` (push event):
- Successful: Workflow engine safety tests; Durable workflow store tests; Execution evidence staging tests; Phase 88 authorized read-only tools; Phase 82 capability contract gate; Phase 93 engineering workflow; Phase 85 specialist handler worker; Phase 91 specialist read-tool integration; Phase 92 approved workspace changes; Built-in authentication security tests; Phase 89 supervised worker recovery; Phase 84 specialist agent coordinator; Phase 83 unified task runtime; Phase 90 authorized task retries.
- Pending: Yuki quality gates; Dependency manifest audit.
- In progress: Native desktop packages.

This is a partial success snapshot, not a full-green CI result or production acceptance. No local test execution is claimed.

## Repository hygiene

No new PR was created. No existing PR was merged or closed. No branch was deleted or force-updated. The feature remains a follow-up integration task on `main`; old PRs remain untouched pending safe reconciliation.


## Additional branch scan

A parallel comparison of selected capability branches against the audited `main` found:

- `feat/main-provider-firewall-composition`: 898 commits ahead / 1,494 behind, with broad API/runtime/coordinator/browser changes. Too divergent for wholesale integration; compare individual security deltas against current provider and guarded-tool contracts.
- `feat/provider-platform-mainline`: 8 commits ahead / 1,495 behind, touching provider registry/runtime tests, `yuki.py`, and `yuki_providers.py`. Its small patch surface is worth a focused compatibility review, but the branch is stale and must not replace current mainline provider composition.
- `feat/evaluation-stack-mainline-integration`: 43 commits ahead / 1,497 behind, adding a persistent evaluation service, benchmark registry, API, and tests. Main already has an independent evaluation engine and benchmark catalog; compare those interfaces before selectively recovering any missing persistent evaluation evidence.
- `feat/hey-yuki-training-pipeline-mainline`: 17 commits ahead / 1,473 behind, adding wake-word asset-manifest validation and a training-validation workflow. Treat as a candidate for a separate narrow review; do not enable model training or import its workflow without validating current consent, provenance, artifact-registry, and supply-chain controls.

These branch counts are comparison snapshots, not proof that every commit is unique or useful. No branch was merged, pushed, rebased, or deleted.
