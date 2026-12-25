# Mainline engineering audit — 2026-12-25

## Scope and evidence

This is a targeted mainline audit, not a claim that every historical PR, issue, or branch has been reviewed. The canonical branch was read at:

- `main`: `742547a018840eb0895836ca988f09b17e5d228b`

The audit checked the canonical launcher, hosted specialist runtime, provider factory/hybrid routing, specialist audit API composition, relevant open PR metadata and patches, and specialist-related branches. No PR was created, merged, closed, retargeted, or otherwise modified. No branch was changed or deleted.

## Verified mainline state

- `main.py` remains a small standard-library dispatcher for terminal, desktop, web, and CLI entrypoints. Domain composition stays in runtime modules.
- The hosted specialist control plane is composed by `automation/hosted_specialist_runtime.py`. It includes the curated specialist catalog, manifest store, activation registry, health stores, and a hosted task runtime whose authorization callback denies execution.
- The authenticated web launcher composes the hosted specialist control plane and durable specialist-tool audit store. `api/runtime.py` mounts the authenticated audit and specialist registry APIs.
- The local Brain runtime composes the hosted specialist registry and shares activation/provider-health dependencies with its worker runtime. Specialist activation remains explicit; catalog presence does not activate a handler.
- The cloud consent store and hybrid provider authorization seam exist. The standard web launcher does not supply the trusted principal, approval verifier, and request-bound authorization gateway required for cloud dispatch. Cloud execution therefore remains disabled/fail-closed.
- The local inference worker and reservation lifecycle are present, but the authenticated reservation-backed admission path remains unavailable when the reservation service is configured. Do not remove the fail-closed response until pre-claim reserve/bind and crash recovery are complete.
- The web launcher remains loopback-only; public deployment is not enabled by this audit.

## PR and branch recovery findings

### Specialist worker deployment chain

Reviewed PRs #1534, #1535, #1536, and #1537, plus related PRs #1550–#1555, #1578, and #1583.

- Activation governance, specialist manifests, provider health, authenticated specialist audit, manifest-authorized read tools, and hosted control-plane composition are already represented on `main`.
- The local Brain activation/provider-health integration from #1583 has already been selectively adapted into mainline composition. Its source PR remains open/draft; no PR state was changed.
- The host-injected worker process-manager and deployment-composition layer has since been selectively recovered onto `main` (`automation/worker_process_manager.py`, `automation/specialist_worker_deployment.py`, and focused tests). It validates activation and manages an injected adapter, but no production OS process adapter, readiness protocol, resource isolation, secret boundary, or automatic recovery is supplied. The interface alone does not make specialist deployment production-ready.
- The old #1536 provider-health patch is not compatible as-is: it wraps `_connect()` in `closing()`, while mainline `ProviderHealthStore._connect()` is already a contextmanager that yields a connection and closes it in its `finally` block. Applying that patch would break the current connection contract. Keep the current mainline implementation.
- The specialist deployment branch is heavily stacked and diverged from main. Do not merge the full branch or import its 100+ commit stack wholesale.

### Cloud-consent chain

Reviewed #1610 and #1611. The request-bound grant store exists on main, but the canonical web launcher does not construct the complete trusted approval and gateway composition. Preserve fail-closed behavior until the end-to-end identity, owner approval, exact request binding, audit, provider-switch, and revocation path is tested.

### Broader integration branches

PR #1606 and related branches contain a large accumulated integration stack with account erasure, device revocation, inference reservations, cloud consent, and other changes. Its head is thousands of commits ahead of and substantially diverged from main. The PR itself documents unfinished recovery, launcher, security, and exact-head CI work. Do not merge it wholesale; recover capabilities only after file-level compatibility and security review.

## Exact-head CI snapshot

For main SHA `83550aad8054bdcd2695acfbb5d916272b741fdd`, GitHub reports 17 push-triggered workflow runs: 12 queued and 5 pending, with no completed conclusions. The combined commit status has no status entries. No local tests were run in this session. This is not a green CI result.

## Next safe engineering order

1. Complete exact-head CI and investigate any failures on the current main SHA.
2. Implement and validate a real host-owned worker process adapter with OS isolation, bounded resource policy, readiness handshake, shutdown, and crash recovery before exposing specialist execution.
3. Complete request-bound cloud-consent composition through authenticated owner approval and every provider creation/switch path; keep cloud dispatch disabled until accepted.
4. Complete inference reservation pre-claim admission and durable recovery without weakening claim-token, encryption, or no-replay guarantees.
5. Finish account-erasure coordination across all stores, credentials, remote grants, backups, replicas, and recovery journals before claiming account-wide erasure.
6. Continue the PR/branch audit in dependency order, comparing each capability against main and porting only independently validated, non-duplicate changes.

## Implementation policy

Python remains the orchestration and integration layer; TypeScript remains the UI layer. Rust, CUDA/C++, Triton, JAX, or Mojo/MAX should be introduced only for measured bottlenecks with reproducible benchmarks, tested fallbacks, and parity coverage. Everyday conversation can improve Yuki through consent-controlled memory, retrieval, feedback, and advisory learning signals; it must not silently retrain foundation-model weights. AGI/ASI are research ambitions, not current capabilities or release claims.


## Follow-up: specialist process lifecycle recovery — 25 December 2026

After this audit, the host-injected lifecycle abstraction and deployment composition were selectively recovered onto main:

- `automation/worker_process_manager.py`
- `automation/specialist_worker_deployment.py`
- `tests/test_worker_process_manager.py`
- `tests/test_specialist_worker_deployment.py`

The manager validates the exact activation registry, checks active trusted bindings before launch, rejects duplicate starts and immediate process exits, supports cooperative stop/join, and prunes exited handles without restart or task replay. The deployment factory shares the runtime, activation registry, and agent health store. Construction is side-effect free; no worker starts automatically.

The old POSIX adapter branches were inspected but not merged. Their fork-only implementation requires a single-threaded main-thread bootstrap, does not provide OS resource limits or a hardened secret/environment boundary, and its adapter signature/readiness contract does not match the recovered manager interface. It is not safe to wire into a running web/desktop host as-is. A production adapter still requires a separately reviewed process bootstrap, readiness handshake, resource isolation, secret policy, and lifecycle tests.

For the updated main SHA `c74de9eab948a6ffb2b21ba53125a31844809572`, GitHub reported 17 push-triggered workflow runs: 12 queued and 5 pending at the time of inspection, with no completed conclusions and no combined status entries. No local test run is claimed.


## Follow-up: legacy intelligence and release-gate recovery audit — 25 December 2026

The current `main` already contains substantial portions of several still-open draft PRs; open PR status is not proof that a capability is absent:

- **#1591 — production release evidence gate:** `core/production_release_gate.py`, `docs/PRODUCTION_RELEASE_GATE.md`, `tests/test_production_release_gate.py`, and the `release gate` CLI surface are present on `main`. The gate correctly reports all twelve areas as unverified and returns a blocked result. It is a checklist, not an evidence collector or cryptographic release attestation.
- **#1593 — intelligence status and ASI research catalog:** `intelligence/status.py`, `intelligence/benchmark_catalog.py`, and the intelligence CLI surface are present on `main`. The catalog is evidence-oriented and unscored; this does not establish AGI/ASI capability.
- **#1595 — consent-gated preference learning:** the owner-scoped preference store, consent/service lifecycle, authenticated API (`api/learning.py`), runtime composition (`api/runtime.py`), launcher injection (`api/launcher.py`), CLI controls, local one-shot reconciliation worker, and regression tests are already present on `main`. The remaining useful slice in the divergent draft is an opt-in supervised reconciliation loop and its single-host maintenance lease; its original launcher assumptions must not be imported wholesale into the multi-owner web runtime. Preference feedback is not model training.
- **#1602 — quality-gate fixture and skill metadata fixes:** the bounded upstream skill metadata parser is present in `core/skill_packs.py`; the PR's full set of test-fixture corrections has not been established as present. Review each remaining test change against current CI failures rather than copying the patch wholesale.
- **#1606 — broad conversation erasure integration:** still a large, multi-subsystem stack (272 changed paths in the inspected PR file listing). It is not a safe wholesale merge candidate. Its individual account-erasure, OAuth, device-revocation, reservation, and learning changes require file-level dependency and exact-head CI review.

## Current repository inventory and limits

- The repository default branch is `main`; the inspected open-PR search returned many still-open draft stacks, including duplicate/superseded work. No PR or issue state was changed.
- The branch search is paginated; the first two pages exposed a large set of historical feature, audit, integration, and dependency branches. This is not a complete audit of every branch.
- The open-issue count reported by GitHub is 1,156. This turn did not inspect every issue; no issue was closed or edited.
- No PRs were created, merged, closed, retargeted, or modified, and no branch was changed or deleted in this follow-up.
- `main.py` remains a lightweight lazy dispatcher. Runtime composition and feature logic belong in their domain modules; the single entry point should route to supported surfaces without collapsing the application into one file.


## Follow-up: opt-in local learning reconciliation supervision — 25 December 2026

Selected the supervisor/lease portion of draft PR #1595 for the local single-owner runtime only:

- `automation/maintenance_lease.py` provides a private SQLite single-host lease with generation fencing and finite clock/TTL validation. It is not a distributed lock or a cross-database transaction fence.
- `automation/learning_reconciliation_supervisor.py` adds a bounded health-reporting loop with exponential backoff and optional lease coordination. Construction does not start a thread.
- `automation/local_worker_runtime.py` composes the supervisor for the trusted local operator. The host must explicitly call `start_learning_reconciliation()`; runtime construction and import do not start it. Shutdown joins the reconciliation thread before closing provider-backed worker resources.
- Hosted multi-owner deployments are intentionally not wired to this local supervisor. They need a trusted multi-tenant maintenance principal/owner enumeration contract and lifecycle ownership appropriate to the hosting platform.
- This is an opt-in local maintenance loop, not proof of production readiness. It has no distributed lease guarantee, no automatic hosted startup, and no foundation-model training behavior.



Exact-head validation snapshot after the local learning supervisor recovery: GitHub reports 17 push-triggered workflow runs for `1736607d463401edef852e1ddef63413a08a9ab1` (15 queued, 2 pending, no completed conclusions) and no combined status entries. No local test run is claimed; this is not a green CI result.


## Follow-up: bounded specialist worker readiness — 25 December 2026

Recovered the useful startup-readiness portion of the old #1446/#1536 worker-manager lineage into the canonical mainline manager:

- The adapter now supplies a process-shared readiness event as well as a cooperative stop event.
- The manager signals readiness only when `WorkerSupervisor.run_forever` publishes its initialized `running` health state.
- Startup has bounded monotonic readiness and polling timeouts. Early exit is rejected; a process that ignores cooperative stop remains tracked as `starting_failed_stopping` so an operator can retry stop rather than losing its handle.
- The deployment factory exposes the readiness timeout settings. Tests were extended for the new adapter contract and startup timeout handling.

The old POSIX adapter is still not merged: it uses `fork`, requires a single-threaded main-thread bootstrap, and lacks OS resource quotas, sanitized environment construction, secret isolation, and a production deployment contract. The readiness enhancement is not a substitute for those controls. No standard launcher starts this worker.

Exact-head CI snapshot for `742547a018840eb0895836ca988f09b17e5d228b`: 16 push-triggered workflow runs (15 queued, 1 pending) and no completed conclusions; combined status has no entries. No local test run is claimed.

## Follow-up: non-blocking worker startup coordination — 25 December 2026

The worker process manager now reserves a worker identity under its lock, then releases the manager-wide lock while the adapter creates the process and while readiness is awaited. This prevents a slow or stuck worker bootstrap from blocking health snapshots and unrelated worker starts. Snapshots report an explicit `starting` state; duplicate starts remain rejected; stop requests during startup return a bounded, explicit `worker_start_in_progress` error. Handles are retained only when a child may still be alive and require operator stop/retry; exited handles are removed without restart or task replay.

A focused threaded regression verifies that a health snapshot remains responsive while startup waits for readiness. The tests use a fake adapter and therefore validate manager coordination only; they do not validate OS process isolation or a real child bootstrap.

The exact-head CI must be checked on the resulting main commit. No local test execution or green CI result is claimed. The production adapter, OS resource enforcement, sanitized child environment, secret boundary, real-process integration tests, and crash recovery remain outstanding.

## Worker readiness test fidelity follow-up — 25 December 2026

The worker-process manager regression adapter now starts the supplied worker target in a real test thread for the normal-ready path. This exercises the actual `WorkerSupervisor.run_forever(on_health=...)` callback; readiness is no longer pre-signalled by the fake adapter before the target runs. The non-ready path remains a controlled fake process state for timeout/lock-responsiveness tests.

This improves unit-test fidelity for the readiness callback but is not a real OS child-process integration test and does not validate spawn semantics, environment sanitization, secret isolation, resource limits, or process crash behavior. A production process adapter remains a separate deployment deliverable.

## Historical capability recovery and account-erasure integration review — 25 December 2026

A fresh review of the open draft stack confirms that several capabilities previously described as outstanding have already been selectively recovered into canonical `main`. Do not duplicate or wholesale-merge their historical branches.

### Capabilities verified on main

- Owner preference learning: `learning/preference_store.py`, `learning/service.py`, `automation/learning_reconciliation.py`, `automation/learning_reconciliation_supervisor.py`, and `automation/maintenance_lease.py` are present. The preference ledger stores bounded strategy identifiers and aggregate signals, not prompts/responses/files/credentials. Local-learning consent is separate from model-training eligibility; no model weights are updated.
- Intelligence assessment: `intelligence/status.py`, the benchmark catalog, and lazy CLI status/benchmark commands are present. Status is read-only; benchmark dimensions remain unassessed until real evaluation evidence exists. No AGI/ASI claim is made.
- Production release inventory: `core/production_release_gate.py`, `docs/PRODUCTION_RELEASE_GATE.md`, and `python main.py release gate` are present. All twelve areas remain `not_verified`; the command does not collect or validate evidence.
- Durable account-erasure foundations: `core/account_erasure_ledger.py`, `core/owner_erasure_fence.py`, and ledger tests are present. These are primitives, not a complete account-erasure workflow.

### PR recovery disposition

- Draft #1595 (owner preference learning): the core preference store, owner learning service, reconciliation worker/supervisor, maintenance lease, and CLI proposal/consent controls are already represented on main. Its remaining branch is not a reason to merge the stale stack. Reconcile any genuinely missing endpoint or regression individually.
- Draft #1593 (intelligence assessment/ASI catalog): its read-only status, benchmark catalog, and research boundaries are represented on main. Keep benchmark results unassessed until reproducible measurements exist.
- Draft #1591 (production release gate): its conservative twelve-area inventory is represented on main. It must remain blocked until independently verified release evidence is available.
- Draft #1598 (durable account-erasure workflow): main contains the ledger primitive, but does not contain its coordinator, supervisor, worker, authenticated erasure API, artifact registry, or complete subsystem adapters. The PR branch is heavily diverged from main (the compare API reports 1,871 commits ahead and 1,496 behind, with a capped 300-file diff). Its coordinator assumes a shared `ConversationStore` work-fence contract, whereas current main uses a distinct `OwnerErasureFence` for owner tombstones and service read/write/cleanup guards. Do not cherry-pick the coordinator or mount the API until this contract is reconciled and all adapter dependencies are independently reviewed.
- Draft #1606 (citation-aware conversation erasure integration) and #1608 (OAuth erasure composition) are stacked on historical integration bases. They are reference material only until their exact dependency contracts are reconciled against current main. Remote OAuth revocation, backup/replica deletion, exports/logs evidence, and durable crash-recovery remain unverified.
- Draft #1600 (owner-scoped OAuth adapters) and #1599 (memory erasure/security bootstrap) also require independent file-level comparison. Existing local key deletion and owner fences do not establish complete account-wide deletion.

### Required next acceptance work

1. Define one canonical owner-erasure/work-fence interface or an explicit adapter that safely bridges the existing `OwnerErasureFence`, `ConversationStore`, learning, memory, knowledge, OAuth, device and backup stores. Preserve the current fail-closed tombstone semantics.
2. Implement a host-owned coordinator with trusted worker identity and exact shared-fence validation. No user request may choose an adapter, worker identity, owner ID, or evidence receipt.
3. Keep erasure API intake unavailable until authenticated owner derivation, explicit confirmation, immediate session revocation, idempotency, recovery-token handling, and durable stage leases are wired and tested.
4. Keep each unavailable stage blocked. In particular, no empty artifact inventory may satisfy exports/logs/backups/final-verification gates, and no OAuth credential stage may pass without provider-confirmed remote revocation evidence.
5. Add fault-injection tests for every stage boundary, cancellation, crash/restart, duplicate delivery, stale lease, owner isolation, tombstone races, and partial adapter failure. Validate the exact main commit on supported CI before enabling any supervisor.

No PR, branch, or issue state was changed in this review. No local tests were run and no CI pass is claimed.
## Open PR, branch, and issue reconciliation — 25 December 2026 (latest review)

Canonical head at review: `740ebf8c3e44e9194b46949b20f8181db3e426bc`.

### Exact-head validation snapshot

The push-triggered workflow query for this commit returned 17 runs: 15 queued and 2 pending, with no completed conclusions. Combined commit status returned no entries. This is not a green CI result. Do not add a documentation-only commit on top of a code commit before checking that the code commit's exact-head workflows have completed; this repository's current workflow keys are SHA-scoped so subsequent commits do not supersede that evidence.

### PR dispositions after comparison with current main

- **#1087 / #1088 — inference reservations:** still open drafts. Their branch heads compare as 60 and 289 commits ahead respectively, but 1,604 commits behind current main; the diffs are stale. The current main already contains reservation-bound claim validation, encrypted reservation operation journaling, cancellation release intent/reconciliation, and device-revocation fencing. Keep issue #576 open: queued-job reserve/bind admission still returns `503 reservation_bound_admission_unavailable` when production reservation enforcement is enabled. Do not weaken claim-token or generation fencing to make submissions succeed.
- **#1610 / #1611 — classified cloud consent:** both remain open drafts. Main has a single-use cloud consent store, deterministic privacy-aware routing, and a HybridProvider authorization gateway seam. Main's normal provider and local Brain composition does not yet provide the trusted authenticated principal, grant service, and policy revision end-to-end. Keep cloud dispatch fail-closed; do not use a boolean `confirm_cloud` or manufacture a principal from prompts/configuration. Port only after API/launcher authenticated-principal and task-bound grant lifecycle are integrated and tested.
- **#1606 — conversation/owner erasure integration:** remains an open draft and its branch is 2,756 commits ahead / 1,497 behind current main (compare output capped at 300 changed files). It combines many unrelated historical capabilities; do not merge it. Its account-erasure coordinator/API/supervisor contracts still need reconciliation with main's separate `OwnerErasureFence` and service read/write/cleanup guards.
- **#1578 / #1555 — shared provider/desktop and hosted specialist runtime:** remain open drafts and compare as 543 / 514 commits ahead, each 1,497 behind. Their principal runtime/catalog/activation components have been selectively recovered on main. The remaining provider health, authenticated desktop composition, and host startup wiring must be compared file-by-file, not imported as historical integration commits.
- **#1444 / #1445 — worker process lifecycle:** remain open drafts. Main has the host-injected manager and deployment composition, but no production process adapter. The documented spawn-safe child bootstrap and parent-owned broker boundary remain required. Do not pass live runtime closures, DB handles, claim tokens, or secrets into a child.
- **#1429 — recurring automation:** this capability is not present on main. The PR is 71 commits ahead / 1,563 behind. Its bounded timezone/DST recurrence, idempotent due-occurrence store, and queue-only dispatch are a useful candidate for selective recovery. Its scheduler/API/service and workflow-store integration need independent review, especially host singleton and multi-owner authorization boundaries; do not merge the stack.
- **#1423 — CI event deduplication:** remains open. Its 19 workflow changes use branch-scoped concurrency, whereas current main's primary quality workflow uses exact commit SHA grouping with `cancel-in-progress: false` to preserve immutable validation evidence. Do not merge the older concurrency policy over current main.
- **#1595 / #1591 / #1593:** owner preference learning, conservative release gate, and intelligence assessment foundations are already on main as recorded above. Their open draft branches are not evidence that the features are missing.

### Open issue priority

1. **#576:** finish owner-authorized pre-claim reservation and bind coordinator with durable intent, idempotent provider operations, exact generation binding, and crash recovery. Keep admission fail-closed until acceptance tests pass.
2. **#562:** retain spawn-isolated local provider execution; add OS-enforced child resource limits and complete supported-platform exact-head acceptance.
3. **#565:** verify the device revocation/heartbeat check-use race is closed with concurrency tests and revoked presence is immediately false.
4. **#573 / #570:** verify fractional CPU and cgroup mount handling end-to-end through scheduler placement, not just discovery metadata.
5. **#1072 / #339 / #338:** complete desktop account isolation and local persistence failure semantics.
6. **#367 / #368:** finish desktop packaging and safe external skill lifecycle only after their security acceptance gates.

### Review scope and operational boundaries

This review sampled the first 100 branch-search results and the currently returned open PR/issue inventories; it is not a claim that every historical branch, all PR pages, or every issue has been exhaustively reviewed. No PR was created, merged, closed, retargeted, or otherwise modified. No branch was deleted or force-updated. No local tests were run. The current exact-head CI state above is the only validation evidence reported here.
