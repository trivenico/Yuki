# Yuki integration reconciliation — 19 December 2026

This document records the integration state observed while preparing the personal MVP release. It is an engineering inventory, not a claim that every listed branch is merged, tested together, or production-ready.

## Release principle

Ship a small, dependable personal assistant before enabling every advanced capability. Keep the usable MVP and research workstreams separate:

- **MVP:** clean installation, secure provider configuration, authenticated chat, persistent conversations, owner-scoped memory, bounded planning, approval-bound task execution, cancellation, recovery, logs, backup/restore, and a working desktop/web entry point.
- **Advanced intelligence:** retrieval, consent-controlled preference learning, evaluation-driven adaptation, specialist coordination, long-context/memory policies, multimodal interfaces, and optional hardware acceleration.
- **Research boundary:** AGI and ASI are aspirations, not present product claims. Do not describe Yuki as AGI/ASI or imply that everyday conversation updates foundation-model weights. Conversation-driven improvement should use explicit memory, retrieval, preference feedback, evaluation, and user-controlled correction.

## Integration inventory

All PRs below were observed as open draft PRs during the 19 December 2026 review. Their branch relationships and CI status must be refreshed before any merge.

| PR | Capability | Integration decision |
|---|---|---|
| #1607 | Measurable agentic-intelligence and safe-learning roadmap | Keep as documentation/research strategy; no capability claim without evaluation evidence. |
| #1606 | Citation-aware conversation runtime, owner-work fences, authenticated erasure intake and bounded service dispatch | Current privacy integration line. Keep draft until exact-head full CI, all erasure adapters, recovery, and clean-install/security acceptance pass. |
| #1605 | Knowledge tool protocol and guarded runtime contracts | Required Knowledge runtime dependency; preserve fail-closed authorization and citation validation. |
| #1603 | Reconciled Knowledge Core foundation | Integrate only through the #1605/#1606 lineage after migration and runtime compatibility checks. |
| #1602 | Quality-gate fixtures and bounded skill metadata | Review changed tests and production code separately; do not merge only to make CI green. |
| #1601 | Python 3.10–3.12 CI matrix | Reuse as CI infrastructure; require terminal results on the release head. |
| #1600 | Owner-scoped OAuth erasure adapters | Reconcile into #1606; remote revocation requires provider-confirmed receipts and must not be blindly retried. |
| #1599 | Owner memory erasure and production security bootstrap | Reconcile only after exact shared-fence and production identity review; current PR reports merge conflict. |
| #1598 | Durable account-erasure ledger and lifecycle stages | Historical source for primitives; avoid parallel merge if the same ledger/coordinator is already ported into #1606. |
| #1597 | Owner-scoped conversation deletion and fencing | Primitive source already reconciled into #1606; do not merge the divergent branch separately without diff review. |
| #1595 | Consent-gated owner preference learning | Reconcile learning service and tests into the shared runtime; preference capture consent must remain distinct from training/export consent. |
| #1594 | Classified cloud routing | Keep fail-closed. Cloud routing requires a one-shot, authenticated, task-bound consent grant and durable audit evidence. |
| #1585 | Approval-bound sandbox execution foundation | Dependency foundation for sandbox-related work; host execution is not a sandbox. |
| #1578 | Provider health and desktop specialist integration | Valuable shared-runtime integration, but full quality matrix and exact dependency lineage must pass before release. |
| #1555 and related specialist PRs | Hosted specialist control plane, manifests, activation, health, worker lifecycle, audit | Reconcile the dependency chain bottom-up; a catalog of 100 profiles is not 100 independent running models. |

## Required integration order

1. Establish one release candidate branch and record its exact base/head SHAs.
2. Reconcile shared runtime and authorization foundations first (#1498 lineage, #1585, #1603/#1605).
3. Reconcile owner-scoped privacy and memory/learning/OAuth adapters into one runtime-owned ConversationStore fence domain (#1597, #1599, #1595, #1600, #1606).
4. Reconcile specialist/task execution and desktop/API parity (#1555 lineage, #1578 and relevant task-runtime PRs).
5. Reconcile classified provider routing and sandbox execution only after explicit approval, isolation and audit evidence are verified (#1594, #1585).
6. Run full cross-platform Python matrix, security workflows, migrations, clean install, upgrade, backup/restore, recovery and end-to-end acceptance on the exact release commit.
7. Merge only after all required checks are terminal and green; no cherry-pick or branch status is a substitute for integrated acceptance.

## Runtime and privacy invariants

- Owner identity is derived from authenticated principals or trusted service-owned ledger rows, never request-body fields.
- Memory, learning, Knowledge, OAuth, and artifact deletion adapters must bind to the exact same runtime-owned owner-work fence where their contracts require it.
- A deletion stage remains pending or blocked when an adapter, provider receipt, destination fence, or authoritative verification is unavailable.
- Never report erasure complete because local metadata was removed while remote credentials, backups, replicas, exports, logs, or keys remain unverified.
- Keep scheduler dispatch opt-in and host-owned; the HTTP intake must not select worker identity or dispatch arbitrary work.
- Persist only sanitized evidence references and reason codes; never log tokens, raw file paths, or provider secrets.
- Retain explicit recovery, cancellation, idempotency, and cross-owner isolation tests.

## AI/ML and systems architecture

Python remains the canonical orchestration/control plane. TypeScript owns the web/desktop UI surfaces. Rust is appropriate for narrow security-sensitive components where its ownership model materially reduces risk. C++/CUDA, Triton, JAX, Mojo/MAX and similar acceleration stacks are optional implementation backends behind versioned interfaces; adopt them only after profiling shows a measurable bottleneck and CI can cover supported hardware. Do not introduce multiple runtimes merely for language count.

Do not train foundation-model weights from raw everyday conversations by default. A safer continual-improvement loop is:

1. Extract candidate facts/preferences with provenance and confidence.
2. Ask for consent before persisting sensitive or durable personal context.
3. Store owner-scoped, editable and deletable memory with retention controls.
4. Retrieve only relevant, authorized context at inference time.
5. Capture explicit feedback separately from training/export consent.
6. Evaluate changes against regression, privacy, safety and task-success benchmarks.
7. Promote model, prompt, tool or retrieval changes only through versioned releases and rollback.

## Readiness evidence

The #1606 head observed during this review is 8554290664d5c956b44574c9f8ab63d4dfc2f97e. On that exact head, several targeted workflows had completed successfully (execution evidence, dependency audit, durable workflow store, workflow safety, authentication regressions, and inference payload encryption). The full Yuki quality matrix was still pending; the pull-request matrix had many queued jobs; learning and cross-platform runtime checks were not all terminal. These are partial checks, not a green release matrix.

Yuki remains a restricted developer preview. No production-ready claim, completion percentage, or calendar delivery date is justified until Gate A MVP acceptance passes on one exact release commit.

## Additional production integration findings — 19 December 2026

Review of `api/launcher.py`, `api/runtime.py`, `core/owner_memory_service.py`, and `learning/service.py` confirms an important boundary that must not be papered over:

- The local launcher currently constructs `OwnerMemoryContextFactory` and `OwnerLearningService` in non-strict mode. These are not equivalent to the encrypted `OwnerMemoryService` and its erasure adapter.
- Strict/public production mode deliberately omits memory, learning, device pairing, inference jobs, income opportunities, OAuth, specialist coordination, MCP, and sandbox surfaces until their central authorization and resource ownership contracts are composed. The strict-mode guard in `build_conversation_runtime` rejects these feature dependencies rather than silently exposing partially authorized services.
- The runtime accepts an opt-in `AccountErasureScheduler` and owns its ASGI lifespan start/close, but `api/launcher.py` does not construct a complete deployment-owned erasure supervisor or its adapters. Passing a scheduler remains a host bootstrap responsibility.
- `OwnerMemoryService` and `OwnerLearningService` can accept a work-fence store, but the canonical launcher does not yet create and inject them against the exact `ConversationStore` instance owned by the conversation application runtime. Do not instantiate a second fence store and call it shared.
- `KnowledgeCoreErasureService` requires a caller-owned, idle SQLite connection at the canonical Knowledge schema version. `OAuthErasureService` requires the exact shared fence plus registry/vault and a trusted provider revoker. The artifact registry requires trusted inventory, deletion-receipt, destination-fence and authoritative status verifiers. These are deployment contracts, not safe defaults to synthesize inside the generic local launcher.

### Required next implementation slice

1. Refactor application composition to expose a single runtime-owned owner-work-fence handle before dependent stores are constructed, without allowing feature adapters to create their own independent fence databases.
2. Add an explicit `RuntimeServices`/composition object for optional services, with typed dependencies, lifecycle ownership, and validation of object identity for every shared-fence adapter.
3. Implement a deployment bootstrap contract that supplies production auth/audit, canonical Knowledge DB, OAuth registry/vault/provider revokers, artifact inventory/evidence verifiers, and trusted service identity. Reject incomplete configurations before startup.
4. Add one integration test that builds the composition root and verifies exact fence object identity across memory, learning, Knowledge, OAuth and artifact adapters; then exercise one stage at a time, restart/recovery, adapter outage, and cross-owner isolation.
5. Keep public/strict mode feature-disabled until those tests and authorization checks pass. Do not loosen `build_conversation_runtime` strict-mode guards to make features appear available.

### Exact-head CI snapshot after documentation commit

Commit `fcf471d38dac8232a0cfbd6e6af3666d5d1eefe0` triggered seven push workflows. Durable workflow store, dependency manifest audit, workflow engine safety, authentication/login regressions and execution-evidence staging had completed successfully. The full Yuki quality gate and inference payload encryption workflows were queued. The PR matrix had consent-aware learning and two Phase 82/93 checks running, many platform/security/unit jobs queued, and several specialist/runtime gates completed. This snapshot is partial; it is not a green matrix.

### MVP usability decision

The quick-start documents a real CLI and local web flow, but the repository's own release-readiness gate still requires a clean install on the target OS, a successful live provider probe, persistent chat and memory acceptance, approved task execution/recovery, backup/restore, and all relevant exact-release CI checks. The current strict-mode production path intentionally exposes only a narrower authenticated surface. Until Gate A is complete, describe Yuki as a developer preview and do not advertise production deployment.
