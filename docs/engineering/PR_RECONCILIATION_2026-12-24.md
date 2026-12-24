# Legacy PR reconciliation — 24 December 2026

## Snapshot and scope

- Canonical branch: `main`
- Initial review head: `a000183b33a90066dcca551eb1c4181ebca4d9f0`
- Latest main head after selective ledger recovery and this document update: recorded in the GitHub commit history.
- This review inspected four pages of branch search results (400 branch names), selected PR file inventories, current mainline modules, and the exact PR #1606 head's GitHub Actions run.
- This is a selective integration assessment, not a complete repository-wide audit. More branch pages and open PRs remain to review.

## PR #1599 — owner-operation fencing and memory lifecycle

- PR: https://github.com/trivenico/Yuki/pull/1599
- Head: `6c0f7b22d2768b03f08b3a98eefbfc5ec16a13df`
- Base: `integration/approval-bound-sandbox-execution-foundation`
- Changed-file inventory: 62 files.
- Relevant additions include `core/postgres_owner_operation_coordinator.py`, durable owner-operation leases and generation fences, context-use draining, owner audit-chain events, and stronger owner-memory fencing.
- Main already has `core/owner_memory_service.py`, but does not have the PostgreSQL coordinator module.
- The PR's coordinator is a substantial production-storage component and must be evaluated with PostgreSQL migration, pool lifecycle, concurrency, failover, and integration tests before adoption.
- The PR description explicitly states that its owner-memory deletion primitive is not a complete account-erasure workflow and that a real distributed fence must be supplied by the host.

**Decision:** do not merge or copy the PR wholesale. Review the coordinator and memory lifecycle as a dependency chain, then port only after compatibility and exact-head tests.

## PR #1598 — selective account-erasure ledger recovery

- PR: https://github.com/trivenico/Yuki/pull/1598
- Reviewed head: `6afab8689ee3921137011f244afb6074b86f3209`
- Changed-file inventory: 63 files.
- Selectively recovered only `core/account_erasure_ledger.py` and `tests/test_account_erasure_ledger.py` onto current `main`.
- The ledger persists owner-bound idempotent requests and 13 ordered stages, exposes sanitized status, keeps a permanent erasure/restore tombstone, and requires current lease ownership plus evidence for stage completion.
- Expired worker leases are not stolen merely because time elapsed: reclaim requires a trusted external worker-fence callback and a separate verifier for one-time evidence bound to owner, request, stage, prior worker, lease-token digest and attempt.
- The ledger uses the existing `core.sqlite_file_security.prepare_private_sqlite_path` helper. It performs metadata/state coordination only; it does not itself delete conversations, memories, credentials, backups, or remote grants.

**Decision:** this is a foundation-only port. The coordinator, supervisor, worker, API, and subsystem adapters remain unintegrated. No account-erasure request can be presented as complete merely because this ledger exists.

## PR #1606 — account erasure and runtime integration

- PR: https://github.com/trivenico/Yuki/pull/1606
- Head: `96eacbaa6c8d3a213689472cc05d0b3edcfd6700`
- Base: `fix/knowledge-runtime-protocol-contracts-dec19`
- Changed-file inventory: 272 files.
- Main currently lacks the account-erasure ledger, coordinator, supervisor, scheduler, worker, authenticated erasure API, artifact registry, OAuth erasure service, and Knowledge Core erasure adapter from this stack.
- Main does already contain several potential integration dependencies, including the conversation store, built-in auth, owner memory, learning service, OAuth credential vault, device pairing, and SQLite file-security helpers.
- The PR is a broad stacked change. Its branch history is materially divergent from main, so the branch cannot be treated as a clean fast-forward or a ready-to-merge patch.

### Exact-head CI evidence

The inspected run is [Yuki quality gates #59605](https://github.com/trivenico/Yuki/actions/runs/50722500462), on the exact head SHA above. It completed with failure.

Observed failures from its job logs:

1. **SQLite file-handle cleanup on Windows:** multiple tests failed during temporary-directory teardown with `PermissionError: [WinError 32]` for SQLite database files, including cloud-consent approval and durable task engine tests.
2. **Desktop path normalization:** macOS and Windows assertions expected the original temporary path, while the implementation passed the canonicalized/resolved path.
3. **Shared desktop bridge contract:** macOS and Windows shared-desktop composition tests failed because their specialist-controller fakes did not implement the newly required `preview_remote_skill()` method.
4. **Runner interruption:** one Ubuntu shard log recorded a runner shutdown signal and cancellation. This is distinct from a deterministic assertion failure.

Other focused workflows on that PR head completed successfully, including specialist worker/audit, authentication, owner-memory security, cloud consent/routing, device revocation, skill proposal safety, workflow engine safety, and several agent/runtime suites. Those successes do not override the failed overall quality gate.

**Decision:** keep the PR unreconciled. Fix the fixture/resource lifecycle, cross-platform path contract and desktop interface compatibility on a coherent branch before considering any selective port. Re-run the complete quality gate on the exact resulting head.

## PR #1608 — OAuth erasure composition

- PR: https://github.com/trivenico/Yuki/pull/1608
- Head: `3899f18947b2b2ae3db086df75f6a53d1ec1270b`
- Base: `integration/conversation-erasure-knowledge-dec19`
- Changed-file inventory: 6 files.
- This composes OAuth erasure into the account-erasure runtime and depends on the broader account-erasure and trusted work-fence contracts.

**Decision:** do not import it ahead of the account-erasure foundation. Verify provider revocation receipts, ambiguous remote outcomes, local token tombstones, key-reference inventory, and retry/reconciliation semantics as one lifecycle.

## Earlier main-based PRs — capability overlap check

### PR #1474 — owner-scoped memory in conversations

- PR: https://github.com/trivenico/Yuki/pull/1474
- Head: `1a7194bc624bae7127163040d3548a5101ee4ec9`
- Four changed files; five commits ahead of its main base at review time.
- The substantive implementation is already present on current `main`: `ConversationService.memory_for_owner`, `build_conversation_application_runtime(memory_for_owner=...)`, and retrieval through `build_memory_context_system_text`.
- The production API composition is also wired: `api/runtime.py` passes `memory_service.context_for_owner` into the conversation application runtime, while the launcher supplies the owner memory service. Retrieval is owner-scoped and consent-checked by the memory service.
- The PR's exact-head Yuki quality-gate workflow ended in failure. Its Ubuntu job log showed a runner shutdown/cancellation; the Windows job also failed, and its logs were not available in the inspected response. Several installed-CLI/platform jobs passed. No duplicate port was needed because the implementation is already in main.

### PR #1473 — task-contract-bound specialist approvals

- PR: https://github.com/trivenico/Yuki/pull/1473
- Its approval fingerprint binds agent identity, task ID, description, capabilities, dependencies and approval requirement.
- The same fingerprint construction and privacy-preserving approval reason are already present in `core/agent_orchestration.py` on current `main`, with regression coverage in `tests/test_agent_orchestration.py`. No duplicate port was needed.

### PR #1465 — bounded agent result validation

- The current mainline orchestration imports and applies `validate_agent_result` before accepting handler output; `core/agent_results.py` and orchestration regression tests are present. This capability does not need to be re-imported from the older branch.

## Earlier capability branches — learning, evolution, UI and OAuth

### PR #1380 — consent-aware experience ledger

- PR: https://github.com/trivenico/Yuki/pull/1380
- The `learning/experience_store.py` module and its tests are already present on current `main`; do not import a duplicate ledger.
- The current integration work is the bounded reconciliation/supervisor lifecycle already tracked under PR #1595, not a second signal store.

### PR #1381 — guarded autonomous evolution

- PR: https://github.com/trivenico/Yuki/pull/1381
- The branch adds a small immutable state machine for proposed, validated, approved, staged, active, rejected and rolled-back candidates.
- It is not on current `main`. I did not port it because the current draft treats caller-supplied `actor_id` / `operator_id` strings as approval evidence; those are not cryptographically or server-side bound to an authenticated owner/approval receipt. The state machine is also in-memory only and cannot itself prove that test/evaluation digests came from trusted CI or that staged/rollback references are immutable.
- Its useful direction is retained: generated improvements remain inert until isolated tests, independent evaluation, authenticated human approval, immutable staging and rollback evidence are verified by separate trusted services.

**Decision:** redesign against the central approval/audit contracts before implementation. Do not expose this draft as a security boundary or enable autonomous code/skill/model activation.

### PR #1383 — live JARVIS cockpit UI

- PR: https://github.com/trivenico/Yuki/pull/1383
- Three changed files: web chat HTML, CSS and JavaScript. Its exact-head quality-gate run was cancelled; other focused workflows passed.
- This is a UI-only slice and its companion integration PR #1384 depends on a separate authenticated task-activity path. I did not copy the UI without verifying the backing API, authorization and live update contract.

**Decision:** keep as a UI candidate until it is integrated with authenticated task/event APIs and the existing web workspace, then test end-to-end.

### PR #1349 — OAuth lifecycle and device security

- PR: https://github.com/trivenico/Yuki/pull/1349
- 57 changed files and a highly divergent history (220 commits ahead / 1,429 behind current main at comparison).
- Main already contains substantial OAuth authorization, connection registry, credential vault, refresh, device pairing and HTTP authentication boundaries. The old branch needs per-file security review against current modules; wholesale import would risk replacing newer implementations.

**Decision:** review only missing, compatible tests or narrowly scoped gaps. No bulk merge.

## Mainline integration gaps

1. **Account erasure:** the durable 13-stage request ledger is now present on `main`; next integrate the coordinator, active-work fence, bounded worker/supervisor, authenticated intake, subsystem adapters and final verification as one coherent vertical slice. Unavailable stores, remote providers, logs, replicas and backups must remain blocked; no stage may report success without authoritative evidence.
2. **Owner-operation fencing:** integrate the PostgreSQL coordinator only with explicit migration and production-storage acceptance; make every relevant owner-data write and read boundary enforce the current lease/generation.
3. **OAuth and device credentials:** bind all credential writers to the same owner-work fence; remote revocation must be confirmed and ambiguous outcomes must require operator reconciliation.
4. **Cloud inference:** the current hybrid provider has a request-scoped principal gate, but the ordinary conversation execution path does not yet supply a trusted principal end-to-end. Cloud dispatch remains fail-closed.
5. **Desktop/runtime contracts:** preserve the existing modular composition and keep `main.py` as the lightweight entry point rather than moving domain logic into it.

## Intelligence and implementation policy

- Everyday conversation may improve owner-approved memory, retrieval, preferences and task workflows. It must not silently retrain foundation-model weights or store sensitive information without consent.
- AGI/ASI remain long-term research objectives, not capabilities Yuki can currently claim.
- Python remains the application/control-plane foundation. Rust, CUDA/C++, Triton, JAX, Mojo/MAX and TypeScript should be introduced only at measured subsystem boundaries with tests and deployment support.

## Validation and change policy

- At the initial inspection, 17 push-triggered workflows for main head `a000183` were queued. The selective ledger commits have no confirmed completed workflow result in the available run query yet.
- No local test suite was run during this review; the newly ported ledger regression suite is awaiting GitHub Actions validation.
- No PR was created, merged or closed. No branch was deleted or retargeted.
- This document records findings and decisions; it does not claim that account erasure, cloud authorization, or production readiness is complete.
