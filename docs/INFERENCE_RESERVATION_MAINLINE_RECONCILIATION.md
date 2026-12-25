# Inference reservation recovery: mainline reconciliation

**Audit date:** 2026-12-22  
**Canonical target:** `main`  
**Status:** implementation remains gated; no reservation-backed inference dispatch is enabled by this note.

## Verified mainline contracts

- `core/inference_jobs.py` stores inference input/result using the authenticated encrypted-payload contract. Associated data binds version, job ID, owner ID, and field name. Legacy plaintext migration is part of the current service.
- `core/inference_runtime.py` constructs the encrypted job service with the OS-keyring-backed key provider. Key initialization is an explicit operator action.
- The current job service and pairing authority share one SQLite database. The resource reservation ledger is a separate SQLite database; there is no distributed transaction.
- Job lease expiry is terminal and uncertain provider work is not automatically replayed.
- The current local worker renews the inference-job lease; it does not yet renew a reservation in lockstep.
- The current launcher does not inject one shared reservation service into the encrypted inference-job factory.

## Historical stack audit

The reservation work is valuable, but the old branches are not safe to merge wholesale:

- `feat/inference-job-reservation-binding-20261121` is a dependent branch with a non-main base and is substantially behind/diverged from current main.
- `feat/inference-reservation-lease-fencing-20261121` is also a dependent, diverged branch.
- `fix/inference-cancel-releases-reservation-20261121` is the head of draft PR #1088, whose base is `feat/inference-job-reservation-binding-20261121`, not `main`.
- The audited #1088 branch version of `core/inference_jobs.py` contains the reservation operation journal and recovery logic, but it does **not** contain main's authenticated-encryption/AAD storage contract. Replacing the mainline file with that version would regress confidentiality and migration guarantees.
- The #1088 branch also carries dependent changes to pairing, reservation ledger, API, and tests. Cherry-picking the whole stack without reconciling current main would risk losing intervening security fixes.

This is a source-recovery target, not a merge recommendation. Keep #1087/#1088 open and draft until a main-based integration preserves both contracts and exact-head CI passes.

## Required integration sequence

1. Port the durable operation-journal schema and state machine into the current encrypted `InferenceJobService` without replacing its payload encryption, AAD, migration, or public-field allowlist.
2. Persist reserve/bind/cancel/complete/renew/expiry/revocation intent in the pairing/jobs database before mutating the separate reservation ledger. Never journal raw reservation secrets, device credentials, or lease tokens.
3. Preserve one lock order everywhere: pairing/jobs database write transaction, then reservation-ledger transaction. Do not claim cross-database atomicity.
4. Bind every job transition to the exact owner, device, job/task, reservation ID, and fencing generation. A mismatch must fail closed and must not release a newer or unrelated reservation.
5. Reconcile stale operations idempotently at startup before accepting worker traffic and in bounded authenticated worker-poll batches. A deferred or failed critical revocation recovery must keep dispatch closed.
6. Renew job and reservation leases under the same fenced operation; if either side loses its race, do not report a successful renewal.
7. Journal terminal completion before reservation release. Recover the exact terminal result only after validating the original lease-token hash and full reservation/fence tuple.
8. Device revocation must invalidate jobs and reservations with durable recovery. Expired or uncertain provider calls remain terminal and are never replayed automatically.
9. Wire one exact reservation-service instance through launcher, encrypted runtime factory, API, device-agent revocation, and local worker.
10. Add crash-boundary, concurrency, revocation, mismatch, encryption-regression, and cross-platform tests. Run exact-head CI plus clean-install/security acceptance before enabling dispatch.

## Explicit non-goals

- No wholesale merge of #1087/#1088 or any divergent branch.
- No remote inference dispatch, automatic retry, or deployment enablement from this work.
- No replacement of the encrypted inference payload contract.
- No claim of production readiness until the acceptance gates above pass.


## 22 December integration-stack re-audit

The current conversation-erasure integration stack (draft PR #1606, head `96eacbaa6c8d3a213689472cc05d0b3edcfd6700`) now contains substantially more reservation work than the earlier #1088-only audit:

- Authenticated device heartbeat and monotonic sequence handling, durable capacity outbox, bounded restart reconciliation, and explicit ASGI lifecycle schedulers.
- Reservation-backed inference API intake, local launcher composition, and exact shared-service checks across pairing, device agent, and reservation ledger.
- A reservation operation journal/reconciler and cancellation handling adapted to the encrypted inference job model.
- Cross-platform regression workflows covering device revocation, capacity publication, and reservation recovery.

This is useful source material, but the exact comparison against current `main` is **diverged: 2,756 commits ahead and 572 behind**. It spans hundreds of paths, including core authorization, API runtime, provider routing, migrations, task runtime, conversation storage, and tests. GitHub's compare result therefore does not establish that its files are independently compatible with current main. Do not merge PR #1606 or its ancestors as a unit, and do not treat the branch's workflow results as evidence for main.

### Safe recovery order

1. Re-compare the branch's exact latest head against the current main SHA before each recovery batch; the PR's base branch is not main.
2. Recover the reservation operation journal and reconciler first, as a focused change to the encrypted mainline `InferenceJobService`. Preserve AES-GCM/key-provider composition, AAD, legacy migration, lease-token hashing, public allowlists, and the existing no-replay rule.
3. Bring over reservation-backed API intake only after the journal state machine and exact shared-service identity are in main. Keep remote dispatch disabled until then.
4. Review heartbeat/capacity-outbox code independently, retaining monotonic replay protection, authenticated device ownership, revocation fencing, and the established pairing/jobs DB → agent DB → reservation ledger lock order.
5. Wire local launcher schedulers only after lifecycle shutdown, restart recovery, and fail-closed behavior are tested on main. Construction must remain inert; production startup must be explicit and observable.
6. Run focused tests plus the full exact-main CI matrix after every integration batch. Do not infer main readiness from a passing workflow on the divergent stack.

The stack also contains cloud-consent, owner-erasure, storage-routing/health, specialist deployment, and learning changes. These remain separate security reviews; none should be activated merely because the reservation branch contains them. In particular, cloud inference must remain fail-closed until trusted owner approval, audited authorization, provider-destination binding, and end-to-end tests are composed on main.

### Mainline guardrail

The canonical `main.py` remains a lazy dispatcher. Runtime construction belongs in typed application/runtime modules; do not turn the entrypoint into a monolith. No PR was merged or created as part of this re-audit.


## 22 December focused mainline correction — reservation expiry retry

A focused audit of open issue #575 found that the core lost-response recovery contract was already implemented on `main`:

- `reserve()` requires a caller-provided high-entropy reservation secret and stores only its SHA-256 hash.
- A retry with the same owner, idempotency key, device/task/resource tuple, and secret returns the original active reservation ID and fencing token.
- Changed request parameters or a different secret are rejected.
- `tests/test_device_resource_reservations.py` already covers same-handle recovery, wrong-secret rejection, and secret non-persistence.

The audit found one remaining terminal-state bug: `_reserve_for_active_device()` marked elapsed rows expired and then raised `StaleReservation` inside the SQLite transaction context. The context manager rolled back on that exception, restoring the elapsed reservation to `active` and potentially leaving capacity accounting inconsistent.

Mainline correction:
- Commit `36bbdc6183aadc45fa35ffdb9d459f67010550f7` explicitly persists the expired state before returning the stale-reservation error.
- Commit `d7756241e295a346943f4587648e65126f0d4ffa` adds a regression test that retries an expired idempotency key and verifies the ledger row remains terminal.
- Exact-head CI for the test commit must complete before issue #575 is closed. No local test pass is claimed here.

This is a focused mainline fix; it does not complete the separate inference-job reservation saga in #1087/#1088. Those branches remain unsafe to merge wholesale because their job-service lineage does not preserve the current encrypted payload/AAD contract.


## 22 December updated PR #1088 diff review — encrypted completion journal blocker

A fresh review of the current draft PR #1088 diff confirms that it has materially advanced beyond the earlier reservation-binding prototype. It now includes a durable reservation-operation journal, cancellation and completion intents, bounded reconciliation, reservation-fenced completion/release, owner-facing reservation intake, and revocation coordination. This is valuable recovery source material, but it is still not safe to port as-is.

**Blocking confidentiality regression:** the proposed `inference_reservation_operations` schema adds a plaintext `result_text TEXT` column. The proposed `complete_job()` path inserts the raw provider result into that journal before the ledger transition, and the reconciler later reads that plaintext field to finish the job. Current `main` deliberately stores inference inputs/results through the authenticated payload cipher (`input_key_id`/`input_ciphertext`, `result_key_id`/`result_ciphertext`) with job/owner/field AAD. The journal would therefore become a second, unencrypted copy of potentially private conversation output. The fact that the final `inference_jobs.result_text` is encrypted does not protect the journal copy.

**Required safe port changes before recovery:**
- Store completion payloads in the journal only as authenticated ciphertext plus key ID; bind AAD to immutable operation ID, owner ID, job ID, and the `completion_result` field (or use an equally strict domain-separated scheme).
- Do not add a plaintext fallback for new journal records. Define explicit handling for any already-written plaintext rows if this draft has been run against persistent data.
- Ensure the reconciler decrypts only after validating the exact operation/job/owner/reservation/fencing tuple and never emits payloads into logs or public serialization.
- Add tests that inspect both `inference_jobs` and `inference_reservation_operations` at rest and prove the known result string is absent, plus tampered ciphertext/AAD and missing-key failure tests.
- Preserve current key-provider startup failure behavior, legacy payload migration, lease-token hashing, and no-automatic-replay semantics.

The PR's operation journal remains a strong candidate for selective recovery, but this plaintext journal field is a release-blocking issue. No part of the draft has been copied to `main` in this step.


## 22 December current-main follow-up — worker lease heartbeat and exact-head CI

Current main has advanced beyond the earlier checkpoint. The latest observed main commit is `27061bca5ab7d75c962e2c2040d0b738719021df` (`test(inference): cover lease renewal during provider readiness`), following `d887e13718f9156eb0a88e50d4dc97a9413a8a61` (`fix(inference): renew job lease during provider readiness checks`).

- `automation/local_inference_worker.py` now uses the same bounded heartbeat lifecycle for provider availability checks and generation. Renewal is bound to the exact job ID and lease token; loss of renewal or deadline expiry prevents generation/result publication.
- Regression coverage includes slow provider readiness successfully renewing the exact claim, and renewal loss preventing generation. The latter intentionally leaves uncertain work running until its lease expires; it is not automatically replayed.
- The worker currently renews the inference-job lease only. It does **not** renew a device-resource reservation lease in lockstep because the encrypted mainline job service still has no reservation binding/journal. Do not enable reservation-backed dispatch until the dual-fence saga and synchronized heartbeat are integrated.
- Exact-head push CI snapshot for `27061bca5ab7d75c962e2c2040d0b738719021df`: 17 workflow runs; 15 successful, 1 pending, 1 in progress. This is not a complete CI pass. Recheck after the remaining runs finish.
- The latest PR #1088 review also confirms a plaintext `result_text TEXT` field in its proposed reservation-operation journal. This remains a release-blocking confidentiality regression against main's authenticated encrypted payload storage. Require ciphertext + key ID with operation/owner/job/field-bound AAD, tamper/missing-key tests, and explicit legacy-row handling before any journal port.
- No PR was merged, closed, or created. No branch was deleted. Reservation-backed remote dispatch remains disabled.


## 22 December deadline acceptance gap — synchronous provider calls

A further source/test audit of issue #562 found an important distinction that must remain explicit in the release gate:

- The worker computes a monotonic deadline for each provider readiness/generation phase and checks it after the synchronous operation returns.
- The heartbeat stops renewing once that deadline is observed, and any late result is rejected.
- However, `OllamaProvider.is_available()` and `generate_chat()` perform synchronous urllib operations. A socket read that continues receiving data, or a provider call that otherwise never returns, can keep `run_once()` blocked beyond the intended wall-clock deadline. The post-return monotonic check cannot interrupt a blocked synchronous call.
- Current tests cover slow operations that eventually return, successful lease renewal, renewal loss, wrong-claim responses, and result rejection. They do not establish a hard upper bound for a continuously active/trickling response or a permanently blocked provider.
- Do not claim issue #562 fully resolved or close it based only on the current heartbeat tests. The remaining implementation choice must provide a genuinely enforceable transport deadline/cancellation boundary without unbounded worker threads or unsafe thread termination. A bounded process/transport isolation design needs explicit lifecycle, resource caps, termination and cleanup tests before adoption.
- Keep the existing no-auto-replay rule: if a provider operation becomes uncertain, its late result must never be committed under a lost/expired claim.


## 22 December current-main composition and branch re-audit

At the time this section was written, `main` was `b416fe193ab6b91820dcc92a5a2321aa2c86f616`; the current follow-up checkpoint is recorded below. The canonical `main.py` remains a lazy dispatcher for desktop, web/API, CLI, and the integrated terminal; runtime composition stays in domain/runtime modules.

### Runtime wiring gap confirmed on main

A source-level audit of `api/launcher.py`, `core/inference_runtime.py`, and `core/inference_jobs.py` confirms that the launcher constructs a `DeviceResourceReservationService` and injects it into `DeviceAgentService`, but calls `build_inference_job_service()` without that service. The factory currently accepts only the pairing service, lease duration, and owner job limit; `InferenceJobService` has no reservation binding/operation-journal contract. Therefore the launcher does not yet establish one shared reservation service across jobs, API, device-agent revocation, and worker execution. This is consistent with the reservation dispatch gate above; do not enable reservation-backed dispatch or infer that constructing the ledger completes integration.

### Exact-head CI snapshot

A fresh push-event query for `b416fe193ab6b91820dcc92a5a2321aa2c86f616` returned 17 workflow runs: 15 completed successfully, 1 pending, and 1 in progress at query time. This is not a completed CI pass. Re-query the exact SHA before any release or issue closure.

### PR/branch recovery audit

- PR #1088 remains draft and targets `feat/inference-job-reservation-binding-20261121`, not `main`; its branch is dependent on a divergent reservation stack. Its journal design is useful source material, but its plaintext completion-result journal field remains a confidentiality blocker against main's encrypted payload/AAD contract.
- PR #1606 remains draft and targets `fix/knowledge-runtime-protocol-contracts-dec19`, not `main`. Its large integration stack must be mined by independently reviewed components, not merged wholesale.
- PR #1498 remains draft and targets `cli/brain-command-surface`, not `main`; treat it as dependent runtime-composition source, not a direct mainline merge.
- PR #1537 remains draft and targets `integration/host-worker-process-manager`, not `main`; its worker deployment composition depends on a prior worker-process stack.
- PR #1513 is draft and directly targets `main`, but its branch is not merge-ready (GitHub reports mergeable=false). Review its bounded execution-spec additions against current task-runtime contracts and resolve conflicts selectively before any recovery.
- PRs #1512/#1519 and #1577/#1583 also target intermediate branches. Their approval and Brain integration capabilities must be recovered in dependency order, preserving persistent approval, task-contract authorization, and bounded worker lifecycle.

No PR was created, merged, or closed, and no branch was deleted in this audit. Branch comparisons are a triage signal only; a non-conflicting GitHub mergeability result is not a substitute for semantic/security review.


## 22 December latest-main checkpoint — after capability audit commits

The current mainline HEAD has advanced to `08a9dc51815bc038646de02966a2c57a3cdf9167` through two documentation-only audit commits:

- `7add027b2272483e7e5bbc2b6131df57044414d5` — current launcher/reservation wiring and branch reconciliation.
- `08a9dc51815bc038646de02966a2c57a3cdf9167` — refreshed legacy capability branch audit.

The implementation files reviewed at this checkpoint still show the same deadline and reservation integration gaps: `LocalInferenceWorker._call_with_heartbeat` invokes the provider operation synchronously and checks the monotonic deadline only after it returns; `OllamaProvider` uses synchronous urllib requests; the job service does not bind reservation operations. No inference/runtime code was changed by the two audit commits.

Exact-head push CI for `08a9dc51815bc038646de02966a2c57a3cdf9167` returned 17 runs: 16 completed successfully and the `Yuki quality gates` workflow remained pending. This is not a complete CI pass. The combined commit-status endpoint returned no status entries. Recheck the pending workflow and run the required full test matrix before release or closing related issues.


## 22 December latest-main checkpoint — model artifact registry recovery

Current `main` is `57f57a97a0c2810f44d3e587cc1053c5e65a9c88`. The following commits selectively recovered a small, isolated first-party model artifact registry from the divergent `feat/first-party-yuki-model-registry` branch:

- `15824138be7a50b4458ba47479ad697da6256dc2` — add `core/model_registry.py`.
- `5a1a5794a974ca5ebe818d113e99987d621d966e` — add `tests/test_first_party_artifact_registry.py`.
- `973ad013e8301b13560e73424a1298bc7dd147d9` — add `docs/FIRST_PARTY_MODEL_PROGRAM.md`.
- `57f57a97a0c2810f44d3e587cc1053c5e65a9c88` — correct semantic-version validation in the manifest parser.

The registry checks schema, declared model provenance, bounded metadata, root-contained artifact paths, and SHA-256 consistency. It does not authenticate publisher identity, load tensors, execute models, train weights, or connect itself to a runtime provider. Do not treat a valid hash as a signed release or an available Yuki model. Runtime integration requires a signed manifest/release trust root, explicit owner/operator installation, model format validation, resource limits, provider adapter, and benchmarked quality gates.

Exact-head push workflow query for `57f57a97a0c2810f44d3e587cc1053c5e65a9c88` returned 17 runs at the latest check: 8 in progress, 8 queued, and 1 pending (`Yuki quality gates`). No completed result was available in that snapshot; the combined status endpoint returned no status entries. The model-registry tests have not yet been verified as passing. Production readiness remains unestablished.


## 22 December correction — newest audit documentation commits

The latest mainline commit after the model-registry recovery and audit refresh is `d921538449c2c8f230e82f57b24c08c9d5fc2b26`. The branch-comparison table immediately above was measured against `57f57a97a0c2810f44d3e587cc1053c5e65a9c88`; the two later commits are documentation-only and do not alter the compared implementation paths.

A push-event query for `d921538449c2c8f230e82f57b24c08c9d5fc2b26` returned 17 workflows: 14 queued and 3 pending, with no completed result at query time. The combined status endpoint returned no entries. Treat CI as incomplete; recheck exact-head workflows after queueing settles.



## 22 December 2026 — live mainline reconciliation (supersedes earlier checkpoints)

The latest mainline checkpoint reviewed in this pass is `43fc98001a0e4f5bb91b61ba3d471c9ef7f3a23b`. `main.py` remains the lightweight canonical dispatcher: it lazily selects desktop, web/API, CLI, or guarded terminal surfaces. It does not eagerly import every subsystem, which is intentional for safe minimal imports and startup.

The local inference worker has since gained a bounded heartbeat thread that renews the exact job claim during both provider readiness and generation. The earlier statement that the worker had no heartbeat is therefore obsolete. The hard-deadline issue remains open: Ollama operations are still synchronous urllib calls, and the worker cannot guarantee that `run_once()` returns by the monotonic deadline if the provider blocks or continuously trickles data. The worker rejects late results after the operation returns, but that is not cancellation or a hard execution bound. Issue #562 was updated to reflect this distinction and its remaining acceptance criteria.

The reservation integration gap remains: PR #1088 is still draft and must not be wholesale merged. Its proposed journal contains plaintext result material and must be redesigned around the encrypted payload/AAD contract, durable operation intent, startup/poll reconciliation, exact owner/device/job/task/reservation/fence binding, and coordinated job/reservation lease renewal.

Selective PR review this pass:
- PR #1593 remains draft. Its test workflow change narrows the declared Python 3.10/3.11/3.12 matrix to Python 3.11 while introducing filename shards; a review comment requests restored supported-version evidence or an explicit support-policy decision, plus proof that every test module is included exactly once on each OS.
- PRs #1512 and #1519 overlap on persistent skill-review enforcement. A review comment requests one authoritative invocation boundary and tests for stale manifests, registry replacement, revocation, concurrent one-shot approval consumption, and audit failure.
- PR #1595, #1498, and #1606 are large, divergent integration stacks. Review them by dependency and security contract; do not wholesale merge.
- The live branch search still exposes many legacy and mainline candidate branches. Branch names alone do not establish that a branch is safe or needed; compare exact commits and tests before recovering code.

Exact-head push workflow query for `43fc98001a0e4f5bb91b61ba3d471c9ef7f3a23b` returned 17 runs: 15 completed successfully, one pending (`Yuki quality gates`), and one in progress (`Native desktop packages`). This is not a complete CI pass. No local test execution was performed in this pass. Do not close #562 or claim production readiness until the bounded provider boundary, full test matrix, platform packaging, and release/security gates are verified.



## 22 December 2026 — correction: provider process isolation is now present on main

A fresh source audit supersedes the earlier synchronous-provider deadline finding above. Current `main` contains:

- `providers/isolated_ollama.py`: `IsolatedOllamaExecutor` starts one allowlisted built-in Ollama operation in a fresh `multiprocessing` child using the `spawn` context. The parent supervises a monotonic deadline, bounded JSON IPC, cancellation, terminate/kill cleanup, and never gives the child a database handle, device credential, or lease token.
- `automation/local_inference_worker.py`: the parent retains job-lease authority, renews the exact claim during readiness and generation, signals cancellation on lease loss, and refuses to commit late provider output.
- `tests/test_isolated_ollama_execution.py`: focused tests cover normal child execution, a continuously trickling HTTP response, a provider that does not return, lease-loss cancellation, child cleanup, and rejection of provider subclasses that bypass the isolation boundary.
- `docs/LOCAL_INFERENCE_PROCESS_ISOLATION.md` documents the design and limitations.

Therefore the earlier statement that current provider calls remain synchronous in the worker and cannot be interrupted is stale: the production default now routes the built-in Ollama provider through a killable child process. Issue #562 should be assessed against this newer implementation, not the older synchronous-only description.

Remaining #562 acceptance gaps are still real:
- No OS-enforced per-child memory/RSS limit or fleet-wide process admission quota is established by this executor.
- Explicit tests are still required for process-start failure, abnormal child exit, stale claims, and repeated worker/executor startup and shutdown.
- The exact current-main macOS, Windows, and Ubuntu test matrix must pass.
- Every production entrypoint must be verified to use trusted composition; the web launcher currently constructs encrypted inference jobs and a reservation service, but does not automatically start the local worker.
- Reservation-aware execution remains gated until the separate durable reservation saga, exact reservation fencing, and synchronized job/reservation heartbeat are implemented.

The process boundary is not a complete OS sandbox and does not by itself close #562. No inference replay is enabled after uncertain provider execution. No PR was created, merged, or closed by this correction.


## 22 December 2026 — mainline checkpoint after encrypted-payload regression tests

The current mainline HEAD at the start of this checkpoint was `72a1fa74243fa3b97f4be2f069a73b67838f3d3c` (`test(inference): verify encrypted payload storage and field binding`). That commit added two focused tests in `tests/test_inference_jobs.py`:

- encrypted input and result values are stored in the cipher columns, with legacy plaintext result/input columns cleared;
- ciphertext from the input field cannot be substituted into the result field because authenticated associated data is field-bound.

The existing `tests/test_inference_payload_cipher.py` already exercises real AES-GCM-backed chunk authentication, modified-ciphertext rejection, AAD mismatch, missing historical keys, truncated/trailing envelopes, and maximum payload bounds. Keep the journal-specific tests separate from this payload-cipher contract.

### Exact-head CI snapshot

The push-event check-run query for `72a1fa74243fa3b97f4be2f069a73b67838f3d3c` returned 28 checks: 25 completed successfully and 3 still in progress at query time; no failures were reported in that snapshot. The remaining jobs included Windows specialist-worker coverage and unsigned desktop packaging on Ubuntu/Windows. This is not a completed CI pass. Re-query this exact SHA before treating the workflow set as green.

### Current branch recovery comparison

Against the exact main HEAD above:

- `integration/host-worker-process-manager`: 423 commits ahead and 691 behind; GitHub reports the histories as diverged.
- `integration/specialist-worker-deployment-composition`: 579 commits ahead and 691 behind; GitHub reports the histories as diverged.

Both branches contain broad cross-cutting changes across API/runtime, activation, catalog, health, event inbox, process management, memory, skills, device workflows, and `main.py`. They are not safe to merge wholesale. Recover only small dependency-closed units after checking current main implementations, authorization contracts, tests, and exact file patches. In particular, the presence of a worker process manager on a branch does not establish that its activation/manifest/health prerequisites are satisfied on main.

### Reservation PR #1088

PR #1088 remains a draft against `feat/inference-job-reservation-binding-20261121`, not main. Its reservation saga contains valuable reserve/bind/cancel/complete/renew/revocation recovery and concurrency test work, but its current journal stores raw completion output in a plaintext `result_text` column. That is incompatible with main's encrypted input/result storage and field-bound AAD. Do not cherry-pick its inference-job implementation wholesale. A safe port must encrypt the journal completion payload with key ID and authenticated AAD bound to operation ID, owner ID, job ID, and the completion-result field; it must define fail-closed handling for legacy plaintext journal rows and test at-rest absence, tampering, wrong AAD, and unavailable historical keys.

No PR was created, merged, or closed, and no branch was deleted in this checkpoint. The repository's main branch protection remains disabled. No local checkout was available for local test execution. Production readiness remains unestablished.

### Focused reservation and learning branch audit (mainline HEAD `a66c781`)

Additional branches were compared against main in parallel:

| Branch | Ahead | Behind | Files changed in comparison | Assessment |
|---|---:|---:|---:|---|
| `feat/reservation-pairing-lock-integration` | 17 | 800 | 8 | Smallest reservation candidate; inspect lock ordering and cross-database failure semantics before porting. |
| `fix/reservation-revocation-api-integration-20261121` | 37 | 800 | 10 | Revocation/API candidate; overlaps the reservation branch and must be reconciled as one dependency set. |
| `feat/resource-reservation-core-integration` | 45 | 1,513 | 44 | Too divergent for wholesale integration. |
| `integration/approved-specialist-activation` | 392 | 693 | 134 | Activation stack is dependency-heavy; no wholesale merge. |
| `integration/agent-health-and-supervised-lifecycle` | 416 | 693 | 142 | Health/supervision stack needs manifest and activation contracts first. |
| `integration/versioned-specialist-manifest-catalog` | 360 | 693 | 126 | Catalog candidate depends on the broader deployment stack. |
| `integration/knowledge-core-reconciled-dec19` | 1,668 | 693 | 300 | Broad integration branch; do not merge wholesale. |
| `learning/task-outcome-integration-v1` | 9 | 762 | 6 | Learning candidate; compare against current consent-aware learning store before recovering individual tests or semantics. |

The reservation-pairing and revocation branches touch overlapping files (`core/device_pairing.py`, `core/device_resource_reservations.py`, `core/inference_jobs.py`, API and tests). They must be reviewed together to avoid cherry-picking one side of a lock-order or revocation invariant. The existing #1088 draft is a separate, broader implementation and still has the plaintext journal-result blocker described above.

### Additional encrypted-row corruption regression coverage

Commit `a66c781ea0516f6f8bdeaeafa5e741e558d5531d` adds two tests in `tests/test_inference_jobs.py`:

- A ciphertext value without its key identifier is rejected as inconsistent storage.
- An encrypted result row that also retains legacy plaintext result material is rejected.

These tests exercise fail-closed reads against malformed or partially migrated records. They do not replace the production reservation journal's required encryption, AAD binding, migration and recovery work.


## 22 December 2026 — exact-main follow-up and reservation patch review

**Verified repository head:** `b0c451d0fe2b77ef4f89f73c161f1a60975a365b` (`docs: refresh mainline capability and reservation audit`). The repository API reports branch protection disabled. Do not silently change repository policy; required checks and protection need an owner-approved governance change.

### Exact-head workflow snapshot for `b0c451d`

At the latest query:
- Completed successfully: execution evidence staging, durable workflow store, Phase 93 engineering workflow, Phase 91 specialist read-tool integration, Phase 92 approved workspace changes, Phase 90 authorized task retries, Phase 85 specialist handler worker, built-in authentication security, dependency manifest audit, workflow engine safety, Phase 88 authorized read-only tools, Phase 89 supervised worker recovery, Phase 82 capability contract, and Phase 84 specialist agent coordinator.
- Still running: native desktop packages, Phase 83 unified task runtime.
- Pending: Yuki quality gates.
- These are exact-head workflow observations, not a full-green release result. No local checkout/test execution is available in this environment.

### PR #1087 source-level findings

The exact compare of `feat/inference-job-reservation-binding-20261121` against this main head is **60 commits ahead / 857 behind**, with a divergent merge base. The focused patch adds reservation ID/fence columns and wraps job claim, renew and complete transitions in the reservation ledger's active-reservation callback. The tests cover unbound jobs, released/expired reservations, and reservation revocation fencing.

That patch is not sufficient as the final integration:
- It has no durable operation intent/reconciler for crashes between ledger reserve and job binding.
- It does not coordinate the reservation lease renewal with the job heartbeat.
- Its shown `cancel_job` transition does not atomically or durably release the reservation.
- The old job implementation in the branch predates the current encrypted payload/AAD schema and cannot replace it.
- Its dependent base is not main, so the compare cannot be treated as a small, safe merge.

### PR #1088 source-level findings

PR #1088 is based on #1087's feature branch, not main, and its all-file patch is broad. It adds a durable operation journal, reserve/bind compensation, cancellation/completion release, revocation handling, and recovery tests. The journal's completion result is persisted in a plaintext `result_text` field in the reviewed branch patch. That is incompatible with the current main encrypted payload contract. The journal must use authenticated ciphertext and domain-separated AAD bound to operation, owner, job, and result field before any code is ported.

### Branch inventory limits

The branch search returned 100 names and a continuation cursor. This is not a complete inventory of all repository branches. Branch-name search results and old issue comments can become stale; re-resolve exact refs and compare them to the current main SHA before any code recovery. No branch was changed, merged, or deleted during this review.

### Decision

Do not port the #1087/#1088 job-service implementation in this batch. The safe next code change must first introduce an encrypted operation-journal primitive with explicit schema/migration behavior and deterministic tests; only then can reservation binding and coordinated lifecycle transitions be composed. Keep issue #576 open and reservation-backed dispatch disabled until that complete path passes exact-main CI and crash/restart/race acceptance.


## 22 December 2026 — mainline encryption, race tests, and #1088 port boundary

### Exact source state

Verified `main` at `5eee72a2aa684ebee9ff03f181b857d34eb2cea5`.

- `core/inference_payload_cipher.py` implements a bounded chunked authenticated envelope over the existing AEAD primitive. Each chunk uses authenticated associated data that includes the caller-provided job/owner/field binding plus envelope length/count/index. It supports up to 256,000 plaintext bytes and validates framing, lengths, chunk key IDs and trailing data.
- `core/inference_jobs.py` uses the cipher when injected and migrates legacy plaintext input/result rows transactionally. It fails closed on inconsistent encrypted metadata and exposes only an allowlisted public job dictionary.
- `core/inference_runtime.py` builds the strict production service with an already initialized OS keyring provider. It does not silently initialize replacement keys or fall back to plaintext.
- `api/launcher.py` uses that strict builder for web composition.
- Compatibility/test construction of `InferenceJobService` still permits `cipher=None`; production composition must continue to use the strict factory. Do not describe the constructor itself as encryption-mandatory.
- `automation/local_inference_worker.py` renews the job lease during bounded provider execution, but it does not renew or validate a resource reservation.

### Cancellation race regression coverage

Commit `ff1a91d79f93e559182204e1e3735e92b53cc495` adds two tests in `tests/test_inference_jobs.py`:
- cancellation versus completion: only one terminal transition may win, terminal lease state must be cleared, and a cancelled job cannot persist late output;
- cancellation versus renewal: the final durable state remains cancelled and has no live lease.

These tests are committed but must not be called passing until the exact-head workflow completes successfully. No local execution was available.

### PR #1087/#1088 exact current comparison

Against the current main head:
- #1087 branch `feat/inference-job-reservation-binding-20261121`: 60 commits ahead / 860 behind; diverged.
- #1088 branch `fix/inference-cancel-releases-reservation-20261121`: 289 commits ahead / 860 behind; diverged.

The #1088 patch has a durable operation table and recovery logic, but the journal stores `result_text` as plaintext. Its job-service code also predates the current mainline cipher integration and would overwrite/revert current encryption behavior if copied wholesale. Therefore, the branch is a design reference only.

Required adaptation before port:
1. Journal completion payloads must be encrypted with the existing payload cipher (or a dedicated operation-journal cipher) and domain-separated AAD binding operation ID, owner ID, job ID, operation type and result field.
2. Persist key/format metadata and define fail-closed migration for any legacy plaintext journal rows; no implicit downgrade.
3. Ensure the journal's operation identity and idempotency key cannot be rebound across owner/device/job/resource tuples.
4. Keep a single documented lock order between the job DB and reservation ledger. Do not hold a job SQLite transaction while performing network/provider work.
5. Preserve exact reservation owner/device/task/fence checks on every bind, renew, complete, cancel, release and recovery path.
6. Make reconciliation idempotent across every crash point, with explicit deferred state when a fence changes; never replay an uncertain provider call.
7. Add dual heartbeat and late-result fencing before enabling reservation-backed dispatch.

### Exact-head CI snapshot

For `5eee72a`, the latest queried workflow snapshot showed successful completion for dependency manifest audit, workflow engine safety, durable workflow store, execution evidence staging, Phase 82/83/84/85/88/90/91/92/93 and built-in authentication security. Native desktop packages were still running; the overall Yuki quality-gate workflow was pending. This is not a full-green release result. No local tests were run.

### Canonical entrypoint and repository policy

`main.py` was rechecked at this head and remains the lightweight lazy dispatcher for terminal, desktop, web and CLI surfaces. It should stay a composition entrypoint, not absorb domain implementations. Branch protection remains disabled. No PR was created, merged or closed; no branch was deleted. Branch enumeration remains paginated and is not claimed exhaustive.


## Exact mainline refresh — 2026-12-23

- Verified main HEAD: `00749beff752f74d480522bd1719005996609489`.
- The encrypted `inference_reservation_operations` journal exists in `core/inference_jobs.py`; it is a durable primitive, not proof that the reservation saga is wired into runtime dispatch.
- The remaining integration gap is unchanged: `InferenceJobService` has no reservation-service lifecycle dependency; the launcher performs bounded expiry only; the local worker renews the job lease only. Reserve/bind, dual renewal, reconciliation, completion/cancellation/revocation compensation and exact fencing are not yet a complete runtime lifecycle.
- Commit `00749be` adds a deterministic regression test for bounded, idempotent expiry recovery while preserving a live lease. It is committed, but no local test result is claimed.
- Exact-head push CI snapshot: 15 of 17 workflows succeeded, 0 failed, native desktop packaging remained in progress (Ubuntu job succeeded; Windows job running), and the overall Yuki quality gate remained pending. This is not release sign-off.
- PR #1088 remains stacked on a divergent base; do not merge or cherry-pick its full inference-job implementation because it predates current encrypted payload integration. Selectively adapt the saga only after preserving the current cipher and domain-separated AAD guarantees.

## 23 December exact-mainline re-audit

**Audited main HEAD:** `e27bb338df8404133820ce354ac8074d7c32ea63`

The following current-main files were fetched directly from `main` for this
re-audit (blob SHAs are recorded to make the inspection reproducible):

- `core/inference_jobs.py`: `363b618b03b42d47205a80a2090f914b987edbb3`
- `core/device_resource_reservations.py`: `d57c4048210317a0cbe1d293ee24c1c77c4bcb86`
- `automation/local_inference_worker.py`: fetched from the audited main HEAD
- `api/launcher.py`: `c68aab308d9ce1b94a735ccfa861399fac590c7b`
- `api/inference.py`: `a42a74216f76c72953239b43c61d881b69a6413f`
- `core/inference_runtime.py`: `3141e3448999b6364f549136df7fd485cb27d52d`

### Confirmed current state

- The encrypted operation journal exists in `InferenceJobService`, with
  encrypted reservation-secret and completion-result payloads, operation-bound
  AAD, idempotency, claim-hash fencing, provider-outcome persistence, and
  compare-and-set terminal transitions.
- The reservation service exposes lock-held active-reservation validation,
  renewal, and release callbacks. The intended lock order remains jobs/pairing
  database → reservation ledger.
- `InferenceJobService.__init__` has no reservation-service dependency.
  `claim_next`, `renew_job_lease`, `complete_job`, and `cancel_job` do not
  coordinate a reservation fence.
- `LocalInferenceWorker` heartbeats only the inference-job lease.
- `api/launcher.py` constructs `DeviceResourceReservationService` separately
  from the encrypted inference-job factory; it does not inject the same
  reservation-service instance into that factory.
- The authenticated inference API therefore has no complete
  reserve/bind/reconcile/cancel lifecycle to expose. The journal primitives
  alone are not an enabled saga.
- Reservation-backed dispatch must remain gated. No partial binding should be
  introduced that allows a worker to run without validating both leases.

### Historical PR and branch recheck

- PR #1087 remains an open draft and mergeable according to GitHub metadata;
  its reservation binding patch is not a safe wholesale port.
- PR #1088 remains an open draft stacked on the old reservation-binding
  branch. Its broader saga is useful design material, but the historical
  implementation must be reconciled with the current encrypted journal,
  AAD, claim-hash fencing, and current revocation path.
- PR #1595 (consent-gated preference learning) and PR #1598 (account-erasure
  ledger) remain open drafts marked non-mergeable. They require independent
  integration/review and are not prerequisites for enabling inference
  reservations.
- PR #1541 (specialist tool audit) remains an open draft marked mergeable.
  Mergeability metadata is not review or acceptance evidence; audit producer,
  gateway, API, authorization, and lifecycle must be verified together.
- Targeted branch searches still find multiple reservation, learning, and
  memory branches. Branch names are discovery hints only; no branch was
  merged, rebased, force-updated, or deleted during this audit.

### Exact-head CI observation

For the audited `main` commit, the push-triggered runs observed:

- Successful: execution evidence staging, dependency manifest audit,
  workflow engine safety, Phase 92 approved workspace changes, Phase 88
  authorized read-only tools, durable workflow store, Phase 82 capability
  contract, built-in authentication security, Phase 91 specialist read-tool
  integration, Phase 90 task retries, Phase 93 engineering workflow, Phase 83
  unified task runtime, Phase 84 specialist coordinator, Phase 89 supervised
  worker recovery, and Phase 85 specialist handler worker.
- Pending at observation: Yuki quality gates (workflow run
  `51257711774`; job listing returned no jobs at that time).
- Native desktop packages (run `51257711612`): Ubuntu completed successfully;
  Windows remained in progress.

This is not a full-green CI result. No local tests were run as part of this
audit. Re-query exact-head workflows before any release decision.

### Next safe implementation slice

Port the binding state machine into the encrypted mainline service as one
coherent change: validate the exact owner/device/job/task/reservation/fence
tuple under the established lock order; persist and reconcile reserve/bind and
terminal-release intents; make worker heartbeat renew both leases; fence
completion, cancellation, and revocation; and prove crash/race recovery with
focused tests. Keep dispatch disabled until that complete slice is integrated
and exact-head CI plus release evidence pass.
## 24 December 2026 — exact-main source reconciliation

This checkpoint supersedes any older wording above that describes the device-revocation/job-fencing composition as absent. The current main source was fetched directly again; the following implementation is present:

- core/inference_jobs.py contains encrypted reservation-operation journal primitives: begin_reservation_operation, record_reservation_operation_outcome, transition_reservation_operation, owner-scoped lookup, and bounded pending-operation listing. Reservation secrets and completion results use encrypted columns and operation-bound associated data. Focused tests cover encrypted-at-rest storage, field/AAD separation, missing keys, idempotency, live-claim binding, and concurrent terminal transitions.
- core/device_agent.py accepts an inference_job_service, validates that it uses the exact pairing service and shared pairing database, and invokes revoke_device_jobs_in_transaction during device revocation.
- api/launcher.py passes the same inference-job service into DeviceAgentService, reconciles pending device revocations before accepting traffic, and only then expires stale reservation rows.
- api/runtime.py independently validates the exact inference-job/device-agent composition and repeats bounded revocation reconciliation as a fail-closed runtime boundary.
- core/device_pairing.py exposes an in-transaction revocation callback while holding the pairing write lock. This is the same-database job-fencing step; reservation-ledger invalidation remains a separate database operation with durable revocation recovery.

### Remaining reservation integration gap

The above is meaningful progress, but it is not yet reservation-bound inference execution:

- InferenceJobService still has no injected DeviceResourceReservationService dependency and its persisted job/claim contract does not yet bind every claim to a reservation ID and fencing generation.
- api/inference.py still calls jobs.claim_next(device_token) directly for worker claims. It does not require a prior reservation-binding operation to have reached a validated terminal admission state.
- automation/local_inference_worker.py renews the job lease, but does not renew and validate a resource reservation lease in lockstep.
- api/launcher.py creates the reservation service separately from the encrypted inference-job factory. Constructing both services and wiring device revocation does not create a complete reserve/bind/claim/renew/complete/cancel saga.
- The journal primitives are not proof that every operation path is orchestrated. The next implementation must connect reserve/bind, worker claim, dual-lease renewal, completion, cancellation, expiry and revocation to the same durable state machine.

### Security and release constraints

- Preserve encrypted operation payloads and operation/owner/job/field-bound AAD. Never port the historical PR #1088 plaintext result_text journal column.
- Preserve the established pairing/jobs database → reservation ledger lock order; do not claim distributed atomicity across SQLite databases.
- A lost reservation fence or job-lease fence must prevent provider output from being committed. Expired or uncertain inference must not be automatically replayed.
- Keep reservation-backed dispatch disabled until crash/restart, cancellation/completion races, two-worker claims, device revocation, key-loss/tamper, and Windows/Linux/macOS acceptance tests pass.

### Reproducible source and CI checkpoint

Fetched current-main blob SHAs during this review:

- core/inference_jobs.py: ca35631ed397236504732b2ed3f5437838f90cc4
- core/device_agent.py: 2c22cb2e6bf7ecc8a729a324173e1d15b5e52f73
- core/device_pairing.py: 18e98c74f195757ade46d6627cb6fdf4eadcb1b7
- api/launcher.py: 513c96d1b53820fab6fcdc1763938bf6685f73d1
- api/runtime.py: 1ca3cf2dec5016689645f93a29734ec8f2cde815
- api/inference.py: 124c94252a917fd882255784d9ecdc7cdb33a947
- automation/local_inference_worker.py: fa7ed8cc87da66d0b1411d1c9f0bfc54ba766317

At commit 0e782f1bf5d555b73b4933f8b110644dacc1da59, the push-triggered snapshot contained 17 workflows and all 17 were still queued at the time of this check. No local tests were run in this environment; no green CI result or production-readiness claim is made.

No PR was created or merged, no branch was rebased or deleted, and no reservation-backed dispatch was enabled by this documentation update.

## 24 December 2026 — follow-up exact-head and historical-branch audit

The latest main commit observed in this pass is `f032dc8723e49e30a1e745e033ef39bb4f1ed1be`. This supersedes the older CI checkpoint above, which referenced commit `0e782f1`.

### Current CI snapshot

The push-triggered workflow query for `f032dc8` returned 17 workflows: 12 queued and 5 pending, with no completed result at query time. This is neither a pass nor a failure. No local checkout or test runner was available, so no local test result is claimed.

### Current branch divergence

Compared directly against current `main`:

| Historical branch | Ahead | Behind | Changed paths |
|---|---:|---:|---:|
| `feat/inference-job-reservation-binding-20261121` | 60 | 1,399 | 12 |
| `fix/inference-cancel-releases-reservation-20261121` | 289 | 1,399 | 13 |
| `feat/inference-worker-central-authorization` | 163 | 1,374 | 49 |
| `feat/inference-lease-renewal-after-no-replay-20261121` | 12 | 1,399 | 6 |
| `feat/inference-reservation-lease-fencing-20261121` | 46 | 1,399 | 12 |

The focused reservation branches are useful source references but are all divergent. Recover individual state transitions and tests into current encrypted mainline files; do not merge their histories wholesale. The central-authorization branch additionally touches specialist/task runtime files and must be audited separately from inference reservation work.

### Confirmed integration boundary

The encrypted mainline job service already persists idempotent reservation-operation intents, encrypted reservation secrets/completion results, and provider outcome records. The missing work is the end-to-end coordinator: the API worker claim path still calls `claim_next(device_token)` directly, and the local worker's heartbeat renews only the job lease. Until admission is made reservation-aware and both leases are renewed/fenced together, a planned device or a separately created reservation is not sufficient authority to run inference.

The next code change must introduce a single coordinator used by both API claim and local worker paths. It must validate the journal's terminal admission state, exact owner/device/job/reservation/fencing tuple, and both lease expiries; serialize job and reservation transitions using the documented lock order; and refuse completion after either fence is lost. Keep this change behind tests for duplicate operation keys, crash after provider reserve, crash after bind, cancellation between reserve and bind, simultaneous claims, renewal races, stale completion, revocation, and encrypted-at-rest payloads.

No dispatch enablement, PR merge, branch mutation, or production-readiness claim is authorized by this audit.
