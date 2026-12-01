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

## 10. PR #1099 branch follow-up (1 December 2026)

This section records observations from the current `feat/durable-worker-registry`
branch; it does not rewrite the historical `main` snapshot above.

### Confirmed composition improvements

- `core/conversation_application_runtime.py` is the shared durable conversation
  service/store lifecycle used by `core/local_cli_runtime.py` and
  `api/runtime.py`.
- `ui/desktop/runtime.py` composes the shared runtime for an authenticated owner;
  the actual desktop login flow reaches it through
  `build_shared_desktop_controller` → `build_authenticated_desktop_conversation`.
  The chat bridge owns conversation and memory-consent operations, while the
  existing authenticated controller retains specialist/task/backup/migration APIs.
- The installed `yuki native` command now forwards the CLI's injected input and
  output functions to `yuki.main`. Native approval prompts and help output use
  those same injected functions. This avoids silently switching to process
  globals when the installed command dispatches to the legacy native assistant.

### Remaining integration gaps observed on this branch

1. **Desktop chat is wired to the canonical runtime.** The actual
   `ui/desktop/launch.py` login path calls
   `build_shared_desktop_controller`; that factory calls
   `build_authenticated_desktop_conversation`, which composes
   `ui/desktop/runtime.py` and the owner-scoped conversation store. The
   `SharedDesktopChatController` routes chat and memory-consent operations
   through that authenticated conversation facade. The older
   `DesktopCompanionController` remains deliberately delegated for specialist
   tasks, approvals, backup and migration. This is a compatibility boundary,
   not evidence that the old controller still handles chat.
2. **Desktop provider remains a startup dependency.** `ui/desktop/launch.py`
   still calls `create_provider(config)` while building process services.
   A genuinely provider-optional desktop path still needs a defined native
   response/intent contract; do not substitute a mock provider or imply
   free-form generation works without a model.
3. **Parallel service abstractions remain outside desktop chat.** The API/CLI
   `ConversationService` path and companion `ConversationSession` path have
   different persistence and memory contracts. Desktop chat is on the former
   canonical runtime, while specialist task planning still uses the companion
   service and its configured provider. Keep these roles explicit until the
   application-level service contracts are reconciled.
4. **Native command remains a separate application path.** The installed CLI
   exposes both `native` and persistent provider-backed `chat`. Their local
   memory, task and conversation stores are not yet shown to share one owner
   identity, data-retention policy or backup lifecycle.

### Next source implementation slice

- Trace the actual desktop launch-to-controller-to-chat call graph and select one
  canonical conversation service without dropping existing authenticated task,
  specialist, memory-consent or lifecycle behavior.
- Define a provider-optional desktop startup contract with deterministic native
  commands clearly separated from model-generated conversation.
- Align CLI native memory/tasks and persistent chat under an explicit local
  profile/data-root policy before changing storage formats.
- Update the project structure and capability catalog only when runtime wiring
  is confirmed. The 100 capability entries remain planned roles, not deployed
  agents.

### Verification status

The branch updates to native CLI I/O composition are source changes only. No
local test execution is available through this repository inspection workflow.
No exact-head CI result is asserted here. PR #1099 remains a draft and is not
being merged.

## Provider factory test-only boundary hardening (2026-12-01)
- The provider registry did not expose the mock adapter, but the shared `create_provider()` factory still accepted `{"provider": "mock"}` from any caller despite describing the adapter as test-only.
- Add an explicit `allow_test_provider=True` opt-in to the factory. Ordinary application/runtime construction now rejects mock selection; tests that deliberately need the mock must opt in at the call site.
- Add a focused factory regression covering default rejection and explicit test opt-in.
- This is a narrow provider-selection boundary fix, not provider-independent runtime support. The native terminal command remains a distinct deterministic command/task path; API, desktop and persistent CLI conversation generation still require a configured model provider. No local tests were run; exact-head CI remains the verification authority.

## Native CLI portable data-root alignment (2026-12-01)
- Move native CLI JSON stores for notes, task list, learning history and metadata-only audit events from paths beside the installed Python module to the shared `core.portable_paths.data_root()` location. Source-checkout defaults remain repository-root compatible; installed deployments now resolve to the per-user/portable application data root.
- Move native CLI durable-task and skill-approval SQLite databases to `desktop_data_root()` (the `.yuki` child of the same portable root), matching the desktop services' profile storage directory rather than the package installation directory.
- Native note writes establish the data directory through `ensure_private_directory`; task, learning and audit JSON stores already use `core.json_file_store`, which creates private parent directories and atomic locked writes.
- This aligns storage locations, but does not yet unify native CLI's local-owner identity with the desktop profile UUID, encrypt native JSON notes, or define cross-surface retention/export semantics. Existing installed-package data migration from historical module-relative paths is not automatic and must be designed before rollout to avoid silently orphaning user data.
- Tests have not been run locally. Exact-head CI remains required.


### Local profile and backup lifecycle follow-up (1 December 2026)

- The native persistent CLI uses a stable `local-owner-id` stored in its configured workspace. It is a local database scope, not an authenticated account credential.
- Desktop has a separate profile UUID used to scope the OS-keyring account for encrypted desktop memory. Authenticated desktop conversation/task ownership uses the account ID from the desktop session. These identities serve different trust domains and must not be collapsed without an explicit account-linking and migration design.
- Desktop backup currently packages the private `.yuki/` profile and explicitly supplied `workspace/` roots. Native CLI JSON stores placed directly at the data root (for example `yuki_memory.json`, `yuki_tasks.json`, `yuki_learning.json`, and `yuki_audit.json`) are not automatically proven to be included in that desktop backup. A unified backup contract must enumerate and classify each store before changing archive contents.
- Hardened `core/local_owner_identity.py`: it now creates missing workspace directories through the shared private-directory helper, fsyncs the identity directory after first publication on POSIX, and rejects owner files with broad permissions, unexpected ownership, or multiple hard links. Added focused regression tests. Tests are committed but not run in this environment.
- Native JSON memory remains plaintext at rest; restrictive filesystem permissions are not encryption. Do not migrate it into desktop encrypted memory or silently include it in a desktop restore until key ownership, user consent, compatibility, and restore collision semantics are defined.
- Legacy module-relative installed-package data migration remains unimplemented. Any migration must be additive, integrity-checked, recoverable, and non-destructive; existing data must never be overwritten or silently abandoned.


### Backup package scope verification (1 December 2026)

The current desktop backup call path was traced end-to-end:

- `DesktopCompanionController.create_backup()` passes `desktop_data_root()` as the primary source and the configured workspace as the only optional additional root.
- `create_encrypted_backup()` archives primary-source files below `.yuki/` and workspace files below `workspace/`; its manifest schema v2 accepts only those two package roots.
- Consequently, native CLI JSON files stored directly in `data_root()`—including `yuki_memory.json`, `yuki_tasks.json`, `yuki_learning.json`, and `yuki_audit.json`—are definitively outside the current desktop backup package. They are not merely an unverified inclusion.
- The local persistent CLI owner identity is stored as `local-owner-id` in the configured workspace, so it is included when that same workspace is supplied to the desktop backup controller. The persistent conversation SQLite database is also included when it resides in that workspace.
- Desktop profile databases/files under `.yuki/` are included in the primary profile inventory. The encrypted memory key remains excluded unless the user explicitly enables portable-memory export.
- Restore publishes the package as a YUKI_HOME-style directory containing `.yuki/` and `workspace/`; it does not rewrite arbitrary native JSON files or merge them with desktop encrypted memory.

No archive-format change was made in this pass. The next implementation must version the backup manifest and explicitly enumerate the native root-level state files, validate each file's type/size/permissions and integrity, and restore them to their canonical root-relative locations. It must also define collision handling and cross-version compatibility before rollout. The current desktop backup UI must not be described as backing up every native CLI data store.


### Versioned native CLI backup coverage (1 December 2026)

- Desktop backup creation now explicitly enumerates the four approved native root-level JSON stores: `yuki_memory.json`, `yuki_tasks.json`, `yuki_learning.json`, and `yuki_audit.json`. It does not recursively include arbitrary files from the Yuki data root.
- New backups use manifest schema v3. Root-level paths are accepted only when they match that fixed allowlist; existing `.yuki/` and `workspace/` package paths remain supported.
- Restore accepts schema v1 and v2 unchanged and schema v3 with the explicit native-root allowlist. Native JSON files are restored at the YUKI_HOME root, not under `.yuki/`.
- Additional native-root sources are opened with no-follow semantics, compared against their pre-open file identity, checked as regular single-link files owned by the current POSIX user with no group/other permission bits, and read through the verified descriptor. File identity and size/timestamps are checked again after reading to detect concurrent mutation.
- Native memory writes now use the shared atomic JSON writer, which creates owner-only temporary files, fsyncs content, atomically replaces the store, and fsyncs the parent directory on POSIX. This fixes the previous ordinary-mode temporary-file writer.
- Added focused tests for canonical native-root restoration and rejection of unapproved root-level files. These tests are committed but have not been executed in this environment.
- Native JSON memory remains plaintext at rest in the live data root. The encrypted archive protects backup contents, not the original files at rest. No claim is made that this closes native-store encryption, migration, or unified identity/retention gaps.
- Restore still publishes the complete staged YUKI_HOME directory atomically and refuses a non-empty destination; a pre-existing empty destination is removed only immediately before publication. End-to-end failure-injection and platform-specific integration testing remain required before calling this production-ready.
