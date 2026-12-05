# Yuki release readiness and progress

**Snapshot:** 20 November 2026  
**Overall estimate:** approximately **40% of the intended personal-assistant MVP**. This is an engineering estimate, not a test-derived metric. It weights user-facing capability, integration, reliability, security, and packaging—not the number of modules or commits.

## Current engineering checkpoint — 5 December 2026

The repository now documents a concrete first-session path for the existing Windows/local CLI in [First personal Yuki session](FIRST_PERSONAL_YUKI_SESSION.md). The path covers Python installation, provider selection, explicit provider connectivity testing, and persistent text chat. It deliberately states that this CLI chat has an empty tool registry: it cannot execute skills, control the PC, or dispatch specialist agents. This is a developer-preview workflow, not a Gate A release.

At the latest observed checkpoint, PR #1422 (`missions/successor-review-decision-ledger-v1`) remained open and draft. Its exact head was `86648b466a4e218f93b9eac2a267d784f490bf7b`; 20 of 62 reported check runs had completed successfully, 42 remained queued or in progress, and no completed failures were reported. This is partial progress, **not a green CI result**. The branch is part of a stacked draft-PR sequence and has not been merged into `main`.

No local Windows acceptance run or real provider test has been performed through the repository connector. No release gate is marked complete by adding setup documentation. The previous 20 November workstream estimates below are historical estimates and have not been recalculated for this checkpoint.

The latest CI snapshot is attached to one exact branch head only; every new commit creates a new validation target. The successful checks include selected task-runtime, authorized-read-tools, engineering-workflow, supervised-worker, desktop Qt smoke, installed-CLI compatibility and audit jobs. Platform matrices and the remaining full test suite must finish before the PR can be called green.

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
