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