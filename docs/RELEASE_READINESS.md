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

## Integration checkpoint — 7 December 2026

The 20 November estimate above is retained as a historical engineering estimate; it has **not** been recalculated from commit count or newly added modules. The current integration review still finds Gate A open. The latest specialist-operations work expands auditability and recovery controls, but it does not by itself make the personal-assistant MVP releasable.

### Release blockers to close first

1. **Green integration baseline.** The active specialist-operations change is a draft PR stacked on a feature branch rather than directly on `main`. Its complete dependency stack must be integrated deliberately, and all required checks must pass on the exact release candidate. A green isolated test job is not a green release.
2. **Real provider acceptance.** Configure one supported provider on a clean target machine using environment/OS-backed credentials; verify model selection, request timeout, safe errors, streaming, and an actual end-to-end conversation. Run `python -m tools.provider_smoke_test --confirm-live-request --json` for a non-streaming round trip and, where native streaming is supported, `python -m tools.provider_smoke_test --confirm-live-request --stream --json`. These commands transmit one short prompt only after explicit confirmation and redact response content. Mock-provider tests are not a substitute for this acceptance run.
3. **Cancellation and task lifecycle.** Exercise cancellation from the CLI and desktop through provider request, task lease, persistence and UI. Built-in provider streams now observe cancellation before connecting and after each response-line read; a synchronous blocked read still ends only when it returns or the configured timeout expires. Hard provider-specific abort remains a follow-up.
4. **One application runtime.** Prove CLI and desktop use the same application/service layer for chat, memory, tasks, approvals and settings, with no duplicate policy or provider routing.
5. **Data safety.** Exercise backup, restore, export/deletion and private data-directory behavior on a clean install, including recovery from interrupted writes and upgrades.
6. **Target-platform install.** Run documented installation and core acceptance workflows on the actual supported OS and hardware; unsigned CI bundles do not establish a production installer.

### Shortest credible path

- Stop adding specialist catalog breadth until the current stacked PR and required integration checks are understood and green.
- Close provider setup and one real-provider conversation as a single acceptance milestone.
- Close end-to-end cancellation, durable task recovery, and backup/restore next.
- Run the clean-install matrix and record reproducible evidence against Gate A.
- Release a restricted personal MVP only when every Gate A checkbox is supported by current test or operator evidence. Keep Gate B sandbox/security work and Gate C always-on voice work explicitly out of scope for that first release.

The 100-specialist catalog is a capability roadmap, not a prerequisite for a useful first release and not a measure of release readiness. Do not claim the 100 specialist roles are all implemented or operational.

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

### Cancellation verification update — 7 December 2026

The current draft PR head `dd339fc74b35abec2993e2474863df0cb9299de1` adds a service-level regression test that drives cancellation during a synchronous provider call through `AgentExecutionLoop` and `ConversationService`. It verifies that the late answer is discarded, the cancellation response is persisted, and retrying the same request ID replays that result without another model call. The provider integration workflow ran both `test_conversation_api.py` and `test_conversation_service.py` and passed; the dedicated provider stream cancellation workflow also passed. This improves automated cancellation evidence, but it does **not** close the CLI/desktop end-to-end acceptance gate or prove immediate interruption of a blocked synchronous network read. At this snapshot the broad quality-gate matrix is still running and several other required workflows are queued; no overall green baseline or release gate is claimed.
