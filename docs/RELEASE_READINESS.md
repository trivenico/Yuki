# Yuki release readiness and progress

**Snapshot:** 20 November 2026  
**Overall estimate:** approximately **40% of the intended personal-assistant MVP**. This is an engineering estimate, not a test-derived metric. It weights user-facing capability, integration, reliability, security, and packaging—not the number of modules or commits.

## What the percentage means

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


## Engineering checkpoint — 25 December 2026

This checkpoint supersedes the dated snapshot above for current engineering blockers. It does not revise the earlier estimated completion percentages because no new reproducible, test-derived scoring exercise was performed.

### Canonical entry point and runtime composition

- The current `main.py` is a lightweight lazy dispatcher for the guarded terminal, CLI, desktop launcher, and web/API launcher. Keep domain logic and service composition in their packages; do not turn `main.py` into a monolithic module.
- The default branch remains the integration target. No side branch was merged or copied wholesale in this checkpoint.
- A query for push-triggered Actions runs on the inspected mainline commit `71ee5a520758764ede34b784c9585abbe44169a0` returned no runs. This is not evidence of passing CI; verify the exact release commit's required checks before release.

### Current hard release blockers

1. **Specialist process isolation:** the specialist process manager still passes a nested closure over live runtime state to its injected adapter. Its fake-adapter tests do not prove OS process isolation or spawn compatibility. The bounded launch descriptor, IPC envelope primitives, and provider-specific spawned Ollama executor are useful foundations, but there is not yet a complete specialist child bootstrap, trusted profile reconstruction, parent-owned authorization/result broker, authenticated readiness transport, or OS-enforced per-child/fleet resource limits. Keep specialist process deployment disabled until Windows and Linux spawn tests and the complete host lifecycle pass.
2. **Inference admission:** reservation-bound claims, exact reservation-generation checks, encrypted operation journaling, cancellation release intents, and revocation reconciliation are present. The owner-authorized queued-job reserve/bind coordinator and crash-safe cross-store recovery are not complete. The production create route must remain fail-closed with `503 reservation_bound_admission_unavailable` until the coordinator and fault-injection acceptance suite exist.
3. **Desktop distribution:** the packaging workflow produces unsigned developer bundles. Issue #367 still requires tested Windows installer and portable artifacts, a documented Linux distribution artifact, architecture coverage, frozen-app smoke tests, and release gating. Do not describe unsigned CI bundles as production installers.
4. **Windows local-data security:** issue #269 remains open. POSIX SQLite permission enforcement exists, but the Windows DACL/parent-directory and handle-lifetime guarantees remain incomplete. Do not claim equivalent Windows private-file protection until it is implemented and tested on Windows.
5. **Owner-controlled learning and memory:** consent, owner-scoped state, and structured learning foundations exist. End-to-end integration across all conversation surfaces, deletion/retention/restore proofs, and a verified offline evaluation loop remain release work. Everyday use may improve retrieval and preferences with explicit consent; it does not silently train or rewrite foundation-model weights.

### Historical branch reconciliation

The following worker branches were compared with `main` and are substantially divergent:

| Branch | Ahead of main | Behind main | Decision |
|---|---:|---:|---|
| `feat/posix-worker-host-bootstrap` | 387 | 1,853 | Do not merge wholesale; POSIX/fork assumptions are not a portable spawn implementation. |
| `feat/specialist-worker-readiness-handshake` | 368 | 1,853 | Recover only independently reviewed contracts after adapting to current APIs. |
| `feat/worker-fleet-operational-reports` | 391 | 1,853 | Do not merge wholesale; inspect individual reports/audit capabilities against current mainline. |

These are targeted worker-branch comparisons, not a complete audit of every repository branch. The broader open-PR backlog contains overlapping runtime, memory, learning, dependency, and security integrations. Review each against current mainline and its tests; a GitHub `mergeable` flag alone is not acceptance evidence.

### AGI/ASI research boundary

AGI and ASI remain research ambitions, not implemented or verified product capabilities. Track reasoning, adaptation, memory retrieval, latency/resource use, decision quality, problem-solving success, creativity, human benefit, robustness, and oversight as separate reproducible measures. Do not collapse them into an AGI/ASI claim or let benchmark gains grant permissions. Add CUDA, Triton, Rust, JAX, C++, Mojo/MAX, or TypeScript only where profiling and product requirements justify the added build and maintenance burden.

### Verification discipline

- No local test suite was run for this documentation checkpoint.
- The exact-head Actions lookup above returned no push runs; no passing CI result is claimed.
- Do not close the release gates or advertise production readiness until supported-platform acceptance and security checks pass on the exact release commit.
- No PR was created, merged, closed, or retargeted, and no branch was rewritten or deleted for this checkpoint.

## Engineering checkpoint — 27 December 2026

This checkpoint supersedes platform and packaging observations in the older dated snapshots above. It does not revise the historical completion estimate; no new test-derived scoring exercise was performed.

### Supported desktop platforms

- Yuki desktop CI and packaging targets are **Windows and Linux only**. macOS is explicitly out of scope under issue #367.
- `.github/workflows/desktop-packages.yml` currently builds unsigned PyInstaller `--onedir` bundles on `windows-latest` and `ubuntu-latest`, runs each packaged executable's `--smoke-test`, generates a Python environment SBOM and SHA-256 checksums, uploads short-retention CI artifacts, and attests provenance on main pushes.
- This workflow does **not** produce a signed Windows installer, a separately validated portable Windows distribution, or a Linux AppImage/package. It does not yet establish supported architecture coverage or end-user install/upgrade acceptance.
- The workflow's smoke test is a packaged-process smoke test, not proof of per-user installation, writable data/config migration, missing-provider UX, camera/screen privacy permissions, or graceful shutdown across real user sessions.

### Release decision

Issue #367 remains open. Do not describe current CI bundles as production installers or a completed desktop release. Required next work is a documented artifact format and architecture policy, reproducible Windows installer and portable build, Linux distribution artifact, install/upgrade/uninstall acceptance, per-user data-path and permission tests, signing/provenance verification, and a release workflow that is gated on the required Windows/Linux acceptance jobs. Keep macOS out of matrices and release artifacts.

### Verification discipline

This is a source/workflow inspection checkpoint, not a CI result. No exact-current-head full quality-gate or packaging run was verified in this checkpoint, and no local tests were run. Do not infer success from the presence of workflow definitions or prior commits. Release status remains unverified until the required checks complete on the exact release commit.

### Intelligence capability boundary

The AGI/ASI roadmap remains a measurable engineering program, not a claim of achieved AGI or ASI. Prioritize evaluated memory retrieval, consent-aware preference/experience learning, planning reliability, tool-use correctness, specialist coordination, calibrated uncertainty, and task-level outcomes. Everyday adaptation should use explicit feedback, owner-scoped memory and retrieval; it must not silently train or modify foundation-model weights. Python remains the orchestration baseline; native/GPU stacks should be added only for measured workloads with reproducible benchmarks and tested fallbacks.


## 27 December 2026 — lazy desktop provider lifecycle

- Mainline commits: `014228c964d009ed3e6c9f34dc509094d52fc30f`, `7d250184da5b2eb7c28d315c58db1b3db2b0e321`, and `7e31b5073acfa3883651f5571b6f1cf28ee68ade`.
- Desktop provider construction is now deferred until first inference. The lifecycle-safe adapter coordinates concurrent initialization, structured/legacy calls, native streaming and a non-streaming fallback.
- Shutdown rejects new provider operations, waits for active generation/stream operations, then closes the concrete provider. Failed close remains retryable through the existing desktop resource lifecycle.
- Desktop launcher composition uses the lazy adapter; regression tests were added for concurrency, shutdown races, streaming and initialization/close failures.
- Exact-head GitHub Actions were queued at the time of this update. No local test execution, CI pass, packaged-app acceptance or production readiness is claimed.
- The feature was selectively ported from the divergent historical desktop lazy-provider branch; no PR or branch state was changed.

## 27 December 2026 — desktop onboarding integration audit

- The durable `DesktopOnboarding` state machine exists and has unit coverage for sequential acceptance, persistence, invalid state, symlink rejection and private-file permissions.
- The current Qt launcher does not import or instantiate `DesktopOnboarding`; its visible first-run path is still local-account sign-in. The six-step onboarding state machine is therefore **not yet connected to the actual desktop UI**.
- The existing launcher also does not yet present a guided provider-selection and connectivity-validation flow before the first conversation. Lazy provider construction is in place, but it is not a substitute for onboarding.
- Next implementation must compose the UI with the existing state machine, use real readiness/provider probes, keep credentials in OS secret storage, and preserve explicit privacy/skill-permission review. Do not mark issue #347 complete until fresh-profile Windows/Linux acceptance covers the full path.
- The integration test commit `c6fb900e031be4fd576b994a3426c644215f6361` is present on `main`. Its inspected push workflow snapshot had 16 queued runs and one pending run, with no completed conclusions; no test or CI pass is claimed.

## 27 December 2026 — historical model-selection recovery review

- Reviewed `feat/desktop-model-selection-current-runtime` against current `main`: the branch is 60 commits ahead and 2,877 behind. It is not a safe merge candidate.
- Its reusable ideas include a user-facing model catalog, bounded Ollama model discovery, and a clear distinction between catalog entries and runtime-supported providers.
- The branch's catalog duplicates the current `providers/catalog.py`, which already reports implemented status, configured model, credential presence without exposing values, privacy class, and readiness caveats. Replacing the current catalog would regress the newer provider/runtime contract.
- Its `model_selection.py` persists YAML by read/temporary-file/replace without the repository's shared cross-process file-lock and hardened path-validation contract. Do not copy its persistence path into production.
- Its advertised provider list includes several adapters marked unsupported by that branch's own runtime metadata. Model selection must be driven by the live provider registry/factory, not by a static catalog claim.
- Recovery decision: retain the current runtime-backed provider catalog; implement a dedicated model-selection UI only after it can use provider-registry capability data, a bounded loopback-only Ollama probe, OS-backed secret storage, and atomic configuration updates through the existing hardened storage primitives.
- No source behavior or provider configuration was changed by this audit. This entry is not a provider-readiness or release-acceptance result.

## 27 December 2026 — stacked PR Windows test failure triage

- Reviewed PR #1608 exact head `3899f18947b2b2ae3db086df75f6a53d1ec1270b`. Its workflow snapshot contains 24 successful runs, one cancelled run, and one failed quality-gates run; GitHub reports the PR is not mergeable and it remains draft.
- The failing Windows unit-test shard ran 1,055 tests and reported one error in `test_legacy_destination_table_migrates_writer_fence_digest`. The error occurs during temporary-directory cleanup: Windows refuses to remove `legacy-artifacts.sqlite3` because a SQLite connection remains open.
- The test already uses `contextlib.closing` for the initial schema creation connection, but its post-migration `PRAGMA table_info` inspection uses only SQLite's connection context manager. That context manager commits/rolls back; it does not close the connection. Use `closing(sqlite3.connect(database))` for the inspection as well, then rerun the exact Windows shard.
- This is a concrete test resource-lifecycle failure, not evidence of a failed erasure assertion or a production runtime defect. The fix has been reported on PR #1608 for its maintainers; no branch was changed by this checkpoint.
- PR #1608 depends on the separate integration base `e83a9836884b8741116210f100b0d4520dcfe399`; it is not a safe candidate for direct merge into `main`. Keep it draft until the base is reconciled, the Windows test is rerun successfully on the exact head, and full required CI/security review completes.

## 27 December 2026 — historical worker and inference PR reconciliation

- PR #1099 (`10fd62a1bbad57c7155062914e5fd892986c58eb`) contains potentially valuable durable worker-session registration, parent/child session fencing, bounded worker supervision, and proactive alert/notification work. Against current `main` (`c55f9756c83e84c45579dd9e0cfdf4447c83eb75`), the branch is 2,306 commits ahead and 2,077 behind; the GitHub comparison is capped at 300 changed paths. It is draft and not mergeable. Its changes span worker lifecycle, task runtime, auth, memory, providers, sandbox, API, UI and CI. Do not merge wholesale. Reconcile worker registry/supervisor and proactive monitoring as separate capability slices against current owner authorization, task lease, consent and runtime contracts.
- PR #1088 (`9eec350b48be4ea1797a8f28be7fb1f108b47c52`) is stacked on #1087 and must not be merged independently. Its exact-head workflow snapshot has 14 successful runs and one failed Windows Python 3.11 quality-gates run; the full suite reports one failure in `test_owner_cancel_endpoint_releases_bound_reservation` and two errors in `test_revocation_between_reserve_and_bind_cannot_leave_orphan_capacity` and `test_revoked_device_cannot_claim_jobs_and_owner_cannot_revoke_another_device`. The focused preflight tests passed; other matrix legs were cancelled. Root causes are not established from the available log excerpt; require full traceback and exact-head rerun before considering promotion.
- Findings were added to the respective existing PR discussions. No PR was created, merged, closed, or retargeted, and no historical branch was modified by this review.

## 27 December 2026 — provider health and desktop integration reconciliation

- Current `main` has a durable sequential `DesktopOnboarding` state machine (`ui/desktop/onboarding.py`) and focused state/security tests, but `ui/desktop/launch.py` still builds the sign-in page as its first page and does not import or compose the onboarding state machine. The feature exists as a domain primitive, not as a completed first-run desktop experience. The Qt launcher also composes the lazy provider, authenticated desktop conversation, task runtime and four built-in specialist profiles. Next desktop work must connect onboarding without bypassing readiness checks, OS keyring, explicit privacy/permission acceptance, or first-conversation completion.
- Historical PR #1578 (`75cb7d849a0a02407104b2ec038bde7df9676b33`) contains potentially useful provider health/live probes, runtime-managed provider switching, local Brain/specialist worker composition, specialist tool audit and desktop integration. Against current `main` (`5dfe84f995bea1763202c5ac419eeeabccd70374`), it is 543 commits ahead and 1,971 behind, with 168 changed paths in the reported comparison. It is draft; GitHub reports mergeable, which is not sufficient for safe promotion. Reconcile capabilities individually against the current provider registry, authenticated task runtime, specialist activation manifest and desktop lifecycle. Do not merge wholesale.
- PR #1578 CI snapshot: 22 workflow runs succeeded and one `Yuki quality gates` run failed. The failed Ubuntu Python 3.11 job received a runner shutdown signal while the full unit suite was still executing; the available log did not show a test assertion failure before cancellation. This is incomplete validation, not a confirmed source defect and not a full-suite pass. Require a complete exact-head rerun after reconciliation.
- Findings were added to the existing PR #1578 discussion. No PR was created, merged, closed or retargeted; no historical branch was modified.

## 27 December 2026 — Agent Skills compatibility and phase-governance checkpoint

- Issue #368 remains an active compatibility/security backlog. Current `core/skill_packs.py` preserves bounded structured `runtime_requirements` from imported Agent Skills frontmatter. `core/skill_compatibility.py` checks declared Python/platform/package/command requirements without executing third-party code or installing dependencies. Free-form compatibility prose and unsupported version/dependency conventions remain explicitly unknown; do not imply complete ecosystem compatibility.
- Remaining #368 acceptance includes broader dependency/runtime convention detection and cross-platform Windows/Linux tests for malformed manifests, duplicate YAML keys, unsafe paths, update/uninstall behavior, and repository pinning. Findings were added to the existing issue discussion.
- Historical `feat/agentskills-markdown-import` is 19 commits ahead and 2,856 behind current `main`. Its changes are not a safe branch merge; the structured runtime-requirements work is already represented on main, while the branch also contains unrelated changes. No cherry-pick or branch mutation was performed.
- Phase governance issue #496 remains the sequencing authority. The phase ledger identifies Phase 154 as undocumented/unknown and requires its intent to be recovered or explicitly reserved with rationale before advancing the numbered phase sequence to Phase 162. No Phase 154 scope has been invented. Work on existing unnumbered security and product backlog issues can continue without claiming the phase gate is satisfied.
- No new PR was created and no existing PR/branch state was changed in this checkpoint.

## 27 December 2026 — classified cloud-consent PR reconciliation

- Reviewed open draft PR #1610 (`371e93dc3b9f6786428a96e5c9806f31fabe4260`) and stacked runtime-composition PR #1611 (`fab05906a776a38a0593ac34a7da442500e5208a`). The feature contract is valuable: explicit owner approval, single-use grants bound to owner/task/classification/prompt/destination, audited authorization, local-first routing, and trusted host-supplied identity/gateway/policy dependencies.
- Neither branch is a safe merge into current main. Comparisons against `94f282e0023dab262541497fda8551c17150f1d5` report #1610 1,881 commits ahead / 1,973 behind and #1611 1,893 ahead / 1,973 behind; comparison listings are capped at 300 paths. The PR bases are integration branches, not main. Do not merge the stacks wholesale.
- Exact-head CI for #1610 returned no PR workflow runs in this lookup. For #1611, 25 workflow runs were returned: 18 successful, 6 reported failures and 1 cancellation. Inspection of the six reported-failure workflows showed successful Ubuntu/Windows legs and cancelled macOS legs; the quality-gates workflow also contains cancelled matrix shards. This is incomplete cross-platform validation, not evidence of six assertion failures and not a full CI pass.
- Current mainline source search did not find `core/cloud_consent_store.py` or the HybridProvider cloud-authorization wiring. The feature therefore remains a recovery candidate, not an implemented mainline capability.
- Recovery order: reconcile the authorization/principal and audit contracts; port the consent store and migration with SQLite/PostgreSQL adapter tests; integrate local-first routing and one-shot grant consumption; then inject the exact trusted dependencies through provider, Brain and top-level application builders. Keep cloud dispatch disabled without the trusted host identity and audited consumed grant.
- Findings were added to the existing PR discussions. Both PRs remain draft and unmerged; no branch or PR state was changed.

## 27 December 2026 — Qt first-run onboarding integration

- Integrated the existing `DesktopOnboarding` sequential progress store into the Qt launcher. The wizard now presents welcome, readiness boundaries, explicit provider deferral, privacy, and permission-review steps. It persists only progress metadata; it does not accept or store credentials, grant permissions, or execute skills.
- The readiness screen is intentionally a boundary explanation, not a fabricated health check. Provider connectivity/model availability are not claimed until real provider validation is implemented in the inference path.
- First-conversation completion is recorded only after a successful authenticated response. An existing OS-keyring session cannot skip incomplete onboarding. If progress storage fails, the existing sign-in route remains available and corrupted state is not reset.
- Added a regression test requiring permission review before the first-conversation step. Mainline commits: `eef28d092dbd3b27a4324d11f3a262ebeea872dd`, `45b9f35ad44d22bf9311861fc80cbce73b503a54`, `80acdc85496eb7a931d714a19b8b960530c0b281`, and `800354e40656d088bfcc77c37f48a11a1768245f`.
- Issue #347 remains open. Remaining acceptance: real provider configuration/connectivity/model validation, OS credential setup UX, registered-skill permission review, first-run packaged Windows/Linux E2E, signing, and upgrade/rollback. This is not production-ready onboarding yet.
- No local test execution is claimed. Exact-main workflow lookup returned zero runs at checkpoint. No new PR was created and no existing PR or branch state changed.

## 27 December 2026 — provider choice in resumable desktop onboarding

- Added OpenAI, Ollama, Gemini CLI and explicit defer choices to the Qt first-run provider step. OpenAI and Ollama accept bounded model identifiers; Gemini model selection remains owned by the CLI.
- Provider preferences use the existing atomic private user-config writer before desktop services are constructed. The UI never asks for API keys or persists credential values in YAML. It explains the supported environment/OS secret boundary.
- Added local readiness feedback: OpenAI key presence/model selection, Ollama executable/model configuration, and Gemini executable detection are distinguished from verified authentication, network reachability, server health or successful inference. No live request is sent during onboarding.
- Startup now pauses service composition while onboarding is incomplete; after the final checklist step, it builds the provider runtime from the saved config. This prevents a stale provider instance being constructed before the user's selection.
- Added regression coverage for all three supported provider preferences and for absence of credential-like config keys. Mainline commits: `f766568a70c0ceb5db8c22b0886b50471e875842`, `fe765b5eb5432765598cd897cbd20e83c694da20`, and `8784e5900b2db9bb2ae43d17aed9d5b403af0dc5`.
- Provider setup still needs a consented live connection/inference test, credential setup UX, retry flow and packaged Windows/Linux E2E. No local test execution is claimed; exact-main workflow lookup returned 17 runs at this checkpoint.

## 27 December 2026 — historical intelligence, learning and security PR reconciliation

- PR #1593 (intelligence assessment/ASI benchmark catalog) is 1,403 commits ahead and 1,982 behind current main. The model-independent `intelligence/status.py` and `intelligence/benchmark_catalog.py` foundations already exist on main. Capability dimensions remain unassessed; AGI/ASI are not claimed.
- PR #1595 (consent-gated preference learning) is 1,554 commits ahead and 1,982 behind. Owner-scoped learning and preference ledger foundations already exist under `learning/`; local-learning consent and model-training eligibility remain separate. No automatic foundation-model weight training is implied.
- PR #1594 (classified cloud routing) is 1,454 commits ahead and 1,982 behind. Its exact-head CI had 24 successes and 2 failed workflows; dependency validation and compilation passed, but multiple unit-test shards failed. Keep cloud dispatch fail-closed pending root-cause triage and trusted host/grant composition.
- PR #1606 (owner erasure/device revocation/inference reservation integration) is 2,756 commits ahead and 1,982 behind. Its exact-head CI had 38 successes, one failure and one cancellation; multiple quality-gate test shards failed/cancelled. It is too broad and divergent for wholesale merge; reconcile bounded capabilities separately with owner fencing, encryption and lock-order review.
- Each compare is capped at 300 changed paths, so the counts are divergence indicators, not a complete review of every file. PR comments record these findings. No existing PR was merged or closed and no new PR was created.
- `main.py` remains a lightweight lazy dispatcher for supported Yuki surfaces; domain and runtime implementations remain modular rather than being copied into the entry point.

## Additional legacy branch inventory — 27 December 2026

- `agents/100-specialist-catalog` is 112 commits ahead and 1,983 behind main. The 100-profile catalog is already present in main at `automation/specialist_catalog.py`, with four bounded execution families and current intent-routing/runtime integration. The branch is not a merge target; compare only any unique profiles or handler improvements.
- `agents/brain-specialist-intent-routing` is 118 ahead and 1,983 behind. Main already contains the current specialist catalog and `core/brain_runtime.py`; inspect any remaining unique intent-routing behavior independently rather than merging the stale branch.
- `docs/agentic-intelligence-roadmap-dec19` is 1,717 ahead and 1,983 behind. Main already contains `docs/AGENTIC_INTELLIGENCE_ROADMAP.md`, `intelligence/status.py` and the benchmark catalog. The roadmap explicitly requires measured capability evidence and does not claim achieved AGI/ASI.
- `architecture/canonical-main-entrypoint` is 3 ahead and 1,983 behind. Main already has the lightweight lazy dispatcher in `main.py`; it remains the only entry-point dispatcher while implementation stays modular.
- These branch comparisons are divergence indicators; no stale branch was force-pushed, merged, deleted or retargeted. No independent agent processes were launched; independent GitHub reads were batched concurrently.
- PR #1594 failure triage found stale provider-registry tests assuming an OpenAI default while the tested runtime reports no provider selected, plus a fixture constructing a provider type from `None`. Do not weaken the runtime's no-implicit-provider behavior to satisfy those tests.
- PR #1606 failure triage found three shared-desktop composition tests requiring missing `preview_remote_skill()` on the specialist controller, plus Windows/macOS path-string comparison mismatches (`RUNNER~1` vs canonical user path; `/var` vs `/private/var`). Remaining SQLite/audit failures need individual traceback triage.

## Provider deferral safety correction — 27 December 2026

- Set the provider-step default to **Keep current configuration** rather than silently preselecting OpenAI. The explanatory text states that a fresh install still inherits the repository's OpenAI default and therefore needs `OPENAI_API_KEY` before inference. Existing user configuration is preserved.
- This is a UX safeguard, not a new no-provider runtime mode. A true unconfigured-provider state remains future work if Yuki needs to support installations with no selected adapter.
- Main commit: `303681bcffedfbfa57d95c76c04823f2c5318294`.
- CI polling correction: the preceding release-doc commit initially returned no workflows, but a later poll found 17 exact-commit workflows (14 queued, 3 pending). No completed result was available at that poll; do not claim a pass.


## Mainline verification checkpoint — 27 December 2026, 10:51 UTC

- Current default branch head at review start: `bb9fbe7e0af74362f728126d065aeb66c627dc4a` (`docs(release): clarify provider deferral semantics`). The prior onboarding implementation commit `72c259788fa5cd2926ea0c550a201881137577a4` is seven commits behind this head; the onboarding and provider setup changes remain present in current `ui/desktop/launch.py`.
- Current Qt onboarding code provides five review/setup pages plus a separately gated first-conversation completion. It preserves incomplete progress across restarts, saves non-secret provider preferences through the private configuration writer, and does not claim a live provider connection. Issue #347 remains open for live provider validation, credential-manager UX, skill-permission review, packaged Windows/Linux first-run E2E, signing and upgrade/rollback acceptance.
- The latest push-triggered workflow lookup for this main head returned 17 workflows: 15 queued and 2 pending at the time of inspection; no completed result was available. Combined commit status returned no status entries. This is not a CI pass and no local test execution is claimed.
- Rechecked issue #9 against current main: its three original symptoms are stale in the present source (the approval coordinator test imports the current modules, the device scanner is constructed without a workspace argument, and provider validation precedes Ollama construction). Keep the issue open until current-main full-suite CI and runtime acceptance pass.
- Rechecked the intelligence/ASI branch PR #1593: the model-independent status and unscored benchmark catalog already exist on main. The status reports no AGI/ASI claim; resource profiling remains unknown unless a trusted profiler is injected. The historical PR imports a resource-profile module absent from current main and is not safe to merge wholesale.
- No PR was created, merged, closed, retargeted or otherwise changed. No branch was force-pushed or deleted. Independent GitHub reads were batched concurrently; no independent agent processes were launched.


## Phase 9 CI issue source revalidation — 27 December 2026

- Rechecked issue #9's original import, skill-registry constructor and provider-factory failure signatures against main at `6d8569382ba8ac37c36514c3ee73fc75271f4764`.
- `ActionApprovalStore` exists in `core/action_approvals.py`; the current approval tests target `ApprovalCoordinator`, `SQLitePendingApprovalStore` and `SQLiteApprovalAuditLog`, rather than the obsolete skill-dispatch/manifest/subprocess imports. The historical modules are not present at the old `core/*` paths.
- The current skill registry instantiates `DeviceScannerSkill()` without a workspace argument, matching its current constructor.
- Provider selection is validated before Ollama construction; `tests/test_provider_factory.py` includes an unknown-provider regression test.
- Posted the exact source-level revalidation to issue #9 (comment 8114279610). This resolves the old reported source signatures on main but does not prove full Phase 9 acceptance. At the last Actions snapshot, all 17 workflows were queued/pending; no completed passing result was available. A local clone/test run was unavailable because the environment could not resolve github.com. Keep issue #9 open until supported CI and Phase 9 acceptance pass.
- No PR or branch state was changed.


## Inference reservation historical PR patch audit — 27 December 2026

- Reviewed the actual four-file patch for PR #1087 against current main. Its exact reservation-service identity check and active-reservation guards are useful historical invariants, but current main already has stronger reservation-bound claim/renew/completion fencing, allowlisted public job serialization, encrypted inference payloads and an encrypted reservation-operation journal.
- PR #1087's older job shape and direct reserve-then-bind tests do not implement the current owner-authorized pre-claim saga, encrypted durable intent/outcome, ambiguous provider mutation recovery, or cancellation/revocation crash reconciliation. It is not safe to merge or cherry-pick wholesale.
- Posted the patch-level reconciliation to issue #576 (comment 8114296069). The remaining work is a host-authorized pre-claim coordinator integrated with current encrypted journal contracts. Keep HTTP 503 `reservation_bound_admission_unavailable` until the complete crash/concurrency matrix and exact-head CI pass.
- No source code was changed because the existing APIs do not yet provide a safe pre-claim authorization/recovery contract. No PR or branch state was changed.


## Consent-aware learning PR revalidation — 27 December 2026

Rechecked PR #1595 against current `main`. Main already contains current-contract owner-scoped consent/experience/preference stores, erasure fencing, deterministic insights, authenticated learning APIs, replay-safe feedback identities, advisory strategy recommendations, and a local CLI/reconciliation path. Main also contains `TaskRuntime.reconcile_learning_events()`, bounded reconciliation worker/supervisor modules and durable owner cursor support.

The remaining web-host integration gap is explicit: `api/launcher.py` constructs its `TaskRuntime` without the learning service and trusted owner resolver, and intentionally does not start a background reconciliation supervisor. The local CLI path is separately composed. Enabling web reconciliation requires a host-maintenance authorization contract, owner enumeration/authorization, consent rechecks, startup/shutdown ownership, and lease/fault-injection acceptance. PR #1595's broad auth/runtime/worker patch is not a safe wholesale merge against the newer mainline architecture. Review was recorded on the existing PR; no PR or branch state changed.


## Classified provider routing input hardening — 27 December 2026

Selective recovery from historical PR #1594: the deterministic routing module was already present on current `main`, so no duplicate file or broad PR merge was needed. Hardened `providers/routing_policy.py` to bound every caller-supplied task/capability/allowlist iterable (maximum 64 entries, maximum 128 characters per name), stop consuming generators at the limit, and cap task identifiers at 128 characters. Added regressions in `tests/test_provider_routing_policy.py` for unbounded generators and oversized names/tasks.

The existing privacy invariants remain unchanged: only public, explicitly consented, allowlisted tasks with complete capability coverage may route to cloud; internal/confidential/restricted/unspecified data remains local; no implicit cloud fallback; HybridProvider still requires trusted host-injected audited authorization before cloud dispatch. The patch does not enable cloud routing in shipped host composition. Exact-head CI for `eaa900ca478b538fb9ebb2ca54b0a1a3beea83a3` was queued/pending at inspection; no test pass is claimed. Existing PR #1594 remains open and unmerged.


## Historical PR #1602 quality-gate re-audit — 27 December 2026

Compared PR #1602 (`35a25590fb2459d2a43cfb4897606ac32e2a4324`) with current main and inspected its exact-head workflow logs.

- Its recursive/bounded `upstream_metadata` validator is already present on main in `core/skill_packs.py`; current `tests/test_skill_pack_installation.py` already exercises nested metadata preservation, structural budgets, unsafe values and Agent Skills frontmatter import. No duplicate code port was needed.
- The PR's failed quality-gate shards report import errors for `core.postgres_migrations` and `core.proactive_awareness`. Current main contains `core/proactive_awareness.py`, while `core/postgres_migrations.py` is absent. This confirms the PR is tied to a stale/incomplete historical base rather than establishing that current main has the same proactive-awareness import defect. PostgreSQL migration support remains unverified and should only be added with an explicit supported storage contract and migrations.
- The macOS shard also fails a sandbox workspace equality assertion because the same temporary directory is represented through `/var` versus `/private/var`. Fix by comparing canonical paths at the owning sandbox boundary and test macOS semantics; do not weaken path-containment checks.
- The persistent skill-review boundary on main intentionally retains an untrusted registry object while blocking invocation with `persistent_approval_required`; it does not treat absence from the registry as the security boundary.
- Exact-head #1602 CI included successful focused/platform jobs, failed quality-gate shards, and a Linux shard interrupted by runner shutdown (exit 143). No full-suite pass is claimed.

Commented on PR #1602 with the exact findings and selective reconciliation recommendation. PR remains open/draft/unmerged. No branch or PR state changed.


## Historical self-upgrade isolation gate revalidation — 27 December 2026

- Rechecked issue #317 and issue #327 against the current `main` workflow directory at `016e78294b5bede0dd97ac56d9ff5979e324b2c1`.
- Issue #317 references the historical `.github/workflows/phase137-rootless-podman.yml`; issue #327 references `.github/workflows/phase144-rootless-docker.yml`. Neither workflow exists in the current `main` workflow directory, and no current-main workflow name indicates rootless Podman/Docker isolation.
- Consequently, the historical issue snapshots do not establish current isolation evidence. This audit did not establish a trusted self-hosted runner, approved immutable worker-image digest, rootless runtime proof, secret non-forwarding, no-network enforcement, bounded mounts/resources, cleanup proof, or independent security review.
- Autonomous self-upgrade/promotion remains disabled. Restore a current-main, manually dispatched isolation workflow only after its runner and immutable image contract are available; preserve exact run evidence and independent review before enabling any promotion path.
- The current `main.py` remains a minimal lazy dispatcher for CLI, desktop, web and terminal surfaces. It should not import every domain package directly; runtime builders compose services while keeping minimal imports safe.
- Revalidation recorded on issue #327 (comment 8114380947). No PR or branch state changed; no workflow was dispatched because the referenced workflow is absent and no approved runner/image inputs were available.


## Engineering checkpoint — 27 December 2026 (latest-main revalidation)

Reviewed canonical `main` at `7869f33ef1f611c88c12da2ecb84b1e1df381ab0`. This is a documentation-only checkpoint; no runtime implementation or release gate is represented as complete.

### Inference admission — issue #576

Re-read `core/inference_jobs.py`, `core/device_resource_reservations.py`, `api/inference.py`, and `api/launcher.py` on this exact mainline:

- The encrypted reservation-operation journal persists idempotent intents and encrypted reservation secrets/outcomes.
- The reservation ledger enforces owner/device/task binding, capacity bounds, expiry, idempotency and fencing generations.
- Worker claims remain bound to an exact active reservation generation; cancellation and device-revocation recovery remain in the existing lifecycle.
- `POST /v1/inference/jobs` still rejects before job creation with HTTP 503 `reservation_bound_admission_unavailable` when reservation enforcement is enabled.
- The missing capability is a distinct authenticated owner-session/host-authorized pre-claim coordinator. It must persist an immutable reserve intent before provider mutation, retain a stable idempotency key across restart, record the encrypted provider outcome, bind the exact reservation generation to the still-queued job, and reconcile ambiguous outcomes and cancellation/revocation races across the separate databases.
- Do not remove the live-worker-claim fence from `begin_reservation_operation()`; do not enable dispatch until the coordinator and fault-injection/concurrency acceptance suite are implemented.

### Historical integration branch review

The following open draft PRs were checked against current `main` and are not safe wholesale merge candidates:

| PR | Head | Ahead / behind main | Review |
|---|---|---:|---|
| #1592 trusted built-in skill approval | `612eab3d7d297c0eda30ecbac1d5dce1e7ce62fb` | 1,453 / 1,995 | Divergent integration branch; recover only missing approval contracts after checking current dispatch and policy APIs. |
| #1585 approval-bound sandbox foundation | `55547c4ebdb0310490ebdea9622862e1b52a7892` | 1,636 / 1,995 | Very broad, deeply stacked branch; no wholesale merge. Independently validate the isolation backend and evidence chain. |
| #1599 owner memory erasure/security bootstrap | `6c0f7b22d2768b03f08b3a98eefbfc5ec16a13df` | 1,692 / 1,995 | Divergent privacy integration; reconcile lifecycle stages and key/backup deletion semantics against current owner-scoped stores. |
| #1604 Knowledge Core quality fixes | `29d2ee0cc4f466dc6bd816d619220b2309909bb6` | 1,682 / 1,995 | Stacked on #1603; review its 12-file quality delta only after its dependency is reconciled. |
| #1603 Knowledge Core reconciliation | `824675ac4749fa85675ddf693b81d3512930ab3e` | 1,668 / 1,995 | Stacked on the approval-bound foundation; inspect individual Knowledge Core contracts, not the aggregate branch. |

A GitHub mergeable flag is not acceptance evidence. No PR was merged, closed, retargeted or rewritten during this review.

### Exact-head CI snapshot

For `7869f33ef1f611c88c12da2ecb84b1e1df381ab0`, the push-triggered Actions query returned 17 runs: 16 queued and 1 pending. The combined commit-status endpoint returned no completed status entries. No passing CI result is inferred; no local tests were run in this connector-only review.

### Architecture and intelligence capability boundary

- `main.py` remains a lightweight lazy dispatcher. Keep domain services, provider orchestration, memory, learning, specialist execution and API composition in their packages.
- AGI/ASI remain intended product capability targets, not verified current capabilities. Track memory retrieval quality, consent-aware adaptation, planning success, tool correctness, calibrated uncertainty, creativity, latency/resource efficiency and task outcomes with reproducible evaluations.
- Everyday adaptation uses consent-controlled memory, preferences, retrieval and evaluated strategies; it does not silently retrain foundation-model weights.
- Python remains the orchestration baseline. Add Rust, CUDA C++, Triton, JAX, C++, Mojo/MAX or TypeScript only for measured workloads with tested fallbacks and a justified maintenance cost.
- Self-improvement remains proposal-only until an authenticated human approves the exact change; testing and deployment require separate authorization.

### Change and release status

This checkpoint changes documentation only. It does not implement the missing inference coordinator, run tests, certify security, or make Yuki production-ready. No PR was created or merged and no branch was mutated.


## Specialist worker isolation re-audit — 27 December 2026

Current `main` remains `3f76b3aee47d527966110a8cec4c2a8d7f0d069b`. Distinguish two separate process paths:

- Local inference already uses `providers/isolated_ollama.py` with a fresh spawned child for the built-in Ollama adapter, bounded IPC, parent-owned deadline/lease/cancellation checks, and terminate/kill cleanup. Issue #562 records remaining OS memory/RSS limits, fleet process quotas, entrypoint composition and cross-platform CI acceptance.
- Specialist orchestration uses `automation/worker_process_manager.py`, whose host-injected adapter receives a nested closure over the live supervisor. This is not a portable spawn contract. Its launch descriptor and authenticated IPC protocol are not yet composed into a child bootstrap and parent-owned broker.

Historical PR #1545 (`8dbab7f84b292266609a023b9377b2c5b9c659d0`) was re-reviewed. Its readiness handshake, cooperative fleet lifecycle and POSIX process tests are useful. Its adapter uses `fork`, requires a single-threaded main-thread bootstrap, is POSIX-only, and does not supply OS sandboxing, resource limits, filesystem confinement or secret isolation. The PR is stacked on an integration branch and compares 488 commits ahead / 1,996 behind current main; its aggregate branch history is not a safe merge unit. A review comment records the selective recovery recommendation.

Required next design: a cross-platform allowlisted child bootstrap that reconstructs trusted dependencies from bounded non-secret descriptors, authenticates parent/child IPC, keeps task authorization and durable state parent-owned, and applies OS resource/isolation controls. Do not serialize live runtime objects or credentials into a launch descriptor. Do not enable specialist production dispatch until Windows/Linux/macOS startup, revocation, cancellation, crash recovery, resource enforcement and isolation acceptance pass.

This re-audit is not a claim of production readiness and does not change runtime code.


## Inference admission implementation boundary — 27 December 2026

Canonical main at the start of this review was `ae0ee75e4dd5c53c1e499ba559088b8970700e4d`. Exact-source review covered `core/inference_jobs.py`, `core/device_resource_reservations.py`, `api/runtime.py` and existing reservation tests.

Existing primitives:
- `create_job()` writes an owner/device-bound queued job in the pairing/jobs database.
- `DeviceResourceReservationService.reserve()` authenticates an owner session and enforces capacity and idempotency in the separate reservation ledger.
- `bind_reservation()` accepts only a queued, unbound job and checks the exact active owner/device/job reservation generation.
- `begin_reservation_operation()` persists encrypted, immutable idempotent operation intents. It deliberately requires a live worker claim for reserve/bind/renew; do not weaken this globally.
- Operation outcomes remain tied to the original operation/claim. Terminal release and device-revocation recovery are already bounded and journaled.

The missing component is a distinct trusted pre-claim admission coordinator. It must derive owner identity from the authenticated owner session; validate device/model/resource policy; persist a stable immutable intent before provider mutation; use a stable idempotency key; persist the encrypted exact reservation identity, fencing generation and secret outcome; bind only that generation to the still-queued job; and recover every interrupted stage without replaying ambiguous provider mutations. It needs a separate host-authorization contract and journal transitions rather than bypassing worker-claim authentication.

Historical PRs #1087 and #1088 remain reference material, not safe merge units: their API/service contracts predate the current encrypted journal and release/revocation recovery. Keep the production HTTP 503 admission guard and explicit non-production legacy-mode requirement until cross-store fault-injection, concurrency, idempotency-conflict and owner/device-isolation acceptance passes.

No runtime code was changed in this checkpoint; no test pass or production readiness is claimed.


## Engineering checkpoint — 27 December 2026 (main bd4371dccbb9c2164e61ce3d23bdb05d678c0c3e)

This checkpoint records a source-level reconciliation against the current canonical branch. It is not a release approval.

### Effective container resource discovery — issue #567

- The current implementation is in `core/device_agent_client.py`, not a separate resource-capabilities module. It resolves cgroup v2 and v1 memberships from process membership and mountinfo, bounds file reads, rejects hierarchy escapes, and applies conservative memory and CPU limits.
- Memory discovery clamps host physical/available values to cgroup limits and usage. An unreadable/malformed discovered limit or unknown usage does not advertise the host budget as available.
- CPU discovery respects process affinity and cgroup v2 `cpu.max` or v1 quota/period, reporting fractional capacity in millicores. Invalid or unreadable quota data yields zero schedulable CPU capacity.
- `tests/test_effective_container_resources.py` already exercises v1/v2 memory and CPU limits, malformed/unreadable values, fractional quotas, mountinfo hierarchy mapping, escaped paths, and symlink escape rejection. Issue #567's principal implementation is therefore already present on main; do not duplicate it or port an older branch over it. Remaining release work is to verify exact-head CI, production scheduler consumption of the effective values, and platform acceptance.

### Current-main and historical integration posture

- The latest commit at inspection is `bd4371dccbb9c2164e61ce3d23bdb05d678c0c3e` (`bd4371dccbb9c2164e61ce3d23bdb05d678c0c3e`). The repository default branch is `main`.
- The first 100 branch-search results were inspected. The result is paginated and is not an exhaustive branch inventory; continue with the returned cursor before making claims about all branches. Branch existence alone is not evidence that its changes are missing from main.
- Open draft integration PRs #1610/#1611 remain stacked and dependent on trusted cloud-consent contracts. PR #1606 remains a broad, draft integration candidate. Do not merge these based solely on a mergeable flag; compare exact changed files, current-main APIs, exact-head CI, and dependency order.
- The hosted inference admission route remains fail-closed with HTTP 503 until the separate owner-authorized pre-claim reservation coordinator can persist and recover immutable encrypted reservation intent/outcome across crashes and cancellation/revocation races.
- Account-wide erasure, production specialist worker isolation, cloud-consent host composition, clean-install/upgrade, backup/restore, signed packaging, and operational acceptance remain release blockers.

### Verification snapshot

- The push-triggered workflow query for this exact commit returned 17 runs: 1 pending and 16 queued. The combined status endpoint returned no status entries. This is not a passing CI result.
- No local tests or clean-install verification were run in this connector-only review.
- No PR was created, merged, closed, retargeted or otherwise changed. No branch was pushed, deleted or rewritten.

### Intelligence capability boundary

Yuki's AGI/ASI direction remains a product capability target expressed through measurable evaluation: memory retrieval and provenance, consent-controlled adaptation, multi-step planning success, tool correctness, calibrated uncertainty, creative task quality, decision quality, latency/resource efficiency and owner-accepted outcomes. Everyday adaptation is through consent-controlled memory, preferences, retrieval and evaluated workflows; it is not automatic foundation-model weight training. Keep Python as the orchestration layer and add Rust, CUDA C++, Triton, JAX, C++, Mojo/MAX or TypeScript only for measured workloads with tested fallbacks. Self-improvement remains proposal-only pending explicit human approval; testing and deployment require separate authorization.


## Exact-head CI/CD checkpoint — 28 December 2026

Canonical main commit inspected: `f632d5c392651ae8d90ada105fdc7d74f6e145f4`.

### Verification snapshot

- GitHub Actions push-event lookup returned 17 workflow runs for this exact commit: 13 queued and 4 pending; none had a completed conclusion in the returned snapshot.
- GitHub combined commit status returned no status entries. This is not a passing status.
- No local checkout or test runner was available in this review, so no local test execution is claimed.
- The quality workflow (`.github/workflows/tests.yml`) defines the Python 3.10/3.11/3.12 full-suite Linux matrix, Windows Python 3.11 full suite, six installed-CLI cells across Windows/Linux and Python 3.10–3.12, Ubuntu Qt offscreen smoke test, and Windows/Linux isolated-provider tests. It runs `pip check`, `compileall`, and `unittest discover`.
- The repository also has a separate dependency-manifest audit workflow and a native desktop packaging workflow. The packaging workflow builds unsigned Windows/Linux onedir bundles, smoke-tests the packaged process, emits a CycloneDX environment SBOM and SHA-256 checksums, and attests provenance on main pushes. These are developer bundles, not signed installers or a complete install/upgrade acceptance test.
- Dependabot is configured for weekly pip and GitHub Actions updates.

### CI/CD gaps and release conditions

1. Keep the release blocked until all required checks complete successfully on the exact release SHA; queued and pending runs are not evidence of a pass.
2. Confirm that the dependency audit covers every supported runtime extra (web, production storage, voice, desktop, email and build dependencies), not only the minimal base requirements. Review and resolve advisories rather than suppressing them to make CI green.
3. Add/verify repository-wide static analysis and security scanning coverage for Python sources, workflow permissions, secrets, dependency vulnerabilities and packaging contents; keep those checks read-only and least-privileged.
4. Complete signed Windows installer and portable distribution, Linux distribution artifact, supported architecture policy, install/upgrade/uninstall acceptance, per-user data-path/permissions, and signature/provenance verification before calling desktop distribution production-ready.
5. Add a release workflow that depends on the required quality, security, packaging and platform acceptance jobs, publishes immutable checksummed artifacts, and never deploys or publishes from an unreviewed branch or untrusted pull-request context.
6. Preserve separate gates for code changes, task execution, release approval and deployment. No autonomous RSI proposal may self-approve, test in a privileged environment, merge or deploy.

This checkpoint records workflow configuration and the exact-head Actions snapshot only. It does not certify a successful test suite, a secure production deployment, a signed release, or production readiness.



## Engineering checkpoint — 28 December 2026 (memory lifecycle and legacy integration)

Canonical main inspected: `c782f4138cd16d98b4fcadf2607c0ac46322f181`.

### Owner-memory lifecycle finding

- `ConversationService._reply_unleased()` obtains the consented memory context and later enters `memory.context_guard()` around the full `agent_loop.run()` call.
- The current `OwnerMemoryService.context_guard()` takes the per-owner lifecycle file lock and then calls `OwnerErasureFence.owner_read_guard()`.
- `OwnerErasureFence.owner_read_guard()` opens SQLite with `BEGIN IMMEDIATE` and holds that write transaction until the context manager exits. In the conversation path this spans model inference and any tool rounds.
- The fence's own contract says its write guard must not be held across network calls or long-running jobs. The current conversation usage therefore creates avoidable writer contention and can delay consent revocation/erasure behind a slow or stalled provider.
- Removing the guard without replacement is unsafe: a stale consented memory snapshot could still be dispatched after revocation. The required replacement is an atomic snapshot plus consent generation, a short transaction for snapshot/lease acquisition, a bounded owner-context lease with an absolute lifetime, generation checks before every model/tool dispatch and before result persistence, and provider timeout/cancellation with fail-closed handling for late workers.
- Required regression coverage: revoke/re-enable during a turn, erasure while inference is in flight, hung provider, lease expiry and late worker resumption, renewal-thread failure, cross-owner isolation, and concurrent unrelated-owner writes.
- No source change is recorded in this checkpoint. Do not treat the existing lifecycle guard as proof of a production-safe long-running inference lease.

### Historical PR reconciliation

- PR #1599 contains useful owner-erasure and audit-bootstrap work, but remains a draft integration candidate. Its documented limits include Windows destructive-cleanup coverage, same-UID namespace mutation, and the need for a real distributed writer-admission fence. Do not merge it wholesale.
- PRs #416 and #417 describe a unified guarded agent execution service and a conversation-to-agent bridge. Their approval, identity, outbox/reconciliation and exact-head CI requirements must be checked against the current runtime before integration. Ordinary chat must remain tool-free unless a separately authenticated, explicitly approved handoff path is composed.
- Existing issue #576 remains the tracking point for owner-authorized pre-claim inference reservation admission; keep the production create route fail-closed until durable reserve/bind recovery and fault-injection acceptance exist.
- Existing issue #562 remains open for specialist worker process isolation, hard deadlines, resource limits and spawn-safe host lifecycle. The isolated Ollama child process is not proof of specialist worker fleet isolation.

### Exact-head verification snapshot

- The current-main push snapshot returned 17 workflow runs for `c782f4138cd16d98b4fcadf2607c0ac46322f181`: 13 queued and 4 pending, with no completed conclusions in that snapshot.
- No local checkout or test runner was available through this connector session; no local test execution is claimed.
- No source files were changed. No PR was created, merged, closed or retargeted, and no branch was rewritten or deleted.
- Keep the release blocked until required CI completes successfully on the exact release SHA and platform/security acceptance gates pass.


## Engineering checkpoint — 28 December 2026 (agent bridge and memory lock review)

Canonical main at review start: `550a6ecab3dfda53feda365d2883fe77e06a968f`.

### Memory dispatch / erasure serialization

- Re-read `core/conversation_service.py` lines 300–355, `core/owner_memory_service.py`, and `core/owner_erasure_fence.py`.
- The conversation runtime builds a memory context before entering `memory.context_guard()`, then holds that guard around the complete `agent_loop.run()`. The owner adapter's guard also holds its per-owner lifecycle file lock and the erasure fence's SQLite `BEGIN IMMEDIATE` transaction for the entire model/tool loop.
- This is a deliberate linearization boundary for revocation, but the current implementation uses a database writer transaction across potentially unbounded provider/network work. It conflicts with the fence contract that says not to hold its guard around network calls or long-running jobs.
- Do not remove the guard without replacement. Design and test a bounded owner-context lease with a snapshot/generation binding, short DB transactions, dispatch-time and persistence-time generation checks, absolute lease lifetime, provider deadlines/cancellation, and rejection of late workers. A renewal thread must not extend a lease forever or keep erasure blocked indefinitely.
- Existing tests verify that revocation waits for an in-flight context guard; they do not establish bounded revocation latency or safe late-worker behavior. Required additions include stalled-provider, revoke/re-enable, erasure during inference, lease expiry/resumption, renewal failure, multi-owner writer concurrency and crash recovery.

### Phase 107/108 legacy bridge audit

- PR #416 adds `core/agent_execution_service.py` as a facade over planner, coordinator, approval and worker supervisor; PR #417 adds an explicit persistent-conversation agent bridge and preflight authorization checks. The designs preserve the important rule that ordinary chat remains tool-free and agent-task submission is a separate authenticated path.
- Compared with current main `550a6ecab3dfda53feda365d2883fe77e06a968f`, PR #416's head is 698 commits ahead and 3,089 behind; PR #417's head is 712 ahead and 3,089 behind. GitHub reports both as mergeable, but both compare results are `diverged` and their bases are old. Do not merge either branch wholesale.
- Recover the narrow service/bridge concepts only after validating owner identity propagation, authenticated actor/workspace binding, durable outbox/reconciliation, idempotent replay, exact approval digest/scope, cancellation and crash recovery against the current runtime. A caller-supplied actor string is not authentication.
- PR #1498 remains the newer candidate for composing Brain and persistent chat under one application runtime; it also needs exact-main integration and tests before adoption.
- PR #1513 restores bounded execution-spec and operational-awareness contracts; review it independently rather than treating its open PR status as evidence of runtime wiring.

### Legacy work and current release state

- PR #1599 remains draft; its own threat model calls out missing Windows destructive-cleanup coverage and the need for a real atomic distributed writer-admission fence. It is not a complete account-erasure workflow.
- PR #1595 and #1380/#1388 contain consent-separated preference/outcome learning concepts. Keep local-learning consent distinct from model-training consent; only structured, minimized task outcomes should enter a ledger, never raw conversation content by default.
- PR #1011 provides a side-effect-free voice-session state machine; PR #1053 addresses a narrow wake-word worker lifecycle bug. Neither by itself delivers a secure, production-ready always-listening voice service.
- The open-PR search returned its 100-result cap; the inventory is therefore at least 100 and remains paginated. The open-issue search also returned a large active backlog; prioritize #339 persistence integrity, #576 reservation fencing, #562 worker isolation, and #347 desktop onboarding acceptance.
- Current-main push workflows for `550a6ecab3dfda53feda365d2883fe77e06a968f` were still 14 queued and 3 pending at this review. No completed conclusion was available. No local test execution is claimed.
- No source-code changes were made in this review. No PR was created, merged, closed or retargeted; no branch was rewritten or deleted. No independent agent processes were launched; independent repository reads were batched concurrently.
- Production readiness remains unverified. Keep autonomous code promotion/deployment disabled until persistence, owner authorization, worker isolation, cross-platform packaging, security scans and exact-SHA CI acceptance pass.


## Engineering checkpoint — 28 December 2026 (consent-generation and lease design)

Canonical main at review: `784f71402b7f2bd3ef5410373a7178a0d75ce25c`.

### Newly verified consent-state limitation

- `companion/memory.py` implements `MemoryConsentStore` as a cross-process locked JSON mapping from hashed owner IDs to boolean consent values. Missing entries fail closed. The persisted value has no monotonic generation or version.
- `OwnerMemoryService.context_guard()` serializes the turn using the per-owner lifecycle file lock and `OwnerErasureFence.owner_read_guard()`. The latter holds SQLite `BEGIN IMMEDIATE` until the context exits. `ConversationService` holds this guard across `agent_loop.run()`, including provider and tool work.
- A boolean alone cannot distinguish an old enabled snapshot from a later disable/re-enable cycle. A lease expiry alone is also insufficient: a stalled worker could resume after expiry and dispatch or persist using stale authorization unless each sensitive boundary checks a current fencing generation.
- The existing consent file and the erasure/lease databases are separate persistence authorities. A future implementation must not pretend that independently updated files/databases provide one atomic transaction.

### Required implementation contract before changing the runtime

1. Establish one authoritative transactional owner-authorization ledger for memory consent generation, erasure tombstones, and context-lease admission/checks, or document and prove an equivalent cross-store protocol with crash-safe ordering. Avoid a non-atomic JSON/SQLite dual-write.
2. Migrate legacy boolean consent entries fail-closed and compatibly; assign a monotonic generation. Every consent transition, including disable followed by re-enable, must invalidate all snapshots and leases from prior generations.
3. Acquire a short-lived, owner-scoped lease against the exact consent generation and memory snapshot. The lease has an absolute maximum lifetime; renewal must not extend it indefinitely. Revocation/erasure must prevent new dispatch promptly and expose bounded drain semantics.
4. Revalidate owner, lease token, expiry, consent generation, and erasure state immediately before every model/provider dispatch, every tool dispatch, and result persistence. Reject late results from expired, revoked, replaced, or cancelled workers.
5. Keep provider deadlines and cancellation bounded. A provider that ignores cancellation must not retain authorization or be able to commit a result after the lease/generation is invalid.
6. Add fault-injection and concurrency tests for revoke/re-enable during inference, erasure during inference, stale worker resumption after expiry, renewal failure, provider timeout, process crash at each lease transition, cross-owner isolation, and unrelated-owner write progress.

### Historical generation-lease branch review

- Compared `feat/conversation-generation-leases` with current `main`: 8 commits ahead, 3,047 behind, status `diverged`; the compare lists changes to `core/conversation_service.py`, `core/conversation_store.py`, one focused test, and a short contract document.
- The branch's SQLite generation lease is useful as a conversation-level single-flight primitive, but it is not an owner-memory consent-generation fence. Its test only checks that a second store cannot claim an active conversation. Its contract permits a lease up to 3,600 seconds and explicitly relies on provider timeouts; it does not demonstrate bounded consent revocation, late-worker dispatch rejection, or cross-store atomicity with memory consent and erasure.
- Decision: do not merge the branch wholesale. Reuse only the conversation single-flight concept after the owner authorization/generation protocol is designed and tested against current mainline.

### Verification and change status

- Exact-SHA push workflow lookup for `784f71402b7f2bd3ef5410373a7178a0d75ce25c` returned 17 runs (12 queued, 5 pending in the latest snapshot); no completed conclusion was available.
- No local checkout or test runner was available in this connector session. No local tests or CI pass are claimed.
- This checkpoint records source inspection and a design/branch audit only. It does not change runtime behavior or certify production readiness. No PR was created, merged, closed or retargeted, and no branch was rewritten or deleted.



## Engineering checkpoint — 31 December 2026 (durable worker, skill inventory, and release status)

Canonical main at review: `4c4ce3d9ea7b1522735ab23f5cd3953fdc906845`.

### Verified changes since the previous checkpoint

- Durable skill-worker lease handling now treats heartbeat failure as an `unknown` execution outcome rather than mutating task state through a potentially stale lease. A heartbeat thread that cannot be joined after invocation also blocks success publication. This is a fail-closed coordination improvement, not process isolation: the in-process skill may still be running and cannot be forcibly terminated by this worker.
- The pinned GitHub Agent Skills importer now recursively inventories recognized dependency-manifest filenames and executable/symlink paths inside the selected skill directory. Both initial import and remote update expose the inventory. Manifest contents and transitive dependencies are not yet parsed; discovered manifests remain `unknown`, and absence of a recognized filename is not proof that no dependencies exist.
- The selected skill importer continues to fetch only the pinned `SKILL.md` blob. It does not fetch sibling manifest blobs, install packages, or execute scripts.
- PR #1521 was closed unmerged as superseded after its lifecycle behavior was reconciled against stronger current-main functionality. This was not a merge.

### Current exact-head CI snapshot

The push-triggered workflow lookup for `4c4ce3d9ea7b1522735ab23f5cd3953fdc906845` returned 17 workflow runs, all queued at inspection. No passing result is claimed. No local test suite was run in this connector session.

### Active production blockers confirmed in this review

1. **Durable worker isolation (#345):** the worker still invokes skills in-process. Lease-loss signaling is not connected to exact sandbox-container termination, and durable result/audit publication is not yet coupled to a verified same-generation sandbox lifecycle. Keep general autonomous skill execution restricted.
2. **Agent Skills compatibility (#368):** parse supported manifest contents under strict size/count/time limits, retain pinned-blob provenance, report parsed requirements and unsupported constructs as `unknown`, and complete Windows/Linux malformed-input, duplicate-key, path, update, uninstall and pinning tests. Do not install or execute dependencies.
3. **Account-wide erasure (#1598):** durable ledger and owner-fence primitives exist, but authenticated API/coordinator/worker composition, all-store deletion, provider confirmation, backup/restore tombstone replay and independent receipt verification are not established on main. Do not claim account-wide erasure is production-ready.
4. **Inference reservation admission (#576):** reservation-bound worker claims and release reconciliation exist, but the crash-safe owner-authorized reserve/bind coordinator across the separate stores is incomplete. Preserve the production admission fail-closed response.
5. **Windows local-data protection (#269):** Windows DACL, parent-directory and handle-lifetime guarantees remain incomplete.
6. **Desktop release (#367):** current Windows/Linux CI bundles are unsigned developer artifacts; installer, portable distribution, Linux package and end-user upgrade acceptance remain open.
7. **Production acceptance:** the release-gate inventory still marks all twelve evidence categories `not_verified`. Exact-release CI, independent security review, auth, deletion/backup/restore, key lifecycle, workspace trust, skill governance, worker supervision, sandbox isolation, operations, supply chain and clean install/upgrade/rollback evidence are still required.

### Historical PR and branch review

- PR #1614 remains open and non-mergeable. Its branch is 1 commit ahead / 45 behind main and changes only optional image/vision OpenAI SDK constraints. A review comment requests a current-base refresh and exact-head install/import plus adapter compatibility evidence. No dependency change was merged.
- PR #1585 and related sandbox branches remain highly divergent integration stacks; no wholesale merge was justified.
- Open-PR and branch searches are paginated/limited. This checkpoint is a targeted review, not a claim that every historical PR, issue, or branch diff has been audited.

### Overall progress and readiness

The last published workstream estimate remains the 20 November 2026 engineering estimate of approximately 40% of the intended personal-assistant MVP. It is stale and has not been recalculated from a reproducible current scoring exercise; do not treat it as today's measured completion percentage. The README continues to classify Yuki as a restricted developer preview, not production-ready.

AGI/ASI remain intended product capability targets (learning, memory, reasoning, processing, decision quality, problem solving, creativity and human benefit), measured independently. No AGI/ASI achievement is claimed. Everyday learning remains consent-based preference/retrieval/verified-outcome adaptation, not silent online foundation-model weight training. Native acceleration languages remain subject to profiling and correctness/security parity.

No PR was created or merged in this checkpoint. No production release certification is claimed.


## Engineering checkpoint — 2 January 2027 (cross-platform CI and backlog refresh)

Canonical main at review: `40d5fb8acfdc025ac0c18ca65f1a3bfcd26122a3`.

### Exact-head CI snapshot

The push-triggered workflow lookup returned 17 runs:

- 4 completed successfully: workflow engine safety, dependency manifest audit, execution evidence staging, and durable workflow store tests.
- 3 completed with failures: built-in authentication security tests, authorized task retries, and specialist handler worker.
- 10 remained queued at the time of inspection, including the aggregate Yuki quality gate and native desktop packages.

Each of the three completed failures has a passing Ubuntu/Python 3.11 counterpart and a failing Windows/Python 3.11 job. The Windows failures occur during SQLite-backed fixture/service initialization and report `core.sqlite_file_security.SQLitePathSecurityError: windows_acl_guarded_sqlite_unavailable`: 18 setup errors in authentication, 32 in authorized task retries, and 42 in specialist worker tests. These are not assertion-level proofs of defects in the respective authorization/retry/worker behaviors; those tests did not reach their intended assertions. Conversely, the Ubuntu results do not establish Windows correctness.

### Windows storage decision

Current `core/sqlite_file_security.py` deliberately fails closed on Windows because it cannot yet prove protected DACL and parent-chain integrity while pinning a no-delete-share guard handle for the lifetime of the SQLite connection. A pathname-only ACL check followed by a separate SQLite open would leave a substitution/TOCTOU gap. Do not weaken or bypass this guard to obtain green CI. Required implementation and acceptance remain: protected DACL validation, reparse-point and file-identity checks, pinned connection-lifetime handle, WAL/SHM/journal sidecar protection, and non-elevated Windows race/ACL tests.

The Windows-related branch search returned candidate implementation and test branches, including `fix/portable-windows-handle-reads`, `fix/portable-windows-reparse-paths`, `fix/sqlite-recovery-windows-handle`, and multiple DACL/reparse/handle race-test branches. Branch names are discovery leads, not evidence of safe integration. No branch was merged or copied into main in this checkpoint.

### Inference admission and worker boundaries

Current `api/inference.py` requires the exact configured pairing, auth, reservation, and encrypted reservation-journal services. The API rejects legacy unreserved mode unless explicitly enabled for a constrained compatibility path, and production reservation configuration remains fail-closed where reserve/bind admission is not safely composed. `core/device_resource_reservations.py` provides authenticated device capacity and fenced reservation primitives, but the cross-store owner-authorized pre-claim reserve/bind/recovery saga is still tracked by issue #576. Do not create an unreserved job as a workaround.

Current `automation/worker_process_manager.py` delegates actual isolation, process creation, environment construction and resource limits to a trusted host adapter. Its existence is not proof that production process/container isolation is composed or accepted. Worker lifecycle and exact-generation termination remain release work.

### Historical work inventory

The refreshed open-PR and open-issue searches each reached their 100-result query cap; they are not exhaustive. The branch query returned the first 100 default entries and targeted Windows/reservation searches returned candidate names only. Continue paginating before claiming a full repository audit.

Priority remains with existing tracking issues: #269 (Windows SQLite protection), #559 (worker lifecycle and inference acceptance), #576 (reservation-bound admission), #368 (Agent Skills compatibility), #345 (durable worker isolation/idempotency), #1598 (account erasure), #367 (desktop packaging), and #317/#331 (rootless sandbox acceptance). Historical PRs should be selectively reconciled against current main; a base-relative GitHub `mergeable` flag is not sufficient when compare history is divergent or exact-head checks are absent.

### Architecture and intelligence scope

`main.py` remains the lightweight lazy dispatcher for chat, terminal, desktop, web/API and database migration. Keep one canonical entry point while keeping domain logic in modules; do not make the dispatcher a monolith.

AGI/ASI remain capability targets, not achieved properties. Implement and evaluate memory provenance/retention/erasure, consent-aware outcome learning, planning and verification, specialist delegation, bounded creativity, and safe self-improvement. Conversation-driven adaptation means explicit preferences, retrieval updates and verified outcome signals; it does not silently retrain foundation-model weights. Candidate code changes and deployments require separate human approvals bound to exact digests and scopes. Python remains the baseline; Rust/C++/CUDA/Triton/JAX/Mojo/MAX/TypeScript are optional, workload-specific tools justified by profiling and parity tests. Keep the default installation CPU-first and lean for the documented hardware profile.

### Change and release status

This checkpoint records repository inspection and exact-head CI evidence. It does not change runtime behavior. No new PR was created and no PR or branch was merged. No local tests were executed through the GitHub connector. Production readiness remains unverified; the quality gate and native desktop workflow were still queued in this snapshot, and Windows storage remains a release blocker.


## Engineering checkpoint — Windows branch and integration triage (2 January 2027)

Current main before this note: `b4ad79c6da8c5193f5f040f95b97e87ec24e2c12`.

### Windows SQLite candidate review

Compared current `core/sqlite_file_security.py` with the discovered branches `fix/portable-windows-handle-reads` and `fix/portable-windows-reparse-paths`. Both branches contain the same older implementation: it describes Windows ACLs as the responsibility of the user profile/deployment installer, checks only whether the final path is a symlink, opens the database by pathname, then closes the file descriptor before SQLite opens it. It does not establish protected DACL ownership/access rules, validate the parent chain against reparse substitution, pin a no-delete-share handle for the SQLite connection lifetime, or secure WAL/SHM/journal sidecars. This is materially weaker than current main's intentional fail-closed policy and must not be copied or merged as a Windows fix.

The targeted Windows test branch names include pinned-root replacement, parent-root replacement, reader mutation detection, pre-existing writer mutation, and nested handle cleanup. They are useful test-discovery leads, but the expected test module path was not present at the guessed location on those branches; inspect their actual changed-file manifests before claiming those tests exist or porting them.

### Mainline integration comparisons

- Worker fleet branch `integration/posix-ready-worker-fleet`: 488 commits ahead, 2,745 behind main; 165 changed files. Its broad runtime, worker, API and workflow surface is not a safe wholesale merge.
- Reservation cancellation branch `fix/inference-cancel-releases-reservation-20261121`: 289 ahead, 2,852 behind; 13 changed files. The PR #1088 saga remains useful as design input but predates current encrypted journal integration and cannot be merged as-is.
- Skill/desktop integration branch `fix/quality-gate-skill-and-desktop-contracts`: 1,710 ahead, 2,745 behind; compare response capped at 300 changed files.
- Owner-memory erasure branch `privacy/owner-memory-erasure-clean`: 1,692 ahead, 2,745 behind; compare response capped at 300 changed files.

These comparisons are against main, not the PRs' configured parent branches. No candidate was merged. The currently closed PR #1614 was checked and is not an open dependency candidate; no dependency changes were made from it.

### Next safe implementation gate

A real Windows fix must be designed around a connection factory that owns both the SQLite connection and a validated native handle for the entire connection lifetime, with ACL and file identity verified from handles rather than pathname-only checks. WAL/SHM/journal handling and cleanup under exceptions/process crashes must be explicit. Until a non-elevated Windows runner can exercise ACL and adversarial replacement races, the current fail-closed guard stays enabled.

This is a source/branch triage checkpoint only. No runtime code or dependency was changed, no PR was created or merged, and no production readiness claim is made.


## Engineering checkpoint — current-main capability reconciliation (2 January 2027)

Canonical main at start of review: `927d69e201350380f71f9b15ec70c0aefcb53df5`.

### Exact-head CI recheck

All 17 push-triggered workflow runs for the preceding commit were still queued at recheck. The aggregate Yuki quality gate exposed 25 jobs, including Python 3.10/3.11/3.12 Ubuntu shards, Python 3.11 Windows shards, installed CLI checks, isolated provider-process checks and desktop smoke tests; all were queued in the returned snapshot. The authentication workflow's Ubuntu and Windows jobs were also queued. No pass/fail result is claimed for this commit.

### Older PRs compared with newer mainline implementations

- **PR #1460 (manifest-authorized specialist reads):** the proposed 103-line gateway is an earlier implementation. Current main already has `automation/manifest_authorized_read_tools.py` and `tests/test_manifest_authorized_read_tools.py`, with required `SpecialistToolAuditStore` persistence, duplicate-key/non-finite JSON rejection, deny-all behavior when secure workspace access is unavailable, and authority re-resolution before each read. The PR's head is 446 commits ahead / 2,812 behind main and is based on an older integration parent. Its implementation must not overwrite the stronger mainline version. A reconciliation comment was added; maintainers should close it as superseded after confirming exact-head tests.
- **PR #1388 (task outcome learning):** its direct `ExperienceStore.record()` callback is superseded by current main's owner-bound `learning_service.record_task_outcome` contract and trusted owner resolver. The canonical web runtime composes `OwnerLearningService` with the durable `OwnerErasureFence`; authenticated learning APIs derive identity from the session, and task learning derives it from the immutable task owner. Consent remains off by default. The current contract is documented in `docs/CONTINUOUS_LEARNING.md`. PR head is 9 commits ahead / 2,815 behind main; do not merge the old parallel path.
- **PR #1352 (Windows SQLite design):** its design content is already present on main at `docs/security/WINDOWS_SQLITE_ACL_DESIGN.md`. It remains a design/acceptance gate, not an implementation. Windows storage continues to fail closed until the native DACL/handle/sidecar implementation and non-elevated race tests pass.

Comments recording these reconciliations were posted to the three existing PRs. No PR was created, merged, or closed automatically.

### Branch inventory progress

The branch listing was paginated through the first 300 entries (three pages of 100). The repository has substantially more branches beyond this snapshot; the listing is not exhaustive. Many are feature and audit branches with broad, overlapping histories. Continue targeted discovery and compare exact refs against current main before any selective integration. Do not merge based only on a PR's base-relative `mergeable` flag.

### Capability and architecture status

Current main already contains a more mature owner-scoped learning integration than the old PR #1388 proposal, and a more mature manifest-authorized read gateway than PR #1460. Preserve these mainline implementations as the canonical path. `main.py` remains a lightweight lazy dispatcher; domain logic stays in modules.

No runtime code or dependency changed in this checkpoint. No local tests were executed through the GitHub connector. Exact-head CI remained queued in the observed snapshot, and production readiness remains unverified.


### Follow-up snapshot — branch pagination and latest push (2 January 2027)

The branch listing has since advanced through four pages (400 branch entries); page five is available via the returned cursor. Targeted learning and manifest searches surfaced additional candidate branches, including adaptive specialist recommendations, experience insights, improvement proposals, independent review, specialist performance signals, and manifest governance/authorization. These names are inventory leads only; no claim is made that every branch's code or every repository branch has been reviewed.

The follow-up documentation commit is `a3490f2ab75cb89937d6c81d5d74a21410e62e91`. Its 14 push-triggered workflows were all queued at the immediate check. No passing or failing conclusion is available yet.


## Engineering checkpoint — skill, task isolation and legacy runtime PR review (2 January 2027)

Canonical main at review start: `97718baf9d20d9981190d83334797d2ea2ee5fea`.

### Exact-head CI

The 17 push workflows for the prior documentation commit were still queued at recheck. This includes the aggregate quality gate, Windows/Linux authentication, specialist worker, reservation retry, workspace change, desktop packaging and workflow safety suites. No passing/failing outcome is claimed.

### Additional PR comparisons against current main

- **PR #96 startup sandbox recovery:** 69 ahead / 3,819 behind, 36 changed files. It is stacked on a non-main base and depends on container recovery and execution journal files absent from main. A previous mainline audit comment already records this. It is not independently portable; needs dependency-chain reconciliation and Docker daemon restart acceptance.
- **PR #459 streaming conversation:** 30 ahead / 3,619 behind, 11 changed files. It is stacked on #458 and provides a provider-neutral iterator, not an HTTP/SSE endpoint. Transport disconnect/timeouts and provider/cloud-consent composition remain separate. A reconciliation comment was added; do not merge by base-relative mergeable status.
- **PR #1545 POSIX worker fleet:** 488 ahead / 2,748 behind, 165 changed files. Broad API/worker/manifest/audit/workflow stack; no wholesale merge. A comment requests narrow recovery only after current lease-generation, owner-scope, result publication and isolation contracts are reconciled.
- **PR #1088 reservation cancellation:** 289 ahead / 2,855 behind, 13 changed files. Already assessed as incompatible with the current encrypted reservation journal and claim-fencing integration; no wholesale merge.
- **PR #1364 resource-aware profiles:** 47 ahead / 2,822 behind, 16 changed files. Useful low-resource architecture and provider profile ideas, but branch is divergent. Keep CUDA/Triton/JAX/Mojo/MAX out of the default install for CPU-only modest-RAM targets; selectively port only tested provider/config/readiness changes.
- **PR #1498 shared application runtime:** 1,058 ahead / 2,748 behind; compare result capped at 300 files. Too broad and divergent for safe merge. Preserve main's lightweight lazy dispatcher and reconcile any required entry-point behavior at the module boundary.

### Agent Skills and task execution gates

Issue #368 remains open. The current importer supports bounded, data-only SKILL.md and repository installation workflows, with runtime-requirements metadata preservation. Remaining acceptance includes broader dependency convention detection and Windows/Linux tests for malformed/duplicate YAML, unsafe paths, updates, uninstall and repository pinning. Import must not execute scripts or install dependencies. An update comment was added.

Issue #345 remains open. Durable idempotency, lease-owner fencing, terminal transition validation and bounded JSON result validation are documented as implemented, but skill invocation still runs in-process. Approval metadata is not an isolation boundary. General autonomous execution remains blocked until a host-owned supervisor enforces invocation-bound approval, owner/task/claim-generation binding, resource/time limits, filesystem/network policy, cancellation on lease loss, and durable audit/result publication. A status comment was added.

### Continuous learning and AGI/ASI capability boundary

The current `docs/CONTINUOUS_LEARNING.md` explicitly describes owner-scoped opt-in learning and best-effort task outcome recording; it notes the lack of a transactional cross-store outbox, desktop/CLI consent UI, and production-grade strategy proposal/activation workflow. Model-generated strategies remain untrusted proposals. Everyday interaction can improve retrieval, preferences and evidence-based strategy selection with consent; it does not automatically retrain foundation-model weights. AGI/ASI are not achieved or current capability claims.

### Actions

Comments were added to existing PRs #459 and #1545 and issues #368, #345, and #1364. No new PRs were created, no PRs were merged/closed, and no runtime code/dependencies were changed. No local tests were run. Production readiness remains unverified.


## Engineering checkpoint — learning ledger, worker host and reservation branch re-audit (2 January 2027)

### Canonical entry point

Re-read `main.py` on current main (blob `c14e40fee218d609e28677c196c79c59953f0089`). It remains a lightweight lazy dispatcher for chat, terminal, desktop, web/API, database migration and CLI surfaces. Keep application composition in runtime modules; do not turn the entry point into a monolith.

### Branch inventory and targeted comparisons

The all-branch listing advanced through page 6 (600 returned entries; continuation cursor `NjAw`). This remains a partial inventory, not an exhaustive review.

- `learning/opt-in-experience-ledger-v1`: 6 ahead / 2,818 behind, 4 files. Its bounded JSON ledger and tests are useful reference material, but it is not safe as a canonical store: it is not owner-scoped or independently encrypted, duplicates current owner-bound learning/preference paths, and does not integrate with task lifecycle or actually train models. Comment added to issue #339.
- `learning/experience-insight-engine-v1`: 15 ahead / 2,818 behind, 8 files. Its experience/insight modules and tests are a small, inspectable slice, but still need owner-scope, consent, erasure and durable-store reconciliation before any port.
- `learning/adaptive-specialist-recommendations-v1`: 306 ahead / 2,818 behind, 47 files. Broad changes to conversation API, coordinator, worker, task runtime and delegation; not a safe merge.
- `learning/improvement-proposal-store-v1`: 179 ahead / 2,818 behind, 41 files. Broad overlapping integration; not a safe merge.
- `learning/specialist-performance-signals-v1`: 298 ahead / 2,818 behind, 47 files. Broad overlapping integration; not a safe merge.
- `learning/preference-feedback-clean`: 1,554 ahead / 2,749 behind; compare output capped at 300 files. Not a safe merge.
- `feat/posix-multiprocessing-worker-adapter`: 385 ahead / 2,815 behind, 102 files. Not a safe wholesale merge.
- `feat/host-worker-process-manager`: 356 ahead / 2,815 behind, 97 files. Not a safe wholesale merge.
- `feat/inference-job-reservation-binding-20261121`: 60 ahead / 2,856 behind, 12 files. Historical API/pairing/reservation contracts.
- `feat/atomic-device-resource-reservations-v2`: 20 ahead / 3,569 behind, 33 files. Historical scheduler/provider integration.

### Remaining issue-level findings

- **#339 persistence:** current shared JSON locking and SQLite transaction work do not close multi-process contention, crash/disk-full/permission fault injection, backup, migration, retention and rollback acceptance. Comment added with the experience-ledger branch review.
- **#559 worker lifecycle:** current main has no inference-worker CLI entry point. The supervisor accepts a preconstructed worker; trusted OS-keyring/device-enrollment credential retrieval and host lifecycle composition are still missing. Do not add a command that accepts browser/session tokens or arbitrary credential strings. Comment added.
- **#576 reservation admission:** the production route remains fail-closed until encrypted pre-claim intent/outcome, stable idempotency, exact generation binding and cross-store crash/revocation recovery are implemented. Comment added with two additional branch comparisons.

### CI and change scope

The exact-head push snapshot for `fe11ff5fec9dedc011bd464d4eae00aaa358807b` returned 17 workflow runs, all queued at inspection. No pass/fail conclusion is available. No local tests were run in this connector-only review.

Three comments were added to existing issues #339, #559 and #576. No PRs were created, merged or closed. No runtime code, dependencies, branch refs or admission/worker security gates were changed. Production readiness remains unverified.


## Focused persistence and learning branch verification (2 January 2027)

A file-level comparison of `learning/experience-insight-engine-v1` against current main (15 ahead / 2,819 behind; 8 files) confirms the branch is an older integration: its TaskRuntime uses actor-scoped `learning_consent` and a generic experience-store callback, while current main uses host-injected `OwnerLearningService`, a trusted persisted-task owner resolver and consent-epoch fencing. Current main also has stronger ledger validation (schema v2 migration, bounded size/records, source-event idempotency, safe opened-file checks, POSIX owner permissions, shared cross-process locking) and richer insight validation. Do not merge or cherry-pick the branch wholesale.

The branch's earlier test gaps have also been partly superseded on main: `tests/test_learning_experience_store.py::test_independent_processes_do_not_lose_experience_signals` exercises four spawned writers and 40 records; `test_failed_atomic_persist_preserves_previous_experience_signal` injects an atomic-write failure and verifies the previous record remains. Additional POSIX permission and symlink/hard-link tests are present. These tests are source evidence only; they were not executed in this connector session.

Issue #339 was updated to correct the previously stale statement that no multi-process contention test existed. Remaining persistence acceptance is broader: process-kill/interrupted replacement and permission/disk-full fault injection across all legacy stores, database-consistent backup/restore drills, retention/erasure and migration/rollback, Windows ACL/reparse-point acceptance, and independent exact-head CI review.

The exact push workflow snapshot for `a39d54f1e8774665072bb00eb731c0f68c28d5ff` contains 17 runs, all queued at inspection. No local tests were run. No runtime code or dependencies changed; no PRs were created or merged.


## Worker credential and branch-inventory correction (2 January 2027)

A deeper current-main source check narrows issue #559. The native credential-store primitive is already implemented in `core/device_credential_store.py`: tokens are namespaced by a hashed local-owner/device identity and stored only in an explicitly selected Windows Credential Locker, macOS Keychain or Linux Secret Service backend. CLI commands `yuki device-credentials store/remove` manage those credentials, and `yuki device-agent` retrieves a token by device ID. The encrypted inference payload key provider is also already OS-keyring-backed in `core/oauth_os_key_provider.py`. Issue #559 was updated to correct any implication that generic device credential storage is absent.

The remaining worker gap is host composition: resolve the trusted local owner and device, verify the paired device remains active, compose the same pairing/job/reservation services with an explicit provider allowlist, execute `LocalInferenceWorker` under `InferenceWorkerSupervisor`, expose bounded health, and deterministically close resources. The current API launcher intentionally does not start inference workers; the device-agent client is heartbeat-only. Reservation admission still fails closed. No CLI worker command was added because this end-to-end trust and recovery boundary has not been proven.

Branch inventory was continued through four additional 100-entry pages (cursors 600, 700, 800 and 900), reaching the 1,000-entry page boundary. This is still not an exhaustive inventory; the next continuation cursor is `MTAwMA`. Targeted PRs remain open and divergent; base-relative mergeability alone is not sufficient to merge them. No PRs were created, merged or closed.

The exact push workflow snapshot for documentation commit `9dff9e01a31266bd4913dbd028229fe794faee92` returned 17 workflows, all queued at inspection. No local tests were run. This pass changed documentation and an existing issue comment only; it did not change runtime code, dependencies, worker admission or security gates.


## Remote inference worker transport integration fix (2 January 2027)

A focused mainline integration review found a concrete protocol mismatch between `automation/remote_inference_client.py` and `automation/local_inference_worker.py`. The worker passes `deadline_monotonic` into `renew_job_lease` and requires the returned lease object to echo the exact `job_id` and `lease_token`. The remote client previously accepted neither contract detail: the keyword caused a `TypeError`, and successful renewals returned only an expiry string. As a result, the worker's heartbeat treated remote renewals as lease loss, preventing safe completion of long-running remote jobs.

Fixed directly on main in `fc19a9e9172b5fdd626a7056fe32b16988bbced7` and regression-tested in `c769ba468377568dba14eab2f9245382690f7933`. The remote client now accepts the worker's monotonic deadline, bounds the HTTP request timeout to the remaining budget, rejects expired deadlines before network I/O, and returns a typed lease containing the exact claim identity and expiry. Added tests cover returned lease identity and deadline enforcement. Issue #559 and historical PR #538 were updated with the finding and disposition.

This is a transport compatibility fix only. It does not enable API job creation while reservation-bound admission is unavailable, does not prove end-to-end remote inference, and does not make PR #538 safe to merge (GitHub currently reports it not mergeable). No local tests were run. Exact-head Actions snapshot for `c769ba468377568dba14eab2f9245382690f7933` returned 17 workflows, all queued at inspection. No PR was created or merged.


## Exact-head CI and branch-inventory recheck (2 January 2027)

The exact push workflow snapshot for main commit `bf306e5a11b90a04f23042a56bdb35d6b1c27961` returned 17 workflows: 7 completed successfully, 9 failed, and 1 remained queued at inspection. All nine failed jobs were Windows/Python 3.11 jobs. Their logs show test fixtures failing before intended assertions because `core.sqlite_file_security.prepare_private_sqlite_path()` raises `SQLitePathSecurityError("windows_acl_guarded_sqlite_unavailable")`. Corresponding Ubuntu jobs passed. This is the known intentional Windows fail-closed SQLite limitation tracked in issue #269; it is not a feature-test failure diagnosis. Do not weaken the guard to make CI green. Required work remains the documented protected DACL, parent/reparse-chain validation, pinned database handle, WAL/SHM/journal sidecar protection and non-elevated Windows acceptance.

Issue #269 and #559 were updated with the exact-head CI evidence. The branch inventory was continued through the next 100-entry page after the 1,400 boundary; inventory has now reached at least 1,500 entries and remains incomplete. No PRs were created, merged or closed. No runtime changes were made in this pass.


## Engineering checkpoint — canonical main recheck (2 January 2027, later session)

Canonical `main` was re-read at `f42c13d81794ec53cc6cd6ab8c36eb2a0f5d27c8`. This checkpoint supersedes earlier main-SHA and CI snapshots above; it does not declare a release gate complete.

### Entry point and inference admission

- `main.py` remains a lightweight lazy dispatcher for chat, standby/terminal, desktop, web/API, database migration, and the CLI. It does not currently expose a supported inference-worker host command. Keep service composition in runtime modules.
- `api/inference.py` remains fail-closed when reservation enforcement is configured: job creation returns `503 reservation_bound_admission_unavailable` until the owner-authorized queued-job reserve/bind coordinator and crash-recovery protocol are implemented.
- Issue #576 remains open. Required work includes encrypted pre-claim intent/outcome persistence, provider idempotency and authoritative resolution of ambiguous outcomes, exact reservation-generation binding, cross-store recovery, cancellation/revocation race tests, and exact-head platform CI.
- Issue #559 remains open. The local worker and supervisor components exist, but trusted host composition, bounded lifecycle ownership, supported worker entry point, and end-to-end local/remote worker acceptance remain incomplete. Do not pass browser-session credentials to workers or start worker execution implicitly from the web launcher.

### Current CI evidence

The push-triggered Actions lookup for exact main commit `f42c13d81794ec53cc6cd6ab8c36eb2a0f5d27c8` returned 17 workflows, all queued at inspection. No completed pass or failure is available from that snapshot. No local tests were run through the connector. Do not infer success from queued checks or from the presence of test files.

### PR and branch reconciliation

- The open-PR search returned 100 records (search result cap); the open-issue search returned 34 records. These are search results, not a complete count of every outstanding item.
- Branch pagination in this session retrieved five pages (500 branch entries); the inventory is not exhaustive.
- Recent candidate PRs #1611, #1610, #1606, #1599, #1594, #1585, #1580, #1545, #538, #1088 and #1364 remain open drafts. The reviewed integration PRs are based on stacked feature/integration branches rather than current `main`; GitHub's base-relative `mergeable` flag is not sufficient reason to merge them.
- PR #1364 is a particularly divergent historical integration (47 commits ahead and 2,849 behind the inspected mainline comparison, 16 changed files). Its resource-profile/offline foundations and llama.cpp integration have already been selectively recovered in prior mainline commits; the remaining branch must not be merged wholesale.
- PR #1602's bounded nested Agent Skills metadata validator is already represented in current main. Its remaining fixture edits should be assessed against exact current failures, not merged as a branch.
- Issue #368 remains open for broader runtime/dependency compatibility reporting and Windows/Linux conformance coverage. Imported skill content remains data, not executable authority.

### Release decision

No PR was created, merged, closed, or retargeted in this checkpoint. No runtime code, dependency, worker admission, or security gate was changed. The exact-head CI snapshot is not green evidence; inference admission and worker-host acceptance remain release blockers. Yuki is not declared production-ready.


### Repository governance — 2 January 2027 follow-up

The GitHub API response for `refs/heads/main` reports `protected: false` and protection disabled, with no required status checks. Direct pushes are currently possible, but CI/review enforcement is not provided by branch protection. This is a release-governance gap: before production release, enable branch protection or an equivalent ruleset requiring the supported-platform quality/security checks and preventing unreviewed changes to the release branch. This observation is not evidence that any check has failed; it means checks are not enforced at the branch boundary.

The exact push-triggered Actions lookup for documentation commit `92c66970e974ecdde5a9122f82e4d36b36af18e4` returned 17 runs, all queued at inspection. No completed result was available. No local tests were run through the GitHub connector.

### Engineering checkpoint — Agent Skills runtime assessment (2 January 2027)

Canonical `main` was re-read at `02772ad381b8ba7b8cf90ca874c05c2b606d1bc0`.

- `core/skill_compatibility.py` now assesses the imported manifest inventory's explicit `python-runtime` declaration using the same bounded numeric version comparator as the existing Python runtime metadata.
- Malformed runtime declarations, unsupported version operators, and unknown host versions remain `unknown`; an unmet supported constraint is `incompatible`.
- `tests/test_skill_compatibility.py` includes regression coverage for compatible, incompatible, unsupported-specifier, and unknown-host-version cases.
- This remains a read-only metadata assessment. It does not install dependencies, execute imported skill code, or establish that a skill is safe to run.
- The exact-head GitHub check-run API returned 53 checks, all queued at inspection. No passing result is claimed, and no local tests were run through the connector.
- The current GitHub API response reports `main` as unprotected. Direct commits are possible, but required-check enforcement is not established.
- Inference admission remains disabled behind the existing HTTP 503 guard until the trusted host admission capability, encrypted durable saga, provider idempotency/ambiguous-outcome resolution, cross-store recovery, and fault-injection acceptance tests are complete (issue #576).
- Worker-host lifecycle and end-to-end acceptance (issue #559), persistence integrity and crash recovery (issue #339), and Windows SQLite ACL hardening (issue #269) remain open release gates.
- No historical PR was merged, closed, or retargeted in this checkpoint. Open-PR search and branch pagination are bounded results, not an exhaustive repository inventory. Mergeability alone is not acceptance evidence.
- No PR was created. Yuki is not declared production-ready.


### Engineering checkpoint — Node.js Agent Skills runtime assessment (2 January 2027)

- Commits 4aaebb0f7152b65cc517868499671b0d466c8138 and e96024a6fa141486bae2f00884f3289f9c8fadee add a bounded Node.js runtime constraint assessor and focused regression tests.
- The assessor compares only numeric dotted constraints using an explicitly supplied trusted host runtime tuple. Missing host version, malformed constraints, and npm semver operators outside the supported grammar remain unknown; unmet supported constraints are incompatible.
- The CLI currently invokes the assessor without a trusted Node.js runtime tuple. Consequently, Node.js checks remain unknown through that CLI path until runtime discovery is added through a trusted host-owned mechanism. Do not infer a runtime version from skill metadata or execute imported skill commands to discover it.
- The assessment is read-only: no package installation, command execution, or skill permission grant occurs.
- Exact push-triggered CI for test commit e96024a6fa141486bae2f00884f3289f9c8fadee returned 17 workflows, all queued at inspection. No completed pass or failure is available; no local tests were run through the GitHub connector.
- Issue #368 remains open for complete ecosystem/dependency analysis and Windows/Linux conformance tests. npm semver, transitive resolution, scripts, workspaces and native build requirements are not claimed as supported.
- Existing inference admission (#576), worker lifecycle (#559), persistence (#339), and Windows private SQLite (#269) release gates remain open. Yuki is not declared production-ready.
- No PR was created or merged for this checkpoint.

### Follow-up — package.json Node.js engine compatibility (2 January 2027)

- Mainline now inventories package.json engines.node declarations using a narrow numeric-comparison grammar, including common whitespace conjunctions such as >=20 <23.
- The compatibility assessor evaluates those declarations only when the caller supplies an explicit trusted Node.js host version. Missing host runtime metadata remains unknown.
- npm, pnpm and yarn engine constraints remain unresolved; npm semver operators, dependency resolution, scripts and workspaces are not claimed as supported.
- Regression tests were added for direct compatibility assessment and package.json manifest inspection. These tests have been committed, but no completed exact-head CI result or local test execution is available in this connector session.
- Issue #368 remains open for broader ecosystem and cross-platform acceptance.

### Agent Skills runtime marker inventory (2 January 2027)

- Added bounded, read-only inventory of exact numeric runtime pins in `.nvmrc`, `.node-version`, `.python-version`, and `.tool-versions` for Node.js and Python.
- Runtime marker values become explicit pinned declarations for the existing compatibility assessor; aliases, ranges, multiple/conflicting versions, unsupported tool entries, and container/build manifests remain unknown/incomplete.
- Marker files are capped at 4 KiB and `.tool-versions` at 64 lines. No imported commands, scripts, package managers, or dependencies are executed or installed.
- Regression tests cover exact pins, Node `v` prefixes, aliases and ambiguous multi-version files. Exact-head Actions for test commit `900f41f44bcaefcff80cf5cc851819d5d0727b96` showed 16 workflows queued; no completed passing result or local test run is claimed.
- Issue #368 remains open for full runtime/dependency conventions and Windows/Linux lifecycle conformance.

### Specialist authority narrowing (2 January 2027)

- `AgentActivationRegistry._approved_binding()` continues to validate that an approved immutable manifest requests no capability or permission outside the trusted host binding.
- The resolved `TrustedHandlerBinding` now retains the trusted host handler but narrows capabilities and permissions to exactly the approved manifest's requested grants. Unused host authority is not exposed through `resolve()` or `resolve_authority()`.
- Regression coverage verifies that additional host capabilities and permissions do not leak into the active specialist grant.
- This is an in-process authorization boundary, not an OS sandbox. Downstream tools must continue enforcing effective permissions on every privileged operation.
- Exact-head GitHub Actions for test commit `4cc686adee32be529e9b50a990bc0778fa09dc13` had 17 workflows queued at inspection; no completed pass or local test run is claimed.

### Additional Agent Skills runtime markers (2 January 2027)

- The read-only manifest inspector now inventories exact numeric pins from `.ruby-version`, `.java-version`, and `.go-version`, in addition to Python/Node marker files.
- `.tool-versions` now recognizes exact numeric `ruby`, `java`, `golang`/`go`, `nodejs`, and `python` entries. Node and Go `v` prefixes are normalized for inventory only.
- Compatibility assessment remains deliberately conservative: only Python and Node.js runtime versions are currently compared against trusted host versions. Ruby, Java, and Go requirements are preserved but explicitly assessed as unknown by the current compatibility engine; aliases, ranges, conflicting entries and non-numeric tool-specific syntax remain unresolved.
- Marker inspection remains bounded and does not execute tools, scripts or installers. Regression tests cover exact pins and unsupported-runtime uncertainty.
- Follow-up hardening: `.tool-versions` now detects conflicting numeric pins for the same runtime and marks that manifest `unknown` while retaining each declaration for review. Regression coverage verifies conflicting Ruby pins are not treated as a usable exact runtime. This remains inventory-only; no tools or installers execute.
- Follow-up: the manifest aggregator now also detects contradictory runtime pins spread across different marker files (for example `.nvmrc` versus `.node-version`). It preserves each declaration and adds a bounded `conflicting_runtime_pins` unresolved record, making the overall inventory `unknown`. A regression test exercises the cross-file case. A malformed test fixture with literal backslash characters was corrected to use actual newline-separated marker contents.


### Intelligence capability contract — AGI/ASI capability engineering (2 January 2027)

Yuki's AGI/ASI direction is an engineering target for increasingly capable assistant behavior. It is not a claim that the current system has achieved artificial general intelligence or superintelligence. Every capability must have an implemented runtime path, explicit authorization boundaries, measurable acceptance criteria, and failure-mode tests before it is described as available.

Capability work is divided into independently testable layers:

- **Adaptive learning:** persist user-approved preferences, corrections, and verified task outcomes as versioned learning signals. Keep learning opt-in, inspectable, attributable, reversible, and scoped to the owner. Ordinary conversation can update memory, retrieval indexes, and preference models; it does not silently retrain foundation-model weights.
- **Long-term memory:** use provenance-tagged records, retention and erasure policies, encrypted private storage, retrieval relevance checks, and backup/restore verification. Memory retrieval must not turn untrusted content into instructions or authority.
- **Reasoning and problem solving:** expose plans, assumptions, uncertainty, evidence, and validation results. Use bounded specialist delegation with least-privilege grants, independent result checks, budgets, deadlines, and cancellation.
- **Decision quality:** distinguish facts from estimates, defer when evidence is insufficient, preserve human approval for consequential or external actions, and measure accuracy, calibration, reversibility, and incident rates on task-specific evaluations.
- **Creativity and innovation:** support draft generation, alternatives, critique, and iterative refinement. Generated proposals remain non-executable until reviewed and separately approved.
- **Processing efficiency:** keep Python as the portable orchestration baseline. CUDA C++, Triton, Rust, JAX, C++, Mojo/MAX, and TypeScript are optional, capability-detected components selected only when measured workload gains justify their installation and maintenance cost. CPU-only operation remains supported; the base installation must not require a GPU toolchain.

Autonomous self-improvement is proposal-driven. A proposed code, policy, model, or configuration change must be bound to an immutable content digest and declared scope. Evaluation, human approval, and deployment authorization are separate gates; approval of one does not imply approval of the others. A failed evaluation must not weaken security controls or be bypassed by an agent.

Release evidence must include task-level benchmarks, regression and adversarial tests, memory consent/erasure tests, authorization and revocation tests, resource-budget tests, and supported-platform CI. Capability claims must match the measured implementation state. No current AGI/ASI achievement, autonomous foundation-model training, or production readiness is implied by this roadmap.


### Operational checkpoint — 2 January 2027

- Verified `main` at `82bae71748da83bdbdb2e4750ec9329ad6c62005`. The exact-head push snapshot contains 17 GitHub Actions runs, all queued at the time of inspection. No passing result is inferred from queued runs.
- The current desktop workflow, `.github/workflows/desktop-packages.yml`, targets Windows and Linux and builds unsigned PyInstaller `--onedir` bundles. It runs packaged smoke checks, emits an environment SBOM and SHA-256 checksums, and attests main-branch build provenance. This is useful CI evidence, but it is not yet a signed Windows installer or a documented Linux AppImage/installer. Architecture-specific release coverage and the remaining per-user data, missing-Ollama, camera/screen permission and release-gate acceptance in issue #367 remain open.
- The canonical `main.py` remains a lazy dispatcher. Keep application composition in domain/runtime modules; optional CUDA, Triton, Rust, JAX, C++, Mojo/MAX and TypeScript components must not become mandatory dependencies of the CPU-first base install.
- The model resource policy registry exists, but it is not yet wired into authenticated inference admission. The pre-claim reservation coordinator and crash-safe reconciliation across the job database and reservation ledger remain incomplete. Keep `reservation_bound_admission_unavailable` fail-closed behavior until the full saga and fault-injection tests pass.
- PRs #1188 and #1189 are stacked on feature branches rather than based on `main`. Their GitHub mergeable flags do not establish that the combined lease-generation and atomic revocation changes are compatible with current mainline. They were not merged in this checkpoint. The other open drafts likewise require per-change reconciliation and exact-head CI; no new PR was created.
- This checkpoint does not revise the earlier percentage estimate: no fresh, reproducible readiness scoring or complete release acceptance was performed. Yuki remains a restricted developer preview, not production-ready.


### Dependency PR integration — 2 January 2027

Two narrowly scoped dependency PRs were revalidated and merged into `main` after exact-head checks:

- PR #312 updates the optional voice dependency constraint to `numpy>=2.5.4,<3.0`. Its head was `a4e80446718ff28d2ba3a2706f696434428cabad`; all 15 reported pull-request workflow runs completed successfully. Squash merge: `52e41afa39adeedf58f2535f51c1697030293c62`.
- PR #234 updates the optional terminal UI dependency constraint to `textual>=8.2.8,<9.0`. Its head was `d6d9c3359f1e985980cce8f678cd74e87dd41e41`; both reported pull-request workflow runs, including Yuki quality gates, completed successfully. The PR was rechecked as open, non-draft, based on `main`, and clean before merge. Squash merge: `5231b01d02adfce1e093d12e38199cbe828617d2`.

These are dependency constraint updates, not evidence that every optional voice or terminal UI integration is production-accepted. No draft or stacked feature PR was merged in this checkpoint. The broader open-PR inventory is larger than one search page; only the first 100 main-targeted PRs were enumerated in this pass, and the first 20 were inspected in detail. Continue selective reconciliation rather than treating GitHub's mergeable flag as a sufficient safety review.


### Exact-main verification snapshot — 2 January 2027 (main `bbf59d32383764e37549198d6d2ec576f4504bcb`)

- Re-read the current inference admission, model resource policy, reservation ledger, encrypted inference job journal, runtime factory, and API launcher composition. The host-owned `ModelResourcePolicyRegistry` remains unconnected to the API/launcher admission path; the public create-job path therefore still has no trusted policy-derived resource tuple or pre-claim reservation coordinator.
- `begin_reservation_operation()` still requires a live worker lease for reserve/bind/renew. Do not remove that fence or repurpose worker credentials as owner-side admission authority. The separate reservation ledger and inference-job database still require explicit crash reconciliation; no cross-database atomicity is assumed.
- Production admission remains fail-closed with `503 reservation_bound_admission_unavailable` when reservation enforcement is configured. This checkpoint did not enable admission or modify inference code.
- The exact push-triggered Actions lookup for this main SHA returned 17 workflow runs, all `queued` at inspection, with no completed conclusions. This is not a green CI result. No local test execution is available through the GitHub connector.
- The open-PR search returned 100 results (the search page limit), and the open-issue search returned 34. The first branch page returned 100 branch entries. These are bounded inventories, not a complete all-history PR/branch audit. No merge decision is made from a mergeable flag alone.
- No PR was created, merged, closed, or retargeted in this checkpoint. No branch was changed. Yuki remains a restricted developer preview, not production-ready.


### Historical PR reconciliation — memory consent and inference reservation (2 January 2027)

- PR #1486 (`brain/api-memory-consent-integration`) was closed unmerged as superseded after verifying that current main already exposes authenticated `GET/PUT /v1/memory/consent` in `api/memory.py`. The current route uses `OwnerMemoryService.status()` and `set_enabled()`, derives the owner from the authenticated session, requires explicit confirmation for updates, returns a fail-closed service error, and is composed with the launcher's per-owner `MemoryConsentStore` and owner-erasure fence. This is stronger and more current than the PR's direct store wiring in `api/conversations.py`; merging the draft would duplicate routes and bypass the existing service/erasure composition. PR comment records the reconciliation.
- PR #1087 remains open and draft, not merged. Its base is `feat/inference-reservation-lease-fencing-20261121` rather than `main`, and GitHub reports `mergeable_state=unstable`. The reservation/claim fencing foundations it carries are already represented in mainline. It does not implement the separate trusted host-side pre-claim admission authority or cross-database ambiguous-outcome/crash recovery required by issue #576. A comment records why the branch remains historical reference rather than a merge candidate.
- Issue #576 was updated against main `497388156814f069ec89ffbd067a795b77a25a95`: keep the 503 admission guard, do not weaken worker-lease renewal fencing, and implement policy-derived resource requirements plus encrypted intent/outcome, provider idempotency/ambiguity resolution, exact reservation-generation binding, and cross-store reconciliation before enabling dispatch.
- No new PR was created. No inference source code or security gate was changed in this checkpoint.


### Historical specialist-authority PR reconciliation — 2 January 2027

- PR #1459 was closed unmerged as superseded. Current main already narrows resolved `TrustedHandlerBinding` capabilities and permissions to the exact immutable approved manifest grants in `automation/agent_activation.py::_approved_binding()`, with regression coverage in `tests/test_agent_activation.py`. The PR was stacked on `feat/unified-agent-operations-overview`, not main.
- PR #1460 was closed unmerged as superseded. Current main already has the more complete `automation/manifest_authorized_read_tools.py` gateway: it intersects host and manifest grants for every read, re-resolves activation, bounds and validates untrusted tool input/evidence, and requires correlated durable audit events before privileged work. Its test and Phase 91 workflow are also present. The PR was stacked on #1459's old feature branch and its patch lacked the current durable audit contract.
- These are reconciliations of capabilities already integrated into main, not newly merged features. No source code changed in this pass; no new PR was created.

- PR #1511 was closed unmerged as superseded. Current main already implements owner-scoped memory CRUD and explicit consent through `core/owner_memory_service.py` and `api/memory.py`, with authenticated session identity, bounded categories/input, consent-gated insights/contradiction review, and account-erasure tombstone handling. Runtime composition wraps the conversation API with `AuthenticatedMemoryAPI` and the owner-erasure fence; the old PR's direct `api/conversations.py` wiring would duplicate endpoints and bypass that wrapper. Its base was an older integration branch, not main.


## Engineering checkpoint — 2 January 2027 (intelligence resource reporting and branch reconciliation)

### Verified mainline change

- Current main at the start of this checkpoint: `c12ade59940519088ae2549056be05b2bd644df4`.
- `intelligence/status.py` now uses `core.resource_profile.build_resource_profile()` by default rather than always reporting an unconfigured/unknown resource profile. An explicitly injected builder remains supported for deterministic tests.
- `tests/test_intelligence_status.py` now verifies default host resource detection and the reported memory capacity. The status command remains read-only and does not probe providers or expose credentials.
- `main.py` remains a small lazy dispatcher. `yuki intelligence status` is routed through the existing CLI dispatch; the feature does not require eager imports or a second application bootstrap.
- The change was committed directly to main as `c12ade59940519088ae2549056be05b2bd644df4`. The exact-head push workflow query returned 17 queued workflows at the time of inspection; no completed CI conclusion or local test run is claimed.

### Branch and PR reconciliation

- The open PR inventory contains many drafts whose base branches are other feature/integration branches. A base-relative `mergeable` value is not evidence that a branch can safely land on main.
- PR #1599's owner-memory changes overlap substantial existing mainline functionality: owner-scoped memory, consent, per-owner lifecycle fencing and local erasure already exist. Its additional Postgres cross-worker coordinator and production bootstrap remain selective-recovery candidates; do not merge its broad stacked diff.
- PR #1594's classified cloud-routing changes remain isolated on a non-main feature branch. Do not enable cloud routing until consent is request-bound, data classification is enforced at the provider boundary, revocation is checked at dispatch, and tests cover ambiguous failures and audit evidence.
- PR #1589's intelligence status work is partially reconciled: the useful default resource-profile reporting fix is now on main. The rest of its older branch is not a reason to merge the whole stacked PR.
- The Cloudflare Code Mode adapter tracked by issue #1074 remains a recovery candidate; its isolated execution, authorization and network controls require current-main contract tests before integration.

### Remaining release blockers

- Inference reservation admission still needs a trusted host-side pre-claim authorization and idempotent reserve/bind saga, encrypted durable outcome recording, exact reservation-generation binding, and cross-store crash/cancellation/revocation recovery. Keep reservation-enforced admission fail-closed until this is complete.
- Worker-host startup must compose OS-vault credential retrieval, authenticated owner/device pairing, provider allowlists, health/readiness, lease fencing, bounded cancellation and deterministic shutdown. Do not start workers implicitly in the web launcher.
- Owner erasure needs cross-process operation fencing, durable tombstones, verified per-owner key deletion, crash-safe retry and proof that other owners' data remains intact.
- Windows/Linux packaging, signed release artifacts, first-run acceptance, platform security checks and release branch protection remain separate release gates.
- AGI/ASI remains a capability-engineering objective, not an achieved-state claim. Report only capabilities with implemented runtime paths, evaluation evidence, explicit authorization boundaries and failure-mode tests.


## Engineering checkpoint — 2 January 2027 (intelligence resource-probe failure handling)

- Hardened `intelligence/status.py`: if the host resource-profile probe raises an ordinary exception, the read-only status report now degrades to a bounded `unknown` profile instead of failing the entire status command. Exception messages are not exposed, avoiding accidental disclosure of host paths or implementation details.
- Added `test_resource_profile_failure_degrades_to_unknown_without_leaking_error` in `tests/test_intelligence_status.py`, covering the unknown fallback, missing memory value, unavailable detection marker and non-disclosure of a simulated private path.
- The CLI already exposes this through `yuki intelligence status`; `main.py` remains the lightweight lazy dispatcher and did not need a new eager integration.
- Direct main commits: `6fe489965e0bd2a42a90005c9700a3a67735fc09` (implementation) and `3725d9697ccabd1bca2c3c8befa14df1a426054f` (regression test).
- Exact-head CI must complete before this change is treated as verified. No local test execution is claimed.


## Engineering checkpoint — 2 January 2027 (falsey resource-probe injection contract)

- Tightened `intelligence/status.py` dependency injection: the default host resource probe is selected only when `resource_profile_builder is None`. A valid callable object with false boolean value is now honored instead of silently replaced by the host probe.
- Added `test_falsey_injected_resource_profile_builder_is_honored` in `tests/test_intelligence_status.py`. This complements the resource-probe exception fallback test and protects deterministic callers/test harnesses from surprising behavior.
- Commits: `08c85daad282f174e163f6c8d8d2ad5ccd2586ff` (implementation), `da6f3d5c65cf6ad5fc58b04807ad38d5e3baae56` (regression test).
- Exact-head CI and the full supported-platform matrix remain required; no local test execution is claimed.



## Engineering checkpoint — 2 January 2027 (main-branch protection verification)

- Queried the GitHub branch resource for `main` at commit `eb37aea3e6eae088bafce0a1d01d5ef73a820ea9`.
- GitHub reported `protected=false`, protection disabled, and no required status checks. This is a production-governance gap: a direct push can update the release branch without enforced CI gates.
- Required repository configuration before production release: protect `main`; require the supported quality-gate and security workflows to pass; require review for changes to security-sensitive paths; dismiss stale approvals after new commits; restrict force-push and branch deletion; and require administrators to follow the same policy where supported.
- The available repository connector can inspect this setting but does not expose the repository-administration operation needed to enable branch protection. No claim is made that protection was enabled. A repository administrator must apply and verify the rules in GitHub settings.
- At this checkpoint, 17 push workflows for the exact main head were queued and the combined commit status contained no status entries. Treat CI as pending, not passing.



## Engineering checkpoint — 2 January 2027 (sandbox execution result validation)

- Hardened `SandboxExecutionResult` so `duration_seconds` must be a finite, non-negative numeric value; booleans, NaN and positive/negative infinity are rejected.
- Added `tests/test_sandbox_execution_result.py` covering non-finite values, valid finite durations and boolean rejection.
- This is input-contract hardening only. It does not establish that the Docker sandbox host probe, namespace enforcement, mandatory access controls, resource limits, network isolation, or cleanup are production-attested.
- The Cloudflare Code Mode adapter remains a separate optional execution-backend feature; native Yuki authorization and approval remain authoritative.
- Exact-head CI and supported-platform tests are pending. No local test execution or production-readiness claim is made.


## Engineering checkpoint — 2 January 2027 (inference timestamp contract)

- Hardened the shared inference-job timestamp formatter: it now rejects non-datetime and naive datetime values instead of allowing host-local timezone interpretation.
- Added regression tests for naive and non-datetime rejection and UTC normalization of an offset-aware datetime.
- All current inference-job timestamp call sites already pass through the service's timezone-aware clock validation; this is defense-in-depth at the shared formatting boundary, not a replacement for the service clock contract.
- The pre-claim reservation coordinator remains unimplemented. Production inference admission remains fail-closed with `503 reservation_bound_admission_unavailable`; no worker lease or reservation fence was relaxed.
- Exact-head CI for the resulting main commit is queued in the observed snapshot; no local test execution or passing CI result is claimed.

## Engineering checkpoint — 2 January 2027 (device pairing timestamp contract)

- Hardened `core/device_pairing.py` timestamp serialization to reject non-datetime and naive datetime values and normalize timezone-aware values to UTC.
- Added `tests/test_device_pairing_timestamp_contract.py` for naive-value rejection, invalid input rejection, and non-UTC offset normalization.
- Commits: `de088f4c9d94103cacb51899f9aa7d7f28a466c6` (source), `95ca05c3b4c12ce83ac7dce6ba1de338af423404` (tests).
- Verification is limited to GitHub source read-back. No local tests were run; GitHub Actions and combined commit status have not yet reported a run/status for the exact test commit.
- This is timestamp-contract hardening only. It does not close device-revocation, inference-admission, Windows acceptance, or overall production-readiness gates.


## Engineering checkpoint — 2 January 2027 (device-agent timestamp contract)

- Hardened `core/device_agent.py` timestamp serialization to reject non-datetime and naive datetime values and normalize timezone-aware values to UTC, matching the device-pairing persistence boundary.
- Added `tests/test_device_agent_timestamp_contract.py` for naive-value rejection, invalid input rejection, and non-UTC offset normalization.
- Commits: `7f676dbd1f42587f27d7590a8a0a4e7db245a659` (source), `718c8500742e8d44867f3e4f7509ee649b2c17d2` (tests).
- GitHub source read-back confirms the source and test files are present on `main`. Exact-head Actions currently show 17 queued workflows and no completed conclusions; combined status is empty. No local test run or CI pass is claimed.
- This is timestamp-contract hardening only. It does not close device revocation, pre-claim inference admission, Windows acceptance, or overall production-readiness gates.
