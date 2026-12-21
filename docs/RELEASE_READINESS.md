# Yuki release readiness and progress

**Current snapshot:** 20 December 2026  
**Overall completion percentage:** not reported. The previous 40% figure and workstream percentages are historical estimates from 20 November, not a current measurement; they are retained below only as archived context.

**Current status update: 20 December 2026**

Yuki remains a restricted developer preview and is **not production-ready**. Work is proceeding across independent draft integration branches rather than one release candidate. Current evidence: PR #1578 has passed its hosted specialist control-plane and three-OS specialist read-tool checks, along with several targeted worker/security checks, but its full quality matrix is still running. PR #1597 now integrates owner-work fencing across conversation writes, generation leases, individual deletion and account-wide conversation erasure; its exact-head quality matrix is queued/running and coordinator-level integration remains to be proven. PR #1605 has many targeted runtime/security gates passing, but its full cross-platform quality matrix is incomplete. None of these PRs is merged. No local clean-install acceptance run was performed in this connector session.

The active integration branches are not yet a single tested release commit. Do not combine their passing checks into a claim that the integrated application is green. Fresh-install acceptance, provider inference acceptance, backup/restore drills, cross-platform full-suite tests, security review and the full release gate remain required. Do not distribute a production build based on code presence or queued workflows. The active integration base is PR #1555, which descends from the shared application runtime in #1498. Its parent chain (#1495, #1498, #1551–#1554) must be reconciled bottom-up; #1552 and #1554 currently report merge conflicts. PR #1578 adds provider-specific live health probes, exact provider attribution, failed-probe reliability accounting, and deterministic provider-health database cleanup. It also restores the missing session-bound desktop task permission authorizer and registers the 100 specialist profiles in desktop planning.

**Current release decision: NOT READY.** The integration work is in draft PRs and its exact-head GitHub Actions runs must pass. PR #1580 now connects the desktop supervisor to the same `TaskRuntime` and `tasks.sqlite3` used by plans, approvals, and task lists. It adds an explicit bounded UI-triggered cycle and owner-scoped task operations; exact-head CI is still required, and CLI/API parity remains unverified. Task ownership is persisted as a one-way owner hash; ownerless legacy rows remain hidden from user views and are not eligible for an owner-scoped desktop cycle until an explicit migration policy is approved. Fresh-install acceptance, provider inference acceptance, backup/restore drills, cross-platform tests, security review, and the full release gate remain required. Do not distribute a production build based on code presence or queued workflows.

## Current integration evidence — 20 December 2026

The active integration candidate remains PR #1606 on
`integration/conversation-erasure-knowledge-dec19`, head
`f7d620c9b1b7b5c6063d233c8a9825cff2de8bf8` (20 December 2026 snapshot).
The PR remains open and draft; no merge has been performed. The latest
observed push workflows for this exact head report successful dependency
manifest audit, workflow engine safety, execution evidence staging,
durable workflow store, authentication/login abuse, and inference payload
encryption checks. The full Yuki quality-gates matrix was pending at the
latest observation. The PR-triggered matrix had 29 jobs queued, including
the `p–t` unit-test shard on Ubuntu, Windows and macOS. Several other
integration and security jobs were still queued or in progress. These
statuses are not a full-suite pass or release approval. A targeted source
review corrected four stale intelligence capability status labels in
`intelligence/status.py`; exact-head cross-platform execution of the
corresponding tests was not yet confirmed. No local test execution or
clean-install acceptance was performed in this connector session.

Historical PR #1605 was closed without merging after a blob-level comparison
confirmed that all six code/test/documentation-adjacent changes are already
present on this integration branch; its release-readiness document was
superseded by the newer 20 December document. Closing it did not discard
unique implementation changes.

The cloud-consent HTTP wrapper and grant/revoke service exist, but the
canonical production host does not yet construct the trusted grant service
with an owner-approval verifier and durable consent audit writer. The
provider application runtime also needs request-scoped authenticated owner
identity and exact prompt/destination/policy binding at dispatch; a fixed
startup principal must not be used for a multi-user host. Cloud inference
must remain disabled unless all of these conditions are met and tested for
owner isolation, replay, expiry, revocation, restart and audit failure.

The historical learning reconciliation worker, supervisor and maintenance
lease modules are present, but the canonical host does not yet supply the
trusted owner enumeration, separate maintenance authorization and shared
owner-erasure fence needed to start the worker safely. Storage routing and
health primitives are also present but are not yet a production-wide routing
authority. These are integration gaps, not reasons to weaken strict-mode
authorization or to enable background services implicitly.

Historical PRs remain capability sources, not independently releasable
components. In particular, #1610/#1611 are stacked cloud-consent work, #1595
contains the learning lineage, #1599 contains owner-memory/storage work, and
#1498 contains shared application-runtime lineage. Reconcile their dependency
chains against #1606 rather than merging stale bases or copying whole files.

## Historical workstream estimates (20 November 2026 — not current)

| Workstream | Estimated completion | Evidence / remaining gap |
|---|---:|---|
| Core CLI, local memory, planning, guarded skills | 65% | Useful prototype workflows exist; end-to-end acceptance and UX consistency remain |
| Model/provider experience | 20% | Provider abstractions and evaluation adapters exist; normal user-facing provider setup, robust streaming/cancellation, and real-provider acceptance remain |
| Agent/task orchestration | 45% | Durable task state, specialist worker, approvals, planning and result review exist; safe tool execution integration, recovery and full lifecycle remain |
| Security and isolated execution | 25% | Strong policy and threat-model foundations; trusted sandbox attestation/backend and independent review are not complete |
| Companion UI, desktop and voice | 30% | UI/voice components and packaging workflows exist; polished integrated experience, wake-word reliability and cross-platform acceptance remain |
| Defensive security and OSINT | 60% | Offline PCAP/PCAPNG, metadata parsing, Nuclei report import and technical-indicator graph foundations exist; integrated workspace, evidence UX and authorization controls remain |
| Annotation, feedback and evaluation | 55% | Bounded dataset adapters, review, preference feedback, benchmark registry and durable evaluation exist; semantic evaluation, real model runs and release gates remain |
| Installation, portability and operations | 35% | Starter launchers and data-path handling exist; self-contained packaging, clean-install matrix, backup/restore and upgrade/recovery remain |

These workstream estimates are rounded and overlap in places; they should not be summed or treated as precise measurements. The overall estimate is rounded to the nearest five percentage points.

## What you can use now

Yuki is a **restricted developer preview**, not a finished JARVIS-style assistant. The current repository documents a Python CLI and starter launchers. Basic local workflows—guarded skills, local notes/memory, planning proposals and selected read-only integrations—are available in the current codebase, subject to dependencies and configuration. Follow the setup instructions in [README](../README.md) and [portable SSD guide](PORTABLE_SSD.md).

Do not treat these as production-ready:
- autonomous shell/code execution or self-modifying behavior;
- active network testing outside an explicitly authorized isolated lab;
- unreviewed third-party Python plugins;
- a fully sandboxed generated-code runner;
- always-on wake-word or reliable unattended operation;
- cloud/provider integrations that have not been configured and acceptance-tested on the target machine.

## Release gates

### Gate A — usable personal MVP
- [ ] One supported provider works end-to-end with secure credential handling, explicit model selection, timeouts, cancellation, and clear errors.
- [ ] CLI and desktop use the same application/service layer for core chat, memory, tasks, approvals, and settings.
- [ ] Fresh-install instructions pass on the target operating system; core workflows pass acceptance tests.
- [ ] Durable task recovery, cancellation, idempotency and audit behavior are verified.
- [ ] Backup/restore and private data-directory behavior are tested.
- [ ] All relevant GitHub Actions checks pass on the release commit.

### Gate B — safe developer and security workspaces
- [ ] A trusted isolated execution backend is implemented and independently validated; host execution is not accepted as a sandbox.
- [ ] Patch review, test execution, deadlines, cancellation and rollback are exercised end-to-end.
- [ ] Network tools remain passive/offline by default; active tests require explicit scope, authorization and verified isolation.
- [ ] Threat model and security-sensitive workflows receive independent review.

### Gate C — polished always-available companion
- [ ] Desktop packaging and upgrades pass on supported operating systems.
- [ ] Voice capture, wake-word, interruption and privacy controls pass hardware acceptance tests.
- [ ] Observability, crash recovery, resource limits, retention and operational diagnostics are complete.

A Gate A release can be useful without claiming Gate B or C is complete. Full JARVIS-like autonomy is not a release criterion and must not bypass owner approval or security controls.

## Timing

No calendar date is committed. A realistic usable-MVP date depends on the target operating system, chosen model/provider, hardware, and whether CI reveals regressions. The next milestone is Gate A, not all 100 planned specialist roles. After Gate A passes, Yuki can be released as a practical personal MVP while the deeper sandbox, security workspace and voice work continue.

## Verification discipline

Commits and files are implementation evidence, not proof of runtime readiness. Do not mark a gate complete until its tests and acceptance checks pass on the release commit. On 20 November 2026, commit `e3fb7e3085dfe86893d2b8adb484707bd966a9af` passed the full 13-job quality workflow on its second attempt: Python 3.11 unit/quality checks on Windows, Linux and macOS; installed CLI checks on Python 3.10/3.11/3.12 across all three operating systems; and the Ubuntu Qt offscreen smoke test. The first Windows Python 3.11 attempt reported a SQLite `database disk image is malformed` error in the evaluation timeout test; the rerun passed without a code change. The cause is therefore unconfirmed and remains a watch item rather than a resolved defect. The native desktop packaging workflow also completed unsigned bundle builds for Windows, macOS and Linux and its release-build provenance attestation job. These are unsigned developer bundles, not production installers. Local tests were not executed through the GitHub connector workflow.

For commit `161fa8d962f2415cfc0c88337162845bac589fc4`, the full Python 3.11 unit-test jobs on macOS and Windows are still running; the Ubuntu unit-test step was cancelled by the runner without a reported test assertion failure. All nine installed-CLI matrix jobs and the Ubuntu Qt offscreen smoke test passed. The workflow's full-suite timeout was raised from 20 to 45 minutes to reduce premature cancellations. The matching desktop packaging workflow completed unsigned bundle builds for Linux, macOS and Windows, and its provenance-attestation job succeeded. The resulting bundles are CI artifacts for developer evaluation, not signed production installers. The quality workflow is not green yet, and its Ubuntu full-suite job must be rerun after the workflow reaches a terminal state. No release gate is marked complete on the basis of this partial run.


### Desktop specialist activation parity

Desktop worker handlers now use the same hosted manifest and activation databases as the authenticated governance API. A specialist remains unavailable to the desktop worker until its immutable manifest is approved and explicitly activated; the local task queue remains owner-scoped and separately approval-gated. This is proposed in draft PR #1580 and is not release-verified until exact-head CI passes.

### Approval-bound sandbox execution integration

Draft PR #1585 selectively ports the exact-task approval contract, session-bound one-shot approval store, owner-scoped submission API, task-type-specific durable worker, bounded Docker runner and separate worker process. It adds a singleton worker lease and task-labeled orphan-container cleanup before expired leases are recorded as unknown outcomes. Execution remains disabled by default. The runner now defaults to the host worker UID/GID to preserve access to its private bind-mounted workspace and refuses Docker daemons that do not self-report rootless mode. These are diagnostic safeguards, not trusted attestation; real Docker and user-namespace mapping remain unvalidated. Trusted host-side attestation, independent isolation validation, quotas and multi-host coordination are still missing. This work does not satisfy Gate B and must not be treated as production-ready.


### Current integration checkpoint — 14 December 2026

The active integration is draft PR #1585, currently based on `integration/digest-bound-sandbox-evidence`. It remains unmerged. `main.py` stays the lightweight canonical dispatcher; `yuki web` and the backwards-compatible `scripts/run_web.py` now converge on `api.launcher`, avoiding the legacy plaintext inference-job composition.

Historical PR #1524's authenticated owner-memory API was selectively recovered: per-owner hashed namespaces, explicit consent, GET/POST/DELETE CRUD, AES-256-GCM encryption with a separate OS-keyring account per owner, verified migration from legacy plaintext memory, shared API/model-context storage, and memory-mutation rate limits. The memory feature remains opt-in. Key rotation and encrypted backup/recovery are not complete; hosts without a supported OS credential store fail closed. Windows DACL and race-resistant path identity protection are still incomplete.

Current exact-head CI for `346f720a1b83c622a12fff2eab1471cb5c88b65b` has the owner-memory three-OS matrix and broader quality/security workflows queued or running at the last inspection. Earlier owner-memory workflow attempts exposed a test-fixture consent omission; the fixture was corrected, and a new run was triggered. Do not count the earlier failed run as a product defect or count the newer run as passing until all jobs complete. The latest exact-head suite is not yet green. No local tests were run in this integration session.

The old PR audit also confirmed that #1523's persistent skill authorization changes are present in the current shared runtime: trusted built-in instance snapshots, persistent manifest approval, fresh argument-bound one-shot approval at invocation, and a fail-closed in-process plugin loader. Interactive terminal opts into the skill runtime with explicit approval; external Python plugins remain non-executable. Knowledge Core remains disabled in default chat until trusted workspace/membership/parser host composition is complete.


Desktop now injects the same owner-learning service into its task runtime and exposes explicit controls in the Learning tab. The specialist worker passes its verified task owner separately from its service actor; TaskRuntime compares that owner to the persisted task owner hash before recording an outcome. This prevents worker service identities from collapsing multiple users into one learning ledger. The hosted TaskRuntime remains mutation-disabled by default.


### Local memory convergence — 14 December 2026

The canonical local Brain runtime and interactive terminal now use the same AES-GCM owner-memory service as the hosted API. The CLI's former global plaintext yuki_memory.json is migrated on first explicit memory access into a hashed owner namespace; migration preserves the original until encrypted read-back verifies. Memory keyring access is lazy, so a host without Secret Service can still start with memory disabled, but memory actions fail closed rather than falling back to plaintext. The owner-memory CI workflow now includes the local application runtime and terminal composition tests.

### Runtime rollback hardening — 15 December 2026

The local Brain composition now explicitly stops an already-created worker supervisor before closing its borrowed provider if later Brain/application-wrapper construction fails. Regression tests assert worker-before-provider cleanup for both planner composition and outer runtime-wrapper failures. The persistent CLI chat builder also preserves the original agent-loop startup exception when provider cleanup itself fails; a regression test covers this double-failure path.

These changes are committed on `integration/approval-bound-sandbox-execution-foundation`. They are lifecycle correctness improvements, not proof of production readiness. The new exact-head quality/security workflows have been triggered; results are pending. A previous full quality-gates matrix was superseded/cancelled by subsequent commits and must not be counted as green. The integration PR remains draft and unmerged.

### Current integration checkpoint — 15 December 2026

The active candidate remains draft PR #1585 at head `3da3dfa2d0dda3e33ab3cad9487011684c49cb3f`, based on `integration/digest-bound-sandbox-evidence`. It is open and mergeable according to GitHub metadata, but it is not approved for merge or release.

The latest exact-head focused workflows completed successfully for:
- authenticated specialist read-tool integration (Ubuntu, macOS, Windows);
- supervised worker recovery (Ubuntu, macOS, Windows);
- owner-scoped memory security (Ubuntu, macOS, Windows);
- inference payload encryption (Ubuntu, macOS, Windows);
- hosted specialist control plane, durable event inbox, durable workflow store, approved specialist activation, manifest catalog, unified task runtime, bounded results, authentication/login-abuse regressions, dependency-manifest audit, execution-evidence staging, workflow engine safety, canonical launcher composition, consent-aware learning, and related specialist lifecycle checks.

The exact-head `Yuki quality gates` workflow is still queued/running. At the last inspection, the Ubuntu Qt smoke test and six installed-CLI matrix jobs had passed; the remaining installed-CLI jobs and the full Python 3.10/3.11/3.12 × Ubuntu/Windows/macOS unit-test matrix had not all completed. Do not infer a green release matrix from focused workflows.

The historical PR audit confirms #1376 (Knowledge Core), #1498 (shared application runtime), #1523 (persistent skill authorization), #1577 (canonical launcher), #1580 (desktop shared task runtime), and #1585 (approval-bound sandbox) remain separate open draft PRs on different base branches. Their changes have been selectively represented in the active integration branch, but the original PRs must not be merged wholesale or assumed to be closed. Knowledge Core's secure retrieval components and request-scoped tool adapter are present; default model-facing search remains disabled until a trusted host supplies authoritative workspace roots, live membership/grants, trusted mount topology, and a verified parser registry.

No production-readiness gate is newly marked complete by this checkpoint. The current release decision remains **NOT READY**. In particular, there has been no independent security review, no validated sandbox attestation, no full clean-install acceptance across supported platforms, and no completed encrypted backup/restore and recovery drill. The historical 20 November 40% estimate above is not a current progress measurement and must not be reused as one.

### Exact-head checkpoint — 15 December 2026 (head `3faf12d407595051b12d6390acb5091a05e7bb03`)

The active candidate is still draft PR #1585 and remains unmerged. This checkpoint supersedes earlier head-SHA references above; those references describe earlier snapshots only.

The legacy provider review selectively recovered the llama.cpp OpenAI-compatible adapter from PR #1364. The current integration includes explicit model configuration, a literal-loopback HTTP endpoint policy, provider-factory selection, local resource-profile admission, CLI setup/readiness reporting, and focused regression tests. It does not download model weights, launch a llama.cpp server, or claim that a configured endpoint is reachable. Readiness is configuration-only until a real server probe and inference acceptance run succeed.

At the exact head above, these focused workflow groups have completed successfully:
- workflow-engine safety and execution-evidence staging;
- canonical launcher/runtime composition (Ubuntu, Windows and macOS);
- specialist read-tool integration (Ubuntu, Windows and macOS);
- supervised worker recovery (Ubuntu, Windows and macOS);
- provider/worker integration tests, specialist activation, hosted specialist control plane, durable workflow store, authentication regressions, dependency manifest audit, bounded result validation, specialist audit/catalog and Linux sandbox policy diagnostics.

The owner-memory workflow has passed on Ubuntu, while its macOS job is queued and Windows is still running at this inspection. Inference payload encryption has passed on Ubuntu and Windows, with macOS queued. The full Yuki quality-gates matrix is not complete: multiple Python-version/OS jobs and installed-CLI matrix jobs remain queued or running, although the Ubuntu Qt smoke test and several installed-CLI jobs have passed. Therefore the exact-head release matrix is **not yet green**. These results are live workflow observations, not a local test run.

The active branch already contains the provider-health integration lineage represented by PR #1578; that PR was inspected as an older capability source rather than merged wholesale. Its provider-specific live probes, provider attribution and health accounting remain distinct from the llama.cpp adapter's configuration-only readiness. Do not conflate one with the other.

The production decision remains **NOT READY**. Remaining Gate A blockers include a completed exact-head quality/security matrix, real-provider inference acceptance, CLI/desktop/API lifecycle and task parity, fresh-install acceptance, and backup/restore validation. Gate B additionally requires trusted sandbox attestation and independent isolation validation. No percentage-complete estimate is asserted by this checkpoint.

## Integration branch update: 2026-12-19

The draft integration branch `integration/conversation-erasure-knowledge-dec19`
now includes additional selective ports from historical PR #1599:

- Bounded local-only semantic memory reranking (`core/semantic_memory.py`).
- Deterministic retrieval metrics (`evaluation/memory_retrieval_metrics.py`).
- Structured memory contradiction detection and owner-confirmed resolution
  record construction.
- Authorization audit checkpoint persistence verification.
- An owner-operation protocol contract.

These are capability foundations, not a release-readiness change. In particular,
semantic retrieval is not wired into `OwnerMemoryService` or the canonical
launcher, has no production embedding backend, and must not be enabled until
consent, cross-process owner fencing, erasure-aware vector lifecycle and
resource budgets are enforced at the owning boundaries.

The canonical launcher currently deliberately omits owner memory in strict
production mode. Do not weaken that restriction by injecting a separate
PostgreSQL coordinator or consent store: the historical coordinator performs
schema setup in its constructor and represents a separate lease/generation
domain from the SQLite conversation fence. A production integration needs one
migration-managed authority and commit-time enforcement at every resource
boundary, not two loosely coupled locks.

The integration PR remains draft. Its latest recorded CI runs are queued or
pending; no full green exact-head matrix, clean-install acceptance, upgrade,
backup/restore, erasure drill or independent security review has been
established. Release decision remains **NOT READY**.


### Current integration update — 20 December 2026

Work continues on the existing draft integration PR #1606; no new PR was created. The Agent Skill acquisition chain now includes pinned GitHub HTTPS acquisition, complete-tree preview, Git blob verification, a guarded owner-approval installation primitive, durable provenance metadata and cross-platform filesystem path checks. The installer uses OS advisory locking so a process crash releases the lock without leaving a permanently stale lock-file sentinel.

These additions do **not** complete the Agent Skill product workflow: durable production approval, CLI/desktop management, update/rollback, removal/revocation and runtime registration are still outstanding. Imported content remains untrusted and non-executable.

The exact-head Actions lookup returned no workflow runs for the most recent code commits at the time of this update. Older-head workflow results do not certify the current branch tip. No local test run, clean install, upgrade, backup/restore drill or production acceptance is claimed. Release decision remains **NOT READY**; keep PR #1606 draft and unmerged until exact-head CI and release gates pass.


### Local Agent Skill installation milestone — 20 December 2026

The existing CLI now has a pinned GitHub installation path for supported data-only Agent Skills. It previews the exact immutable source and resources, requires interactive confirmation, issues and consumes a short-lived owner/source/tree-bound local approval, and publishes the verified resource tree atomically with provenance. This makes a narrow local installation workflow usable; it does not complete hosted or desktop skill management.

Still missing are installed-version inventory, update/rollback, removal/revocation, compatibility diagnostics for unsupported resources, desktop parity and a hosted approval authority. Imported content remains untrusted and cannot execute scripts or install dependencies. The exact-head security workflow must pass before this milestone is treated as verified.


### Installed Agent Skill lifecycle follow-up — 20 December 2026

The local CLI now supports listing and inspecting installed pinned skill versions and explicitly uninstalling one exact owner-owned version. Inventory rechecks owner-bound provenance, complete resource membership, portable paths, Git blob IDs, SHA-256 content hashes and the canonical tree digest. Removal requires confirmation and uses the same inter-process installation lock with a tombstone/restore attempt.

This is not yet an update/rollback manager, desktop integration or hosted skill registry. Cross-platform exact-head CI is pending; no local test execution or clean-install verification is claimed.


### Installed skill integrity hardening — 20 December 2026

The pinned local skill installer and installed-version registry now reject case-folded path-component collisions and file/directory prefix conflicts, which matter on case-insensitive filesystems. Inventory checks each path component for symlinks before reading resource bytes and enforces the acquisition limits (128 resources, 256 KiB per resource, 1 MiB aggregate). Uninstall validates owner identity and the exact install ID before entering the locked removal transaction.

Regression coverage was added for directory symlinks, malformed removal identity, and path collisions. The current exact-head cross-platform and full quality workflows are queued; these changes are not yet verified by CI. No production skill execution is enabled.


### Exact-head owner-memory security checkpoint — 20 December 2026

Active integration branch: `integration/conversation-erasure-knowledge-dec19`  
Exact code head: `574ad750b9239c92021819b57e09979b09b45b61`

The owner-memory erasure path now opens and validates the POSIX owner namespace with directory descriptors before invoking the current request-bound durable work-fence verifier. File enumeration and unlink operations are relative to the pinned descriptor and limited to known single-link regular files. A namespace pathname replacement during fence verification cannot redirect cleanup to a replacement directory or symlink target. On Windows, erasure fails closed when an existing namespace requires cleanup until an equivalent reparse-point-safe implementation is available.

Regression tests in `tests/test_owner_memory_erasure.py` exercise namespace replacement and unmanaged files. The tests are included in the owner-scoped memory security workflow.

At exact head `574ad750b9239c92021819b57e09979b09b45b61`, these focused workflows completed successfully: owner-scoped memory security (Ubuntu, Windows and macOS), execution evidence staging, inference payload encryption security, authentication/login abuse, workflow engine safety, durable workflow store and dependency manifest audit.

The full Yuki quality-gates workflow is still running: 13 of 29 jobs completed successfully, 2 Ubuntu unit-test shards are in progress and 14 jobs are queued at this inspection. No failing job was reported in this snapshot. This is not a complete green matrix. No local test run, clean install, backup/restore drill, independent security review or production acceptance is claimed.

The integration PR #1606 remains draft and unmerged. Release decision remains **NOT READY**. The isolated registered-skill worker gate (#345), trusted sandbox enforcement/attestation, account-erasure completeness, desktop/CLI parity and deployment acceptance remain open.
