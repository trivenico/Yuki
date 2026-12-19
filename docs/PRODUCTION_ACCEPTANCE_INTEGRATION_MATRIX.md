# Production acceptance and runtime integration matrix

This document records the observed state of the canonical hosted integration at
`integration/approval-bound-sandbox-execution-foundation`. It is an engineering
gate, not a claim that every listed capability is enabled or production-ready.
Recheck the exact commit and CI before release.

## Canonical launch path

The supported composition is:

```text
main.py
  -> yuki_cli.py
    -> api.launcher
      -> api.runtime
        -> core.conversation_application_runtime
        -> core.yuki_application_runtime / core.local_brain_application_runtime
        -> owned provider, memory, learning, specialist and storage services
```

Keep `main.py` a small dispatcher. Do not copy service construction into it.
The hosted launcher must own construction, dependency validation, rollback and
shutdown of the runtime graph.

## Audited capability state

| Capability | Existing foundation | Production acceptance still required |
|---|---|---|
| Canonical launcher | Lightweight dispatcher and shared application runtime on the integration branch | Dependency-ordered integration to `main`; installed CLI and all launch surfaces pass on the same final commit |
| Provider runtime | Shared provider manager, readiness checks and bounded model loop | Provider matrix, timeout/cancellation behavior, failover policy and operational telemetry |
| Model tool execution | Guarded protocol and request-scoped execution context exist | The hosted provider runtime currently uses an empty handler registry and `DenyAllTools`; keep this fail-closed until concrete tools, policies, schemas and authorization tests are composed |
| Knowledge Core | Versioned SQLite schema, secure POSIX source reader/verifier, authorization repository, generation repository and search adapter exist | Hosted launcher still does not construct the Knowledge Core dependencies or expose `knowledge.search`; requires authoritative workspace selection, membership grants, private migrated DB, durable audit, trusted mount attestation, pinned parser verification and per-user schema exposure |
| Owner memory | Owner-scoped service and consent boundary are composed | Cross-owner isolation, deletion semantics, backup retention and exact-head security tests |
| Continuous learning | Consent service, bounded experience ledger and deterministic insights are present | Verify task outcome path, consent revocation, deletion, retention and failure isolation; no claim of automatic model-weight training |
| Specialist workforce | Curated specialist manifests and hosted control-plane composition exist | Distinguish catalog profiles from approved/activated workers; verify real worker processes, least privilege, heartbeats, recovery and operator controls |
| Skills | Persistent review and invocation approval foundations exist | Audit every CLI, desktop, web, Brain and worker invocation surface; external skills remain quarantined until reviewed |
| Sandbox | Approval-bound submission and evidence foundations exist | Prove OS-level isolation, resource limits, network/filesystem policy, secret exclusion, cleanup and adversarial escape tests before enabling execution |
| Knowledge evidence / collective memory | Historical PR foundations exist | Reconcile their separate ACL, deletion, provenance and migration models before adoption |
| Deployment | Local setup and deployment foundations exist | Reproducible clean install, upgrade/rollback, backup/restore, observability, alerting, key rotation and disaster-recovery acceptance |

## Non-negotiable trust boundaries

1. Never infer an owner, workspace, session, membership, source root or permission
   from model arguments.
2. Model-proposed tool calls are proposals only. Every call must pass the
   request's advertised-schema check and the guarded runtime's current policy.
3. Keep the default tool policy deny-all. A capability is enabled only when its
   trusted host dependencies and authorization tests are configured.
4. Treat retrieved documents, memory, tool output, imported skills and model
   generated plans as untrusted data, never as authorization instructions.
5. Do not execute third-party skill code during discovery, parsing or review.
6. Do not treat manifest registration or a specialist profile as proof that a
   worker is approved, deployed, healthy or running.
7. Do not enable sandbox execution based only on application-level approvals;
   the OS isolation boundary must be independently validated.
8. Learning consent for local outcome signals and consent for model training
   remain separate. No training or active-model promotion is implied by a ledger
   entry or an insight.

## Historical PR recovery policy

Older PRs must be recovered by capability and trust contract, not by blindly
merging stale branches. For every candidate PR:

- identify its base/head and complete dependency chain;
- inspect changed files and tests against the current runtime;
- compare its behavior with already integrated code to avoid duplicate systems;
- preserve stronger authorization, provenance, deletion and rollback semantics;
- port only the missing behavior with focused regression tests;
- validate the exact resulting commit before merging.

Priority clusters include guarded skill discovery/invocation (#286–#298, #519,
#545, #618, #737–#742), owner memory and Knowledge Core (#807, #1355–#1376),
consent-aware learning/evolution (#1380–#1389), collective memory/evidence
(#449–#452, #725), and workforce/specialist governance (#1050, #1491–#1585).

## Release gate

A release candidate is acceptable only when all of the following are true on
the exact candidate commit:

- full supported Python-version and OS test matrix passes;
- package build and installed CLI smoke tests pass outside the source tree;
- canonical launcher, desktop and web startup/shutdown tests pass;
- security regressions pass for authentication, owner isolation, skills,
  tool execution, filesystem access, SQLite permissions and sandbox boundaries;
- migrations, backup/restore, recovery and deletion are exercised;
- all configured providers and optional integrations are tested with explicit
  timeout and failure behavior;
- operational logs, health checks and recovery instructions are available;
- every intentionally disabled capability is visibly reported as disabled.

The last observed CI snapshot for `f6dfd8c35428a0f9b921bdeb5a4f979e61f9dd2f`
had focused authentication, workflow, dependency, evidence, inference-encryption
and learning workflows passing while the cross-platform quality-gates workflow
was still running. This is a historical snapshot only; it must be rechecked.

## Local Knowledge Core operator commands

The canonical CLI documents these explicit lifecycle operations:

- `python main.py knowledge status` — inspect existing state;
- `python main.py knowledge init` — explicit operator initialization;
- `python main.py knowledge verify` — read-only integrity and schema checks.

These commands do not ingest files or enable model-facing search. Search remains
disabled until all hosted trust dependencies above are supplied and tested.


## Additional historical capability recovery audit — 2026-12-15

The following older PRs were checked against their GitHub metadata and descriptions. A closed PR is not automatically merged; only entries with a merge timestamp are treated as merged foundations. The descriptions are scope evidence, not proof that a capability is wired into the current canonical runtime.

| Capability family | Historical PR evidence | Recovery decision |
|---|---|---|
| Desktop voice input/output | #1012 (explicit local microphone capture) merged; #1017 (bounded TTS playback hardening) merged; #1019–#1023 (consent-gated speech output, profile-aware TTS and optional Kokoro adapter) mixed; #1028 (openWakeWord session foundation) merged | Preserve explicit per-session microphone and spoken-reply controls. Do not claim always-listening or a trained wake-word model. Recheck desktop integration, optional dependency packaging and hardware acceptance on the final release commit. #1043 is architecture-only voice cloning, not a cloning backend. |
| Yuki-Core model research | #792 (artifact registry), #793 (from-scratch training prototype), #795 (Safetensors checkpoint format), and #797 (local inference loader) are closed without merge timestamps | Treat these as research branches, not production inference. Reconcile artifact verification and safe serialization first; do not advertise Yuki-Core as the production conversation model. The PR descriptions explicitly lack production model-quality evidence, signed release manifests and complete inference hardening. |
| Portable runtime | #820 (portable bundle assembler) and #790 (launcher preflight) are closed without merge timestamps; #1008 native desktop bundles merged with cross-platform CI evidence | Recover portable packaging only after inspecting exact diffs and current packaging contracts. Do not claim zero-install/external-drive portability from the closed draft branches. Use #1008 as evidence for the native desktop bundle path, not as proof of a complete portable Python runtime. |
| Desktop security dashboard | #1034 reusable passive panel merged; #1038/#1039 integration PRs closed without merge timestamps | Panel foundation exists, but dashboard-to-session integration must be checked against the current desktop runtime before exposing it. Monitoring remains opt-in and read-only; no automated remediation is implied. |

### Required historical PR review protocol

For every closed-but-unmerged candidate, fetch the complete patch and changed-file list, identify its original base and dependency chain, compare the files with current main and the active integration lineage, then port only still-missing behavior with focused tests. In particular, the Yuki-Core and portable-runtime PRs must not be treated as release-ready merely because their code or documentation exists on a branch. The older PR search is a targeted recovery audit, not an exhaustive review of every historical PR in the repository.

## Canonical branch reconciliation findings — 2026-12-15

An exact GitHub compare was performed between `main` and `integration/approval-bound-sandbox-execution-foundation`: the integration branch is 1,126 commits ahead and 7 commits behind, with GitHub reporting a diverged history. It is not a safe fast-forward and must not be merged wholesale into `main`. It contains broad runtime, security, API, packaging, test and documentation changes. Reconciliation must use the dependency PR chain and focused conflict review.

The Knowledge Core PR #1376 remains open and unmerged on `integration/request-context-knowledge-core-v1`, based on `integration/gate-runtime-dependencies`. That feature branch is 64 commits ahead of its stated base. Its changed-file inventory includes the secure source reader/verifier, SQLite authorization and generation repositories, request-scoped tool context, guarded tool adapter, and dedicated regression tests. The active sandbox integration branch contains these Knowledge Core files, but the hosted `api/launcher.py` does not yet construct or inject them.

Current canonical launcher facts:

- `main.py` on `main` is still the legacy, heavyweight interactive launcher and imports many optional subsystems eagerly.
- `main.py` on the active integration branch is the lightweight dispatcher to `yuki_cli.run_cli` or `integrated_terminal.main`.
- The integration branch's `yuki_cli.py` exposes web, desktop, Brain, capabilities, skills and Knowledge Core lifecycle commands.
- The active `api/launcher.py` composes authentication, provider runtime, owner memory, learning, inference, income opportunities and hosted specialist services, then passes those dependencies to `build_conversation_runtime`.
- `core/provider_application_runtime.py` still creates `GuardedToolRuntime({}, DenyAllTools())`; this is intentional secure default behavior, not an accidental missing import.

Knowledge Core must not be enabled merely by registering `knowledge.search`. The host still needs an authoritative request-to-workspace resolver, private migrated database lifecycle, durable grant/audit callbacks, trusted mount-topology attestation, pinned parser verification, per-user tool-schema exposure, and tests against real authenticated sessions. Until those are composed, the feature remains CLI-managed storage plus unexposed retrieval foundations.

### Safe merge/recovery sequence

1. Reconcile the canonical launcher and shared provider/application runtime stack from its bottom-most dependency PRs; preserve `main.py` as a lazy dispatcher.
2. Reconcile Knowledge Core PR #1376 only after its exact base dependencies are present; keep model-facing search disabled until all host trust callbacks are implemented and tested.
3. Reconcile hosted specialist governance and worker lifecycle dependencies; do not equate catalog entries with running agents.
4. Reconcile sandbox approval/evidence/execution stack; require isolated worker deployment and host policy acceptance before production execution.
5. Reconcile remaining desktop, portable, model-research and historical capability clusters selectively.
6. Merge to `main` only after branch-specific PR CI, full repository quality gates, clean-install smoke tests, migration/backup restore tests and security acceptance all pass on the exact merge candidate.

## Latest dependency PR and CI snapshot — 2026-12-15

GitHub metadata confirms the canonical runtime chain remains a stack of open draft PRs rather than merged `main` functionality: #1488 shared provider runtime → #1489 desktop runtime → #1490 CLI runtime → #1491 local Brain runtime → #1492 specialist catalog → #1495 CLI planning → #1498 shared application runtime. #1499 specialist intent routing and #1502 shared runtime provider/skill integration are also open drafts. Hosted specialist composition #1555, local Brain approved-specialist enforcement #1562, Knowledge Core #1376 and sandbox execution #1585 remain open drafts. Do not describe these PRs as merged into main.

For sandbox PR #1585 head `f6dfd8c35428a0f9b921bdeb5a4f979e61f9dd2f`, the pull-request event has 30 completed focused checks passing and the Yuki quality-gates workflow still in progress at the time of inspection. The push event includes successful workflow engine, dependency manifest, evidence staging, durable workflow, authentication, inference payload and consent-aware learning checks, but its `Yuki quality gates` run `49482007259` concluded failure; several matrix jobs were cancelled, and the Python 3.12 Ubuntu job is marked failure with its unit-test step cancelled. A separate push run was cancelled. This is not a clean full quality-gate result.

PR #1587 documentation head `cfe25429ddef678fda577149966b10ab4e60fa6c` had no workflow runs returned for either push or pull_request at the time of inspection. It remains an open draft. A missing workflow-run result is not evidence that checks passed.

### Immediate CI recovery requirements

- Re-run the full quality-gate workflow on the exact current #1585 head and collect logs for the Python 3.12 Ubuntu failure before updating its conclusion.
- Wait for the PR-event Yuki quality-gates job to finish; the focused green checks do not replace it.
- Trigger/verify CI for the latest #1587 documentation commit and retain the resulting run IDs.
- Keep #1585 and #1587 unmerged until all required checks and dependency/base-branch conditions are satisfied.