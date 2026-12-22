# Repository source-completion audit

**Snapshot:** 20 November 2026  
**Repository:** `trivenico/Yuki`  
**Default branch inspected:** `main`  
**Purpose:** source and integration inventory before the next broad CI/runtime campaign.

This is a repository inventory, not a release certification. Counts are from the GitHub tree, open PR pages, and open-issue search at the snapshot time. The current source tree is large, but file count and PR count are not measures of usable product completion.

## 1. Repository inventory

| Area | Count / observation |
|---|---:|
| Tracked files on `main` | 837 |
| Python test files | 257 |
| Documentation files | 159 |
| Open pull requests | 620 |
| Open issues | 31 |
| Open PRs marked draft | 488 |
| Open PRs marked ready for review | 132 |
| Open PRs targeting `main` directly | 179 |
| Open PRs targeting another feature branch | 441 |

The open PRs are heavily stacked. A large number of branches are dependent steps in long chains, not independent merge candidates. Merging by age, title, or green individual checks would be unsafe.

Top-level tracked-file distribution includes: `core/` 97, `tests/` 255, `docs/` 158, `skills/` 55, `automation/` 34, `ui/` 31, `defense/` 25, `voice/` 20, `providers/` 16, and `companion/` 14.

## 2. Main-branch source baseline

The current source already contains substantial foundations:

- Shared conversation application runtime and owner-scoped SQLite conversation store.
- Conversation generation leases, heartbeat renewal, fencing, cancellation and crash recovery.
- Provider adapters for OpenAI-compatible APIs, Ollama, Gemini CLI and hybrid routing.
- Local CLI composition with an empty guarded-tool registry by default.
- Built-in authentication, durable workflow/task state, approval gates and audit primitives.
- Desktop authentication, shared conversation/controller composition, lifecycle cleanup and optional voice services.
- Defensive security/OSINT analysis and offline PCAP/PCAPNG parsing foundations.
- Annotation, feedback, benchmark and model-evaluation foundations.
- Device pairing, persistent inference jobs, authenticated inference API, local worker and remote worker client source files.

These are foundations, not proof that every workflow is integrated or production-ready.

## 3. Highest-priority source-completion gaps

### P0 — usable personal-assistant MVP

1. **Provider-independent startup across every entry point.** The legacy `yuki.py` path has native-only selection, but the installed CLI composition in `yuki_cli.py` / `core/local_cli_runtime.py`, API runtime and desktop composition still construct provider-backed execution paths. External providers must be optional everywhere. No mock substitution in production.
2. **Native local interaction.** Build a real provider-independent command/intent layer for help, status, local memory, task inspection, planning, approvals and other deterministic workflows. Be explicit that free-form natural-language generation is unavailable until Yuki's own model exists or an optional provider is enabled.
3. **One canonical application lifecycle.** CLI, API and desktop should use the same application services, owner identity, conversation store, task runtime, memory and shutdown semantics.
4. **First-run onboarding.** Issue #347 tracks guided onboarding, capability/readiness reporting, optional provider setup, private data location, permission review and a safe first conversation.
5. **Memory and local persistence integrity.** Issues #338/#339 track concurrent JSON read-modify-write risks in task, memory, learning and audit stores. Prefer transactional storage where concurrency is expected; preserve migrations, backups and privacy.
6. **Authentication correctness and local DB protections.** Issue #553 identifies a login lockout-expiry bug; a source fix and regression test have now been pushed, pending verification. Issue #269 tracks restrictive auth database/WAL/SHM permissions.
7. **Desktop product completion.** Shared runtime and lifecycle foundations exist, but onboarding, integrated memory controls, task/activity views, diagnostics, and supported-platform packaging still need a coherent end-to-end path.

### P1 — safe execution and extensibility

- Durable task idempotency, claim fencing, lease renewal, cancellation, recovery and actor-attributed audit.
- Approval-bound tools with one consistent policy boundary across CLI, API and desktop.
- Sandboxed execution with real trusted isolation evidence before enabling arbitrary code or self-upgrade.
- Skill install/list/inspect/update/remove with pinned provenance and untrusted-content handling (issue #368).
- Backup/restore, retention, migration and failure semantics.

### P2 — defer until the personal MVP is usable

- Distributed inference/device fleet and multi-device scheduling.
- 100-role workforce, parallel fine-tuning/SFT, voice cloning, wake-word model training.
- Broad OAuth/MCP connector expansion, income operations, annotation platform expansion.
- Live host firewall changes, autonomous remediation and autonomous self-upgrade promotion.

These may be valuable later, but they must not block the first dependable local assistant.

## 4. PR and branch audit

### Mainline-relevant open PRs

| PR | Scope | Current integration concern |
|---|---|---|
| #1050 | 100-agent workforce registry | 207 files; draft; 951 commits ahead / 601 behind `main`; keep deferred |
| #1049 | SFT/few-shot learning foundations | Draft; learning pipeline is not MVP-critical |
| #1048 | system-prompt-aware model evaluation | Draft; useful later for model quality |
| #1047 | prompt-first fine-tuning gates | Docs; no model training completed |
| #1046 | specialist role manifests | Draft; do not activate role slots without ready handlers |
| #1045 | 100-role company charter | Docs; role definitions are not deployed agents |
| #1044/#1042 | consent-gated voice profile lifecycle | Optional voice extension; not required for first usable MVP |
| #1040 | desktop security dashboard integration | Open and ready; useful optional defensive UI, not core onboarding |
| #1033 | dry-run-only firewall hardening | Draft; remains plan-only |
| #1029/#1027/#1011 | wake-word controls/training/voice state | Stacked or model-training-dependent; physical-device acceptance remains |
| #1000 | desktop canonical conversation runtime | 82 files / 8,411 additions; 320 commits; targets `feat/desktop-architecture-foundation`, not `main` |
| #999 | desktop shared conversation adapter | 18 files / 2,289 additions; 63 commits; targets `feat/owner-agent-execution-component`, not `main` |
| #946 | owner-scoped persistent conversation memory | 16 files / 1,322 additions; 52 commits; targets `test/concurrent-approved-action-claim`, not `main` |
| #998–#990 | memory backup, provenance, retention and storage | Multi-PR dependency chain; review as one coherent memory lifecycle |
| #538 | remote inference worker transport | 55 commits, 29 files, about 2,500 additions; based on `feature/distributed-model-placement`, explicitly not production-ready |
| #574 | atomic device resource reservations | Draft; dependent on inference scheduling and claim fencing |

The 620-open-PR inventory includes 441 stacked PRs. Do not attempt a mass merge or automatic rebase. The next integration pass should identify one canonical branch per MVP workstream, close or supersede duplicate attempts only after preserving useful changes, and keep feature PRs small.

### Inference chain discrepancy

- PR #534 is marked merged with merge commit `a265e7f4687e3fd9e563875da25697ae47c252e0`, whose diff contains `core/distributed_model_scheduler.py`.
- That scheduler file is absent from the current `main` tree.
- PR #535's `core/device_pairing.py` and `core/inference_jobs.py` are present on `main`.
- PR #536 (local worker) is closed but unmerged; the local worker file is nevertheless present on `main`.
- PR #537 is closed but unmerged; authenticated inference routes are present through `api/inference.py` and `api/runtime.py`.
- PR #538 remains open and stacked on `feature/distributed-model-placement`.

This is a history/integration discrepancy, not a reason to blindly merge the old scheduler. The scheduler is an optional multi-device feature and remains deferred until its resource model, reservation contract and execution safety are complete.

## 5. Open issue triage

| Issue | Topic | Source-completion status |
|---|---|---|
| #553 | Login lockout re-triggers after expiry | Fix and regression test pushed; pending verification |
| #559 | Missing inference modules in CI | The named pairing/local/remote client files now exist on `main`; keep open until exact-head CI and the remaining inference chain are reconciled |
| #560 | Do not replay inference after lease expiry | Open; current `InferenceJobService.claim_next` still returns expired running jobs to `queued`; block worker activation |
| #561 | Per-claim inference fencing | Current job code has hashed lease tokens, but review the complete renewal/reclaim contract before dispatch |
| #562 | Inference wall-clock deadline and lease renewal | Open; local worker has no heartbeat and socket timeout is not a total deadline |
| #558 | Specialist worker lease renewal | Open; long-running handler lease renewal must be coordinated with worker completion fencing |
| #567/#570/#573 | Effective cgroup resources and fractional CPU | Open; scheduler/resource discovery must not overstate usable capacity |
| #568/#574/#575/#576 | Atomic resource reservations and job/reservation fencing | Open; no inference dispatch before reservation ownership is atomic and recoverable |
| #565/#566/#563/#564 | Device revocation, enrollment and heartbeat safety | Open; complete owner-authenticated pairing and immediate revocation semantics |
| #347 | Desktop app and guided onboarding | P0 product work |
| #338/#339 | Local persistence concurrency/failure semantics | Cross-process JSON locking/atomic writes now cover core local memory, reminders, evolution, task, learning and metadata-audit stores; remaining feature stores and exact-head CI still pending |
| #269 | Auth database permissions | P0 security hardening |
| #368 | Agent Skills repository install/update lifecycle | P1 extensibility |
| #367 | Windows/Linux desktop packaging and release smoke tests | P0/P1 delivery gate; issue explicitly excludes macOS |
| #327/#331/#317 | Approval review and rootless isolation acceptance | Release/security gates; self-upgrade remains disabled |
| #495 | Shared provider control plane | Multi-worker deployment feature; defer for single-user MVP |
| #496 | Phase ledger governance | Documentation/governance cleanup; do not let phase serials drive product priority |
| #55 | Upstream reuse/license audit | Do before copying/vendoring upstream code |
| #499 | Hugging Face model metadata update | Informational; optional model scouting |
| #9 | Historical Phase 9 CI issue | Re-evaluate against current source; likely stale historical issue |

## 6. Recent source-completion work

Since the initial inventory, the following source-only changes have been pushed to `main`:

- `core/json_file_store.py` adds process/thread locking and durable atomic JSON replacement.
- Companion memory, reminders, evolution state, legacy tasks, learning history and the legacy metadata audit log now serialize read-modify-write transactions.
- Stale task-list snapshots are rejected instead of overwriting concurrent updates.
- Regression tests cover independent store instances, stale task snapshots, lock-file symlinks, local data ignore rules, and concurrent learning/audit writes. These tests have not yet been run.
- Authentication lockout expiry fix and regression test are present; verification remains pending.
- Private SQLite path protections and `.gitignore` coverage are documented; cross-platform and backup acceptance remain pending.

## 7. Recent commit-history themes

The latest 100 commits on `main` were reviewed. Recent work is concentrated in:

- Provider request/stream validation, redirect rejection, Gemini subprocess output bounds, stdin prompt delivery and cleanup.
- Desktop startup/shutdown, microphone/session teardown and partial-initialization cleanup.
- Provider-independent native-only direction in the legacy CLI.
- Documentation and release-readiness evidence.

The native-only provider work is not yet consistent across every entry point. The next code work must converge the installed CLI, API and desktop onto a provider-optional core rather than adding another parallel assistant runtime.

## 8. Completion plan

1. Finish the core source audit and map each user-facing feature to its canonical module and entry point.
2. Make the application start without an external provider on CLI, API and desktop.
3. Implement deterministic native commands and local task/memory workflows.
4. Consolidate memory, task, audit and backup persistence around explicit transactional/failure contracts.
5. Complete first-run onboarding and a single polished desktop/CLI first-conversation path.
6. Reconcile only the PRs required for those MVP workstreams; defer experimental and stacked branches.
7. Once source completion is stable, run the focused test suite, full cross-platform CI, runtime acceptance and packaging/release checks.

## 9. Verification discipline

- No local test run is claimed from GitHub connector inspection.
- No CI pass is inferred from a PR being closed or marked merged.
- A source file existing does not prove its feature is wired or safe to execute.
- Model/provider status must distinguish configured, installed, reachable and inference-verified.
- External AI models remain optional adapters. Yuki owns its identity, data, policies, planning, task state and native workflows.
- The repository remains not production-ready until the release gates in `docs/RELEASE_READINESS.md` are met.

## 10. Mainline reconciliation update — 22 December 2026

**Inspected main:** `d46a69e9a3f15d37430a0125921b2d939e8def68`.

### Canonical entrypoint

`main.py` remains a lightweight dispatcher for desktop, web/API, CLI and integrated terminal. This is the correct architecture: keep composition in runtime modules and do not move all application logic into the entrypoint. The remaining work is to verify that each surface receives the same authenticated owner and lifecycle services.

### Workflow ownership gap

The current `automation/task_runtime.py` authorizes actions through an injected callback, but the durable `automation/workflow_store.py` schema has no immutable `owner_id` column. The current task facade consequently creates records without a durable owner, and its list/get/event operations depend entirely on the authorization callback. This is insufficient as a storage-level cross-account isolation boundary when multiple authenticated owners share a store.

The existing branch `feat/account-owned-workflow-records` was compared against this exact main head:

- 29 commits ahead and 544 commits behind; GitHub reports the branch as diverged.
- Its delta touches `automation/workflow_store.py`, `automation/task_runtime.py`, `automation/local_worker_runtime.py`, `companion/application.py`, `ui/desktop/controller.py`, and task/worker tests.
- The branch adds an immutable owner field, owner-filtered reads/listing, and quarantine of legacy rows whose owner cannot be proven. These are useful recovery concepts.
- The branch still needs a full call-site review before adoption: service-worker claims, session-approval revocation, learning event reconciliation, event pagination, task cancellation/retry, and all local/desktop/API construction paths must consistently use the same owner contract.
- Its schema retains a globally unique idempotency key and rejects cross-owner reuse. This prevents disclosure but is not equivalent to per-owner idempotency namespaces; decide and document the intended API semantics before finalizing.
- Do not infer owners for pre-existing rows from event actors, approval actors, or local operator labels. Keep unverifiable legacy rows quarantined until an explicit migration/recovery policy is approved.

### Safe integration sequence

1. Define the authenticated principal-to-owner mapping once in the canonical runtime; do not accept owner identity from untrusted request payloads.
2. Add immutable owner identity to new task records and owner-scoped storage queries in a schema migration.
3. Require owner checks for every user-facing get/list/event/approve/cancel/retry operation; keep worker service access on a separate explicit capability.
4. Make idempotency semantics explicit and test same-key retries within one owner and collisions across owners.
5. Test legacy unowned-row quarantine, multi-owner isolation, concurrent enqueue, lease claims, session revocation, event pagination and learning reconciliation.
6. Wire CLI, desktop and API to the same owner contract without turning the local operator identity into a hosted-account identity.

No branch was merged and no source-code change was made during this audit. This is a security-sensitive persistence migration and must be implemented with focused tests and exact-head CI, not by copying the divergent branch wholesale.

## 11. Durable workflow ownership implementation — 22 December 2026

The following source changes were implemented directly on `main`:

- `automation/workflow_store.py`: nullable `owner_id` migration, immutable-owner SQLite trigger, owner/state/creation index, owner-aware create/get/list operations, cross-owner idempotency collision rejection, and optional owner-required claims.
- `automation/task_runtime.py`: new tasks persist the authenticated actor; user-facing task operations are owner-scoped; approval revocation and learning reconciliation are checked against persisted ownership; worker mutations require an explicit worker-service identity or task ownership.
- `automation/specialist_worker.py`: specialist workers claim only tasks with a persisted owner, leaving unowned legacy rows out of this execution path.
- `automation/local_worker_runtime.py`: explicitly grants the worker service actor lease renewal, which the specialist worker heartbeat requires.
- `tests/test_task_runtime.py` and `tests/test_specialist_worker.py`: add cross-owner read/list/idempotency/mutation coverage, owner immutability, legacy-row quarantine, and specialist-worker legacy claim exclusion.

Legacy rows migrate with `owner_id=NULL`; ownership is never inferred from event actors, approval actors, or process labels. The existing globally unique idempotency key remains global; cross-owner collisions return a conflict. A per-owner idempotency namespace requires a separate migration and API semantics decision.

The specialist worker now calls `claim_next(require_owner=True)`; generic workflow callers retain the default behavior for compatibility. The store's unscoped read/list APIs remain internal compatibility surfaces and must not be exposed directly to untrusted API/UI callers.

Exact application-source head before this documentation-only commit: `39dada57427e32286f8d910e512e7d7a1801c0eb`. GitHub Actions jobs for task runtime, specialist worker, workflow store and full quality gates were queued/pending at inspection time; no test pass is claimed. The migration still requires exact-head CI, an existing-database upgrade test, cross-process concurrency and crash/disk-full/backup-restore acceptance, plus a full audit of API and desktop construction paths.
