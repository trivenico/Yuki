# Legacy capability integration map — 25 December 2026

**Reviewed main:** `cf1213679601b54796ac1a513f50eb087e47ca7f`  
**Purpose:** avoid duplicate or unsafe wholesale merges while recovering useful work from open historical PRs.

## Capability map

| Historical PR | Capability | Mainline evidence | Decision |
|---|---|---|---|
| #1583 | Approved specialist activation in local Brain | `core/local_brain_application_runtime.py` composes the hosted specialist runtime and passes its activation registry into `build_local_worker_runtime`; the worker receives the registry and remains inactive until a trusted manifest version is approved. | Core activation path is already integrated. Do not merge the PR wholesale. |
| #1578 | Provider health, shared specialist runtime and tool audit | Main contains `automation/provider_health.py`, `automation/specialist_tool_audit.py`, `automation/hosted_specialist_runtime.py`; local Brain composition shares provider and agent health stores. | Foundations are present. Audit any remaining desktop/provider-switch deltas individually. |
| #1595 | Consent-aware owner preference learning | Main contains `learning/preference_store.py`, owner-isolated `OwnerLearningService`, explicit consent checks, pairwise preference APIs, aggregate recommendations and task outcome reconciliation. | Do not duplicate the preference ledger. Review only branch deltas that are absent from main and preserve consent/erasure serialization. |
| #1611 | Request-bound authorization for classified cloud inference | Main provider layer exposes authorization-gateway hooks in `core/provider_application_runtime.py`, `providers/factory.py` and `providers/hybrid.py`. However, `core/local_brain_application_runtime.py` composes provider runtime without a trusted request-bound gateway context, and local specialist workers are explicitly configured with `allow_cloud=False`. The standard web launcher also creates its provider without cloud authorization dependencies. | Partial integration only. Keep cloud dispatch disabled until authenticated request principal, consent reference, policy revision, prompt/provider binding and audit decision are carried end-to-end for every cloud call. A task allowlist is not consent. |

## Important implementation boundaries

- The local Brain composition constructs a hosted specialist activation registry and shares its exact handler bindings with local workers. Catalog presence does not activate a specialist.
- Owner preference feedback is stored as bounded identifiers and aggregate counts; conversation prompts and responses are not accepted by the preference ledger. Local-learning consent and model-training consent remain separate.
- The provider hybrid adapter's compatibility `generate()` path is local-only. Classified cloud dispatch requires an `AuthorizationGateway`, authenticated `Principal`, one-shot consent reference and policy revision.
- `main.py` remains a lazy dispatcher. Runtime composition belongs in the application runtime and launcher modules.
- Do not transplant historical PRs with their branch ancestry. Reconcile individual files against current main and test lifecycle, authorization, cancellation, shutdown and erasure semantics.

## Remaining priorities

1. Complete the owner-authorized pre-claim inference reservation coordinator and cross-store crash recovery tracked by #576. Keep the inference API fail-closed until exact-generation reservation binding and fault-injection tests pass.
2. Complete the request-bound cloud authorization path across authenticated conversation requests and every provider switch. Keep cloud dispatch disabled until verified.
3. Continue production spawn-based specialist process isolation; current thread/fake adapters are not proof of OS process isolation.
4. Continue owner-erasure and OAuth lifecycle integration only with durable tombstones, cross-store recovery and account-isolation tests.
5. Run exact-head CI and supported OS/Python matrix before changing release gates.

## Verification limits

This is a source-level integration audit, not a test run. No local tests were executed. The previous mainline documentation commit is the reviewed parent; its push CI showed queued/pending jobs only. This document does not claim production readiness or a passing CI result.

No PR was created, merged, closed or retargeted. No side branch was changed or deleted.


## Follow-up review — PR #1611 patch compatibility and authorization boundary

A closer patch-level review found two additional blockers in the historical PR #1611 proposal:

1. The PR changes `providers/factory.py` to pass `cloud_principal` into `HybridProvider(...)`, but the current mainline `HybridProvider.__init__` signature does not accept or retain a `cloud_principal` argument. The proposal's own constructor patch only changes the `generate()` docstring. As written, that path is incompatible and would raise a constructor `TypeError` when enabled.
2. The PR propagates a `Principal` object through application-runtime construction. A principal captured at startup is not sufficient evidence of the currently authenticated conversation request. The cloud authorization decision must receive a request-scoped principal and one-shot consent reference at the actual provider dispatch boundary; provider selection or a long-lived runtime must not retain user consent as ambient authority.

The current mainline remains safer: hybrid compatibility methods stay local-only, and classified cloud dispatch requires the caller to supply a principal, consent reference and policy revision to the provider authorization path. Do not merge PR #1611 as written. Recover only after redesigning the API to carry a request-scoped authorization context per call, and add tests for principal swapping, cross-owner consent replay, provider switching, prompt/provider digest binding, and denied/expired consent.

This is a source/patch review, not a test run. No code execution, provider dispatch, PR mutation or branch mutation was performed.


## Inference recovery stack — exact-head CI review (25 December 2026)

The dependent open draft stack #1084 → #1085 → #1087 → #1088 was rechecked against current main and the recorded exact-head CI comments on #1088.

- #1087 adds reservation-generation fencing to worker claims; it does not implement pre-claim reservation admission or cross-store crash recovery.
- #1088 adds owner-facing reservation binding and a durable cancellation/recovery saga, but its recorded exact-head Windows/Python 3.11 quality gate failed. Reported failures include `test_owner_cancel_endpoint_releases_bound_reservation`, `test_revocation_between_reserve_and_bind_cannot_leave_orphan_capacity`, and `test_revoked_device_cannot_claim_jobs_and_owner_cannot_revoke_another_device`, alongside reservation heartbeat/watermark and device-agent/reservation errors. The complete unittest traceback was not available in the recorded logs; do not guess the root cause.
- Despite GitHub reporting the draft PR as mergeable, its 229-commit historical stack is not safe to merge wholesale. Reconcile individual changes against main's encrypted operation journal, revocation saga, reservation generation fences and lock order. Keep the stack ordered; do not merge dependent layers independently.
- Main intentionally returns `503 reservation_bound_admission_unavailable` before job creation when production reservation enforcement is configured. Do not remove this guard until the host-authorized pre-claim coordinator, stable idempotency, exact reservation-generation binding and cross-store fault-injection suite are implemented and exact-head Windows/Linux CI passes.

This is a review of recorded CI evidence and current source, not a new test run. No PR or branch state was changed.


## Specialist worker isolation — lineage and implementation gate (25 December 2026; main 21abde8be33ac65a6de1e1985ff1690c99514182)

- Re-read main's `automation/worker_process_manager.py`: it still passes a nested `run_worker` closure over live supervisor/runtime objects to the injected adapter. Its manager tests use a fake adapter backed by `threading.Thread`; these are lifecycle tests, not spawn-process isolation evidence.
- Main has bounded launch-descriptor validation (`automation/worker_launch_descriptor.py`) and authenticated IPC envelope primitives (`automation/worker_ipc_protocol.py`), but no composed module-level spawn target, trusted child runtime reconstruction, authenticated instance-bound readiness transport or parent authorization broker.
- The narrow `providers/isolated_ollama.py` spawn executor is a reference for subprocess supervision only. It does not authorize specialist task/lease operations.
- PRs #1444/#1445/#1446/#1536 remain open drafts. Their manager/deployment/liveness capabilities are substantially represented on main, but do not close the spawn gap. Do not merge their historical stacks wholesale.
- Historical POSIX fork adapters are not portable spawn solutions. Treat worker branches as references and recover only isolated contracts after current-main security review.
- Safe sequence: module-level child bootstrap; bounded non-secret descriptor; fixed host-owned runtime profile registry; parent-owned DB/claims/identity; authenticated instance-bound readiness and directional IPC; per-operation parent authorization; OS resource limits and fleet admission; real spawn-context and cross-platform failure tests. Keep startup disabled until all acceptance gates pass.

Detailed acceptance and lineage notes are appended to issue #562. No runtime code, PR or branch state was changed in this review; no local tests were run.


## Selective multilingual memory retrieval recovery — 25 December 2026

Recovered a narrow retrieval improvement from `feature/multilingual-local-memory-retrieval` directly onto main without importing its owner-storage facade or broad historical branch:

- `core/vector_memory.py` now uses deterministic BM25-style lexical ranking with Unicode-aware tokenization, optional category filtering, and stable tie-breaking. It remains offline and embedding-free; the historical class name `VectorMemory` is retained for compatibility.
- Added `tests/test_vector_memory.py` covering BM25 ranking, Unicode text (including Japanese), category filtering, punctuation-only queries, explicit deletion/list behavior, and invalid query/limit/category input.
- Branch comparison showed the source branch was 10 commits ahead but 2,450 behind main. Its separate `core/scoped_memory.py` facade uses plaintext JSON stores and is not imported: owner isolation must continue through the canonical consent-aware owner memory services, not a second unintegrated storage path.
- The exact-head quality/security/worker workflow snapshot for the code commit showed 16 runs queued or pending and no completed conclusions. The focused tests were not run locally in this session. This change is not represented as tested or production-ready until exact-head CI completes.

Commits: `bb4dd4cad73c92cc7bbaeb9c6b4f844cab38b4c2` (retrieval implementation), `8a7f81e9cce67710fa1615db2375191d050eacb4` (focused tests), `67739f4f716000eca05a1ec34b43f2b0f30e5a20` (Unicode token pattern correction), and `92bceebe5e2d400d9c2ff1ccf0fda92761818f77` (scope clarification).


## Conversation-memory retrieval integration — 25 December 2026

The earlier standalone BM25 improvement is now applied to the actual consent-gated conversation retrieval path:

- `companion/memory.py` — `MemoryContextAdapter.context_entries()` builds a bounded in-memory BM25 lexical index over at most 200 records in the already owner-scoped store. Tokenization remains Unicode-aware. No memory text, lexical index or embedding is persisted by this retrieval operation.
- When an explicitly approved embedding provider is configured, semantic cosine similarity remains active and is combined with a bounded normalized BM25 score. The embedding provider is still invoked only after the owner memory service has verified consent and acquired its existing lifecycle/erasure guards.
- `tests/test_owner_memory_service.py` adds regression coverage for BM25 term-frequency ranking and Japanese Unicode retrieval through `OwnerMemoryService.context_for_owner()`, not just the standalone `VectorMemory` helper.
- The existing context builder continues to treat saved memories as untrusted reference data, enforce strict context size limits, and fail closed on retrieval/provenance errors. Consent revocation and owner erasure guards were not weakened.
- Exact-head Actions query for code commit `30b2f589fa1454a06bcf09d23490a5068f4b8f34` and test commit `d4b3b01b04f3b8c1d3d71af2829d43affc133d95` showed quality gates queued and several specialist/security workflows pending or queued; earlier associated runs were cancelled. Combined status is empty. No local test execution or passing CI result is claimed.

Commits: `30b2f589fa1454a06bcf09d23490a5068f4b8f34` (runtime retrieval), `2129b2fa26d9ab93c4d49e363e486e764bb66346` (owner-scoped tests), `d4b3b01b04f3b8c1d3d71af2829d43affc133d95` (test query refinement).


## Task-outcome learning branch reconciliation — 25 December 2026

Compared `learning/task-outcome-integration-v1` against main at `f7f191581ff39b6d8796e7af824e191aa1b2c991`: the branch is 9 commits ahead and 1,714 commits behind, with a divergent history. Its original experience ledger and direct task-completion hook are superseded by main's hardened `learning/experience_store.py`, owner-scoped `OwnerLearningService`, and consent-generation-fenced task event reconciliation in `automation/task_runtime.py` and `automation/workflow_store.py`. Do not merge the branch wholesale.

Added `tests/test_task_runtime_learning_reconciliation.py` on main to cover idempotent replay, retry after a learning-ledger outage without cursor advancement, consent-generation changes, dedicated maintenance authorization, and paired learning-service/owner-resolver configuration. Commit: `dc079c0c8a813de7de02a93a43d373a9dfce3ffd`. The focused test suite was not run locally. Exact-head push workflow lookup returned no runs and combined status returned no status checks; CI is therefore unverified, not passing.

No PR was created or modified, and no historical branch was changed or deleted.

## Additional legacy security review — OAuth disconnect and sandbox worker (25 December 2026; main 8f5cded52e3cc46a3d17644b46d0b6fd8fba4109)

### PR #1349 — OAuth lifecycle and request security

- Compared the open security/oauth-lifecycle-hardening branch to main: it is 220 commits ahead and 1,742 behind, with changes spanning authenticated APIs, OAuth vault/registry, inference, rate limiting, and device pairing. It is not a safe wholesale merge target.
- Main already contains substantial foundations: encrypted owner-scoped OAuth credential storage, owner-erasure read/write fences, private SQLite path preparation, device-pairing rate limits, and a local OAuth disconnect service.
- A material remaining delta is durable OAuth disconnect coordination. Main's OAuthDisconnectService.disconnect() performs provider revocation and then calls an unfenced vault.disconnect() by owner/provider/account. It does not require a credential-generation precondition or persist a no-replay operation state before remote I/O.
- PR #1349 proposes a durable disconnect operation with credential-generation/version fencing, an outcome-unknown state before provider I/O, and no automatic replay after an ambiguous response. Its approach is worth adapting, but its vault schema/methods and registry grant-generation changes must be reconciled together with current main's owner-erasure fences and credential encryption/AAD contracts.
- Do not transplant only the service patch: its required vault APIs (begin_disconnect, mark_disconnect_outcome_unknown, record_disconnect_outcome, finish_disconnect, and recovery reads) are not present in current main. Add crash-boundary, concurrent reauthorization, owner-erasure race, provider-timeout, and exact-generation tests before changing the live disconnect path.

### Specialist sandbox worker branch review

- Reviewed feat/supervised-sandbox-worker-process as a candidate source for the specialist spawn work. The branch is 1,023 commits ahead and 2,414 behind main and modifies broad API, conversation, OAuth, task, provider, and tool-runtime surfaces; it is not a suitable merge/cherry-pick base.
- Its dedicated scripts/run_sandbox_worker.py is a supervised durable-queue polling process for approval-bound Docker execution, not a specialist worker bootstrap. The corresponding runtime constructs database and Docker objects inside the worker process; it does not implement the specialist launch-descriptor plus parent-owned IPC broker architecture.
- The retrieved branch bootstrap also contains suspicious literal escaped newline sequences in the worker configuration block. Treat that file as untrusted historical reference until its exact branch contents are independently syntax-checked; do not copy it to main.
- Main's core/sandbox_runtime.py explicitly treats Docker daemon capability declarations as diagnostic only and refuses to promote them to trusted isolation attestation. Preserve this fail-closed boundary.

### Recovery decision

Recover the OAuth disconnect state machine as a coordinated, narrow change only after adapting the vault and registry contracts. Keep specialist worker process isolation separate from the Docker sandbox queue runner. No PR was created, merged, closed, retargeted, or modified; no side branch was changed or deleted. This is a source-level review, not a test run.
## OAuth disconnect compare-and-delete hardening — 25 December 2026

Commit `aa2f31575a362c331ee55236e8ba7441b2c3eeb5` applies a narrow mainline fix using the existing vault API:

- `core/oauth_disconnect_service.py` now captures the credential version returned by the encrypted vault and passes it as `expected_version` to the vault's transactional delete. A stale disconnect can no longer delete a newer credential generation.
- If no credential exists at lookup time, the service returns without issuing a blind delete. This prevents a credential created by a concurrent reauthorization from being removed by the earlier disconnect request.
- Invalid or absent credential versions fail closed before provider I/O or deletion. Remote revocation success is accepted only for a real integer HTTP 2xx status (booleans and malformed return values do not count).
- `tests/test_oauth_disconnect_service.py` adds coverage for stale-version compare-and-delete, missing-credential no-delete, and invalid-version fail-closed behavior.

Scope limitation: this is a compare-and-delete race fix, not the complete durable OAuth disconnect saga proposed in PR #1349. The current service still does not persist an outcome-unknown state before provider I/O, so it does not provide crash-recoverable no-replay semantics for ambiguous remote revocation. Do not claim that the broader PR is integrated.

Verification: the commit and both changed files were fetched from main after push. No exact-head Actions runs or combined status entries were returned at verification time. Tests were not executed locally. PR #1349 remains open and unchanged.
## OAuth connection-registry generation fencing — 25 December 2026

Pushed directly to canonical `main`:
- `aeb1dba898e208dd77630c920b34920392568119` adds a monotonic per-connection registry generation, migrates existing SQLite registries with generation 1, increments generation on every re-registration, and supports conditional removal by the generation observed by the caller.
- `4f200b6998fb599d4ed2622987b3e9656a2baacc` corrects the scope-character validator in the new registry implementation.
- `api/oauth_connections.py` now removes metadata only when the generation matches the connection record read before provider revocation. If a concurrent reconnect replaces that registry record, the API returns HTTP 409 and preserves the newer metadata instead of blindly deleting it.
- Added tests for legacy-schema migration, generation increments, stale-generation removal, and reconnect racing with disconnect.

This complements the prior credential-vault compare-and-delete fence. It narrows the gap between credential deletion and metadata cleanup, but does not make the vault and registry separate SQLite databases transactionally atomic. A durable cross-store OAuth disconnect saga with persisted operation state and outcome-unknown recovery remains outstanding (PR #1349 is still a reference, not integrated). No PR or side branch was modified.

Branch review: `fix/068-version-fence-oauth-disconnect` contains the earlier two-commit version-fence service/test change, now independently implemented on current main and extended with registry generation fencing. Its branch is highly divergent and was not merged or changed. `feat/oauth-revocation-disconnect` is four commits ahead but 2,452 behind main; its older service still performs unfenced deletion, so it is not a safe cherry-pick candidate. No other branch was changed.

Verification: source and test files were fetched from main after push. Exact-head Actions were queued/pending at inspection; combined status returned no status entries. Tests were not run locally. No test pass is claimed.


## PR #1349 durable OAuth branch re-audit — 25 December 2026 (main `eb01afe47ebf0d4dc2e7ab977e6f631e402fe557`)

Re-fetched the current PR head `096ecf3c0a002e5fabb82b0b9ab2463e159ecc4a` and compared it against current main. The branch is **220 commits ahead and 1,748 behind** (diverged from merge base `e3c93bb19027bcb4e893cfab23daed54afaa81c9`). It remains open and was not modified.

Useful, narrowly recoverable design:
- The branch adds a durable `oauth_disconnect_operations` journal with a partial unique index for one unresolved operation per owner/provider/account.
- `begin_disconnect()` uses `BEGIN IMMEDIATE` to bind the operation to credential version and random credential generation while fencing refresh.
- It persists `outcome_unknown` before the provider POST; restart recovery does not replay an ambiguous revocation.
- A known remote result is persisted before `finish_disconnect()` deletes the exact credential generation. Unknown outcomes remain blocked pending trusted resolution; ordinary credential reads are withheld while unresolved.
- It adds result-classification tests for non-2xx/malformed status values, no-replay after restart, and pending-operation recovery.

Blocking integration regressions/contract mismatches found in the PR head:
- Its vault source removes the current mainline `OwnerErasureFence` integration: the branch file no longer imports or accepts the fence, and the owner read/write/cleanup decorators are absent. The branch's `store()`, `get()`, `rotate()`, and cleanup paths therefore cannot be transplanted as-is without reopening the owner-erasure race that main explicitly fences.
- Its registry implementation adds credential-generation metadata and a persistent disconnect claim, but its branch contract must be reconciled with main's existing registry generation migration and owner-erasure guards. Replacing the main registry wholesale would regress those guarantees.
- The PR API coordinates a registry claim in one SQLite database and a credential operation journal in another. Those commits are not one atomic transaction; crash recovery must explicitly reconcile stale registry claims against the vault's durable operation state. Do not assume the two stores are transactionally consistent.
- Its durable schema adds credential-generation and refresh-state columns, migrates existing rows, and changes credential storage/refresh semantics. This is a coordinated vault/refresh/authorization/registry migration, not a service-only patch. Preserve the existing encrypted-token AAD, HMAC refresh-token digest, and erasure-fence invariants while adapting it.
- The PR branch contains broad changes across inference, auth, rate limits, device pairing, API runtime and OAuth. Its focused OAuth tests and historical workflow comments do not establish current-main compatibility or exact-head CI for this branch.

Integration decision: do not merge, cherry-pick, or copy the branch wholesale. Recover the durable operation state machine only as a new, narrow mainline implementation that retains owner-erasure fencing, uses the current credential version and registry generation contracts, coordinates refresh/authorization writes, and includes crash/restart plus cross-store reconciliation tests. Keep provider revocation no-replay: after the durable unknown boundary, no automatic second POST. Until that complete contract is integrated and exact-head CI is green, current OAuth disconnect remains partially hardened rather than production-complete.

Verification: fetched current main's vault, disconnect service, registry, API and relevant tests, plus the PR-head versions of the vault/service/registry/API/tests. No code was copied from the PR and no test pass is claimed. PR #1349, its branch, and all other branches/PR states were left unchanged.


## Focused legacy PR review — 25 December 2026 (main `d42a62ed91dd800fabe75a16e92b65a42e812583`)

Reviewed PRs #1513, #1514, #1526, #1529 and #1519 against the current mainline. These reviews are selective and do not represent a complete audit of every open PR or branch.

### PR #1526 — Ollama readiness redirect protection

The core security behavior is already present on main in `core/readiness.py`: the default probe uses a redirect-rejecting `HTTPRedirectHandler`, remains loopback-only, applies a bounded timeout, and caps the response body. Main's implementation also validates the timeout and URL more strictly than the focused PR patch. The PR is based on an intermediate integration branch rather than main and is not a safe merge candidate. Keep the current mainline implementation; do not duplicate it or merge the divergent branch.

### PR #1514 — private SQLite parent directories

Main's `core/sqlite_file_security.py` deliberately rejects permissive or foreign-owned parent directories without changing their permissions. The PR instead proposes chmod'ing an existing parent directory to 0700. That can unexpectedly change permissions on a caller-owned shared directory and is less conservative than main's existing fail-closed behavior. Its sidecar-containment objective is already represented in main's contract and tests. Do not transplant the chmod behavior.

### PR #1513 — bounded agent execution specs and operational awareness

The PR introduces a declarative execution-spec data model and an operational-awareness snapshot/service. The concepts are potentially useful, but the proposed awareness service expects `list_task_summaries()` and `list_workers()` interfaces that were not found in the current mainline search. Copying the service without first defining and testing those authorization-aware reader contracts would create a disconnected integration and could accidentally imply worker-health visibility without a complete permission boundary. Keep this PR as a design reference. A future recovery should first define owner-scoped task summaries, explicitly authorized worker-health reads, bounded serialization, and prompt-context integration, then add contract tests.

### PRs #1529 and #1519

Both branches are based on the intermediate `security/compose-persistent-skill-runtime` / `security/require-persistent-skill-approval` lineage rather than current main. Their patches touch provider identity attribution and persistent skill approval at agent execution. These are security-sensitive runtime boundaries; do not cherry-pick isolated hunks based only on patch shape. Reconcile the exact current provider-selection lifecycle and all agent entry points first, then recover with adversarial tests for provider switches, invocation bypasses, unavailable approval storage, and untrusted skill registration.

### Review boundary and verification

The open-PR inventory was fetched from GitHub, and the named PR file lists and patches were inspected. No PR was merged, closed, retargeted, or edited; no side branch was changed or deleted. No local tests were run for this source review. This review does not establish production readiness or a complete audit of all repository folders, PRs, issues, or branches.


## Follow-up capability reconciliation — 27 December 2026

**Reviewed source baseline:** `main` at `f2d633ad1649a2b804b6d408411df7f2471f6851`.  
**Method:** parallel source, test, PR-patch, workflow, and branch-reference reads. No local test execution was available in this review.

### PR disposition against current main

| PR | Current-main evidence / review | Decision |
|---|---|---|
| #1492 — 100 specialist profiles | Main already has a 356-line deterministic 100-profile catalog and local Brain worker composition. The PR's catalog patch is an older 181-line version. Desktop composition still uses four generalist profiles; the 100-profile catalog is not universal runtime coverage. | Do not merge the older catalog. Track desktop runtime parity as a separate integration gap. |
| #1545 — POSIX specialist worker fleet | Main has a host-injected manager with readiness deadlines, shutdown, handle retention and health snapshots. Its target remains a nested closure over the live supervisor/runtime; the adapter owns actual process isolation. Historical POSIX/fork assumptions do not prove Windows spawn safety. | Do not merge wholesale. Recover only a portable module-level child bootstrap, bounded descriptor and authenticated parent-owned IPC/authorization contract, with real spawn-context tests. |
| #1592 — trusted built-in skill approval | Main's `ApprovedSkillRuntime` compares the exact constructor-time trusted built-in object, keeps imported skills behind persistent manifest review, and consumes one-shot argument-bound invocation approvals. | Main has the core trust boundary. Reconcile any narrow revocation/audit race fixes individually; no broad historical merge. |
| #1593 — intelligence / ASI catalog | Main already contains the benchmark catalog, status surface and AGI/ASI measurement roadmap. | Avoid duplicate catalog files. Continue implementing and measuring product capabilities; do not claim AGI/ASI achievement. |
| #1595 — consent-gated learning | Main has owner-scoped consent, preference and experience stores, task feedback, bounded event reconciliation and a host-supervised reconciliation worker. | Do not duplicate the learning ledger. Audit missing API/desktop event composition and end-to-end deletion/retention/restore evidence individually. |
| #1614 — OpenAI SDK dependency update | PR changes only optional image/vision requirement pins to OpenAI 3.76.0. The previously reviewed PR-head quality run had unrelated failing test groups and the 3.x image/vision adapter compatibility was not established. | Keep open; do not merge until exact-head supported-platform checks and provider contract tests pass. |

### Additional branch-level findings

- `feat/inference-job-reservation-binding-20261121`: 60 commits ahead / 2,177 behind; 12 changed files. Current main has since evolved reservation generation checks, encrypted operation journaling and revocation recovery. The branch is not a safe wholesale merge; the separate owner-authorized pre-claim coordinator remains the blocker documented in `INFERENCE_RESERVATION_SAGA.md`.
- `feat/hybrid-memory-retrieval`: 10 ahead / 2,941 behind; 7 files. Its retriever applies explicit scope ACL filtering before embedding calls and has useful dimension/error tests. Its separate collective vault is not the canonical owner-encrypted memory/consent service. Treat it as an algorithm reference, not a storage integration to merge wholesale.
- `feat/desktop-onboarding-state-machine`: 46 ahead / 2,177 behind. Main already has `ui/desktop/onboarding.py` and tests, but `ui/desktop/launch.py` does not instantiate that state machine. The actual first-run UI remains a separate integration task; do not mark onboarding complete based on the state module alone.
- `feat/specialist-worker-readiness-handshake`: 368 ahead / 2,136 behind; 99 changed files. `feat/worker-fleet-operational-reports`: 391 ahead / 2,136 behind; 103 changed files. Both are broad historical stacks, not safe cherry-pick/merge units.
- `integration/approval-bound-sandbox-execution-foundation`: 1,636 ahead / 2,070 behind and 300 files in the compare response. It must be decomposed into independently reviewed security contracts; never merge this branch wholesale.

Seven pages of branch-name inventory (700 entries) and targeted inference, memory, desktop, sandbox and worker branch searches were inspected. This is not proof that every branch's source was audited. No branch was modified or deleted.

### Current runtime gaps and release implications

1. The authenticated reservation-enforced inference create/retry paths still return HTTP 503 before creating/retrying a job. Preserve this guard until the separate owner-session pre-claim saga and cross-store recovery tests pass.
2. Desktop first-run onboarding state exists but is not wired into the desktop launcher UI.
3. The 100 specialist profiles are present in local Brain composition, but the desktop launcher currently composes four generalist agents. Profile count is not evidence of 100 active or independent model workers.
4. Specialist process lifecycle management is not yet a spawn-safe, OS-isolated child runtime. Fake/thread adapters are not isolation evidence.
5. Main's local `VectorMemory` is explicitly lexical BM25-style retrieval. Hybrid semantic retrieval remains a candidate capability, but must be integrated through owner-scoped encrypted memory and consent policy, not a parallel ungoverned vault.
6. The README continues to mark Yuki as not production-ready. Release readiness requires exact-commit supported-platform CI and end-to-end acceptance, not documentation or module presence.

### Verification snapshot

For documentation commit `f2d633ad1649a2b804b6d408411df7f2471f6851`, the push-workflow query returned 17 queued runs and the combined-status endpoint returned no status entries. This is not a passing CI result. No local tests were run in this audit.

No PR was created, merged, closed, or retargeted. No branch was rewritten or deleted. No source-code change is claimed by this documentation review.


## Follow-up branch compatibility pass — 27 December 2026

**Reviewed main commit:** `2c1211a1bf71d9edcae96977457361c25834e5dc`.

The following additional historical branches were compared to main in parallel. They are references only; ahead/behind counts are relative to the reviewed main at the time of comparison.

| Branch | Divergence | Review decision |
|---|---:|---|
| `brain/consent-gated-memory-conversation-integration` | 5 ahead / 2,071 behind; 4 files | Its conversation application runtime predates main's retryable `ResourceLifecycle` shutdown and its tests do not cover the newer cleanup-failure cases. Do not transplant its older runtime. |
| `brain/memory-context-provenance-integrity` | 64 ahead / 2,071 behind; 26 files | Broad historical runtime and memory-context stack; decompose individual contracts only. |
| `brain/idempotent-plan-submission` | 107 ahead / 2,071 behind; 36 files | Large plan/conversation stack; reconcile individual idempotency semantics against current durable task and conversation stores before recovery. |
| `architecture/shared-yuki-application-runtime` | 1,058 ahead / 2,071 behind; compare response capped at 300 files | Historical broad integration stack; not a safe merge unit. |
| `architecture/main-entrypoint-contract-tests` | 104 ahead / 2,071 behind; 37 files | Main already has a lightweight lazy dispatcher; inspect only missing contract coverage, not the branch's old runtime ancestry. |
| `api/owner-review-reconciliation-v1` | 425 ahead / 2,140 behind; 65 files | Broad review/reconciliation stack; no wholesale integration. |
| `ci/full-suite-supported-python-matrix` | 1 ahead / 2,045 behind; 1 file | Its older workflow lacks main's immutable-commit concurrency grouping and current installed-CLI/desktop/provider job structure. Keep main's workflow. |
| `feature/multilingual-local-memory-retrieval` | 10 ahead / 2,892 behind; 6 files | Main already contains the selective Unicode-aware lexical retrieval recovery. Do not add its separate scoped-memory facade. |
| `feat/hybrid-memory-retrieval` | 10 ahead / 2,942 behind; 7 files | Useful algorithm and ACL test reference; collective vault is not the canonical owner-encrypted memory store. |
| `feat/desktop-onboarding-state-machine` | 46 ahead / 2,178 behind; 28 files | Main has the hardened onboarding state object and tests. The missing work is launcher/UI composition, not replacing the state implementation. |
| `feat/inference-job-reservation-binding-20261121` | 60 ahead / 2,178 behind; 12 files | Stale reservation saga; main has since added stronger encrypted journaling, fencing and revocation recovery. Keep the 503 guard. |
| `feat/specialist-worker-readiness-handshake` | 368 ahead / 2,137 behind; 99 files | Large historical worker stack; no wholesale merge. |
| `feat/worker-fleet-operational-reports` | 391 ahead / 2,137 behind; 103 files | Large historical worker stack; no wholesale merge. |
| `integration/approval-bound-sandbox-execution-foundation` | 1,636 ahead / 2,071 behind; compare response capped at 300 files | Very large divergent security/runtime stack; recover only independently reviewed contracts. |

### Runtime composition observations

- `main.py` remains the correct single entry point: it lazily dispatches terminal, desktop, web and CLI surfaces. Do not turn it into a monolithic application implementation.
- The web launcher already composes authenticated owner memory, consent-gated learning, the shared task journal, provider management, specialist control plane and reservation-aware inference services. Its task execution is intentionally inert without a trusted worker/approval path.
- The desktop launcher composes a separate desktop surface and currently instantiates four generalist agents; it does not yet instantiate the hardened onboarding state machine or the 100-profile catalog.
- Main's README explicitly says the project is not production-ready. No release status should be upgraded based on branch counts or module presence.

### Recovery and verification decision

No candidate in this pass was safe to merge wholesale. In particular, the old CI workflow is weaker than current main, and the short consent-memory branch is superseded by newer resource-lifecycle guarantees. No source file was changed in this pass because the available GitHub connector does not provide a local execution environment to run focused regression tests before committing source changes.

This is a source/compare review, not a test run. No PR was created, merged, closed or retargeted. No branch was rewritten or deleted.


## Release blocker and open-work triage — 27 December 2026

**Reviewed main:** `3e7f9467fe048fc292fe364af95778d750cf1829`.

### Exact-main CI state

The push workflow inventory for this commit returned 17 runs: 15 queued and 2 pending. The combined-status endpoint returned no status entries. No run has provided a passing result in this snapshot. The Actions queue is not evidence of test failure or success; obtain actual job execution and logs before changing tests or claiming a pass.

### High-priority open PR review

| PR | Current status | Decision |
|---|---|---|
| #8 — Phase 9 agent organization | Draft, 3 commits, 3 files, 420 additions; in-memory task dictionary and callback approval | Do not merge or wire into production. Preserve its 120-role taxonomy as a planning reference only. Use the existing durable task store, authenticated one-shot approval and audit path; no in-process privileged dispatch. |
| #1545 — POSIX specialist worker fleet | Draft, 17 commits, 9 files; POSIX fork and single-threaded host bootstrap | Not a cross-platform desktop worker solution. Do not enable in production; require spawn-safe child bootstrap and OS isolation. |
| #1593 — intelligence / ASI assessment | Draft and divergent; main already has read-only status, nine-dimension benchmark catalog and roadmap | Do not duplicate; continue implementing real benchmarked capability behavior. |
| #1595 — consent-gated learning | Draft, 186 commits, 41 files; large divergent integration | Main already has owner-scoped consent, preference/experience stores and reconciliation. Review individual missing API/UI integrations only. |
| #1492 — 100 specialist profiles | Draft; main already has the newer 100-profile catalog and local worker composition | Do not merge older catalog. Desktop parity remains incomplete. |
| #1614 — OpenAI SDK major update | Non-draft, two requirement-file changes, mergeable metadata true | Do not merge on metadata alone. Exact supported-platform adapter/import/API compatibility evidence is still required. |
| #604 — device capacity reservations | Draft reservation service and scheduler integration | Useful foundation, but does not complete the owner-authorized pre-claim inference admission saga. |
| #1088 — reservation cancellation/recovery | Draft, 229 commits and 12 files on old stacked lineage | Do not merge wholesale; adapt individual invariants to current encrypted journal and fencing contracts. |
| #1592 — trusted built-in approval | Draft, broad divergent stack | Main already has the trusted built-in approval foundation. Reconcile only narrowly scoped missing revocation/audit behavior. |
| #1580 — desktop specialist runtime | Draft and divergent | Reconcile against the desktop's exact task store, authenticated owner and approval authority; no second worker/task authority. |

### Open issue reconciliation

- **#9 / PR #8:** Keep the Phase 9 organization PR unmerged. The issue's original 7-errors/1-failure report is historical; the current mainline code has since changed. Current exact-main workflows are queued/pending, so obtain actual job logs before diagnosing present failures.
- **#559:** The original missing-module diagnosis is now stale: `core/device_pairing.py`, `automation/local_inference_worker.py`, and `automation/remote_inference_client.py` are present on main. Keep the issue open until exact-main full-suite and inference-specific tests pass.
- **#576 / #568:** Reservation service and worker-claim fencing are present; owner-authorized pre-claim job admission, ambiguous cross-database recovery and fault-injection acceptance remain blockers. Keep create/retry fail-closed with HTTP 503.
- **#347 / #367:** Desktop onboarding and the Linux/Windows packaged-artifact first-run acceptance remain open. State-machine modules alone do not constitute a usable packaged desktop product.
- **#339 / #345:** Persistence hardening and durable task idempotency have substantial mainline coverage, but multi-process/disk/crash/restore evidence and OS-isolated skill execution remain open release gates.

### Current execution decision

No PR is safe to merge solely because GitHub reports `mergeable=true`. No workflow run was green in this snapshot, and no local test execution environment is available through the current GitHub connector. Therefore this pass does not change production source code or weaken admission/approval/worker fences. The next source implementation remains the distinct owner-session pre-claim admission coordinator; the existing worker-claim journal must remain claim-bound.
