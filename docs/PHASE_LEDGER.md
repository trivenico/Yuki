# Yuki Engineering Phase Ledger

Last reconciled: 2026-11-02
Repository: https://github.com/trivenico/Yuki

## Governance

This ledger is the serial-integrity source of truth. A phase is not complete because a PR exists, a document says "delivered", or a test claim appears in a PR body. Completion requires reviewed implementation on the default branch, acceptance tests on the exact merged commit, documented operational limits, and closure of linked blockers. Deferred or moved work must retain a source phase and a named destination. Unknown serials block advancement until recovered or explicitly reserved with rationale.

Allowed statuses: `complete`, `in_progress`, `blocked`, `deferred`, `moved`, `superseded`, `reserved`, `unknown`.

## Initial repository inventory

The following phase documents were present under `docs/` on 2026-11-02. "Documented; acceptance audit pending" is deliberately not a completion claim.

| Serial | Document(s) | Initial status / note |
|---:|---|---|
| 8 | PHASE8_UPSTREAM_INTEGRATION_AUDIT.md | Documented; acceptance audit pending |
| 46–51 | PHASE46_READINESS.md through PHASE51_CLOUD_REDIRECT_PROTECTION.md | Documented; acceptance audit pending |
| 53–60 | PHASE53_GEMINI_CLI_RUNTIME.md through PHASE60_PROVIDER_MODEL_CATALOG.md | Documented; acceptance audit pending |
| 62 | PHASE62_HUGGINGFACE_DISCOVERY.md; PHASE62_HUGGINGFACE_MODEL_DISCOVERY.md | **Duplicate serial; reconcile canonical scope** |
| 63–71 | PHASE63_MODEL_EVALUATION.md through PHASE71_PROVIDER_WORKER_INTEGRATION.md | Documented; acceptance audit pending |
| 73–93 | PHASE73_JULES_INSPIRED_WORKFLOWS.md through PHASE93_ENGINEERING_WORKFLOW.md | Documented; acceptance audit pending |
| 121 | PHASE121_GUARDED_AGENT_SKILL_ADAPTER.md | Documented; acceptance audit pending |
| 124–132 | PHASE124_STATIC_EXECUTION_AUDITOR.md through PHASE132_RESILIENCE_SELF_HEALING.md | Documented; acceptance audit pending |
| 136 | PHASE136_SELF_UPGRADE_PIPELINE.md | Documented; acceptance audit pending |
| 138 | PHASE138_EVIDENCE_BACKED_SPECIALIST_CAPABILITIES.md | Documented; acceptance audit pending |
| 141–143 | PHASE141_BOUNDED_AGENT_EXECUTION_LOOP.md through PHASE143_WORKER_LEASE_COORDINATION.md | Documented; acceptance audit pending |
| 145–153 | PHASE145_PROVIDER_AGENT_LOOP_INTEGRATION.md through PHASE153_OLLAMA_NATIVE_STREAMING.md | Documented; acceptance audit pending |
| 154 | No phase document found | **Unknown serial; must recover scope or explicitly reserve** |
| 155–161 | PHASE155_GENERATION_CANCELLATION.md through PHASE161_PROVIDER_SWITCHING.md | Documented; acceptance audit pending |
| 162 | GitHub issue #495 only | **Queued; not implemented** |

The ranges above are compact inventory notation, not a claim that every integer in a range has a separate document. The source filenames define the actual documented serials. Undocumented serial ranges (including 1–7, 9–45, 52, 61, 72, 94–120, 122–123, 133–135, 137, 139–140, 144, and 154) require historical classification; some may be represented by PRs/issues rather than phase documents.

## Known open blockers and sequencing

| Serial / track | Evidence | Status | Required disposition |
|---|---|---|---|
| Phase 9 agent organization / CI | Issue #9; draft PR #8 | `in_progress` / blocked | PR #8 remains open and draft. Its CI/approval gate must be reconciled with later specialist-agent work before it can be closed or superseded. |
| Phase 9 CI remediation overlap | PR #17 and its review comments | `blocked` | PR #17 is open, reported non-mergeable, broad (62 files), and has unresolved security/documentation review findings. Do not merge wholesale. Issue #9 comments report fixes on a PR branch, not proof of a safe merge. |
| Phase 95 auth DB permissions | Issue #269 | `in_progress` | Verify DB, parent directory, WAL/SHM, backup and pre-existing file behavior on supported OSes; test ignore rules and recovery. |
| Phase 137 rootless Podman acceptance | Issues #317 and #331 | `blocked` | Requires protected-main dispatch, dedicated disposable runner, immutable image digest, non-skipped integration tests, retained evidence and independent security review. PR CI alone is insufficient. |
| Phase 154 | No matching doc/issue/commit found in initial search | `unknown` | Recover intended scope from full commit/PR history or explicitly reserve with rationale before advancing beyond 153. |
| Phase 162 shared provider control plane | Issue #495 | `deferred` pending serial audit | Do not implement until all earlier serial gaps and blockers are classified. |

Other open product tracks that must be assigned to a phase only after scope/dependency analysis: issue #347 (desktop/onboarding), #367 (Windows/Linux packaging and release smoke tests), and #368 (Agent Skills repository install/management).

## Important known phase limitations retained from phase documents

- Phase 143: lease renewal is cooperative; no automatic task replay or exactly-once external side effects.
- Phase 145: no single deployed UI → enqueue → task-journal lease → approval-UI end-to-end flow.
- Phase 147: Gemini CLI and Hybrid worker support are documented as not yet available in the provider support matrix.
- Phase 150: lease expiry is not automatic turn resumption; crash reconciliation/checkpoints remain separate.
- Phase 153: native Anthropic Messages API streaming was still separate work at the time of that document; compare with PR #486 and update evidence only after merge/test review.
- Phase 155: provider cancellation is cooperative and cannot interrupt a blocked synchronous socket read.
- Phase 157: versioned DB migration tracking and real PostgreSQL integration/failover/restore/load/monitoring acceptance remain follow-ups.
- Phase 158: no public deployment, TLS edge, registration, secrets manager, or production provider/tool policy is supplied by the ASGI composition alone.
- Phase 159: CSRF/origin and trusted-host policy, edge login throttling, real PostgreSQL validation, browser accessibility/security tests and provider-by-provider streaming checks remain production follow-ups.
- Phase 160: provider status is read-only; dynamic switching is not implemented by that phase.
- Phase 161: centralized multi-process coordination, durable actor-attributed audit, connectivity probes and credential rotation remain follow-ups (Phase 162 proposal addresses the first two).

## Phase 1 current disposition (verified 2026-11-02)

| Item | Evidence | Status |
|---|---|---|
| Historical Phase 1 PR | #24 | `superseded` in scope by focused replacement; keep open until replacement disposition is final |
| Focused replacement | #497 | `in_progress`; ready for review, mergeable, 2 files changed |
| Exact-head CI | Commit `c2d29def97e2c1eca927bf9a1dd50319def0077b` | 15 reported workflow runs completed successfully, including Yuki quality gates and specialised tests |
| Independent PR review | PR #497 has no submitted reviews and no inline review threads | **Outstanding**; do not claim review complete or merge under this ledger's governance |
| Acceptance coverage | `tests/test_phase1_cli_safety.py` | Parser, missing-name, skill exception sanitization, success dispatch/data, config/agent/provider startup sanitization |

PR #497 is marked ready for review. Phase 1 remains `in_progress` until an independent review is recorded and the replacement is merged. No phase completion claim is made from CI alone.

## Phase 2 preliminary reconciliation and implementation (user-directed parallel start)

Static comparison of open draft PRs #27 and #30 against current `main` (2026-11-02):

| Candidate | Observed scope | Current-main overlap / risk | Preliminary disposition |
|---|---|---|---|
| #27 | Rotating local logs, JSONL approval audit, SQLite connection lifecycle cleanup, PermissionGate audit wiring | Current `core/approval_audit.py` is a newer SQLite event ledger with hashed pending IDs, hash-chain verification and migrations; current `core/pending_approvals.py` already uses explicit connection closing and bounded atomic claims. The PR introduces a separate JSONL audit path and duplicate audit surface. Its patch also contains a likely typo at the end of `consume_receipt`: `action_fingerprin` (missing final `t`), which requires exact source/test verification. | Do not merge wholesale. Most persistence cleanup is already present on main; determine whether any unique logging/audit wiring remains necessary. |
| #30 | Redact actor/session identities, add append-only triggers, WAL/FULL sync and migration for `approval_audit` | Current main uses a different `approval_audit_events` schema, hash-chain integrity and pending-ID hashing. The PR's old `approval_audit` schema and trigger migration are not drop-in compatible and could create a parallel/obsolete store. | Do not merge wholesale. Reconcile its privacy/integrity requirements against the current hash-chain implementation and its tests. |

Current-main evidence: `core/approval_audit.py` already implements allowed event types, hashed identifiers, a hash chain, explicit transaction handling and a legacy migration; `core/pending_approvals.py` already uses bounded JSON serialization, TTL/capacity controls, actor/session binding and explicit connection closing. This means Phase 2 must be judged by its acceptance requirements, not by whether the old draft PRs merge.

**Sequencing exception (2026-11-02):** the project owner explicitly directed work to proceed on Phase 2 while Phase 1 is deferred for later remediation. Phase 1 (#497) remains `in_progress`; this exception authorizes Phase 2 implementation work only. It does not waive independent review, acceptance testing, or the requirement to reconcile the Phase 1/2 integration before either phase is declared complete or merged out of order.

| Item | Evidence | Status | Disposition |
|---|---|---|---|
| Focused Phase 2 implementation | PR #498, head `22b36ceadb4c1900b4d23aac055273edef69aee8` | `in_progress` | Durable SQLite approval lifecycle, rotating logs, HMAC actor/session pseudonyms, append-only hash-chain audit, private file handling, durable coordinator on the real CLI skill path, read-only recovery queue, and explicit operator resolution. Reconciliation now reserves a receipt using `BEGIN IMMEDIATE`, persists decision/actor/session hashes, rejects competing decisions or identities, remains visible after interruption, and can resume after audit-write failure using idempotent audit events. Tests cover lifecycle, process claims, identity-bound reservation, interrupted lookup, retry, denial, and audit integrity. Exact-head CI, mainline reconciliation, administrative takeover/release design, and independent security review remain open. |
| Historical Phase 2 PR | #27 | `superseded` in approach, not yet closed | Contains a parallel JSONL audit store and older persistence changes. Retain as source evidence; do not merge wholesale. |
| Phase 2 hardening PR | #30 | `superseded` in approach, not yet closed | Targets an older audit schema; current main already hashes pending IDs/actors and verifies a hash chain. Its trigger migration is not a drop-in. |
| Remaining acceptance gaps | PR #498 body and CI | `in_progress` | Latest head `22b36ceadb4c1900b4d23aac055273edef69aee8`; 7 exact-head checks registered (1 running, 6 queued, 0 failures at inspection). Branch is diverged from main (98 ahead, 20 behind); integrate/reconcile main before merge. Independent security review outstanding. CLI actor is process-level `local-cli`, not verified human identity; web/API principal propagation remains open. Administrative takeover for abandoned `reconciling` reservations, multi-host storage validation, recovery crash/race tests, operational runbook, retention/archival policy, and deployment parent-directory ownership remain open. SQLite triggers/file modes are not administrator-proof tamper resistance.

## Earlier PR backlog evidence (verified 2026-11-02)

The first page of the open-PR search shows that several early serials are still represented by draft PRs, not merged completions:

| Phase / track | PR | Current state | Notes |
|---|---:|---|---|
| Phase 1 (historical) | #24 | Open, draft | Stale replacement candidate; original branch had CI import failures and obsolete patches. Do not merge wholesale. Focused replacement is PR #497. |
| Phase 2 | #27 and #30 | Open, draft | #27 currently reports non-mergeable; #30 is follow-up hardening |
| Phase 3 | #2 and #28 | Open, draft | Two different tracks claim Phase 3; scope reconciliation required |
| Phase 3 resilience | #2 | Open, draft | Separate bounded resilience/self-healing scope |
| Phase 4 | #3 | Open, draft | Persistent earning tracker |
| Phase 5 | #4 | Open, draft | Consent-based companion memory |
| Phase 6 | #5 | Open, draft | Earning opportunity research/coaching |
| Phase 7 | #6 | Open, draft | Companion orchestrator |
| Phase 8 | #7 | Open, draft | Capability readiness/gap audit |
| Phase 9 | #8 | Open, draft | CEO-style specialist organization; issue #9 records original CI blocker |
| Phase 10 | #10 and #25 | Open, draft | Provider/registry stabilization and safety evaluation are distinct follow-on work |

This evidence changes the sequencing: **Phase 1 / Phase 2 are the earliest explicit unmerged phase tracks**, ahead of Phase 9. The first phase number cannot be inferred from document inventory alone. Several early phase PRs have overlapping serials and the open PR search is not a complete audit of every PR or closed PR. Reconcile their diffs against current `main` before deciding whether a phase is already implemented elsewhere, superseded, or still incomplete.

## Next serial execution order

1. **Phase 1 is explicitly deferred by the owner**: keep PR #497 open and unmerged; return to its independent review, acceptance gaps, and stale PR #24 disposition before Phase 3 or any later serial is declared complete. The owner has asked to continue Phase 2 in the meantime.
2. Finish Phase 2 PR #498 against current `main`: exact-head cross-platform CI, independent security review, actor-attribution decision, storage-permission validation, and acceptance evidence. Close or supersede historical PRs #27/#30 only after the replacement is accepted; do not bulk-merge stale drafts.
3. Reconcile Phase 1 and Phase 2 integration and close their outstanding gates before starting Phase 3. Resolve duplicate Phase 3 tracks (#2 and #28), then Phase 4–8 in serial order (#3–#7), recording moved/superseded scope and acceptance evidence.
4. Reconcile Phase 9 PR #8 and issue #9 with later specialist-agent implementation; close or supersede only with evidence.
5. Continue the full historical serial audit, including undocumented ranges and Phase 154.
6. Complete explicit security/release blockers (#269, #317/#331) at their correct serial positions after confirming their original phase mapping.
7. Only then begin Phase 162 (#495), after all predecessor serials and acceptance gates are reconciled.

## Change log

- 2026-11-02: Initial ledger created from docs inventory and verified open issues/PR discussions. This is a baseline, not a completed historical audit.
- 2026-11-02: Owner-directed sequencing exception recorded: Phase 1 deferred, Phase 2 active; both must be reconciled before Phase 3.


## External platform assessment — Agent37 (2026-11-03)

- Added [docs/AGENT37_PLATFORM_ASSESSMENT.md](AGENT37_PLATFORM_ASSESSMENT.md), assessing Agent37's persistent sandboxes, agent provisioning/lifecycle API, durable workspaces, streaming, scheduling, integrations, observability and usage controls.
- Repository audit found existing Yuki foundations in Phases 69, 70, 74, 83, 84 and 142, including durable task journals, specialist coordination, finite-cycle worker supervision, a Docker command builder, and an approval-gated bounded coding-task runner.
- Key gap: Yuki does not yet have a tenant-isolated persistent agent-instance control plane with a hardened multi-tenant execution backend, workspace backup/restore, authenticated lifecycle API, or usage metering.
- Recommendation: reuse existing task/runtime and sandbox foundations; do not introduce a second task engine. Finish Phase 2 identity/approval/recovery gates first. Then reconcile earlier phase serials before assigning any new numbered phase to agent hosting.
- Security boundary: current Docker runner is not equivalent to a hardened multi-tenant sandbox or a gVisor/microVM boundary. No production parity claim is made.
- This is a research/architecture artifact only; it does not mark any phase complete or waive Phase 1/2 gates.

## Phase 2 follow-up — authorized stale recovery takeover

- Added explicit operator/admin role to PermissionGate; default role is operator. The role must be populated by trusted server-side authentication, never client-provided input.
- Added an admin-only, high-risk-confirmed takeover for stale `reconciling` approvals. A SQLite transaction replaces the old reservation with an admin-owned `uncertain` reservation, idempotent audit records the takeover, and successful completion returns the receipt to the recovery queue. Original skill execution is never retried.
- Same-admin retry after audit outage is supported. Tests cover role denial, fresh reservation denial, stale takeover, audit integrity, and audit-failure retry.
- Latest PR #498 head: `596cd7779638588b8f0139ca2aabd7020636241d`; 8 exact-head checks queued at inspection. Independent review, trusted API identity propagation, and production authorization integration remain open. No phase completion claimed.

## Phase 2 follow-up — verified authenticated identity propagation

- Added `core.identity.AuthenticatedIdentity`, deriving actor ID, role, and SHA-256 session pseudonym only after resolving the bearer token through `BuiltInAuthService`. Actor and session are resolved as one pair; invalid, expired, or revoked sessions are rejected.
- Authenticated API conversation ownership, cancellation keys, streaming and history now consistently use the verified identity actor ID. Provider selection admin checks use the resolved identity role.
- Added `PermissionGate.from_authenticated_identity`; only admin/operator roles may create an approval gate. End-user role is denied. Added six focused tests for pairing, role policy, forged objects, revoked sessions, malformed tokens and bearer non-disclosure.
- Latest PR #498 head: `59f2ea5dcb85825b69396f0102257a310f894908`; 15 exact-head checks queued at inspection, none failed. Branch 113 ahead / 1 behind main. CI and mainline reconciliation remain open. This is an integration seam: existing CLI approvals are not yet a multi-user web approval workflow. No phase completion claimed.

## Phase 2 CI correction — admin takeover audit allowlist

- Full Python 3.11 CI on the prior identity-propagation head exposed two cross-platform failures in the stale-admin-takeover tests. Root cause: the append-only audit event allowlist omitted `admin_reconciliation_takeover`, so the correctly fail-closed audit append rejected the new event after the atomic reservation.
- Added the event type to the explicit audit allowlist. Tests were not weakened. Latest fix head: `cf0099b94c214d83326ac464846d7ae570a3ef57`; 39 exact-head checks registered, 15 running and 24 queued at initial inspection. Revalidation pending.

## Phase 2 follow-up — request-scoped agent factory

- Added `YukiCoreAgent.from_authenticated_identity`, constructing a fresh agent and fresh PermissionGate from the verified authenticated identity. This prevents accidental cross-session sharing when callers follow the documented request-scoped construction pattern.
- Added regression coverage authenticating one admin twice and verifying separate agent/gate objects with distinct session pseudonyms.
- Latest PR #498 head: `cd1efdd6ee669227ae00613de7ccbab831962f45`; 9 exact-head checks queued at initial inspection. Branch 116 ahead / 3 behind main. CI pending. Web chat tool execution remains disabled; this factory is not yet wired to enable multi-user web tools. End-to-end runtime integration and independent review remain open.

## Phase 2 follow-up — request-scoped conversation execution boundary

- `ConversationService` now accepts an optional `agent_loop_factory(identity)` and validates that the verified identity actor matches the conversation owner.
- Any non-empty tool list is rejected unless a verified `AuthenticatedIdentity` and request-scoped agent-loop factory are supplied. This blocks accidental use of the shared process-wide execution loop for multi-user tool execution.
- The authenticated ASGI API passes its resolved identity into conversation generation. Factory output is type-checked as `AgentExecutionLoop`.
- Tests cover tool execution denial without verified identity/factory, owner mismatch, and identity propagation. Latest PR #498 head: `67c770b3cfdf29bc126cad2ab8cca2918d2f57c0`; 26 checks registered (4 running, 22 queued, no failures at initial inspection). Branch 119 ahead / 4 behind main. The web profile remains deny-by-default for tools; no production multi-user tool capability is claimed.

## Phase 2 CI correction — request identity validation ordering

- Ubuntu Python 3.11 surfaced two errors in the request-scoped conversation tests. A fixture used a placeholder conversation owner rather than the authenticated account ID; the second exposed that principal mismatch was detected only after generation lease acquisition.
- Moved verified-principal and tool-execution preconditions ahead of lease acquisition and corrected the fixture to use the authenticated actor ID. No tests were weakened or removed.
- Latest PR #498 head: `d90a813f7f86d9d7d1ffa7275f9b64828c48eb2c`; 5 exact-head checks queued at initial inspection. Revalidation pending.

## Current-main tree reconciliation — 2026-12-23

This snapshot supersedes the 2026-11-02 **filename inventory only**; it does not rewrite the historical findings or certify phase completion.

A fresh recursive Git tree scan of current main found **122 phase documents across 118 distinct serials**, from Phase 8 through Phase 206. Duplicate serials are Phase 62 (2 documents), Phase 160 (2 documents), Phase 161 (2 documents), Phase 191 (2 documents). Missing serials in the observed range 1–206 are: 1–7, 9–45, 52, 61, 72, 94–120, 122–123, 133–135, 137, 139–140, 144, 154, 201–204.

| Serial | Current-main documentation evidence | Status |
|---:|---|---|
| 8 | `docs/PHASE8_UPSTREAM_INTEGRATION_AUDIT.md` | Document exists; implementation/acceptance status unverified |
| 46 | `docs/PHASE46_READINESS.md` | Document exists; implementation/acceptance status unverified |
| 47 | `docs/PHASE47_LIVE_SMOKE_TEST.md` | Document exists; implementation/acceptance status unverified |
| 48 | `docs/PHASE48_CI_QUALITY_GATES.md` | Document exists; implementation/acceptance status unverified |
| 49 | `docs/PHASE49_PROVIDER_RUNTIME_INTEGRATION.md` | Document exists; implementation/acceptance status unverified |
| 50 | `docs/PHASE50_CLOUD_ENDPOINT_TRUST.md` | Document exists; implementation/acceptance status unverified |
| 51 | `docs/PHASE51_CLOUD_REDIRECT_PROTECTION.md` | Document exists; implementation/acceptance status unverified |
| 53 | `docs/PHASE53_GEMINI_CLI_RUNTIME.md` | Document exists; implementation/acceptance status unverified |
| 54 | `docs/PHASE54_PROVIDER_RUNTIME_HARDENING.md` | Document exists; implementation/acceptance status unverified |
| 55 | `docs/PHASE55_PROVIDER_SMOKE_TEST.md` | Document exists; implementation/acceptance status unverified |
| 56 | `docs/PHASE56_GITHUB_PLUGIN.md` | Document exists; implementation/acceptance status unverified |
| 57 | `docs/PHASE57_MCP_PLUGINS.md` | Document exists; implementation/acceptance status unverified |
| 58 | `docs/PHASE58_GITHUB_LIFECYCLE.md` | Document exists; implementation/acceptance status unverified |
| 59 | `docs/PHASE59_CONNECTOR_MANAGEMENT.md` | Document exists; implementation/acceptance status unverified |
| 60 | `docs/PHASE60_PROVIDER_MODEL_CATALOG.md` | Document exists; implementation/acceptance status unverified |
| 62 | `docs/PHASE62_HUGGINGFACE_DISCOVERY.md`<br>`docs/PHASE62_HUGGINGFACE_MODEL_DISCOVERY.md` | Document exists; implementation/acceptance status unverified |
| 63 | `docs/PHASE63_MODEL_EVALUATION.md` | Document exists; implementation/acceptance status unverified |
| 64 | `docs/PHASE64_MODEL_RECOMMENDATIONS.md` | Document exists; implementation/acceptance status unverified |
| 65 | `docs/PHASE65_HF_MODEL_SCOUT.md` | Document exists; implementation/acceptance status unverified |
| 66 | `docs/PHASE66_MODEL_CHANGE_DETECTION.md` | Document exists; implementation/acceptance status unverified |
| 67 | `docs/PHASE67_MODEL_ALERTING.md` | Document exists; implementation/acceptance status unverified |
| 68 | `docs/PHASE68_PROVIDER_CAPABILITY_REGISTRY.md` | Document exists; implementation/acceptance status unverified |
| 69 | `docs/PHASE69_DURABLE_AGENT_RUNTIME.md` | Document exists; implementation/acceptance status unverified |
| 70 | `docs/PHASE70_BOUNDED_AGENT_WORKER.md` | Document exists; implementation/acceptance status unverified |
| 71 | `docs/PHASE71_PROVIDER_WORKER_INTEGRATION.md` | Document exists; implementation/acceptance status unverified |
| 73 | `docs/PHASE73_JULES_INSPIRED_WORKFLOWS.md` | Document exists; implementation/acceptance status unverified |
| 74 | `docs/PHASE74_ISOLATED_CODING_TASK_RUNNER.md` | Document exists; implementation/acceptance status unverified |
| 75 | `docs/PHASE75_CODING_TASK_EXECUTION_EVIDENCE.md` | Document exists; implementation/acceptance status unverified |
| 76 | `docs/PHASE76_WORKFLOW_ENGINE_SAFETY.md` | Document exists; implementation/acceptance status unverified |
| 77 | `docs/PHASE77_DURABLE_WORKFLOW_STORE.md` | Document exists; implementation/acceptance status unverified |
| 78 | `docs/PHASE78_ATOMIC_WORKFLOW_CLAIMS.md` | Document exists; implementation/acceptance status unverified |
| 79 | `docs/PHASE79_DURABLE_APPROVAL_ENFORCEMENT.md` | Document exists; implementation/acceptance status unverified |
| 80 | `docs/PHASE80_AUTHENTICATED_WORKFLOW_APPROVAL.md` | Document exists; implementation/acceptance status unverified |
| 81 | `docs/PHASE81_BUILT_IN_AUTH.md` | Document exists; implementation/acceptance status unverified |
| 82 | `docs/PHASE82_CAPABILITY_CONTRACTS.md` | Document exists; implementation/acceptance status unverified |
| 83 | `docs/PHASE83_UNIFIED_TASK_RUNTIME.md` | Document exists; implementation/acceptance status unverified |
| 84 | `docs/PHASE84_SPECIALIST_AGENT_COORDINATOR.md` | Document exists; implementation/acceptance status unverified |
| 85 | `docs/PHASE85_SPECIALIST_HANDLER_WORKER.md` | Document exists; implementation/acceptance status unverified |
| 86 | `docs/PHASE86_SPECIALIST_ACTION_CONTRACT.md` | Document exists; implementation/acceptance status unverified |
| 87 | `docs/PHASE87_SELECTED_PROVIDER_SPECIALISTS.md` | Document exists; implementation/acceptance status unverified |
| 88 | `docs/PHASE88_AUTHORIZED_READ_TOOLS.md` | Document exists; implementation/acceptance status unverified |
| 89 | `docs/PHASE89_SUPERVISED_WORKER_RECOVERY.md` | Document exists; implementation/acceptance status unverified |
| 90 | `docs/PHASE90_AUTHORIZED_EXPLICIT_RETRIES.md` | Document exists; implementation/acceptance status unverified |
| 91 | `docs/PHASE91_SPECIALIST_READ_TOOL_INTEGRATION.md` | Document exists; implementation/acceptance status unverified |
| 92 | `docs/PHASE92_APPROVED_WORKSPACE_CHANGES.md` | Document exists; implementation/acceptance status unverified |
| 93 | `docs/PHASE93_ENGINEERING_WORKFLOW.md` | Document exists; implementation/acceptance status unverified |
| 121 | `docs/PHASE121_GUARDED_AGENT_SKILL_ADAPTER.md` | Document exists; implementation/acceptance status unverified |
| 124 | `docs/PHASE124_STATIC_EXECUTION_AUDITOR.md` | Document exists; implementation/acceptance status unverified |
| 125 | `docs/PHASE125_METADATA_SKILL_DISCOVERY.md` | Document exists; implementation/acceptance status unverified |
| 126 | `docs/PHASE126_APPROVED_SKILL_WIRING.md` | Document exists; implementation/acceptance status unverified |
| 127 | `docs/PHASE127_GUARDED_APPROVED_SKILL_RUNTIME.md` | Document exists; implementation/acceptance status unverified |
| 128 | `docs/PHASE128_CLI_SKILL_RUNTIME_INTEGRATION.md` | Document exists; implementation/acceptance status unverified |
| 129 | `docs/PHASE129_GUARDED_TOOL_DISPATCH.md` | Document exists; implementation/acceptance status unverified |
| 130 | `docs/PHASE130_ON_DEMAND_SKILL_CATALOG.md` | Document exists; implementation/acceptance status unverified |
| 131 | `docs/PHASE131_AGENT_SKILL_CATALOG_INTEGRATION.md` | Document exists; implementation/acceptance status unverified |
| 132 | `docs/PHASE132_RESILIENCE_SELF_HEALING.md` | Document exists; implementation/acceptance status unverified |
| 136 | `docs/PHASE136_SELF_UPGRADE_PIPELINE.md` | Document exists; implementation/acceptance status unverified |
| 138 | `docs/PHASE138_EVIDENCE_BACKED_SPECIALIST_CAPABILITIES.md` | Document exists; implementation/acceptance status unverified |
| 141 | `docs/PHASE141_BOUNDED_AGENT_EXECUTION_LOOP.md` | Document exists; implementation/acceptance status unverified |
| 142 | `docs/PHASE142_DURABLE_AGENT_TASK_JOURNAL.md` | Document exists; implementation/acceptance status unverified |
| 143 | `docs/PHASE143_WORKER_LEASE_COORDINATION.md` | Document exists; implementation/acceptance status unverified |
| 145 | `docs/PHASE145_PROVIDER_AGENT_LOOP_INTEGRATION.md` | Document exists; implementation/acceptance status unverified |
| 146 | `docs/PHASE146_LOCAL_OLLAMA_AGENT_EXECUTION.md` | Document exists; implementation/acceptance status unverified |
| 147 | `docs/PHASE147_SELECTED_PROVIDER_AGENT_COMPOSITION.md` | Document exists; implementation/acceptance status unverified |
| 148 | `docs/PHASE148_PERSISTENT_CONVERSATIONS.md` | Document exists; implementation/acceptance status unverified |
| 149 | `docs/PHASE149_AUTHENTICATED_CONVERSATION_API.md` | Document exists; implementation/acceptance status unverified |
| 150 | `docs/PHASE150_GENERATION_LEASES.md` | Document exists; implementation/acceptance status unverified |
| 151 | `docs/PHASE151_STREAMING_RESPONSES.md` | Document exists; implementation/acceptance status unverified |
| 152 | `docs/PHASE152_PROVIDER_NATIVE_STREAMING.md` | Document exists; implementation/acceptance status unverified |
| 153 | `docs/PHASE153_OLLAMA_NATIVE_STREAMING.md` | Document exists; implementation/acceptance status unverified |
| 155 | `docs/PHASE155_GENERATION_CANCELLATION.md` | Document exists; implementation/acceptance status unverified |
| 156 | `docs/PHASE156_DURABLE_GENERATION_RECOVERY.md` | Document exists; implementation/acceptance status unverified |
| 157 | `docs/PHASE157_POSTGRES_CONVERSATION_STORAGE.md` | Document exists; implementation/acceptance status unverified |
| 158 | `docs/PHASE158_APPLICATION_RUNTIME_WIRING.md` | Document exists; implementation/acceptance status unverified |
| 159 | `docs/PHASE159_AUTHENTICATED_WEB_CHAT.md` | Document exists; implementation/acceptance status unverified |
| 160 | `docs/PHASE160_AUTHENTICATED_DEVICE_INFERENCE_API.md`<br>`docs/PHASE160_PROVIDER_STATUS.md` | Document exists; implementation/acceptance status unverified |
| 161 | `docs/PHASE161_PROVIDER_SWITCHING.md`<br>`docs/PHASE161_SUPERVISED_LOCAL_INFERENCE_WORKER.md` | Document exists; implementation/acceptance status unverified |
| 162 | `docs/PHASE162_INCOME_OPERATIONS_PLATFORM.md` | Document exists; implementation/acceptance status unverified |
| 163 | `docs/PHASE163_INCOME_OPPORTUNITY_PIPELINE.md` | Document exists; implementation/acceptance status unverified |
| 164 | `docs/PHASE164_AUTHENTICATED_INCOME_OPPORTUNITY_API.md` | Document exists; implementation/acceptance status unverified |
| 165 | `docs/PHASE165_READ_ONLY_INCOME_DISCOVERY.md` | Document exists; implementation/acceptance status unverified |
| 166 | `docs/PHASE166_AUTHENTICATED_MCP_TRANSPORT.md` | Document exists; implementation/acceptance status unverified |
| 167 | `docs/PHASE167_OAUTH21_PKCE_PRIMITIVES.md` | Document exists; implementation/acceptance status unverified |
| 168 | `docs/PHASE168_MCP_OAUTH_METADATA_VALIDATION.md` | Document exists; implementation/acceptance status unverified |
| 169 | `docs/PHASE169_DURABLE_OAUTH_TRANSACTION_STORE.md` | Document exists; implementation/acceptance status unverified |
| 170 | `docs/PHASE170_PINNED_OAUTH_HTTP_TRANSPORT.md` | Document exists; implementation/acceptance status unverified |
| 171 | `docs/PHASE171_OAUTH_TOKEN_RESPONSE_VALIDATION.md` | Document exists; implementation/acceptance status unverified |
| 172 | `docs/PHASE172_ENCRYPTED_OAUTH_CREDENTIAL_VAULT.md` | Document exists; implementation/acceptance status unverified |
| 173 | `docs/PHASE173_AES_GCM_CREDENTIAL_CIPHER.md` | Document exists; implementation/acceptance status unverified |
| 174 | `docs/PHASE174_OS_BACKED_OAUTH_KEY_PROVIDER.md` | Document exists; implementation/acceptance status unverified |
| 175 | `docs/PHASE175_OAUTH_KEY_VAULT_RUNTIME_WIRING.md` | Document exists; implementation/acceptance status unverified |
| 176 | `docs/PHASE176_OAUTH_AUTHORIZATION_EXCHANGE.md` | Document exists; implementation/acceptance status unverified |
| 177 | `docs/PHASE177_OAUTH_REFRESH_LIFECYCLE.md` | Document exists; implementation/acceptance status unverified |
| 178 | `docs/PHASE178_MCP_PINNED_HTTP_TRANSPORT.md` | Document exists; implementation/acceptance status unverified |
| 179 | `docs/PHASE179_OAUTH_PROVIDER_IDENTITY.md` | Document exists; implementation/acceptance status unverified |
| 180 | `docs/PHASE180_OAUTH_REVOCATION_DISCONNECT.md` | Document exists; implementation/acceptance status unverified |
| 181 | `docs/PHASE181_MCP_STREAMABLE_HTTP_SSE.md` | Document exists; implementation/acceptance status unverified |
| 182 | `docs/PHASE182_OAUTH_RESPONSE_ISSUER_VALIDATION.md` | Document exists; implementation/acceptance status unverified |
| 183 | `docs/PHASE183_OIDC_ID_TOKEN_VERIFICATION.md` | Document exists; implementation/acceptance status unverified |
| 184 | `docs/PHASE184_OIDC_AUTHORIZATION_FLOW_INTEGRATION.md` | Document exists; implementation/acceptance status unverified |
| 185 | `docs/PHASE185_OIDC_DISCOVERY_JWKS_METADATA.md` | Document exists; implementation/acceptance status unverified |
| 186 | `docs/PHASE186_OIDC_JWKS_CACHE_ROTATION.md` | Document exists; implementation/acceptance status unverified |
| 187 | `docs/PHASE187_OAUTH_MCP_RUNTIME_CONNECTION.md` | Document exists; implementation/acceptance status unverified |
| 188 | `docs/PHASE188_OAUTH_CONNECTION_MANAGEMENT.md` | Document exists; implementation/acceptance status unverified |
| 189 | `docs/PHASE189_AUTHENTICATED_OAUTH_AUTHORIZATION.md` | Document exists; implementation/acceptance status unverified |
| 190 | `docs/PHASE190_MCP_OAUTH_PROVIDER_BOOTSTRAP.md` | Document exists; implementation/acceptance status unverified |
| 191 | `docs/PHASE191_PREPARED_OAUTH_PROVIDER_REGISTRY.md`<br>`docs/PHASE191_UPWORK_OFFICIAL_MCP_READINESS.md` | Document exists; implementation/acceptance status unverified |
| 192 | `docs/PHASE192_PREPARED_OAUTH_RUNTIME_WIRING.md` | Document exists; implementation/acceptance status unverified |
| 193 | `docs/PHASE193_OWNER_SCOPED_MCP_TOOL_DISCOVERY.md` | Document exists; implementation/acceptance status unverified |
| 194 | `docs/PHASE194_TRUSTED_MCP_TOOL_POLICY.md` | Document exists; implementation/acceptance status unverified |
| 195 | `docs/PHASE195_DURABLE_MCP_TOOL_POLICY_STORE.md` | Document exists; implementation/acceptance status unverified |
| 196 | `docs/PHASE196_MCP_EXECUTION_AUDIT.md` | Document exists; implementation/acceptance status unverified |
| 197 | `docs/PHASE197_MCP_APPLICATION_RUNTIME.md` | Document exists; implementation/acceptance status unverified |
| 198 | `docs/PHASE198_AUTHENTICATED_MCP_MANAGEMENT_READS.md` | Document exists; implementation/acceptance status unverified |
| 199 | `docs/PHASE199_AUDITED_MCP_POLICY_CONTROLS.md` | Document exists; implementation/acceptance status unverified |
| 200 | `docs/PHASE200_LOCAL_NETWORK_DEVICE_CONTROL.md` | Document exists; implementation/acceptance status unverified |
| 205 | `docs/PHASE205_SHARED_CONVERSATION_RUNTIME.md` | Document exists; implementation/acceptance status unverified |
| 206 | `docs/PHASE206_PRIVATE_SQLITE_CONVERSATION_STORAGE.md` | Document exists; implementation/acceptance status unverified |

### Updated conclusions

- The earlier statement that Phase 162 was represented by issue #495 only is stale. Current main has `docs/PHASE162_INCOME_OPERATIONS_PLATFORM.md` and documents through Phase 206. This corrects the inventory, **not** the acceptance status: each phase still needs implementation/test/CI evidence review.
- Phase 154 remains undocumented in the current tree. Its scope is still unknown; do not invent it or mark it reserved without historical evidence.
- Duplicate serials now observed are Phases 62, 160, 161, 191. Reconcile scope and canonical references while preserving both documents.
- Missing serials remain `unknown` until issue/PR/commit/release evidence is reviewed. Current gaps are 1–7, 9–45, 52, 61, 72, 94–120, 122–123, 133–135, 137, 139–140, 144, 154, 201–204.
- The earlier Phase 162 sequencing restriction must be revisited: Phase 162 is no longer merely a queued issue, but no later phase should be declared complete based on document presence.

### Full filename inventory

- `docs/PHASE8_UPSTREAM_INTEGRATION_AUDIT.md`
- `docs/PHASE46_READINESS.md`
- `docs/PHASE47_LIVE_SMOKE_TEST.md`
- `docs/PHASE48_CI_QUALITY_GATES.md`
- `docs/PHASE49_PROVIDER_RUNTIME_INTEGRATION.md`
- `docs/PHASE50_CLOUD_ENDPOINT_TRUST.md`
- `docs/PHASE51_CLOUD_REDIRECT_PROTECTION.md`
- `docs/PHASE53_GEMINI_CLI_RUNTIME.md`
- `docs/PHASE54_PROVIDER_RUNTIME_HARDENING.md`
- `docs/PHASE55_PROVIDER_SMOKE_TEST.md`
- `docs/PHASE56_GITHUB_PLUGIN.md`
- `docs/PHASE57_MCP_PLUGINS.md`
- `docs/PHASE58_GITHUB_LIFECYCLE.md`
- `docs/PHASE59_CONNECTOR_MANAGEMENT.md`
- `docs/PHASE60_PROVIDER_MODEL_CATALOG.md`
- `docs/PHASE62_HUGGINGFACE_DISCOVERY.md`
- `docs/PHASE62_HUGGINGFACE_MODEL_DISCOVERY.md`
- `docs/PHASE63_MODEL_EVALUATION.md`
- `docs/PHASE64_MODEL_RECOMMENDATIONS.md`
- `docs/PHASE65_HF_MODEL_SCOUT.md`
- `docs/PHASE66_MODEL_CHANGE_DETECTION.md`
- `docs/PHASE67_MODEL_ALERTING.md`
- `docs/PHASE68_PROVIDER_CAPABILITY_REGISTRY.md`
- `docs/PHASE69_DURABLE_AGENT_RUNTIME.md`
- `docs/PHASE70_BOUNDED_AGENT_WORKER.md`
- `docs/PHASE71_PROVIDER_WORKER_INTEGRATION.md`
- `docs/PHASE73_JULES_INSPIRED_WORKFLOWS.md`
- `docs/PHASE74_ISOLATED_CODING_TASK_RUNNER.md`
- `docs/PHASE75_CODING_TASK_EXECUTION_EVIDENCE.md`
- `docs/PHASE76_WORKFLOW_ENGINE_SAFETY.md`
- `docs/PHASE77_DURABLE_WORKFLOW_STORE.md`
- `docs/PHASE78_ATOMIC_WORKFLOW_CLAIMS.md`
- `docs/PHASE79_DURABLE_APPROVAL_ENFORCEMENT.md`
- `docs/PHASE80_AUTHENTICATED_WORKFLOW_APPROVAL.md`
- `docs/PHASE81_BUILT_IN_AUTH.md`
- `docs/PHASE82_CAPABILITY_CONTRACTS.md`
- `docs/PHASE83_UNIFIED_TASK_RUNTIME.md`
- `docs/PHASE84_SPECIALIST_AGENT_COORDINATOR.md`
- `docs/PHASE85_SPECIALIST_HANDLER_WORKER.md`
- `docs/PHASE86_SPECIALIST_ACTION_CONTRACT.md`
- `docs/PHASE87_SELECTED_PROVIDER_SPECIALISTS.md`
- `docs/PHASE88_AUTHORIZED_READ_TOOLS.md`
- `docs/PHASE89_SUPERVISED_WORKER_RECOVERY.md`
- `docs/PHASE90_AUTHORIZED_EXPLICIT_RETRIES.md`
- `docs/PHASE91_SPECIALIST_READ_TOOL_INTEGRATION.md`
- `docs/PHASE92_APPROVED_WORKSPACE_CHANGES.md`
- `docs/PHASE93_ENGINEERING_WORKFLOW.md`
- `docs/PHASE121_GUARDED_AGENT_SKILL_ADAPTER.md`
- `docs/PHASE124_STATIC_EXECUTION_AUDITOR.md`
- `docs/PHASE125_METADATA_SKILL_DISCOVERY.md`
- `docs/PHASE126_APPROVED_SKILL_WIRING.md`
- `docs/PHASE127_GUARDED_APPROVED_SKILL_RUNTIME.md`
- `docs/PHASE128_CLI_SKILL_RUNTIME_INTEGRATION.md`
- `docs/PHASE129_GUARDED_TOOL_DISPATCH.md`
- `docs/PHASE130_ON_DEMAND_SKILL_CATALOG.md`
- `docs/PHASE131_AGENT_SKILL_CATALOG_INTEGRATION.md`
- `docs/PHASE132_RESILIENCE_SELF_HEALING.md`
- `docs/PHASE136_SELF_UPGRADE_PIPELINE.md`
- `docs/PHASE138_EVIDENCE_BACKED_SPECIALIST_CAPABILITIES.md`
- `docs/PHASE141_BOUNDED_AGENT_EXECUTION_LOOP.md`
- `docs/PHASE142_DURABLE_AGENT_TASK_JOURNAL.md`
- `docs/PHASE143_WORKER_LEASE_COORDINATION.md`
- `docs/PHASE145_PROVIDER_AGENT_LOOP_INTEGRATION.md`
- `docs/PHASE146_LOCAL_OLLAMA_AGENT_EXECUTION.md`
- `docs/PHASE147_SELECTED_PROVIDER_AGENT_COMPOSITION.md`
- `docs/PHASE148_PERSISTENT_CONVERSATIONS.md`
- `docs/PHASE149_AUTHENTICATED_CONVERSATION_API.md`
- `docs/PHASE150_GENERATION_LEASES.md`
- `docs/PHASE151_STREAMING_RESPONSES.md`
- `docs/PHASE152_PROVIDER_NATIVE_STREAMING.md`
- `docs/PHASE153_OLLAMA_NATIVE_STREAMING.md`
- `docs/PHASE155_GENERATION_CANCELLATION.md`
- `docs/PHASE156_DURABLE_GENERATION_RECOVERY.md`
- `docs/PHASE157_POSTGRES_CONVERSATION_STORAGE.md`
- `docs/PHASE158_APPLICATION_RUNTIME_WIRING.md`
- `docs/PHASE159_AUTHENTICATED_WEB_CHAT.md`
- `docs/PHASE160_AUTHENTICATED_DEVICE_INFERENCE_API.md`
- `docs/PHASE160_PROVIDER_STATUS.md`
- `docs/PHASE161_PROVIDER_SWITCHING.md`
- `docs/PHASE161_SUPERVISED_LOCAL_INFERENCE_WORKER.md`
- `docs/PHASE162_INCOME_OPERATIONS_PLATFORM.md`
- `docs/PHASE163_INCOME_OPPORTUNITY_PIPELINE.md`
- `docs/PHASE164_AUTHENTICATED_INCOME_OPPORTUNITY_API.md`
- `docs/PHASE165_READ_ONLY_INCOME_DISCOVERY.md`
- `docs/PHASE166_AUTHENTICATED_MCP_TRANSPORT.md`
- `docs/PHASE167_OAUTH21_PKCE_PRIMITIVES.md`
- `docs/PHASE168_MCP_OAUTH_METADATA_VALIDATION.md`
- `docs/PHASE169_DURABLE_OAUTH_TRANSACTION_STORE.md`
- `docs/PHASE170_PINNED_OAUTH_HTTP_TRANSPORT.md`
- `docs/PHASE171_OAUTH_TOKEN_RESPONSE_VALIDATION.md`
- `docs/PHASE172_ENCRYPTED_OAUTH_CREDENTIAL_VAULT.md`
- `docs/PHASE173_AES_GCM_CREDENTIAL_CIPHER.md`
- `docs/PHASE174_OS_BACKED_OAUTH_KEY_PROVIDER.md`
- `docs/PHASE175_OAUTH_KEY_VAULT_RUNTIME_WIRING.md`
- `docs/PHASE176_OAUTH_AUTHORIZATION_EXCHANGE.md`
- `docs/PHASE177_OAUTH_REFRESH_LIFECYCLE.md`
- `docs/PHASE178_MCP_PINNED_HTTP_TRANSPORT.md`
- `docs/PHASE179_OAUTH_PROVIDER_IDENTITY.md`
- `docs/PHASE180_OAUTH_REVOCATION_DISCONNECT.md`
- `docs/PHASE181_MCP_STREAMABLE_HTTP_SSE.md`
- `docs/PHASE182_OAUTH_RESPONSE_ISSUER_VALIDATION.md`
- `docs/PHASE183_OIDC_ID_TOKEN_VERIFICATION.md`
- `docs/PHASE184_OIDC_AUTHORIZATION_FLOW_INTEGRATION.md`
- `docs/PHASE185_OIDC_DISCOVERY_JWKS_METADATA.md`
- `docs/PHASE186_OIDC_JWKS_CACHE_ROTATION.md`
- `docs/PHASE187_OAUTH_MCP_RUNTIME_CONNECTION.md`
- `docs/PHASE188_OAUTH_CONNECTION_MANAGEMENT.md`
- `docs/PHASE189_AUTHENTICATED_OAUTH_AUTHORIZATION.md`
- `docs/PHASE190_MCP_OAUTH_PROVIDER_BOOTSTRAP.md`
- `docs/PHASE191_PREPARED_OAUTH_PROVIDER_REGISTRY.md`
- `docs/PHASE191_UPWORK_OFFICIAL_MCP_READINESS.md`
- `docs/PHASE192_PREPARED_OAUTH_RUNTIME_WIRING.md`
- `docs/PHASE193_OWNER_SCOPED_MCP_TOOL_DISCOVERY.md`
- `docs/PHASE194_TRUSTED_MCP_TOOL_POLICY.md`
- `docs/PHASE195_DURABLE_MCP_TOOL_POLICY_STORE.md`
- `docs/PHASE196_MCP_EXECUTION_AUDIT.md`
- `docs/PHASE197_MCP_APPLICATION_RUNTIME.md`
- `docs/PHASE198_AUTHENTICATED_MCP_MANAGEMENT_READS.md`
- `docs/PHASE199_AUDITED_MCP_POLICY_CONTROLS.md`
- `docs/PHASE200_LOCAL_NETWORK_DEVICE_CONTROL.md`
- `docs/PHASE205_SHARED_CONVERSATION_RUNTIME.md`
- `docs/PHASE206_PRIVATE_SQLITE_CONVERSATION_STORAGE.md`

### Next audit execution

1. Fetch historical issues, PRs and commits for Phase 154 and each duplicate serial.
2. For Phases 162–206, verify the documented code paths, acceptance tests, exact-head workflow results and dependencies. Preserve blockers and incomplete scope.
3. Classify every gap serial from historical evidence; keep unsupported entries `unknown`.
4. Update this ledger as each evidence-backed audit batch is completed.
5. Keep production readiness separate from phase numbering: a documented feature can remain experimental, disabled, or unintegrated.


## Repository inventory refresh — 2027-01-01

This refresh is based on the recursive Git tree for the then-current `main`
commit `e3abe339e4d63079777dbdfdb260b07a01873118` (tree response reported
`truncated=false`). It updates document inventory only; it does not certify
implementation or acceptance.

### Newly documented serials after the 2026-11-02 baseline

The tree contains the following additional phase documents:

| Serial | Documents | Disposition |
|---:|---|---|
| 162–164 | Shared provider control plane; income operations platform; authenticated income opportunity API | Documented; acceptance audit pending. Issue #495 is still open; do not treat the document as proof of multi-worker consistency. |
| 165–170 | Read-only income discovery; authenticated MCP transport; OAuth 2.1 PKCE; MCP OAuth metadata validation; durable OAuth transaction store; pinned OAuth HTTP transport | Documented; acceptance audit pending. |
| 171–180 | OAuth token response validation; encrypted credential vault; AES-GCM credential cipher; OS-backed key provider; OAuth key-vault runtime wiring; authorization exchange; refresh lifecycle; pinned MCP HTTP transport; provider identity; revocation/disconnect | Documented; acceptance audit pending. |
| 181–190 | MCP streamable HTTP/SSE; OAuth issuer validation; OIDC ID-token verification; authorization flow integration; discovery/JWKS metadata; JWKS cache rotation; MCP OAuth runtime connection; connection management; authenticated OAuth authorization; provider bootstrap | Documented; acceptance audit pending. |
| 191–200 | Prepared OAuth provider registry; Upwork MCP readiness; prepared OAuth runtime wiring; owner-scoped tool discovery; trusted tool policy; durable tool policy store; execution audit; MCP application runtime; authenticated management reads; audited policy controls; local-network device control | Documented; acceptance audit pending. Note that serial 191 has two documents and requires a scope relationship entry. |
| 205–206 | Shared conversation runtime; private SQLite conversation storage | Documented; acceptance audit pending. |

The recursive tree currently contains 124 phase-named Markdown documents. The
inventory includes duplicate serials 62, 160, 161 and 191; these must be
classified by scope relationship, not counted as separate serial completions.
Phase 62's two documents explicitly describe complementary discovery-policy
and operational-contract material for one capability, so the duplicate is
explained rather than an unresolved competing delivery. The same scope check is
still required for 160, 161 and 191.

### Phase 154 and sequencing

No `docs/PHASE154_*.md` document exists in this tree. The original Phase 154
scope remains unknown; do not invent it from adjacent phase titles. Recover it
from commit/PR/issue history or explicitly reserve it with owner-approved
rationale. Later numbered documents do not imply Phase 154 is complete.

The old statement that Phase 162 has only an issue and is not implemented is
stale: phase documents 162 onward now exist. This does **not** establish that
Phase 162's shared multi-worker control plane is implemented or accepted.
Issue #495 remains the authoritative open acceptance track until code, tests,
and operational evidence are checked.

### Current audit limits

- The 124-document tree inventory is complete for the returned non-truncated
  Git tree, but it is not a complete history of all phase work in commits,
  closed PRs, issues, releases, or external operational evidence.
- A document's existence is not implementation evidence. Each serial still
  requires source/test/CI/dependency review before status can change to
  `complete`.
- Open PR search returned a first page of 100 results in this refresh. It is
  not a complete PR inventory and no PR is approved for bulk merge from this
  search alone.
- The next audit should reconcile duplicate serials 160, 161 and 191, map
  issues/PRs to the newer 162–206 documents, and recover Phase 154 from full
  history. Keep the inference-admission blocker (#576) and Phase 137
  rootless-Podman acceptance (#331) open until their independent gates pass.

## Change log

- 2027-01-01: Refreshed phase-document inventory against the recursive main
  tree at `e3abe339e4d63079777dbdfdb260b07a01873118`; recorded 162–200 and
  205–206 documentation, clarified Phase 62's complementary documents, and
  retained Phase 154 as unknown. No completion status was inferred.


## Exact-main inventory recheck — 2027-01-01 (`d4e1aec795633d96272d9dc26675b382944254c2`)

A fresh recursive Git tree query against the current canonical `main` returned `truncated=false`. The current snapshot contains **123 phase-named Markdown files** across **119 distinct serials**, from Phase 8 through Phase 206. This supersedes the prior inventory as the current-main snapshot; the earlier 124-file count remains historical for its cited commit.

Duplicate serials in the current tree:
- 62: docs/PHASE62_HUGGINGFACE_DISCOVERY.md, docs/PHASE62_HUGGINGFACE_MODEL_DISCOVERY.md
- 160: docs/PHASE160_AUTHENTICATED_DEVICE_INFERENCE_API.md, docs/PHASE160_PROVIDER_STATUS.md
- 161: docs/PHASE161_PROVIDER_SWITCHING.md, docs/PHASE161_SUPERVISED_LOCAL_INFERENCE_WORKER.md
- 191: docs/PHASE191_PREPARED_OAUTH_PROVIDER_REGISTRY.md, docs/PHASE191_UPWORK_OFFICIAL_MCP_READINESS.md

Serials with no matching phase-named document in the observed 1–206 range: 1–7, 9–45, 52, 61, 72, 94–99, 101–120, 122–123, 133–135, 137, 139–140, 144, 154, 201–204.

This is a filename inventory only. It does not establish implementation, integration, test, CI, deployment or production acceptance. In particular:
- Phase 154 remains undocumented and its intended scope remains unknown; no scope is inferred.
- Duplicate serials 160, 161 and 191 represent distinct named subtracks requiring an explicit governance relationship; Phase 62 remains complementary policy/operational documentation.
- The open Phase 162 shared provider control-plane issue (#495) is not completed merely because Phase 162–206 documents exist.
- Current main's lightweight `main.py` dispatcher remains the canonical entry point; application composition belongs in domain/runtime modules.

The current exact-main push CI query returned 17 workflows, all queued at inspection time. No exact-head passing result is claimed. The open-PR search returned only its first 100 results; it is not an exhaustive PR/branch history audit.

