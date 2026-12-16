# Yuki release readiness and progress

**Historical estimate snapshot:** 20 November 2026  
**Historical overall estimate:** approximately **40% of the intended personal-assistant MVP**. This is an engineering estimate, not a test-derived metric. It weights user-facing capability, integration, reliability, security, and packaging—not the number of modules or commits.

**Engineering update:** 16 December 2026. The 40% figure and workstream percentages below are historical and must not be presented as a verified current completion percentage. Recent integration work has extended specialist deployment into the API runtime and tightened manifest-scoped authority, but the exact-head CI for those stacked branches is still queued/pending. No new release gate is marked complete by those commits alone.

## Supported platform target

The first release target is deliberately limited to two environments:

- **Desktop:** Windows 11 x64 on Python 3.11, with Python 3.12 included in compatibility CI. PowerShell is the documented shell. Windows 10 and macOS are not first-release acceptance targets.
- **Cloud:** Oracle Cloud Infrastructure (OCI), Oracle Linux 9 x86_64, Python 3.11. Deployment must use a dedicated non-root service account, private application/data directories, explicit firewall rules, TLS termination at a trusted reverse proxy, and systemd supervision. Do not expose the development server directly to the public network.
- **Optional later target:** macOS. It must not delay the Windows + Oracle Linux release, but changes should avoid unnecessary platform-specific assumptions.

The supported Python floor remains the package's declared Python 3.10 minimum until the complete test matrix establishes whether that floor is supportable. The first-release reference environment is Python 3.11; compatibility with Python 3.10 and 3.12 must be demonstrated by CI rather than inferred from the version declaration. The OCI image, architecture, Python build, and available system libraries must be recorded in deployment acceptance evidence.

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

## First use: restricted local preview

A restricted local developer preview is already represented by the current CLI/runtime path; it does not require waiting for all specialist or ASI research work. On a checked-out integration revision with its declared dependencies installed, the documented first-use sequence is:

**Windows 11 (PowerShell):**

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install -e .
python main.py doctor
python main.py setup
python main.py provider-status
python main.py provider-test
python main.py chat
```

**Oracle Linux 9 on OCI (Bash):**

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install -e .
python main.py doctor
python main.py setup
python main.py provider-status
python main.py provider-test
python main.py chat
```

On OCI, run the application under a dedicated non-root service account and keep its workspace and secrets outside the source checkout with restrictive ownership and permissions. Keep inbound access closed except for explicitly required ports; terminate TLS at a trusted reverse proxy. The interactive CLI sequence above is a setup/acceptance path, not a systemd service installation or a public-web deployment recipe.

The provider test is an explicit live request. Run it only when you intend to contact the configured provider. Use `python main.py doctor --strict` to fail the readiness check when provider setup is incomplete. The authenticated local web surface is an optional separate command: `python main.py web`; it binds to loopback by default and requires the optional web dependencies.

This is a developer preview, not a release endorsement. A user should only treat it as usable after the installation and chat path succeeds on their own machine. A GitHub branch or documentation sequence is not evidence that a fresh install has passed.

## Unified cloud + Windows desktop operating model

The target is one owner identity and one Yuki assistant with an always-available OCI control plane and separately enrolled Windows execution devices. See [Cloud + Windows Companion Architecture](CLOUD_DESKTOP_COMPANION_ARCHITECTURE.md) for the protocol, data ownership, routing, security boundaries and phased acceptance contract.

The existing paired-device foundation supports owner-authenticated pairing and inference-job execution. The integration branch now includes the no-replay inference lifecycle ported from PR #1091: terminal unknown outcomes on expiry, explicit owner-confirmed retry lineage, token-fenced renewal and bounded local-worker execution deadlines. It also contains a bounded, owner-scoped device task-queue service with explicit device targeting, deny-by-default capability authorization, lease fencing, idempotency and unknown-outcome handling. That queue is not yet composed into authenticated API routes or the Windows companion runtime. The metadata-only heartbeat/presence API is now composed into the canonical web runtime; persistent capability-grant authority, outbound reconnecting transport, local task executor/workspace UX, cloud-canonical desktop session integration and end-to-end device security tests remain implementation work. Historical PRs #531, #1077, #604, #1091 and #538 contain related device/worker foundations that must be reconciled bottom-up; see [Cloud + Windows Companion Architecture](CLOUD_DESKTOP_COMPANION_ARCHITECTURE.md).

Release acceptance must prove that cloud-safe tasks continue while Windows devices are offline; local-only tasks never silently upload or fall back to cloud; device revocation prevents new claims; and owner/device/task authorization is enforced on both cloud and device sides. A Windows device must initiate outbound connections; do not require inbound PC ports or expose unrestricted remote shell access.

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

No release date is committed. A planning range of **2–4 weeks for Gate A** is a working estimate only, contingent on exact-head CI, clean installation on the target operating system, provider connectivity, persistent-chat acceptance, task lifecycle tests, and backup/restore evidence. CI failures, dependency/base-branch conflicts, or security findings can extend it. This estimate is not a promise or proof of completion. The next milestone is Gate A, not all 100 planned specialist roles. After Gate A passes, Yuki can be released as a practical personal MVP while the deeper sandbox, security workspace and voice work continue.

## Verification discipline

Commits and files are implementation evidence, not proof of runtime readiness. Do not mark a gate complete until its tests and acceptance checks pass on the release commit. On 20 November 2026, commit `e3fb7e3085dfe86893d2b8adb484707bd966a9af` passed the full 13-job quality workflow on its second attempt: Python 3.11 unit/quality checks on Windows, Linux and macOS; installed CLI checks on Python 3.10/3.11/3.12 across all three operating systems; and the Ubuntu Qt offscreen smoke test. The first Windows Python 3.11 attempt reported a SQLite `database disk image is malformed` error in the evaluation timeout test; the rerun passed without a code change. The cause is therefore unconfirmed and remains a watch item rather than a resolved defect. The native desktop packaging workflow also completed unsigned bundle builds for Windows, macOS and Linux and its release-build provenance attestation job. These are unsigned developer bundles, not production installers. Local tests were not executed through the GitHub connector workflow.

For commit `161fa8d962f2415cfc0c88337162845bac589fc4`, the full Python 3.11 unit-test jobs on macOS and Windows are still running; the Ubuntu unit-test step was cancelled by the runner without a reported test assertion failure. All nine installed-CLI matrix jobs and the Ubuntu Qt offscreen smoke test passed. The workflow's full-suite timeout was raised from 20 to 45 minutes to reduce premature cancellations. The matching desktop packaging workflow completed unsigned bundle builds for Linux, macOS and Windows, and its provenance-attestation job succeeded. The resulting bundles are CI artifacts for developer evaluation, not signed production installers. The quality workflow is not green yet, and its Ubuntu full-suite job must be rerun after the workflow reaches a terminal state. No release gate is marked complete on the basis of this partial run.
