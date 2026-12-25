# Mainline capability reconciliation — 25 December 2026

**Repository:** `trivenico/Yuki`  
**Reviewed main:** `92145682a8ddb0a522ceb02e453cbb5846034e66`  
**Scope:** learning capability recovery, inference admission, legacy PRs, branch inventory and CI evidence.

## Findings

### Learning and feedback

- The deterministic learning capability described by draft PR #1389 is already present on `main`: `learning/insight_engine.py`, aggregate task-type counts in `learning/experience_store.py`, and `tests/test_learning_insight_engine.py`.
- The implementation accepts only explicitly content-free aggregate summaries, validates bounded and internally consistent counts, excludes partial outcomes from the failure-rate denominator, applies minimum-sample thresholds, and returns deterministic advisory recommendations.
- The PR's changed-file list maps to the current mainline learning files and tests. Do not duplicate or wholesale merge #1389.
- PR #1595 is a separate owner-preference learning integration with 186 commits and 41 changed files. It remains an open draft based on a historical integration branch; its full change set is not a safe direct merge. Review preference-ledger, consent, erasure and API slices independently against current main.
- Learning is not automatic foundation-model weight training. Keep local learning consent separate from model-training consent; proposals remain advisory unless a separately authorized and evaluated lifecycle is implemented.

### Inference admission

- `POST /v1/inference/jobs` remains intentionally fail-closed with HTTP 503 `reservation_bound_admission_unavailable` when production reservation enforcement is configured.
- Existing claim fencing, encrypted reservation-operation journal, cancellation release intent and device-revocation reconciliation must remain intact.
- The missing component is the distinct owner-authorized pre-claim admission coordinator, including trusted server-side resource policy, durable encrypted reserve intent/outcome, stable idempotency, exact reservation-generation binding and crash recovery across separate SQLite stores.
- Do not use PR #1088 as a wholesale merge source; its old API/journal contracts diverge from main.

### Other historical PRs reviewed

- #1376 (Knowledge Core): 77-commit draft integration on a historical base; review capability slices and security contracts rather than importing the full branch.
- #1389 (learning insight engine): capability already present in mainline; no duplicate integration needed.
- #1595 (owner preference learning): potentially useful, but 186 commits / 41 files and historical base make wholesale integration unsafe.
- #1610 (request-bound cloud consent): potentially important security work, but it is an open draft based on a non-main integration branch; keep cloud dispatch gated until the complete request-bound consent contract is integrated and verified.
- #1606 (owner erasure/conversation integration): extremely broad draft (1,064 commits / 272 files); not a safe wholesale merge.
- #1583 (approved specialist activation): isolated capability worth checking against current local Brain composition before any selective recovery.
- #1577 (canonical launcher/Brain composition): not a direct merge because it is a divergent integration branch; current `main.py` already dispatches CLI, desktop and web lazily.

No PR was created, merged, closed, retargeted or otherwise modified. No side branch was changed or deleted.

### Branch inventory

Four paginated branch-search pages were inspected (up to 400 branch entries; the fourth page still returned a continuation cursor). The inventory contains many potentially useful families: worker isolation, durable task journals, hybrid memory retrieval, local inference, specialist authorization, learning/evaluation, evolution governance, desktop and provider integration. This is a sampled paginated inventory, not a claim that every branch was inspected or that branch contents are production-ready.

### Entry point

`main.py` remains a lightweight lazy dispatcher. Keep domain logic in its modules and application composition in runtime/launcher modules. Turning `main.py` into a monolith would weaken import safety and make the application harder to operate.

### CI evidence

For exact main head `92145682a8ddb0a522ceb02e453cbb5846034e66`, the push workflow query returned 17 runs: 3 pending and 14 queued. The combined commit status had no entries. No completed pass was observed and no local tests were run in this audit. Do not claim CI or production readiness.

## Next engineering sequence

1. Build the owner-authorized pre-claim inference reservation coordinator with crash-boundary fault injection; keep admission disabled until verified.
2. Recover the owner-preference learning capability from #1595 in narrow, testable slices, with consent revocation and owner erasure reviewed together.
3. Compare #1583 specialist activation against current Brain runtime composition and tests; preserve default-deny activation.
4. Reconcile request-bound cloud consent and owner erasure from #1610/#1606 only after rebasing each capability against current main and testing every provider/API boundary.
5. Build real spawn-based worker isolation and authenticated IPC; thread-backed adapters are not production process isolation.
6. Run exact-head CI and supported-platform acceptance before enabling release-gated APIs.

AGI/ASI remains a research aspiration, not a demonstrated property of Yuki. Track measurable task success, memory/retrieval quality, calibration, planning reliability, latency, robustness and safe tool-use outcomes. Add CUDA, Triton, Rust, C++, JAX, Mojo/MAX or TypeScript where a concrete workload and benchmark justify the complexity.
