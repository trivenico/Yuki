# Yuki release readiness and progress

**Snapshot:** 14 December 2026  
**Latest integration update:** Added an authenticated action gateway and connected its protocol-composition path to the shared hosted runtime: `build_conversation_runtime(tool_capability_for_user=...)` now forwards the request-scoped capability into `YukiConversationAPI`, validates the callback and rejects simultaneous legacy schema-only binding. This closes a real composition gap: the conversation API supported request-scoped protocol/schema binding, but the shared runtime factory did not expose it. Added runtime composition tests and documentation. The gateway itself remains opt-in and requires host-provided identity/grant checks, context-aware handlers and durable audit; not every action surface is wired to it. The branch already contains authenticated specialist manifest governance, activation and deployment API layers; these must remain opt-in until host composition and acceptance gates are complete. Tests are committed but not executed in this environment. Exact-head CI status must be checked before release. Production release remains NOT READY.

**Overall estimate:** approximately **40% of the intended personal-assistant MVP** (last substantive estimate; not recalculated in this update). This is an engineering estimate, not a test-derived metric. It weights user-facing capability, integration, reliability, security, and packaging—not the number of modules or commits.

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

## Latest integration evidence — 13 December 2026

The shared application integration branch now includes the provider-health store recovered selectively from PR #1437. The shared provider runtime exposes persisted health, and the explicit `provider-test` command records successful or failed live probes. `provider-status` reports the last recorded live-probe state separately from provider-defined availability. This does not yet provide automatic probe scheduling, provider-health-aware routing, or per-attempt telemetry for all chat/Brain generations.

At the latest recorded check for integration branch head `e0a50727426fff302e925b94012ca9703cee495f` (including provider-health failure-path tests), the five main GitHub Actions workflows were queued, not passed. The five workflows triggered for this branch head were still queued at the latest poll; no exact-head pass result is available. No local test execution is claimed. The release gates below remain open.

## WSL2 compatibility update — 14 December 2026

The shared Python core and CLI are intended to run on WSL2 Linux. A dedicated [WSL2 setup guide](WSL2_SETUP.md) now documents installation, provider networking, data boundaries, optional components, and acceptance requirements. This is a support target, not a claim that every subsystem is WSL-certified: desktop/audio integration and platform-specific workspace protections still require explicit acceptance testing. The Linux CI matrix is useful coverage but does not replace testing inside the user's actual WSL distribution.

At branch head `77c5cc206235b0a042aea9a949bf165372325d68`, the GitHub push workflow runs were queued/pending when checked: durable workflow store, workflow engine safety, dependency manifest audit, execution evidence staging, and Yuki quality gates. No exact-head pass is claimed. The specialist read-tool integration and desktop wake-word integration workflows had passed on the immediately preceding code head `6bfb4ef18c216bd9c2fb73df10b602dc2de38ef7`; the quality gate was still running at that check. Documentation-only commits do not establish runtime test success.

The integration branch currently compares as 779 commits ahead and 6 behind `main`, with 254 changed files in the compare response. This is a material integration risk: do not merge or rebase the branch wholesale without a controlled integration plan and validation of the six incoming commits and migration/workflow interactions.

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


## Provider switch consistency hardening
- Local Brain now gives specialist workers the shared provider manager instead of a snapshot of the initially selected provider.
- The manager exposes a lazy selected-provider adapter; each specialist task resolves and pins one concrete provider for the entire invocation. An explicit provider switch affects subsequent tasks without splitting an in-flight task across two provider clients.
- Added regression tests for selected-provider resolution and per-task provider pinning.
- This is selection consistency, not health-aware automatic routing. Circuit-breaker enforcement, outcome telemetry, scheduled probes, and retry policy remain separate work.

## Exact-head validation — 14 December 2026 (shared runtime PR #1498)

- Commit: `10c90e59f13384b2586566cb30f90b1328cba222`.
- GitHub Actions reported 68 completed checks with success and 3 quality-matrix jobs still in progress at the latest poll; no failed checks were observed in that snapshot.
- Completed coverage included specialist activation, manifest catalog, durable workflow storage, supervised worker recovery, authorized read tools, hosted specialist control plane, desktop task-owner isolation, provider-worker integration, wake-word adapter/UI, persistent skill approval, dependency manifest audit, and installed CLI matrices on Python 3.10, 3.11, and 3.12 across Windows, macOS, and Ubuntu.
- The remaining quality-matrix jobs were the full Python 3.11 suite on Ubuntu, Windows, and macOS. Until those jobs complete successfully, the full quality workflow is not green.
- The exact-task-approval end-to-end specialist test fixture was corrected to include the explicit `task:approve` capability. This changes test authorization setup only; production authorization requirements remain intact.
- This is CI evidence for the named commit, not a release sign-off. The PR remains draft and open. No local test execution, target-machine installation test, backup/restore acceptance, or independent security review is claimed.



## Desktop execution and event inbox integration evidence — 14 December 2026

- Added an end-to-end desktop worker regression for manifest approval/activation, exact task-version approval, owner-scoped execution and text-only completion. The focused **Task owner isolation and desktop worker** workflow passed on commit `5295da565cb60ccfd8e1813eb64478dbee2b32d8` (run 49215599895).
- Selectively integrated PR #1582's authenticated owner-scoped event inbox into hosted web composition. The **Durable event inbox** workflow passed on commit `55b16a743d558c3e0e70bf352f8d9189ba916d50` (run 49215993513): event store, authenticated API, runtime/launcher composition, dispatcher and workflow ownership/approval tests.
- Event ingestion remains pending-only. It does not start workers or execute tasks. External webhook signatures/source authentication, a deployed dispatcher service, distributed coordination and multi-host storage remain absent.
- These focused workflow results do not establish full-suite success on the current head. PR #1498 remains open and draft; its Yuki quality-gates workflow must complete successfully on the exact final commit before release review. Release readiness remains **NOT READY**.

## Engineering progress update — 14 December 2026

- Shared application runtime remains the composition root for local CLI/terminal Brain and persistent chat. `main.py` remains intentionally lightweight and lazily dispatches to `yuki_cli` or `integrated_terminal`; it does not own service lifecycles or business logic.
- Restored the missing gate-first Docker command builder and aligned the guarded tool runtime with typed context-aware handlers. Fixed Windows SQLite test cleanup by explicitly closing test connections.
- Added bounded, redirect-rejecting Ollama model discovery through `OllamaProvider.list_models()` and the read-only `yuki ollama-models` command. It lists installed model identifiers only; it does not pull, load, select, or execute models.
- Added the Windows desktop + Oracle Cloud target topology and deployment gates in `docs/WINDOWS_ORACLE_CLOUD_DEPLOYMENT.md`. This is an architecture plan, not proof of a deployed Oracle environment.
- Exact-head CI for the Ollama model discovery change is queued/pending. The preceding quality-gate attempt completed all installed-CLI matrix jobs and the Qt smoke job successfully, but the three full Python 3.11 test jobs were cancelled before completion. Therefore the full quality gate remains unverified.
- PR #1498 remains a draft integration PR. Do not merge or label the product production-ready until exact-head full-suite CI, security review, Windows installation/upgrade acceptance, and cloud deployment/restore tests pass.


## Cross-branch security and integration audit — 14 December 2026

- Reviewed open PR #1583 against the current local Brain/hosted specialist composition. The current branch already injects the shared provider manager, persistent provider-health store, activation registry and agent-health store into local workers. PR #1583 remains a delta-review source on a separate stacked base; do not merge it wholesale.
- Reviewed PR #1574's descriptor-relative workspace reader. Its POSIX descriptor approach is useful against symlink/TOCTOU races, but its fail-closed capability gate has no Windows handle/reparse-point implementation. Since Windows is a primary target, this patch must not replace the current reader until a Windows-safe adapter and platform race tests exist.
- Reviewed PR #1577's launcher consolidation. The lightweight dispatcher contract is already present; preserve the existing CLI regression coverage rather than copying a branch diff that rewrites the CLI test module.
- Added these findings and explicit acceptance requirements to `docs/LEGACY_PR_INTEGRATION_BACKLOG.md` in commit `70f86e930ebd76fb495a9df3847863180b42bbfd`.
- On that exact commit, Dependency manifest audit, Durable workflow store tests, Execution evidence staging tests, and Workflow engine safety tests completed successfully. The Yuki quality-gates workflow was queued at the latest poll. The prior head's three full Python 3.11 jobs eventually ended cancelled; the installed CLI matrix and Qt offscreen smoke test passed. The full suite is therefore still not green.
- No local test execution, Windows installation acceptance, Oracle deployment, backup/restore drill, independent security review, or production sandbox attestation is claimed. Release readiness remains **NOT READY**.

## Exact-head CI and branch integration snapshot — 14 December 2026

- Provider-selection CLI test head: `89876c961e8020a4e5e90985c25552549b1d0c71`.
- The push-triggered focused workflows reported success for durable workflow-store tests, execution-evidence staging, dependency-manifest audit, workflow-engine safety, and persistent skill approval/quarantine.
- The push-triggered `Yuki quality gates` run (`49226077960`) was still running when inspected. Its Windows and macOS Python 3.11 full-suite jobs were in progress; the Ubuntu Python 3.11 full-suite job was cancelled by the runner. Installed-CLI matrix jobs and the Ubuntu Qt offscreen desktop smoke test had succeeded.
- The pull-request-triggered quality-gates run (`49226086625`) showed the same pattern at inspection: Windows/macOS full suites in progress, Ubuntu full suite cancelled, while installed-CLI matrix and Qt smoke jobs succeeded. Do not count either broad quality-gates run as green.
- The latest compare against `main` reports a diverged history: 769 commits ahead and 6 behind. Do not merge or rebase blindly. Reconcile the six incoming commits on a dedicated integration step, then rerun the full cross-platform suite.
- No local test execution is claimed. No production readiness gate is closed by this snapshot.

## Exact-head verification — 14 December 2026

For branch head `cfeba23049cfe0b6150996e66cc967f0f14673cb` (installed-only Ollama model selection and its CLI regression tests), GitHub Actions reported 32 pull-request workflow runs: **30 succeeded and 2 were cancelled**. The successful focused runs include the worker service, provider worker integration, supervised worker fleet, task-owner isolation, durable workflow store, approved specialist activation, manifest-authorized specialist read tools, authorized read-only tools, skill approval/quarantine, wake-word UI integration, and dependency manifest audit. The cancelled runs were the broad `Yuki quality gates` and `Phase 91 specialist read-tool integration` workflows. A cancelled workflow is not a pass; the full quality gate remains unverified and the Phase 91 integration workflow needs a fresh run or an explained cancellation.

A fresh comparison against `main` reports the integration branch as diverged: **780 commits ahead and 6 behind** (merge base `893ef7f262437db55e0bee43044c9e673be51286`). Do not merge or rebase this branch blindly. First reconcile the six incoming commits on a dedicated integration branch, inspect conflicts and migration/workflow effects, then rerun the complete CI matrix. PR #1498 remains draft and unmerged.

The canonical `main.py` remains intentionally small: explicit arguments dispatch to `yuki_cli.run_cli`; no arguments launch the integrated terminal. Application composition belongs in the shared runtime modules, not in the launcher. The manifest-authorized read handler exists and its focused test workflow passed, but this does not prove that all specialist worker surfaces are composed with that handler. The local default remains deny-all for interactive conversation tools, and privileged workspace reads must stay opt-in until a single owner-scoped composition path, Windows-safe filesystem behavior, durable audit, and end-to-end revocation tests are verified.

No local test execution is claimed. The 30 successful workflows are focused checks, not evidence that the complete repository suite or a target-machine acceptance matrix is green. **Production release remains NOT READY.**


## Current integration checkpoint — 2026-12-14

The latest code head checked is `67383913becc09ca7a42aa72c130330c2024bc4f`. Its focused pull-request workflow matrix had 32 runs: 31 completed successfully and the broad `Yuki quality gates` run was cancelled. The specialist worker and specialist read-tool jobs completed successfully on Ubuntu, macOS, and Windows. Installed CLI checks passed on Python 3.10, 3.11, and 3.12 across Ubuntu, Windows, and macOS; the Ubuntu Qt offscreen smoke test also passed. A cancelled broad quality gate is not a pass, and this is not evidence of full end-to-end product acceptance.

The comparison with `main` is **780 commits ahead and 6 behind** across 254 changed files. PR #1498 currently targets `cli/brain-command-surface`, not `main`; this is a material integration constraint. Its base relationship must be reconciled deliberately before proposing a mainline release. Do not change the PR base or merge the six incoming commits without reviewing ancestry, migrations, workflows, and the full test matrix.

The latest CI run confirms focused checks for the worker service, supervised fleet, specialist activation, durable task/workflow stores, bounded orchestration, provider integration, skill quarantine, specialist manifest, authorized read tools on Linux/macOS, desktop wake-word UI, and capability manifest. Windows variants and the broad quality gates remain in progress. No local execution or target-machine acceptance is claimed.

The WSL2 guide describes the supported development path for the shared Python core; it is not evidence that Windows-host device/audio integration, Windows secure workspace access, or the complete desktop product has passed acceptance. Privileged workspace reads remain disabled where the platform-specific security implementation is not verified. Production release remains **NOT READY**.


The documentation-only follow-up commits after this tested code head do not alter the tested application code, but their commit-level workflows have not been represented as a new full code validation run. Re-run the broad quality gate on the final merge candidate after integration.


## Worker shutdown safety — 14 December 2026

The local Brain application previously released its provider runtime directly during shutdown, even though a user-triggered specialist worker cycle could still be executing a provider call. This created a lifecycle race: provider teardown could overlap an in-flight worker operation.

The runtime now closes the specialist supervisor first. `WorkerSupervisor.close()` fences subsequent cycles and waits for an active bounded cycle to drain; the local Brain runtime then releases the provider through retryable resource lifecycle handling. Regression coverage was added for the drain/reject behavior and for worker-before-provider shutdown ordering.

Changes:
- `automation/worker_supervisor.py`
- `core/local_brain_application_runtime.py`
- `tests/test_worker_supervisor.py`
- `tests/test_local_brain_application_runtime.py`

Commits: `09e96de7995e4c570e0a52baca2ae1a546b04a6a`, `9c9d0cba40f74fe1d41881201ae5141ca0190b3f`, `372110487d4d475944d98650ac8ccdb75514f3ce`, and `93ce31cba00fe11f350d7ac9ab070f24d943d89c`.

No CI runs or commit status checks were returned for the latest test commit at the time of this update. The new regression tests are therefore **committed but not yet CI-verified**. Do not claim this fix has passed CI until a workflow run on the exact commit completes.

The branch compares as 787 commits ahead and 6 behind `main` (254 changed files). PR #1498 remains draft and targets `cli/brain-command-surface`. Controlled integration and a fresh broad quality-gate run remain mandatory. Production release remains NOT READY.

## Engineering batch — worker shutdown re-entrancy guard (14 December 2026)

- Hardened `automation/worker_supervisor.py`: if a task handler attempts to close the supervisor from inside its own active cycle, shutdown now fails fast with a clear `RuntimeError` instead of deadlocking while waiting for the cycle lock.
- Added `test_close_from_active_cycle_fails_fast_instead_of_deadlocking` in `tests/test_worker_supervisor.py`.
- Commits: `c871f7c2249d4dbff14de98ee6b7781ce3baac9c` (guard) and `58d0666ec0b9fd901c22a5d83d9ca2960637da0a` (regression test).
- Exact-head GitHub Actions for `58d0666ec0b9fd901c22a5d83d9ca2960637da0a` were queued/pending when checked. No test pass is claimed for this change.
- On the preceding code head `93ce31cba00fe11f350d7ac9ab070f24d943d89c`, the Yuki worker service tests, provider-worker integration tests, bounded agent orchestration, and worker-fleet lifecycle audit reported success. Multiple other specialist, event-inbox, desktop, and broad quality-gate workflows were cancelled; cancelled is not a pass.
- The current shared-runtime branch remains draft PR #1498, based on `cli/brain-command-surface`; its head is `f39fda75bb323810ee823c813f3a77762c251569`. Compared with `main`, it is 788 commits ahead and 6 behind, with 254 changed paths. The six incoming commits and migration/workflow interactions must be reconciled before integration.
- `main.py` remains the canonical lightweight dispatcher. Application composition and lifecycle ownership stay in shared runtime modules; this avoids turning the entrypoint into an unsafe, tightly coupled service container.

## Engineering batch — desktop worker ownership during application shutdown (14 December 2026)

- Fixed a lifecycle composition gap in `ui/desktop/launch.py`: the desktop already constructed an authenticated, bounded specialist worker supervisor, but did not include it in `DesktopServiceLifecycle`.
- Added the supervisor as the final lifecycle resource. Reverse-order shutdown now fences/drains the worker before closing the task runtime and shared provider it borrows. No background worker was enabled; execution remains explicitly user-triggered and approval-gated.
- Commit: `7a0364adbfca9a5dd77ca3e253209bd9995deee6`.
- No workflow runs were returned for this exact commit at the time of inspection. This integration change is therefore unverified by CI; no local test run is claimed.

## Engineering batch — atomic worker shutdown fencing (14 December 2026)

- Hardened `automation/worker_supervisor.py` against a close/claim race. Shutdown now marks the supervisor as closing under a state lock before waiting for an active cycle to drain; any later `run_cycle()` is rejected immediately. Previously, a new cycle could win the cycle lock while shutdown was waiting, extending teardown and potentially delaying release of shared dependencies.
- Added a thread-safe `closing` state and updated the shutdown regression test to prove that new cycles are rejected while the original handler remains in flight.
- Commits: `55e87adeb8275bfc0b544e2b15bb0cdd772f6b52` (atomic shutdown fence), `2d9acc08f224dbc3a863138302f7dda95291ecc9` (race regression test).
- Exact-head CI for the code commit was queued/in progress at inspection; no pass is claimed for this batch.
- The preceding desktop lifecycle commit `7a0364adbfca9a5dd77ca3e253209bd9995deee6` had 20 focused workflows completed successfully, including desktop wake-word UI, durable event inbox, specialist activation, provider worker integration, authentication security, and worker fleet lifecycle. Twelve deeper workflows, including the broad quality gate, were still running at that snapshot.
- `main.py` was re-inspected and remains the lazy canonical dispatcher: explicit arguments dispatch to `yuki_cli.run_cli`; no arguments dispatch to `integrated_terminal.main`. Desktop, API, voice, provider, and specialist composition remains in their respective runtime modules. No unnecessary entrypoint rewrite was made.
- The current PR #1498 remains draft and targets `cli/brain-command-surface`. Latest branch comparison at this batch start was 793 commits ahead / 6 behind `main`, with 254 changed paths. Integration must remain controlled; do not merge this diverged branch directly.

## Engineering batch — wake long-running workers during shutdown (14 December 2026)

- Fixed `WorkerSupervisor.run_forever()` idle/backoff waits so normal supervisor shutdown wakes the loop promptly, even when the caller supplied a separate external stop event. A private shutdown event is signalled before close waits for active work to drain; the default wait observes both stop sources.
- Added `test_close_wakes_run_forever_waiting_on_external_stop_event` to cover the previously hanging idle-worker shutdown case.
- Commits: `6ee9d758aa4179161f6900bb9fc183fce7941468` (shutdown wake-up) and `7e9b02da9d1717b0a08134e8563d3daaee0ec213` (regression test).
- Exact-head CI for the test commit was still queued/in progress when inspected. No local test run or CI pass is claimed for this batch.
- Current PR #1498 head at inspection: `7e9b02da9d1717b0a08134e8563d3daaee0ec213`; base remains `cli/brain-command-surface`. Compare against `main`: 799 commits ahead, 6 behind, 254 changed paths. The branch remains too divergent for a blind merge.
- `main.py` remains the lightweight lazy dispatcher; runtime service construction remains in the dedicated desktop/shared-runtime modules.

## Engineering batch — desktop event inbox inspection (14 December 2026)

- Connected the existing hosted `EventInboxStore` to the authenticated desktop controller and added owner-scoped `list_events` / `get_event` methods. Both revalidate the exact live desktop session and request metadata only; event payloads and workflow definitions are not exposed.
- Added an Events tab to Yuki Desktop with bounded refresh and safe metadata inspection. It does not accept external events, dispatch pending events, or execute event workflows.
- Added controller regression coverage for owner isolation, missing events, invalid store injection, and session expiry.
- Commits: `a58be87d4820fd5f2673eb827796d4e5dd5309d5` (controller), `76441e50c1904e6f0e25b2b438bf5cfa1065d20d` (desktop UI), `4c52e1c95273a377a4676ce4536d0722b2826045` (tests), `e732efc655c00e5ce96a0e26bf0a093d666f8927` (readable metadata formatting).
- The event inbox remains an authenticated intake and inspection surface. External webhook signature verification, event dispatch to an executable owner-scoped worker, and provider-specific event payload retrieval remain separate release gates.
- No local test run is claimed; exact-head GitHub Actions must verify this integration.

### CI follow-up — worker close/run-loop race

- The new worker shutdown regression exposed a race in `run_forever()`: after the close event woke the idle wait, the loop could observe the supervisor as `closing` but not yet `closed`, then repeatedly attempt a cycle and hit the consecutive-error limit.
- Updated the loop to exit on the closing fence and classify that exit as normal shutdown. Commit: `2075c95face93156efd4187f93480f2414da5208`.
- The earlier run for commit `3b87d8f24aee331e2193f3a7c0253928ae6140e1` had 2 focused workflow successes and one failure in `test_close_wakes_run_forever_waiting_on_external_stop_event`; the failure was this race, not the new event inbox tests. A fresh workflow set was queued for the fix commit; results are pending.

- Verification update for fix commit `2075c95face93156efd4187f93480f2414da5208`: GitHub Actions `Task owner isolation and desktop worker` passed, including the close-wakeup regression and both new desktop event-inbox owner/session tests. The job compiled `ui/desktop/launch.py`, controller and worker modules; test batches passed (26 task-runtime, 16 supervisor, 24 specialist-worker, 15 local-worker-runtime, 4 desktop-worker-runtime, 28 desktop-controller tests). `Durable workflow store tests`, `Workflow engine safety tests`, `Execution evidence staging tests`, `Supervised specialist worker fleet`, and `Host worker process manager and fleet operations` also succeeded. `Yuki quality gates` and `Dependency manifest audit` were cancelled, not passed; this is focused CI evidence, not a full-suite release sign-off.


## Engineering batch — activation, Knowledge Core and Windows security audit (14 December 2026)

- Re-fetched PR #1498 and confirmed its current head is `022461d679d72e31aac05d2c9bf635a05cbe0403`; it remains open, draft, and based on `cli/brain-command-surface`. A fresh compare reports 809 commits ahead and 6 behind `main`. Do not merge or rebase the diverged branch without a dedicated integration plan.
- Re-inspected `main.py`: it remains the canonical lazy dispatcher. `core/yuki_application_runtime.py` and `core/local_brain_application_runtime.py` are the application composition layers; no unnecessary launcher rewrite was made.
- Verified that the current local Brain composition already passes the hosted activation registry, provider-health store and agent-health store into `build_local_worker_runtime()`. This means PR #1583's central activation wiring is present; its remaining changes require delta review, not wholesale merge.
- Re-reviewed PR #1574. Its descriptor-relative workspace implementation is POSIX-only and deliberately fails closed without `O_NOFOLLOW`, `dir_fd`, and descriptor-based enumeration. Windows handle/reparse-point protections and adversarial race tests are still missing. No unsafe Windows fallback was added.
- Re-reviewed PR #1376 and `knowledge/runtime_dependencies.py`. Knowledge Core has protected retrieval and authorization composition primitives, but the local application runtime does not yet compose an enabled Knowledge Search capability. Its deny-all default remains intact pending host-owned identity, grants, private database lifecycle, secure source verification and request-scoped schema/handler wiring.
- Exact-head CI snapshot for `022461d679d72e31aac05d2c9bf635a05cbe0403`: specialist activation, durable event inbox, task-owner/desktop worker, hosted specialist control plane, provider-worker integration, supervised worker fleet, authorized read tools, worker service, workflow safety, dependency audit, and many other focused workflows reported success. `Yuki quality gates` was still in progress and `Phase 90 authorized task retries` was queued at inspection. This is not a full-suite release sign-off.
- No local tests, Windows desktop acceptance, Oracle deployment/restore drill, or independent sandbox security review are claimed. Release readiness remains **NOT READY**.

## Next engineering sequence

1. Implement a Windows-specific handle-based workspace reader with explicit reparse-point/junction rejection, handle identity checks and adversarial race tests; retain fail-closed behavior until it passes on Windows CI.
2. Compose Knowledge Core through host-owned authenticated dependencies and a request-scoped capability; add integration tests for revocation, owner/workspace isolation, source identity/digest changes and audit failure.
3. Reconcile remaining PR deltas (#1574, #1376, #1583 and the event/desktop stack) by dependency order and exact changed-file review.
4. Re-run full quality gates on the final integration head, then complete Windows installer/upgrade acceptance and OCI backup/restore/security drills.


## Engineering batch — owner-scoped memory management CLI (14 December 2026)

- Added `OwnerMemoryContextFactory.store_for_owner()` so explicit note-management surfaces can access the same stable owner-hashed store used by consent-gated conversation memory. The factory validates owner identity and keeps owner storage paths isolated.
- Added provider-free CLI commands: `yuki memory add`, `yuki memory list`, and `yuki memory delete MEMORY_ID --confirm`. These commands do not initialize a model provider or worker runtime. Deletion without `--confirm` returns `confirmation_required` before configuration access.
- Explicit note storage is intentionally separate from memory-context consent. A note can be saved while retrieval remains disabled; conversation retrieval still requires the existing explicit `/memory context enable` decision.
- Added unit coverage for owner isolation, stable paths, consent independence, owner validation, parser exposure, provider-free command behavior, and delete confirmation.
- Commits: `f157f1e` (memory store factory), `613f117` (CLI commands), `354a4af` (owner isolation tests), `d87cd8d` (CLI tests).
- At commit `d87cd8dcadf47631d828adf96aea575a6f8f193b`, PR #1498 remained draft; branch comparison reported 815 commits ahead and 6 behind `main`. Focused and full quality workflows were queued/pending at the time of inspection; no test pass is claimed for this batch until CI completes.
- Windows secure workspace access and Knowledge Core host composition remain blocked on audited Windows handle/reparse-point protections and host-owned trust-anchor wiring. Release readiness remains **NOT READY**.


- CI follow-up for the memory-management code head `408086fedf404f30e1249fbeccdcb5b82dd595f3`: `Durable workflow store tests`, `Execution evidence staging tests`, and `Dependency manifest audit` completed successfully. `Workflow engine safety tests` remained pending and `Yuki quality gates` remained queued at the latest poll. The targeted new memory tests have not yet been confirmed by a completed CI run; do not infer their result from unrelated successful workflows.


## Memory-context consent CLI controls — 14 December 2026

- Added `yuki memory context status`, `enable --confirm`, and `disable --confirm`.
- The commands use the same `MemoryConsentStore` file and stable local owner identity as the shared conversation runtime. They do not create a second consent database or initialize an AI provider.
- Enable/disable requests without `--confirm` return `confirmation_required` before workspace/configuration access. Disabling context preserves saved notes.
- Updated `OwnerMemoryContextFactory` wiring in the CLI so note-management and conversation context share the authoritative consent store; explicit note storage itself remains separate from context permission.
- Commits: `99df679` (CLI), `f9e8918` (tests).
- CI is pending for this code head; no test pass is claimed yet.


## Current exact-head engineering batch — 14 December 2026

- PR #1498 head at this checkpoint: `864e887202d0219c1ae8ab264682f6ca31df56fa`; still open, draft and unmerged. The branch is not approved for production release.
- Recovered the strict workflow JSON validation diagnostics and corrected the event-inbox workflow so the strict JSON regression test is selected by both push and pull-request path filters.
- Recovered focused bounded-agent-result and canonical-launcher CI workflows from legacy PRs #1581 and #1577, adapted to the current integration branch. The current packaging contract deliberately retains the `api*` package inclusion assertion; the legacy patch that removed it was not copied.
- Re-audited legacy PR file deltas: #1581 6/8 paths previously represented, #1577 3/5, #1584 4/15, #1585 8/28, and #1497's old root checklist is superseded by this maintained file. Missing sandbox evidence/approval execution services are not being enabled.
- At the latest poll for the preceding head, focused push workflows were queued/pending. New exact-head workflows must finish before these changes are considered validated; no local test execution is claimed.

### Windows filesystem acceptance blocker

The current `core/secure_local_files.py` pins and validates the final opened file and rejects final-component POSIX symlinks and Windows reparse points. It does **not** yet provide race-resistant traversal of parent directories or reject every parent junction/reparse-point swap on Windows. The helper's contract explicitly requires callers to protect parent directory topology. Therefore:

- [ ] Implement and independently review a Windows handle-relative traversal strategy, or keep sensitive workspace operations disabled on Windows until a safe strategy is available.
- [ ] Reject reparse points/junctions at every path component and validate opened handle identity against the trusted workspace root.
- [ ] Add adversarial tests that swap parent junctions/reparse points during traversal and run them on Windows CI.
- [ ] Verify owner-memory and consent-store parent directories, SQLite database/WAL paths, and desktop profile ACLs under the same threat model.

A final-component no-follow check is useful defense-in-depth, not a complete Windows workspace boundary. WSL/Linux coverage does not close this Windows acceptance gate.

### Knowledge Core activation blocker

Knowledge Core remains disabled in the default runtime. The repository contains authorization, fresh-session, source-verification and request-scoped capability primitives, but the host must still provide authoritative session resolution, current membership/policy callbacks, workspace-root resolution, parser verification, trusted mount topology and private database lifecycle. Do not replace the default deny-all tool runtime or advertise Knowledge Search until those dependencies are composed in one host-owned capability and revocation/audit-failure tests pass end-to-end.

Production release remains **NOT READY**. No merge, cloud exposure, sandbox activation, or broad autonomous execution is authorized by this engineering batch.


## Follow-up verification — Windows secure-file semantics (14 December 2026)

- The Phase 91 cross-platform run on commit `1173400cd78ca0dc74fa87d10324e45e4ec66526` passed all secure-file, memory-integrity and specialist read-tool tests on Ubuntu and macOS, but failed on Windows in the missing-file contract. The Windows failure was not a reparse-point bypass: the optional missing-file read returned correctly, but the required-file read raised `UnsafeLocalFileError` instead of preserving the documented `FileNotFoundError` API.
- The first correction accounted for Windows `CreateFileW` error codes 2 and 3 and normalized ctypes invalid-handle representations. The next Windows run showed the remaining contract mismatch: when `missing_ok=False`, the helper must raise `FileNotFoundError`, not the generic unsafe-open error. Commit `0854dd686e6a3e73ee13d0d003f4423278f3612b` now preserves that behavior while keeping access-denied and all other errors fail-closed.
- A fresh Phase 91 cross-platform run is queued for commit `0854dd686e6a3e73ee13d0d003f4423278f3612b`; its Windows job must pass before the file helper is considered validated. The Windows parent-directory junction/reparse-point traversal gap remains separate and unresolved.
- Recovered PR #1581's explicit `agent_allowlist: []` in the repository-root `config.yaml`, matching the packaged `core/default_config.yaml`. Empty remains deny-by-default. The focused bounded-agent-result workflow passed on the config-change commit.
- On the latest checked code head, durable workflow-store, workflow-engine-safety, dependency-manifest and bounded-agent-result workflows passed; the broad Yuki quality gate was cancelled on the preceding run and is pending again on the latest code commit. Do not describe the full suite as green.

Production release remains **NOT READY**. Windows workspace traversal, full-suite completion, target-machine acceptance, Oracle deployment/restore evidence and independent security review remain open.


## Exact-head verification update — 14 December 2026

Current integration head: `c9ad55142ea5c772aeaff551de9a707cc4ba63ec` (PR #1498, branch `architecture/shared-yuki-application-runtime`, base `cli/brain-command-surface`).

- The owner-isolation/desktop-worker workflow rerun completed successfully after the test tasks explicitly set `requires_approval=False`. The production approval default and owner-scoped claim filter were not weakened.
- Exact-head jobs confirmed successful in the pull-request run include dependency manifest audit, desktop wake-word UI integration tests, durable workflow store, Yuki worker service, canonical launcher/CLI dispatch, supervised specialist worker fleet, manifest-authorized specialist read tools, desired-state specialist deployment, durable event inbox, workflow engine safety, bounded agent orchestration/results, host worker process manager, and durable agent runtime tests.
- The exact-head quality matrix was still running/queued at the latest poll: Ubuntu, Windows, macOS, installed CLI Python 3.10/3.11/3.12 and Qt offscreen smoke are not yet all complete. No full-matrix pass is claimed.
- PR #1498 remains open, draft and mergeable, with 298 changed files and 937 commits ahead of its base. The branch is 0 commits behind its current PR base. This does not mean it is ready to merge: the PR is unusually large and still requires review, complete CI and release-gate acceptance.
- `main.py` remains the canonical lightweight dispatcher. New functionality should be exposed through `yuki_cli` and the shared application runtime; it should not become a monolithic service container.
- No local test execution is claimed. No merge or new PR was created.

The release remains **NOT READY** until the complete quality matrix and Gate A end-to-end acceptance pass. Windows filesystem reparse-point protections, signed installation/update/rollback, provider and model acceptance, durable task recovery, backup/restore, and operational observability remain material gaps.


## Installed-package regression and correction — 14 December 2026

At integration head `c0177bccb4f41d70956d65d3f2107d5162050fc8`, the installed-CLI Python 3.10/3.11/3.12 matrix failed consistently on Linux and Windows after the learning service was composed into the local worker runtime. The wheel omitted the top-level `learning` package because `pyproject.toml`'s explicit setuptools package-discovery allowlist did not include it. Source-tree unit tests did not expose this installed-wheel defect.

Correction committed to the same integration branch:
- `729a48c`: include `learning*` in setuptools package discovery.
- `4da2439`: add a packaging regression assertion that the allowlist includes `learning*`.

This is a packaging fix, not yet a verified fix: the new exact-head installed-CLI matrix must pass after these commits. The earlier failure is a confirmed production-distribution blocker and demonstrates why wheel-installed smoke tests are release-critical.

The same CI run also showed successful Qt offscreen smoke, approved workspace changes on Linux/macOS/Windows, authorized task retries on all three operating systems, and bounded-agent orchestration validation. The broad quality matrix still had failures and in-progress jobs at the last poll. Do not treat the full suite as green.

Current release remains **NOT READY** pending rerun of the installed package matrix, full quality gates, Windows filesystem acceptance, provider/desktop end-to-end acceptance, backup/restore and deployment validation.
