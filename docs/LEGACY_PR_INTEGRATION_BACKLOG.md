# Legacy PR integration backlog

## Mainline audit update — 2027-01-01

**Verified main HEAD:** `bd5eb091bcb1999111f23d01b691317c4b1d7947`.

- PR #1580 (desktop shared specialist worker) remains draft and is stacked on `integration/provider-health-hosted-control-plane`; its head is not based on main and GitHub reports conflicts. Keep the shared `TaskRuntime`/owner-scoped design for selective recovery, but do not merge the stack before provider-health/runtime dependencies and desktop auth/cancellation/ownership tests are reconciled.
- PR #1614 (OpenAI SDK optional image/vision dependency bump) is conflict-free, but its exact head has 87 check-runs: 54 success, 25 failure, 7 cancelled and 1 skipped. The dependency bump is not merge-ready until the failed Windows/Linux full-suite checks are understood and optional image/vision adapter compatibility is demonstrated.
- PR #1429 (recurring schedules) remains open with merge conflicts. Its large branch has not been proven fully superseded; compare remaining unique behavior and tests file-by-file before closing or porting. Do not merge wholesale.
- Main's exact-head Actions snapshot returned 53 queued checks when queried. No test pass is claimed from that snapshot.
- The current main entry point remains a lightweight lazy dispatcher. Keep application composition and business logic in modular runtime packages.
- No new PR was created, no branch was merged, and no production-readiness claim is made. PR comments record the three reviews above.


## Selective security recovery — PR #1427 gate-first host preflight

On 23 December 2026, selectively recovered the security-relevant portion of draft PR #1427 directly onto `main`:

- `core/gate_first_sandbox_executor.py` now invokes operator-owned host preflight at the `execute()` boundary, after task/spec/policy validation and before private execution state or Docker access.
- The report must be an exact built-in dictionary with an exact key set; all evidence flags must be literal `True`, and UID/binary/socket fields must have exact expected types and values. This rejects truthy integers (for example `1 == True`) and unrecognized/omitted fields.
- `tests/test_gate_first_sandbox_executor.py` now includes missing-preflight, incomplete-report and integer-as-boolean regression cases; existing valid execution test setup supplies an explicit test preflight.
- `docs/ISOLATED_EXECUTION_THREAT_MODEL.md` records the new invocation-order boundary and explicitly says this is not independent cryptographic attestation or proof of production sandbox isolation.

PR #1427's branch remains open and divergent (7 commits ahead / 1,002 behind at review time); this is a selective port, not a merge. The PR's additional `core/sandbox_executor.py` data-contract file was not ported because current main already has that module and its contract needs separate comparison. Exact-head Actions runs for the resulting code head were queued/pending when checked; no local tests were run and no pass is claimed. No PR created, merged, closed or retargeted; no branch deleted.


## Selective review — PRs #1610–#1611 classified cloud inference

- PR #1610 adds request-bound classification/consent routing in `providers/hybrid.py`, a consent ledger and routing policy. PR #1611 threads a trusted authorization gateway, authenticated principal and policy revision through the provider factory, provider switching, local Brain and Yuki application composition.
- These are not independent patches: the inspected #1610 code imports `core.authorization.AuthorizationRequest`, `AuthorizationPolicy`, `Principal` and `core.authorization_gateway.AuthorizationGateway`; those modules are absent from current main. The consent store and routing policy are also absent. PR #1611 depends on that missing base and does not provide the complete host-owned grant/audit lifecycle itself.
- Both drafts are stacked on the divergent conversation-erasure/knowledge branch lineage. #1611 is based on #1610; neither is a direct-main integration candidate. Do not cherry-pick the provider changes without the trusted identity, policy revision, consent persistence, audited gateway, revocation and request-bound approval dependencies.
- Current main's provider factory explicitly keeps hybrid inference local and states that cloud dispatch remains disabled until trusted execution-bound consent is enforced at the provider boundary. Preserve this fail-closed behavior. A task allowlist or boolean consent flag must never be treated as authorization.
- **Decision:** retain #1610–#1611 as a coherent future integration candidate; do not merge or partially enable cloud routing. First recover and review the authorization gateway/identity/audit foundation as a complete dependency set, then add end-to-end request-bound consent and revocation tests across initial provider creation and provider switching. No PR state or branch was changed.

## Selective review — PR #1595 owner preference learning

A focused comparison of PR #1595 (`learning/preference-feedback-clean`) against canonical main confirms that its principal feature is already present and, in several areas, main has moved beyond the PR's implementation:

- Main already contains `learning/preference_store.py`, `learning/service.py`, authenticated `api/learning.py` routes for explicit preference feedback and aggregate summaries, and the learning service is composed by `api/launcher.py` and `api/runtime.py`.
- Main's `OwnerLearningService` already exposes pairwise preference recording, aggregate summaries, and advisory strategy recommendations. Recommendations explicitly do not auto-apply and do not change model weights.
- Main's consent store has schema-v2 `consent_epoch` support, and task outcome reconciliation uses consent-generation checks. The PR branch's consent schema is still v1 in the inspected file and its experience-store read path is less hardened than main's descriptor-based bounded read.
- Main's canonical CLI already exposes consent status/enable/disable and bounded reconciliation. The PR's additional CLI commands and workflow/tests must be compared individually; do not copy the entire 41-file/186-commit stack to recover those surfaces.
- The PR is open/draft and its branch compares as 1,554 commits ahead / 933 behind current main with a merge base far behind. This is a stacked historical lineage, not a safe merge candidate.

**Decision:** treat the core preference-learning capability as already integrated; do not merge or wholesale port PR #1595. Any follow-up should be limited to a demonstrated missing CLI surface or regression test after checking current main, and must preserve consent epochs, lifecycle serialization, authenticated owner derivation, bounded structured-only data, and no automatic model-weight updates. No PR state or branch was changed.

## Mainline reconciliation update — 2026-12-23 (latest exact-head refresh)

**Verified canonical main HEAD:** `6967475adccdd61985be597f950725b1b9e500e4`.

- Exact-head push workflow snapshot: 17 runs observed; 14 completed successfully, 2 remained pending (Yuki quality gates and durable workflow store tests), and 1 remained in progress (native desktop packages). No completed failure was reported in this snapshot. This is not a full-suite pass or production sign-off.
- The native desktop workflow had Windows dependency installation in progress; Ubuntu had passed dependency consistency and was building the unsigned package. Platform smoke tests, SBOM/checksum generation and artifact upload had not yet completed.
- The exact-head quality-gate and durable-workflow runs had not exposed jobs when queried. Recheck their run states before making any release decision.
- `main.py` was fetched from canonical main and remains a small, import-safe, lazy dispatcher for terminal, desktop, web and CLI surfaces. Keep business logic and service lifecycle in modular runtime modules.
- The open-PR API returned its first 100 results (all drafts in that page); this is not an exhaustive PR inventory. The branch search returned 100 integration branches and a continuation cursor; it is not an exhaustive branch audit.
- Open PRs #1610–#1611 remain stacked on the conversation-erasure/cloud-consent lineage, not directly on main. Review their full dependency chains and compare each capability against current main before selectively porting. No branch was merged or deleted.
- Issue #576 remains open. Current main still needs a durable reservation/job saga with dual fencing, dual lease renewal, restart reconciliation and late-result rejection before reservation-backed dispatch can be enabled. Preserve no-replay semantics and do not claim cross-database atomicity.
- No PR was created, merged, closed or retargeted; no branch was deleted. No local test execution is claimed.

**Next integration gate:** recheck exact-head quality and desktop workflows; then recover one coherent high-risk vertical slice (reservation saga, trusted cloud-consent host composition, or owner-erasure lifecycle) with migration, fail-closed behavior and crash/race/restart tests. Keep release blocked until exact-head quality gates and all supported platform acceptance checks pass.

## Mainline reconciliation update — 2026-12-23

**Verified main HEAD:** `00749beff752f74d480522bd1719005996609489` (2026-12-23). This update records a selective review; it is not a claim that every historical PR or branch has been audited.

- Exact-head push workflows: 17 observed; 15 succeeded, 0 failed, 1 remained in progress, and 1 remained pending. Native desktop packages had a successful Ubuntu job while the Windows job was still running. The Yuki quality-gates run was pending and had not exposed jobs. Do not treat this as a full-green release.
- The open-PR search returned its 100-result cap. Branch discovery has inspected three pages (300 branch names) and still returned a continuation cursor. Neither inventory is exhaustive.
- PR #1519 is not a safe merge candidate. Its base branch is 289 commits ahead / 834 behind current main, and its 9-commit patch is stacked on that divergent base. Main already injects `ApprovedSkillRuntime` into `YukiCoreAgent`, requires persistent review for managed skills plus fresh argument-bound invocation approval, and has dedicated regression coverage in `tests/test_persistent_skill_review_boundary.py`. Re-review the exact diff for any genuinely missing test, but do not duplicate the already-present execution boundary or merge the stack wholesale.
- PR #1541 is also stacked on a divergent base (436 ahead / 834 behind main). Its 12-commit patch introduces the durable specialist-tool audit ledger and wires it through a manifest-authorized read gateway. Current main has the authorized read-tool adapter, but not the manifest-authorized gateway file on which this PR depends. Porting only the ledger would leave it disconnected; recover this as a coherent, selectively rebased integration after the gateway and host-owned audit-store lifecycle are reviewed.
- PR #1088 remains a design reference for the reservation saga, not a merge candidate. Preserve mainline encrypted payload/journal semantics and require exact owner/device/job/reservation/fence binding, dual lease renewal, reconciliation, compensation and crash/race/restart evidence before reservation-backed dispatch.
- PR #1593 appears superseded by main: `intelligence/status.py`, `intelligence/benchmark_catalog.py`, their focused tests, and the `python main.py intelligence status|benchmarks` CLI dispatch are already present. The mainline implementation explicitly reports unassessed dimensions and makes no AGI/ASI claim. Do not duplicate or merge this stacked draft; compare only for genuinely missing tests or documentation.
- Remaining current draft capability clusters include consent-gated learning (#1595), owner erasure/conversation lifecycle (#1597–#1608), and trusted cloud-consent composition (#1610–#1611). Review each against current main and its full dependency chain before selective recovery; do not infer readiness from a mergeable flag.
- `main.py` was rechecked and remains the lightweight lazy dispatcher for terminal, desktop, web and CLI. Keep domain logic in modular runtime/service modules.
- No PR was created, merged or closed; no branch was deleted; no local test execution is claimed.

**Next integration gate:** finish one coherent, testable vertical slice at a time. Highest-risk active integration remains the inference reservation saga; specialist audit must be rebased together with its manifest-authorized gateway and explicit host lifecycle. Keep release status blocked until exact-head quality gates and platform packaging complete.

**Audit snapshot:** 2026-12-13  
**Purpose:** Preserve the existing Yuki capability backlog, identify dependency order, and prevent duplicate implementations while the local MVP is integrated through `main.py`.

This is a review of the currently visible open-PR backlog and selected older PR chains. GitHub search returns at most 100 results per query; this document records the major capability clusters reviewed, not a claim that every historical PR has been exhaustively code-reviewed.

## Mainline reconciliation update — 2026-12-22

**Verified main head:** `db79ebb1ac5d6e50eb01b9d936236a784cbf63df`. This is a new audit snapshot, not a claim that all branches have been code-reviewed.

- The current canonical launcher is `main.py`, a small standard-library dispatcher. Keep it as the single command entrypoint while composing features in modular runtimes; do not move application logic into it.
- The current mainline inference store has chunked authenticated encryption, key IDs, owner/job/field-bound AAD, transactional plaintext migration, and strict OS-keyring runtime construction. The production web launcher uses that encrypted factory.
- The current web runtime still constructs `InferenceJobService` without a reservation-service binding. The local inference worker performs bounded synchronous provider calls and renews only the job lease contract; it has no reservation-aware heartbeat. Resource reservations and inference jobs therefore do not yet share a durable lifecycle.
- PR #1088 (`fix/inference-cancel-releases-reservation-20261121`) is 289 commits ahead / 629 behind main at its current head, with merge base `e808d18b16eef1ce6c6f60233c407a79cb369e36`. Its inference-jobs file lacks the encrypted payload integration on main. Do not merge or copy the file wholesale. Selectively port the operation journal, reserve/bind idempotency, cancellation/completion reconciliation, device-revocation journal and race tests while retaining mainline encryption.
- PR #1087 is also on a divergent historical base. Treat its reservation binding as an invariant source, not a merge candidate.
- PR #1591's production-release and broad runtime lineage is heavily divergent (1374 ahead / 522 behind main in the comparison checked on this date); do not merge its entire stack. Its conservative release-gate idea has already been selectively recovered in main.
- PR #1592 remains a candidate for selective skill-proposal lifecycle recovery. Main already enforces persistent manifest-digest approval, trusted-instance identity, one-shot invocation approval and review rechecks. Do not replace the current runtime with the historical branch wholesale.
- PR #1519's historical branch includes many capabilities already represented in main; the active persistent review boundary has dedicated tests in `tests/test_persistent_skill_review_boundary.py`.
- PR #1492's 100 specialist profiles are a bounded routing catalog, not 100 permanently running autonomous agents. Main's launcher remains modular and canonical.
- Exact-head Actions for this main commit: 16 successful workflows, 0 completed failures, and 1 pending quality-gates workflow. This is not a complete quality-gate pass.
- Branch page 1 was re-inventoried, but this is not a diff audit of every branch. Keep branch merges and deletions review-gated.
- No PR was created, merged or closed in this reconciliation pass.

**Next integration gate:** implement a durable reservation-operation journal in the encrypted inference mainline; bind claim/renew/complete/cancel/revoke to both job and reservation fencing; provide bounded worker heartbeat and late-result rejection; add restart/race/crash tests; then verify all runtime entrypoints and exact-head CI.

## Latest recovery update — 2026-12-14

- Active working branch: `integration/approval-bound-sandbox-execution-foundation`, PR #1585, stacked on PR #1584 / #1583 and the digest-bound sandbox evidence branch. Keep the chain bottom-up; do not merge the top PR independently.
- Canonical `main.py` on this branch is intentionally a small, import-safe dispatcher: explicit commands go to `yuki_cli.run_cli`; no-argument startup goes to `integrated_terminal.main`. Web startup is a CLI surface routed through `api.launcher`; do not move business logic into `main.py`.
- This recovery pass added the missing `api/request_body.py` bounded ASGI JSON parser. It rejects oversized bodies, invalid UTF-8, duplicate keys, non-object JSON, non-standard constants and client disconnects. Dedicated regression tests are in `tests/test_request_body.py`.
- Corrected test assumptions that violated owner-scoped task-event authorization and the tuple return contract of provider-health snapshots. The sandbox API runtime composition test now stubs Docker's rootless diagnostic response instead of executing the Python interpreter as if it were Docker.
- Added declared dependency installation to the hosted-specialist and durable-event-inbox CI workflows; their API launcher tests import `core.config`, which requires the declared PyYAML dependency.
- Exact-head CI at `f1f499e9938fed8886178ef555a60f67e95f5203` is in progress. Hosted specialist control plane (including API runtime and strict request-body parser tests), durable workflow store, bounded result validation, Linux sandbox diagnostics, dependency audit, manifest catalog, approved specialist activation, and execution-evidence staging have passed. Remaining cross-platform worker/task/security suites and the full quality gate are still pending; do not treat partial green jobs as release sign-off.
- Older capability recovery remains broader than the sandbox stack: #1490–#1499 contain shared provider/application runtime, 100 specialist profiles, Brain planning/idempotency, consent-gated memory, and local MVP/release documentation. #1502–#1527 add provider health, approved/quarantined skills, skill invocation audit, persistent owner memory, bounded agent contracts and strict provider readiness. #1528–#1555 add planner wiring, private SQLite, durable owner event inbox, manifest authorization, specialist tool audit, operations console and hosted control plane. #1556–#1585 add digest-bound sandbox evidence, activation-gated workers, desktop shared task runtime, bounded results, event inbox composition, canonical launcher integration and approval-bound sandbox execution.
- Historical #970/#973/#975 are being selectively ported through #1585. Preserve their exact-task approval, owner-scoped submission, idempotency, dedicated worker and unknown-outcome semantics; do not restore old host execution shortcuts.
- Production status remains **NOT READY**. The sandbox stays opt-in and disabled by default. No merge, production deployment, real rootless-host isolation claim, or full historical-PR audit is implied by these commits. Remaining work includes exact-head full-suite success, Windows SQLite handle cleanup, cross-surface task/runtime parity, trusted sandbox isolation evidence, backup/restore and migration drills, deployment hardening, security review and fresh-install acceptance.

## Latest integration progress — 2026-12-13

## Active integration lineage — 13 December 2026

- Use PR #1555 (`integration/web-specialist-control-plane`) as the active hosted-control-plane base. It is a descendant of PR #1498's shared Yuki application runtime and carries the 100-profile catalog, authenticated web control plane, manifest governance, audit, and supervised worker foundations.
- Merge dependency order for this lineage is #1495 → #1498 → #1551 → #1552 → #1553 → #1554 → #1555 → #1578. At this audit, #1552 and #1554 report merge conflicts/need branch reconciliation; resolve those parent PRs before attempting to merge the top of the stack.
- PR #1578 is the provider-health integration branch stacked on #1555. It preserves the host activation registry while adding provider-specific live probes and outcome telemetry; it must not be replaced wholesale with older specialist-worker files that remove activation enforcement.
- Desktop specialist routing and session-bound task authorization are included in the provider-health recovery branch. PR #1580 now composes the desktop worker over the same `TaskRuntime` and `tasks.sqlite3` store as approvals and task lists, adds an explicit bounded UI-triggered cycle, and scopes task reads/claims/recovery to the authenticated owner. Exact-head CI remains pending; do not mark parity complete until workflows pass and CLI/API composition is verified.
- PR #1572 was closed as a duplicate and its branch is not the release integration base. Do not stack new work on that closed lineage.


- Historical integration head in the earlier review: f69e4b0ba837cf906d586287e5121c43a4f67cf9 (PR #1498, 120 commits, 57 changed files; base cli/brain-command-surface). The active hosted-control-plane lineage is PR #1555 (`integration/web-specialist-control-plane`), which descends from the shared application runtime in #1498.
- main.py remains the stdlib-only canonical lazy launcher. Explicit commands dispatch through yuki_cli.py; no-argument startup enters integrated_terminal.py. Keep application composition and business logic outside the launcher.
- The shared application runtime enforces the same 1–10 Brain step bound as the local Brain planner. The local worker runtime registers 100 specialist profiles across four bounded handler families; these are routing profiles, not 100 always-running processes.
- Skill operations now include static AST scan, metadata-only JSON manifest discovery, exact-manifest-digest approval/revocation, persisted approval listing, and an approval-drift audit. The new skills approvals audit classifies current, stale, missing, and revoked manifests. Manifest approval remains metadata-only: it does not import, trust, register, or execute external Python.
- The older #286–#298 guarded invocation chain remains a source of capabilities to reconcile. Its historical name-only approval behavior must not be restored; retain the current argument-bound one-shot approval boundary and exact registered-object checks.
- Request-scoped execution context from #1376 is now carried out-of-band from the authenticated conversation API through ConversationService, AgentExecutionLoop, StructuredToolProtocol, and GuardedToolRuntime. Context-aware handlers receive the authenticated actor, bearer session token (excluded from repr), and request ID; handlers still must revalidate the live session and resource grants. Existing non-context-aware tools retain their legacy call contract; protected handlers must deny in __call__ and implement invoke_with_context.
- The #1376 Knowledge Core storage/read foundation is now selectively ported: schema v4 and migrations, authorization tables/repository, transactional generation staging/activation/reclamation, bounded lexical retrieval, POSIX source verification, host dependency composition, and a protected knowledge.search adapter. The POSIX reader rejects non-canonical paths, symlinks, hard links, traversal, and oversized reads with before/after authorization. GuardedToolRuntime now supports explicit context-required versus legacy tool classification; protected handlers cannot run without an out-of-band ToolExecutionContext. These components are implemented but not yet enabled in the default Yuki application runtime: the host must still supply private DB lifecycle, live auth, workspace selection/root mapping, trusted mount topology, and a version-pinned parser verifier. Knowledge Core #1376 remains stacked on #1355; the #1355 base divergence still blocks wholesale merge.
- At the earlier f69e4b0 code head, dependency manifest audit and full Yuki quality gates were queued; the new Knowledge Core and context-required tool tests had not produced exact-head results. Earlier successful workflow subsets do not substitute for validation of that head.
- Current recovery PR #1578 is stacked on active PR #1555 and ports provider health into the shared local Brain runtime: provider-manager-following adapters, bounded live probes for OpenAI-compatible and Ollama providers, exact provider attribution, failed-probe outcome accounting, and deterministic SQLite closure. It also restores the session-bound desktop task permission helper.
- Desktop planning now registers the 100 specialist profiles and applies the shared deterministic intent resolver. Desktop still owns a separate task database and has no desktop worker-cycle button; CLI/desktop task-store and worker-lifecycle parity remain incomplete.
- The #1572 side branch was closed as a duplicate; do not use it as the integration base. The older #1565/#1567/#1571 branches overlap with the active stack and must be reconciled rather than merged independently.
- Exact-head GitHub Actions for the current recovery branch must pass before merge. No merge or production-readiness claim is authorized by this snapshot.

This is a selective metadata and patch review of named capability families, not a claim that every historical PR has been exhaustively code-reviewed or that the MVP release gates have passed.

## Production-readiness gate (release blocking)

Yuki must not be called production-ready until each gate below has implementation evidence and a passing automated or operational check. A feature catalog entry is not evidence.

| Gate | Required evidence | Current assessment |
|---|---|---|
| Canonical startup | Import-safe main.py; all supported surfaces dispatch through it; startup/shutdown tests | Launcher contract exists; full surface coverage still needs verification |
| Provider lifecycle | Secret-safe configuration, live health checks, timeouts, retry policy, circuit breaking, deterministic close | Setup/readiness exists; health-aware routing and operational validation remain |
| Skills and tools | Trusted registration, argument-bound authorization, sandbox/isolation for untrusted code, immutable audit, revocation | Partial; external skill execution must remain disabled until isolation and dispatch are complete |
| Brain and workers | Durable claims, idempotency, lease fencing, bounded JSON results, crash recovery, explicit approvals | Several foundations exist; end-to-end operational proof remains |
| Knowledge and memory | Owner/workspace isolation, source verification, consent enforcement, deletion/retention behavior | Consent-aware memory foundation exists; Knowledge Core integration remains |
| API and identity | Authentication, authorization, CSRF protection, session expiry, rate limits, secure defaults | Historical PRs contain partial work; integrated deployment review required |
| Data durability | Schema migrations, atomic writes, backup/restore, corruption handling, file permissions | Partial local stores; migration and restore drills required |
| Observability | Structured redacted logs, metrics, traces, health/readiness endpoints, incident diagnostics | Several telemetry components exist; unified operations remain |
| Supply chain | Pinned dependencies, vulnerability scanning, SBOM, reproducible build, signed release artifacts | Dependency audit exists; full release pipeline remains |
| Deployment | Supported OS/runtime matrix, service supervision, secrets injection, rollback, upgrade path | Not yet demonstrated end-to-end |
| Quality gates | Full unit, integration, security, cross-platform, and smoke suites on exact release commit | Not passed as a complete release gate |
| Product acceptance | Fresh-install onboarding and real end-to-end workflows using configured providers | Not yet signed off |

## Next dependency-aware recovery batches

1. Skill lifecycle: reconcile #286–#298 with current registry, guarded runtime, and approval wiring. Implement trusted built-in invocation first; keep external Python quarantined until OS-level isolation is available.
2. Knowledge Core: compare #1355 and #1376 file-by-file; port the minimum secure retrieval/source-verification primitives with request-owner binding and tests. Do not merge the 589-commit divergent base as a unit.
3. Provider resilience: review #1437 against the current provider factory/runtime. Add bounded health telemetry and fail-closed circuit state without allowing stale health to authorize requests.
4. Worker governance: recover versioned manifests and bounded result validation from #1440–#1472 only after task identity, claim fencing, and execution evidence contracts are verified.
5. Consent-aware learning: recover #1380/#1381 only after conversation/task outcome sources are explicit and local-learning consent remains separate from model-training consent.
6. Release engineering: complete cross-platform install, migration/restore, security, observability, and clean-machine smoke tests before changing PR #1498 from draft.

## Repository-wide PR metadata sweep

A paginated GitHub PR metadata sweep retrieved 1,460 PR records numbered 1–1,500 (40 numbers were absent from the API result). Snapshot counts:

| PR state | Count |
|---|---:|
| Open | 1,031 |
| Open drafts | 700 |
| Open non-drafts | 331 |
| Closed without merge | 141 |
| Merged | 288 |

This is a metadata inventory, not a source-code audit of all 1,460 PRs. Many open PRs are dependency updates, experiments, or branches stacked on other unmerged PRs. The counts must not be interpreted as 1,031 independently usable features.

Additional older feature families surfaced in the sweep and should be included in recovery planning:

- #128–146: durable skill execution approvals, strict skill result contracts, runtime environment guards, performance/token telemetry, side-effect inventory, and explicit CLI confirmation.
- #160–172: telemetry efficiency, non-blocking GPU metrics, safe self-improvement staging and integrity checks, honest capability/permission catalog, provider failover and routing diagnostics.
- #180–182: real provider wiring and authenticated ChatGPT MCP bridge hardening.
- #264: ASGI authentication and CSRF integration.
- #326 and #337: instance-bound skill approvals and atomic local JSON persistence.
- #486–487: native Anthropic Messages streaming and authenticated conversation cancellation.
- #519 and #545: approved skill-container request contract and quarantined external skill catalog.
- #808: trusted portable bootstrap.
- #1027 and #1040: wake-phrase training pipeline and opt-in read-only desktop security dashboard.
- #1200–1207: paired-device inference publication authorization, policy revision enforcement, durable authorization audit, independent audit anchors, and production readiness gating.

Before integrating any of these, inspect the PR's exact head, base dependency, changed files, test evidence, and overlap with code already present on the #1498 integration branch. Prefer extracting narrowly scoped changes over merging long dependent stacks.

## Integration rules

1. Keep `main.py` as the only canonical launcher. It remains a stdlib-only lazy dispatcher into `yuki_cli.py` and the integrated terminal.
2. Compose services in application runtimes; do not put business logic, provider initialization, or every subsystem import into `main.py`.
3. Reuse existing stores, authorization contracts, approval sessions, and execution loops. Do not duplicate them to make a feature appear integrated.
4. Keep optional surfaces (desktop, web, voice, scheduler, training, remote workers) opt-in and separately owned.
5. A PR being open or mergeable is not proof of passing CI. Resolve dependencies and review exact-head checks before merge.
6. Catalog entries, capability manifests, or skill files are not proof of executable/validated capability. Require explicit registration, policy, tests, and evidence.

## Current MVP integration stack

| PR | Capability | Snapshot / dependency |
|---|---|---|
| [#1476](https://github.com/trivenico/Yuki/pull/1476) | Canonical `main.py` launcher | Base of launcher work; verify its dependency chain before merge. |
| [#1477](https://github.com/trivenico/Yuki/pull/1477) | Lightweight launcher and integrated terminal preservation | Keep lazy imports. |
| [#1478](https://github.com/trivenico/Yuki/pull/1478) | Web and desktop CLI surfaces | Optional surfaces, not eager startup. |
| [#1488](https://github.com/trivenico/Yuki/pull/1488) | Shared provider application runtime | Provider ownership/lifecycle foundation. |
| [#1489](https://github.com/trivenico/Yuki/pull/1489), [#1490](https://github.com/trivenico/Yuki/pull/1490) | Desktop and CLI shared provider runtime | Depend on #1488. |
| [#1480](https://github.com/trivenico/Yuki/pull/1480), [#1491](https://github.com/trivenico/Yuki/pull/1491) | Brain service and local Brain composition | Durable task/worker runtime; operator-driven only. |
| [#1493](https://github.com/trivenico/Yuki/pull/1493), [#1495](https://github.com/trivenico/Yuki/pull/1495) | Idempotent Brain planning and CLI | Planning is not task completion. |
| [#1492](https://github.com/trivenico/Yuki/pull/1492) | 100 bounded specialist profiles | Catalog and worker registration ported into #1498 branch; read-only CLI listing is included. |
| [#1499](https://github.com/trivenico/Yuki/pull/1499) | Intent-to-specialist routing | Deterministic intent routing ported into #1498 branch; original PR branch remains divergent and should not be merged separately. |
| [#1498](https://github.com/trivenico/Yuki/pull/1498) | Shared Brain + persistent chat runtime | Added `python main.py brain tasks list`; uses authorized redacted summaries. |
| [#1500](https://github.com/trivenico/Yuki/pull/1500) | Provider readiness diagnostics | Read-only doctor and explicit Hybrid setup ported into #1498; original PR quality gate was cancelled. |
| [#1494](https://github.com/trivenico/Yuki/pull/1494), [#1496](https://github.com/trivenico/Yuki/pull/1496), [#1497](https://github.com/trivenico/Yuki/pull/1497) | Launcher contract, quickstart, release gates | Contract tests and docs; do not claim production readiness until acceptance gates pass. |

## Older capability clusters that must not be lost

### 1. Skills, plugins, and guarded tool execution

Relevant PR chain:
- [#286–#298](https://github.com/trivenico/Yuki/pull/286) — safe skill discovery, trust-gated registration, scan/status commands, registry audits, guarded invocation, agent adapter, CLI tool adapter, and execution-path audit.
- [#545](https://github.com/trivenico/Yuki/pull/545) — quarantined external skill catalog.
- [#519](https://github.com/trivenico/Yuki/pull/519) — approved skill container request contract.
- [#618](https://github.com/trivenico/Yuki/pull/618), [#737](https://github.com/trivenico/Yuki/pull/737), [#739](https://github.com/trivenico/Yuki/pull/739), [#740](https://github.com/trivenico/Yuki/pull/740), [#742](https://github.com/trivenico/Yuki/pull/742) — durable skill approval, task-owner binding, trusted policy context, and per-claim fencing.
- [#807](https://github.com/trivenico/Yuki/pull/807) — consent-aware memory in authenticated conversations.

**Observed state:** The #286–#298 series is still open/draft and its PRs target `main`; most are non-mergeable against the current branch state. #545 is also open/draft. The AST-only candidate scanner from #286/#408 has now been ported into #1498 and exposed as `python main.py skills scan`. Treat the old chain as a source of implementation to reconcile, not a stack to merge blindly.

**Next integration:** Audit the current `core/plugin_loader.py`, skill registry, `GuardedToolRuntime`, approval/audit boundary, and the newer request-scoped execution context from #1376. Port one coherent skill lifecycle into the current runtime: discover -> quarantine/review -> register -> authorize -> invoke -> audit -> revoke. Static candidate scanning and registry-wiring audit are now available, but dynamic registration/invocation are not yet connected to the MVP CLI. Keep arbitrary external Python disabled by default.

### 2. Knowledge Core and secure workspace retrieval

Relevant PRs:
- [#1355](https://github.com/trivenico/Yuki/pull/1355) — unified runtime dependencies and CI baseline (prerequisite integration base).
- [#1376](https://github.com/trivenico/Yuki/pull/1376) — Knowledge Core SQLite generations, authorized lexical retrieval, POSIX source verification, and request-scoped tool context.
- [#1361](https://github.com/trivenico/Yuki/pull/1361), [#1362](https://github.com/trivenico/Yuki/pull/1362), [#1363](https://github.com/trivenico/Yuki/pull/1363), [#1365](https://github.com/trivenico/Yuki/pull/1365), [#1366](https://github.com/trivenico/Yuki/pull/1366), [#1369](https://github.com/trivenico/Yuki/pull/1369), [#1154](https://github.com/trivenico/Yuki/pull/1154), [#1170](https://github.com/trivenico/Yuki/pull/1170), [#1191](https://github.com/trivenico/Yuki/pull/1191) — bounded workspace search, identity-bearing readers, source contracts, and race/symlink/hard-link protections.

**Observed state:** #1376 is stacked on #1355 and compares cleanly as 63 commits ahead / 0 behind its dependency branch. However, #1355 itself compares against `main` as 589 commits ahead / 79 behind (`diverged`), so it is not a safe simple merge base and must be decomposed/reconciled before merge. The missing modules reported by #1429's broad test collection (`automation.agent_execution_spec`, `core.postgres_migrations`, and `core.proactive_awareness`) are present on the #1355 integration branch but absent from #1429's `main` base. Do not retarget #1429 to the entire #1355 branch without reviewing that large dependency delta.


**Next integration:** Once the dependency baseline is reconciled, expose Knowledge Search through the shared runtime using the request/session context and current workspace authorization. Do not enable broad filesystem access in the chat loop.

### 3. Specialist governance, provider health, and worker operations

Relevant PR families:
- [#1437–#1439](https://github.com/trivenico/Yuki/pull/1437) — provider health metrics/circuit breakers, fail-closed health-aware routing, owner notification preferences.
- [#1440–#1443](https://github.com/trivenico/Yuki/pull/1440) — immutable versioned manifests, authenticated catalog governance, activation/revocation enforcement.
- [#1444–#1456](https://github.com/trivenico/Yuki/pull/1444) — host-injected process manager, readiness/liveness, fleet lifecycle, audit, authenticated operations API/dashboard, activation console.
- [#1457–#1464](https://github.com/trivenico/Yuki/pull/1457) — manifest review/revocation console, unified operations overview, scoped authority, tool invocation audit, authenticated audit API/console, incidents and supervised operations.
- [#1430–#1436](https://github.com/trivenico/Yuki/pull/1430) — event inbox, workflow lifecycle, lease heartbeat, managed worker service, coding execution attempt reservation/reconciliation and owner-scoped coding tasks.
- [#1465–#1472](https://github.com/trivenico/Yuki/pull/1465) — bounded JSON results, registration/approval policy, durable task execution, execution observability/retries, runtime security controls, digest-bound sandbox manifests, trusted evidence protocol, Linux host policy observer.

**Observed state:** These are mostly draft PRs stacked in dependency chains. Several are mergeable individually, but they are not independent. #1429 is the notable non-draft recurring automation PR; its latest broad quality gate failed during test collection because its branch lacked `automation.agent_execution_spec`, `core.postgres_migrations`, and `core.proactive_awareness`. Its focused recurring tests and installed CLI checks passed, but the full gate did not. Fix the dependency/base mismatch before merge.

**Next integration:** Prioritize the local supervised worker path already present in #1491/#1492. Add governance, health-aware routing, and process fleet only after local task contracts are stable. Do not start a fleet or scheduler automatically from CLI startup.

### 4. Independent review, immutable evidence, and successor workflows

Relevant PRs:
- [#1408–#1419](https://github.com/trivenico/Yuki/pull/1408) — evidence manifests, owner-scoped evidence storage, task-journal evidence resolution, reviewer task materialization, immutable decision ledger, semantic-review history and mission completion gates.
- [#1420–#1425](https://github.com/trivenico/Yuki/pull/1420) — owner-authorized successor proposals, materialization, immutable review lifecycle, and digest-bound approvals.
- [#1426](https://github.com/trivenico/Yuki/pull/1426) — evidence-based specialist readiness.
- [#1427](https://github.com/trivenico/Yuki/pull/1427), [#1428](https://github.com/trivenico/Yuki/pull/1428) — mandatory host preflight and restored gate-first sandbox contracts.

**Next integration:** Keep these as a separate high-assurance workflow domain. Reuse task runtime and evidence stores, but require owner identity, immutable manifest digests, independent reviewer identity, and explicit approval. Do not present this as ordinary chat capability.

### 5. Learning and guarded evolution

Relevant PRs:
- [#1377](https://github.com/trivenico/Yuki/pull/1377) — consent-aware training dataset pipeline.
- [#1380](https://github.com/trivenico/Yuki/pull/1380) — privacy-minimizing experience ledger with separate local-learning and model-training consent.
- [#1381](https://github.com/trivenico/Yuki/pull/1381) — guarded autonomous evolution lifecycle.
- [#1388](https://github.com/trivenico/Yuki/pull/1388), [#1389](https://github.com/trivenico/Yuki/pull/1389), [#1390](https://github.com/trivenico/Yuki/pull/1390) — task outcome integration, deterministic insights, evidence-backed improvement proposals.
- [#1403](https://github.com/trivenico/Yuki/pull/1403) — specialist performance signals.
- [#1364](https://github.com/trivenico/Yuki/pull/1364) — resource-aware runtime profiles and learning architecture.

**Observed state:** The ledger PR explicitly says it does not collect transcripts, does not train models, and is not wired to live task/conversation lifecycle yet. Preserve separate opt-ins and human-reviewed model promotion.

### 6. Voice and desktop companion

Relevant PRs:
- [#1385–#1387](https://github.com/trivenico/Yuki/pull/1385) — desktop-safe opt-in wake-word bridge, microphone-closed-on-failure behavior, and model validation tests.
- [#1029](https://github.com/trivenico/Yuki/pull/1029), [#1011](https://github.com/trivenico/Yuki/pull/1011) — opt-in desktop wake-word controls and fail-closed voice session state machine.
- [#1042](https://github.com/trivenico/Yuki/pull/1042), [#1044](https://github.com/trivenico/Yuki/pull/1044), [#1041](https://github.com/trivenico/Yuki/pull/1041) — consent-gated voice clone profiles and optional Kokoro voice setup.
- [#1382–#1384](https://github.com/trivenico/Yuki/pull/1382) — companion operating model and JARVIS cockpit/live authorized task status.

**Next integration:** Voice remains opt-in, with explicit microphone consent, separate push-to-talk/task authorization, and no bundled/unreviewed wake-word model. Cockpit views must display authorized read-only task status and never grant controls by visibility alone.

### 7. Native companion, provider and 100-role foundations

Relevant older PRs:
- [#414–#416](https://github.com/trivenico/Yuki/pull/414) — persistent conversation runtime, model-assisted guarded planning, unified guarded agent execution.
- [#422](https://github.com/trivenico/Yuki/pull/422) and [#1050](https://github.com/trivenico/Yuki/pull/1050) — earlier 100-role catalogs/workforce registry; reconcile with the newer 100-profile catalog in #1492 rather than duplicating profiles.
- [#423–#425](https://github.com/trivenico/Yuki/pull/423) — companion persona and role-preserving structured chat.
- [#353](https://github.com/trivenico/Yuki/pull/353), [#359](https://github.com/trivenico/Yuki/pull/359), [#362](https://github.com/trivenico/Yuki/pull/362), [#363](https://github.com/trivenico/Yuki/pull/363), [#366](https://github.com/trivenico/Yuki/pull/366), [#370](https://github.com/trivenico/Yuki/pull/370) — Gemini/NVIDIA NIM, provider selection, model catalog and desktop integration.
- [#32–#35](https://github.com/trivenico/Yuki/pull/32) — onboarding, provider ecosystem, MCP registry, async daemon/messaging bridges, skill proposals and native inference.

**Next integration:** Reconcile provider/model capabilities with the shared provider runtime and current provider readiness doctor. Keep role/persona profiles separate from permission grants. Validate provider adapters with the shared timeout/error/lifecycle contract.

## Recommended merge and delivery order

1. Finish exact-head CI and review for #1492 and #1498; resolve the cancelled quality-gate runs for #1494/#1500 and the divergence in #1499. Do not merge drafts or failed/cancelled gates.
2. Resolve the provider/runtime dependency chain (#1488–#1490) and canonical launcher chain (#1476–#1478) in dependency order, with #1491/#1498 as the local Brain/chat composition.
3. Integrate the bounded specialist catalog and deterministic routing (#1492/#1499), then expose operator-approved task creation/approval/cycle operations through a local-only Brain CLI surface.
4. Port the coherent guarded-skill lifecycle from #286–#298 and external-skill quarantine from #545 into the current runtime; static skill scan/audit commands are now exposed, while trusted registration/invocation still needs integration.
5. Rebase/retarget the Knowledge Core dependency stack (#1355/#1376) only after checking the full dependency tree and security invariants.
6. Integrate provider health and manifest governance (#1437–#1443), then worker fleet/operations (#1444–#1464), only when their prerequisite layers and CI are green.
7. Integrate recurring automation (#1429) after its missing dependency modules and full quality gate are resolved. Scheduler must remain a separate opt-in service.
8. Add learning, voice, cockpit, and successor-review workflows as optional domains with independent acceptance gates.
9. Keep PostgreSQL production services, remote workers, model training, wake-word listening, and autonomous evolution out of the first local MVP release until their deployment/security evidence is complete.

## Explicitly not production claims

An open PR, a branch being mergeable, a 100-entry catalog, a passing focused test suite, or a documented architecture does not mean the capability is integrated or production-ready. The local MVP should ship only after clean install, CLI startup, provider setup, persistent chat, Brain planning, supervised task approval/execution, privacy defaults, lifecycle shutdown, and cross-platform CI are verified on the exact release commit.


- Desktop worker execution now resolves specialist handlers through the same `hosted-specialist-manifests.sqlite3` and `hosted-specialist-activations.sqlite3` used by the authenticated governance API. Catalog presence alone does not authorize execution; the active approved manifest pin is required. See draft PR #1580; exact-head CI is pending.

## Follow-up: Windows SQLite test cleanup (2026-12-14)

The exact-head Phase 92 matrix isolated its only failure to
`test_task_reads_lists_and_worker_claims_are_owner_scoped` on Windows.
The test used `with sqlite3.connect(...)`, whose connection context manager
commits/rolls back but does not close the connection. The open handle prevented
`TemporaryDirectory` cleanup (`WinError 32`). The test now wraps that
connection in `contextlib.closing` and explicitly commits the fixture update.
This is a test-resource-lifecycle fix, not a production database behavior
change. The fix is committed as `45bd210`; rerun the exact-head Windows job
before marking the issue resolved.

## Historical security PR recovery audit (2026-12-14)

A targeted comparison of closed PR #1348 (`security/harden-auth-device-lifecycle`)
against the active integration head found that its authentication timing and
lockout hardening was not present in the current `core/auth.py`, even though
the broader task/runtime stack had evolved beyond that branch.

Recovered in this integration:
- Serialize the login failure-counter/lockout read-modify-write transaction
  with `BEGIN IMMEDIATE`, preventing concurrent failed attempts from racing.
- Perform comparable PBKDF2 work for unknown, disabled and currently locked
  accounts before returning the same generic authentication error.
- Add regression coverage that verifies the expensive password-hash path for
  all three failure classes.

Commits: `41aaf3c` (implementation), `a6e497f` (regression test).

The audit also found that other #1348 lifecycle changes are not fully represented
in the active head: OAuth credential-version fencing during disconnect,
connection-registry generation fencing, and device-revocation/inference-job
cancellation need separate compatibility ports and exact-head tests. Do not
treat #1348 as wholly recovered. PR #1376's Knowledge Core and request-scoped
tool implementation is present on the active lineage (the inspected generation
repository has the same content SHA on both branches). Continue auditing old PRs
by comparing actual files and behavior, not by assuming a closed PR was merged.


## Follow-up recovery: OAuth disconnect and connection fencing

Compared the active integration branch against historical PR #1348 branch
`security/harden-auth-device-lifecycle` and recovered two additional protections:

- OAuth credential disconnect now captures the observed credential version and
  supplies it as `expected_version` to the vault's conditional delete. If the
  credential is already absent, it returns without issuing an unfenced delete.
  This prevents a stale disconnect from deleting a credential created by a
  concurrent reauthorization.
- OAuth connection metadata now uses a monotonically increasing generation.
  Re-registration increments the generation, and callers can conditionally
  remove only the generation they observed. Existing SQLite databases are
  migrated by adding the generation column with a default of 1.
- The connection registry now uses the existing private SQLite path preparation
  helper, matching the historical security hardening for metadata at rest.

Regression tests were extended for stale credential deletion and stale
connection-registry removal. These changes are committed on the active stacked
integration branch. Exact-head workflow results must be checked before treating
them as validated; no local test execution is claimed.


## Follow-up recovery: device revocation invalidates inference work

Historical PR #1348 also contained an important device lifecycle guarantee that
was absent from the active integration branch. It is now selectively restored:

- Device revocation and cancellation of queued/running inference jobs occur in
  one `BEGIN IMMEDIATE` SQLite transaction against the shared database.
- Cancellation clears lease expiry and lease-token hashes, and records the
  non-secret `device_revoked` error code.
- A stale worker can no longer complete a job using a lease invalidated by
  device revocation; subsequent device authentication is rejected.
- A regression test exercises revocation while a job is running and checks
  cancellation, lease invalidation, and rejection of the revoked device.

This port relies on device pairing and inference jobs sharing the same SQLite
database, as they do in the current runtime composition. Verify that invariant
in all launch modes and run the targeted tests on the exact PR head before
release. No local test execution is claimed.


## Follow-up recovery: OAuth registry race and duplicate bearer headers (2026-12-14)

A further review of closed PR #1348 found two remaining API-boundary gaps:

- The OAuth connection DELETE handler read a registry generation, performed a potentially slow disconnect, then removed the registry row without a generation condition. It now supplies the originally observed `record.generation` to conditional removal, so a concurrent reconnect is not erased by the stale request. A regression test simulates re-registration while disconnect is in flight.
- Both the OAuth connections API and inference/device API previously collapsed duplicate Authorization headers into a dictionary, making the effective credential dependent on header ordering. Both now require exactly one byte-valued Authorization header and enforce the historical bearer-token shape (20–256 non-whitespace characters with no surrounding whitespace); duplicate, missing, short, or malformed credentials fail authentication. Regression tests cover both surfaces.

Commits: `bef7646` (generation-fenced API removal), `8773628` (stale disconnect regression), `5a00147` and `dfe8941` (strict header parsing), `99dacd7` and `fd56124` (duplicate-header regressions).

Remaining #1348 follow-ups are still open: OAuth transaction verifier/nonce ciphertext associated-data binding, a verified production purge schedule for expired OAuth transactions, and request-level login rate limiting at the HTTP edge. Sensitive inference payload/result encryption at rest also remains a production data-protection decision. These are not claimed complete.


## Follow-up recovery: OAuth transaction binding and auth authorization versions (2026-12-14)

A patch-level review of historical PR #1376 found a missing authorization-version migration in the current authentication service. Recovered:

- `AuthenticatedUser` now carries `authorization_version`.
- Existing `auth_users` databases are migrated with a default version of 1.
- A SQLite trigger increments the version whenever role or disabled state changes; the version is returned by authentication, session resolution, and user listing.
- Regression coverage verifies role-change and disable transitions increment the version and that disabled sessions are rejected.

The same review recovered an OAuth transaction-storage hardening item previously tracked as outstanding:

- New PKCE verifier and OIDC nonce ciphertexts now contain an encrypted, versioned envelope bound to the HMAC digests of state, owner and session, plus a distinct field purpose. Ciphertext copied across transactions or between verifier/nonce columns fails closed.
- OAuth transaction SQLite storage now uses the private-file path preparation helper.
- Regression tests cover verifier ciphertext swapping and cross-purpose nonce substitution.

Legacy ciphertext rows remain readable for backward compatibility until they expire; they do not receive the new inner binding protection. The maximum transaction TTL bounds that compatibility window. The host-provided cipher must still provide authenticated encryption; the inner envelope is defense in depth, not a replacement for AEAD.

Commits: `c21f460` (bound envelopes), `97197c1` (swap tests), `1ea1082` (private SQLite path), `a24da08` (authorization version migration), `67e2f18` (authorization-version regression), `b04d0c1` (deterministic swap test).

Still open: operational scheduling and monitoring of `purge_expired`, HTTP-edge login rate limiting, encryption-at-rest policy for inference job payloads/results, and full audit of PR #1376 integration. Authorization-version exposure is restored, but each protected consumer must explicitly compare/revalidate versions; presence of the field alone does not prove every consumer is fenced.

## Follow-up: specialist catalog and CLI integration audit (2026-12-14)

A targeted patch comparison of historical PR #1492 against the active integration
head confirms that the 100-profile catalog work is already present in this
lineage, rather than needing a blind re-port:

- `automation/specialist_catalog.py` defines 100 unique bounded profiles across
  research, coding, testing, and reporting families.
- `automation/local_worker_runtime.py` composes the 100 profiles with the four
  generalist handlers and delegates each profile to its bounded family handler.
- `yuki_cli.py` exposes a read-only `agents catalog list` command that does not
  initialize provider configuration.
- `main.py` remains the canonical lightweight dispatcher into `yuki_cli.run_cli`
  for explicit commands; no-argument startup remains delegated to the integrated
  terminal. Keeping it thin is intentional and avoids importing optional runtime
  dependencies during packaging or command discovery.

This is source-level integration evidence only. The 100 entries are routing
profiles, not 100 independent model instances or autonomous workers. Execution
still shares the supervised task runtime, approval boundaries, provider
configuration, and worker concurrency limits. Exact-head CI and end-to-end
approval/execution validation remain required before release.

## Follow-up: local Brain shutdown now drains worker cycles (2026-12-14)

A lifecycle review of historical PR #1498 found that the active integration
head had the shared Brain/conversation composition, but its local Brain
runtime still closed the provider directly. That left a shutdown race: an
explicit worker cycle could still be using the provider while the owner closed
it.

Recovered the missing lifecycle boundary:
- `WorkerSupervisor.close()` acquires the cycle lock, waits for an active
  bounded cycle to finish, and rejects later cycle attempts. It does not
  force-kill provider calls.
- `LocalBrainApplicationRuntime` now requires a closeable supervisor and uses
  retryable `ResourceLifecycle` teardown, draining workers before closing the
  provider runtime.
- Regression coverage verifies post-close cycle rejection and that local
  runtime shutdown invokes supervisor drain before provider close.

This is cooperative shutdown for explicit local worker cycles. It is not a
claim that a separately managed `run_forever()` process has been integrated
into the local CLI; fleet startup remains opt-in and host-managed. Exact-head
CI is required before considering the lifecycle recovery validated.

## Follow-up: provider onboarding and readiness audit (historical PR #1500)

Compared historical PR #1500 against the active integration head. Its provider
onboarding work is already present and was not re-ported:

- `core/provider_readiness.py` provides read-only OpenAI, Ollama, Gemini CLI,
  and Hybrid configuration diagnostics. It does not send network requests or
  expose credential values, and explicitly reports `verified: false` until a
  live provider check is performed.
- `core/provider_setup.py` supports Hybrid preferences while persisting only
  non-secret model/provider settings.
- `yuki_cli.py` integrates provider readiness into `doctor`, preserving the
  distinction between configured and live-verified provider access.
- `tests/test_provider_readiness.py`, `tests/test_provider_setup.py`, and
  `tests/test_yuki_cli.py` cover the provider diagnostics and setup paths.
- `docs/LOCAL_MVP_QUICKSTART.md` documents first-run setup and explicit
  cloud-routing configuration.

This confirms the PR #1500 capability exists in the active source tree; it
does not prove a successful provider connection or live inference. The provider
test remains an explicit network operation, and Hybrid cloud routes remain
separately configured rather than implicitly enabled.

## Follow-up: readiness gates, provider health, Knowledge Core, and terminal planner (PRs #1501–#1503)

Patch-level comparison of historical PRs #1501, #1502 and #1503 against the
active integration head found the following:

- PR #1501's `yuki doctor --strict` readiness gate is already present in
  `yuki_cli.py`; informational mode remains non-blocking when a provider still
  needs setup.
- PR #1502's provider health store and observed specialist handler are present
  in `automation/provider_health.py` and `automation/specialist_worker.py`,
  with provider-health regression tests. The Knowledge Core SQLite schema
  management commands (`knowledge status/init/verify`) are also present in
  `yuki_cli.py` and `knowledge/sqlite_repository.py`. Search remains
  intentionally disabled until authentication, workspace grants, source
  verification and parser trust are composed.
- PR #1503's `/plan` handler was present in `integrated_terminal.py`, but
  its required `planner` variable was never constructed. This made the
  interactive proposal command fail at runtime with an undefined name.
  Recovered the missing wiring by adding a bounded `build_planner(config)`
  factory using the configured `max_agent_steps`, constructing it during
  terminal startup, and adding focused regression tests.

The planner fix is source-level only until its exact-head workflow completes.
This audit also illustrates why historical PR integration must compare runtime
call sites, not just check whether a file or feature name exists.

## Follow-up: durable HTTP login abuse controls (2026-12-14)

The authenticated conversation API now checks a persistent SQLite login budget
before running PBKDF2 authentication. The limiter uses two independently keyed
HMAC buckets (normalized username and direct ASGI peer IP), with the HMAC key
stored in the private auth database; raw usernames/IP addresses are not written
to the rate-limit table. BEGIN IMMEDIATE serializes attempts across multiple API
processes sharing that database. Expired buckets are pruned during requests,
and a cardinality ceiling fails closed rather than allowing unbounded attacker-
controlled growth. The HTTP layer returns 429 with Retry-After when limited and
503 if the limiter storage is unavailable.

The limiter intentionally uses the transport peer address, not forwarded
headers. Deployments behind a reverse proxy must configure trusted-proxy handling
at the ASGI server/network boundary before expecting per-client IP attribution;
otherwise all requests may be grouped under the peer seen by the application.
This SQLite design is single-host/shared-file coordination, not a multi-host
distributed rate limiter. Add external edge throttling for internet-facing
deployments. Regression tests cover shared service instances, username
normalization, IP rotation resistance, and policy validation; exact-head CI
must pass before release.
## Historical security recovery: PRs #557, #1132 and #1349 (2026-12-14)

- PR #557's expired-lockout behavior is present in the current `BuiltInAuthService.authenticate`: an expired or malformed lockout deadline starts the next failure window from one. Added explicit regression coverage for first-attempt reset, successful recovery, and relocking at the next threshold.
- PR #1132's API abuse-resilience audit remains relevant: request bounds and generic authentication failures exist, but process-wide capacity controls, operational telemetry, deadlines, and load-shedding still require deployment-level design and validation.
- PR #1349 contains a broader SQLite sliding-window ASGI middleware for OAuth, device, inference and MCP routes. It was audited but not blindly copied: the proposed middleware uses an unkeyed SHA-256 client identity and lacks a strict global cardinality cap. The current branch instead has a narrower keyed-HMAC username/IP limiter at the login boundary. Broader endpoint throttling remains a follow-up with hardened identity handling and bounded storage.
- The new API regression test drives the ASGI login route through ten invalid attempts and checks the eleventh request returns 429 with `Retry-After`. Auth regression tests cover shared-instance durable buckets and expired account lockout windows.
- `main.py` remains a lazy canonical dispatcher into `yuki_cli` and `integrated_terminal`; runtime composition remains in `core`/`api` launchers. This is intentional separation of concerns, not an incomplete launcher.
- No local test execution is claimed. Exact-head GitHub Actions must pass before these changes are considered validated.

## Follow-up recovery audit — 2026-12-21 (canonical main)

This pass rechecked the current default branch rather than assuming that work present
on a historical integration branch is already available to users on `main`.

### PR #1608 — host-owned OAuth account erasure composition

- PR #1608 remains open, draft, unmerged, and targets
  `integration/conversation-erasure-knowledge-dec19`, not `main`. Its head is
  `3899f18947b2b2ae3db086df75f6a53d1ec1270b`; its declared base is
  `e83a9836884b8741116210f100b0d4520dcfe399`.
- The PR adds launcher/runtime injection and exact shared owner-work-fence
  validation for a host-owned `OAuthErasureService`, plus restart-recovery tests
  and an operator recovery runbook.
- A direct file-presence check on `main` found no
  `core/oauth_erasure_service.py` or `tests/test_oauth_erasure_service.py`.
  The current `api/runtime.py` also has no OAuth erasure service composition
  parameter. The PR's `api/launcher.py` path is not present on `main`.
- Therefore, do not copy the runtime wiring alone. Recover the complete dependency
  slice (service, durable journal, credential/connection stores, shared owner
  fence, lifecycle and tests) against the actual `main` APIs. Keep provider
  revocation host-supplied and fail closed when no trusted adapter exists.
- Preserve ambiguous remote-revocation outcomes for operator review; never retry
  a potentially completed provider side effect automatically.

### PR #1595 — consent-gated owner learning

- PR #1595 remains open, draft, unmerged, and its 41-file change set spans the
  API launcher/runtime, task and workflow stores, hosted/local workers, auth,
  learning stores, reconciliation and tests.
- The current `main` branch does not contain
  `learning/consent.py`, `learning/experience_store.py`, or
  `learning/service.py`. Presence on the divergent integration lineage is not
  proof of integration into the canonical application.
- Recover this as a dependency-aware feature slice, not a wholesale PR merge.
  First define canonical owner/task outcome events and the existing auth/runtime
  interfaces; then port consent, preference/experience persistence, idempotent
  reconciliation and supervised maintenance lifecycle with tests.
- Keep local preference/memory learning consent distinct from any offline model
  training consent. Everyday conversation must not silently authorize training
  foundation-model weights or export owner data.

### Validation and delivery policy

- The focused owner-identity hardening commit
  `cdf861fc7fdd063e578f1fc3032be81e445df4fc` is on `main`. At this audit,
  its 17 push-triggered workflow runs include 2 successful, 2 in progress,
  12 queued and 1 pending; this is partial CI, not a complete green quality gate.
- No local checkout/test execution is available in this session. Do not claim
  tests pass unless exact-head results establish that.
- `main` remains canonical. No PR was created, no PR merged, and no branch
  history rewritten during this audit. Keep capability recovery traceable through
  direct, focused commits to `main` and update this backlog as evidence changes.


## Selective recovery on canonical main — 2026-12-21

Recovered the isolated pairwise preference ledger from the reviewed PR #1595
patch onto `main`, without merging its divergent runtime stack:

- `learning/__init__.py` defines the learning package boundary and explicitly
  documents that authenticated owner scoping and consent enforcement belong to
  the composing application runtime.
- `learning/preference_store.py` stores only bounded task-family and strategy
  identifiers, criteria, timestamps, a separate training-eligibility boolean,
  and optional idempotency event IDs. It caps records and file size, validates
  persisted schemas/types/timestamps, supports schema-v1 read migration,
  deduplicates source events, exposes aggregate-only outcomes, and supports
  ledger erasure.
- `tests/test_preference_store.py` carries the focused store regression suite;
  symlink creation is skipped only when the host OS does not permit creating
  the fixture.

This is a storage primitive only. It is **not yet owner-isolated by itself**,
does not derive consent from an authenticated principal, is not wired into
conversation/task outcomes, and does not train or modify models. Do not expose
it directly as an API or share one file between owners. The next integration
must compose it beneath an owner-keyed service and durable consent lifecycle,
then add revocation/erasure race tests and Windows/Linux exact-head CI.

Files were pushed directly to `main` in commits:
`1b5160e9f23f07245f25d42625beeff7f1bca6bf`,
`726fb67ffcadddec5e1263fd781f602f36a11185`,
`181587f13056a71b65de322767d6bd9c5e62d286`.
No local test suite was executed in this environment; the new commit's
push-workflow query returned no workflow runs at the time of this check.


## Follow-up: preference-ledger descriptor hardening — 2026-12-21

The selectively recovered `learning.preference_store.PreferenceStore` previously
checked the pathname with `lstat` and then called `Path.read_text`. A same-user
pathname replacement between those operations could redirect the read after the
check. The canonical-main implementation now opens the store once, applies
`O_NOFOLLOW` on POSIX, validates the opened descriptor with `fstat` (regular
single-link file and current-user ownership), restricts POSIX permissions through
`fchmod` on that descriptor, and reads at most 2,000,000 bytes before decoding
UTF-8. This prevents a pathname swap after open from redirecting the read on
POSIX; the private parent directory remains a required boundary. Windows does
not expose the same `O_NOFOLLOW` semantics through this implementation, so
cross-platform reparse-point/ACL hardening remains a release requirement.

Regression coverage now includes hard-link rejection and owner-only POSIX
permissions. Tests have not been executed locally. GitHub Actions for the
resulting `main` commit are queued/pending; no green result is claimed.


## Selective owner-learning recovery on canonical main — 2026-12-21 (continued)

Recovered from the open, unmerged PR #1595 without merging its highly divergent
runtime stack:

- `learning/consent.py`
- `learning/experience_store.py`
- `learning/insight_engine.py`
- `learning/service.py`
- `tests/test_learning_service.py`
- `tests/test_learning_experience_store.py`
- `tests/test_learning_insight_engine.py`

The consent and experience stores were hardened during recovery to read through
one verified file descriptor, use POSIX `O_NOFOLLOW` where available, validate
the opened regular single-link file and owner, bound reads, and restrict POSIX
permissions on the descriptor. Regression tests cover hard-link rejection and
POSIX mode correction. The owner service serializes writes and revocation with
an owner lifecycle lock, revokes consent before erasure, keeps per-owner ledgers
separate, and provides advisory-only aggregate recommendations.

This is **not yet wired into the task runtime, authenticated API, desktop UI or
CLI**. The owner identifier is supplied by a trusted caller; authentication
must be composed at the host boundary. It must not be exposed to network
callers as a caller-selected owner ID. Windows ACL/reparse-point guarantees and
cross-platform execution remain unverified. No local test execution is
available in this environment.

### Branch audit — selective candidates, not merge instructions

A focused compare against `main` found:

- `learning/task-outcome-integration-v1`: 9 commits ahead, 126 behind,
  6 changed files. Its task-runtime hook receives the actor completing/failing
  a task and uses a generic shared experience-store dependency. It does not
  prove that this actor is the task's authenticated owner or that the ledger is
  owner-isolated under the lifecycle lock. Do not port this hook as-is; adapt
  it to the new `OwnerLearningService` only after task ownership is resolved
  from trusted persisted task metadata and tests prove post-commit behavior.
- `feature/specialist-outcome-learning-integration`: 191 ahead, 877 behind,
  89 changed files; too divergent for bulk integration.
- `fix/host-owned-oauth-erasure-composition-dec19`: 1,876 ahead, 57 behind,
  300 changed files in the compare response; do not merge wholesale.
- `privacy/oauth-local-erasure-adapters-clean`: 1,376 ahead, 57 behind,
  300 changed files in the compare response; do not merge wholesale.
- `security/oauth-lifecycle-hardening`: 220 ahead, 131 behind, 57 changed
  files; inspect dependency slices before recovery.
- `integration/approval-bound-sandbox-execution-foundation`: 1,636 ahead,
  57 behind, 300 changed files in the compare response; do not merge wholesale.
- `integration/100-specialist-local-brain`: 13 ahead, 51 behind, 11 changed
  files; catalog/runtime wiring still needs current-main compatibility review.
- `feat/100-specialist-agent-catalog`: 4 ahead, 936 behind, 2 changed files;
  inspect only its catalog/test delta if not already superseded.
- `fix/phase143-approval-binding-on-current-main`: 3 ahead, 971 behind,
  3 changed files; compare against current approval-bound runtime before use.
- `feat/skill-inspect-command-mainline`: 8 ahead, 972 behind, 2 changed
  files; inspect its CLI/test delta against issue #368 before use.

Closed PRs #1605, #1607, #1609 and #1571 were closed unmerged; their closure
does not mean their code is present in `main`. Recover only unique, verified
changes after checking current-main equivalents. No branch was merged or
deleted during this audit.


### Task-runtime learning hook follow-up — 2026-12-21

Rather than porting the stale `learning/task-outcome-integration-v1` branch
hook (which attributes learning to the completing actor and accepts a shared
ledger), `automation.task_runtime.TaskRuntime` now offers an optional
post-commit integration requiring both a learning service and a trusted
`learning_owner_resolver(WorkflowRun)`. The resolver must derive the owner
from immutable authenticated task metadata, not from the worker actor or
request body. The hook records only a bounded success/failure signal with a
stable task/version source-event ID, catches learning failures after commit,
and is disabled unless both dependencies are supplied.

New regression coverage is in `tests/test_task_runtime_learning.py`. This
does not finish production integration: the canonical host/API still needs to
supply and test a resolver based on persisted task ownership, and the desktop,
CLI and hosted runtime are not yet composed. Workflow runs for the latest
commit are pending/in progress; no test pass is claimed.


### Consent-gated conversation memory — selective recovery, 2026-12-21

A small, dependency-compatible slice from
`brain/consent-gated-memory-conversation-integration` was selectively
recovered onto canonical `main`; the source branch was 5 commits ahead and
68 behind at comparison time, so it was not merged.

- `ConversationApplicationRuntime` now accepts an optional
  `memory_for_owner` factory and passes it into `ConversationService`.
- `ConversationService` resolves the memory facade from its trusted
  `owner_id` only for a new turn, after ownership/version/replay checks.
  It adds bounded, consent-gated context through
  `build_memory_context_system_text`; disabled consent is a no-op and a
  retrieval/validation failure prevents the model request.
- Added runtime composition and conversation-service regression tests.
- Commits: `33ab231`, `c1894d0`, `edfad33`, `acf97cd`.

This is a composition seam, not a complete memory product. The host must
provide a trustworthy owner-specific facade whose consent state and
retrieval scope are derived from authenticated identity. This change does not
wire the memory store into API, desktop or CLI launchers, and does not
implement consent UI, erasure propagation, cross-device synchronization or
automatic ingestion. CI was queued when checked; no local tests were run and
no test pass is claimed.


### Memory context provenance integrity — selective recovery, 2026-12-21

Recovered only `core/memory_context.py` from
`brain/memory-context-provenance-integrity` (64 commits ahead, 70 behind at
the time of comparison). The source branch was not merged because it also
changes API/launcher/runtime composition and many unrelated subsystems.

The current-main test suite already asserted source identity, owner-approved
provenance, bounded confidence, timestamp validation, correction lineage,
duplicate suppression, and possible-conflict annotations. The previous
implementation stripped these fields, so the tests and runtime contract were
inconsistent. The recovered module validates and preserves the supported
metadata, omits superseded correction text, rejects malformed metadata, and
marks possible conflicts without selecting a winner or treating memory as
instructions.

Commit: `62ad3be21e2f2e91f475bef39cc179764f047fc5`.

No local test execution was available. The push workflow query returned no
runs at the time checked, so CI is unverified. This remains a context
normalization component, not proof that the underlying memory store is
authenticated, encrypted, owner-isolated or fully erasable.


## Mainline reconciliation checkpoint — 2026-12-21

Canonical main at the start of this checkpoint: `ee06ea56066344d729bfb6a2e2e3a4cb97496e17` (`test(memory): cover missing and replaced ciphertext races`). This checkpoint records an audit, not a production-readiness declaration.

### Exact-head CI snapshot

The push-triggered workflow query for the above commit returned 17 runs: 15 completed successfully, 2 still in progress (`Native desktop packages` and `Yuki quality gates`), and no completed failures or cancellations at observation time. The two in-progress workflows are release-blocking evidence; do not treat the 15 passing subsets as a full green release matrix.

### Branch reconciliation decisions

All comparisons below are against `main` at the checkpoint SHA. These branches are divergent and are not safe for wholesale merge:

| Branch | Ahead | Behind | Changed files | Decision |
|---|---:|---:|---:|---|
| `feature/owner-managed-external-skill-lifecycle-cli` | 312 | 81 | 103 | Recover only reviewed lifecycle/registry units and tests; preserve owner identity and provenance contracts. |
| `integration/conversation-erasure-knowledge-dec19` | 2,756 | 81 | 300 (compare API cap) | Do not merge; extract narrow owner-erasure, knowledge and consent components only after dependency and authorization review. |
| `brain/consent-gated-memory-conversation-integration` | 5 | 81 | 4 | Candidate for focused conversation composition recovery after verifying consent and owner-facade contracts. |
| `phase/100-skill-dependency-compatibility` | 634 | 987 | 144 | Do not merge; inspect individual compatibility checks and tests. |
| `phase/101-isolated-skill-environments` | 642 | 987 | 147 | Do not merge; inspect sandbox contract and host evidence independently. |
| `design/windows-handle-relative-workspace-reader` | 2 | 155 | 1 | Inspect as a narrow Windows filesystem-security research candidate; not yet a validated encrypted-memory implementation. |
| `design/source-scoped-knowledge-core-contract` | 7 | 155 | 2 | Inspect contract/tests before any selective port. |
| `feat/agent-capability-orchestrator` | 3 | 827 | 3 | Do not merge; validate overlap with current specialist runtime first. |
| `security/account-scoped-desktop-memory` | 129 | 188 | 18 | Already selectively recovered on main; retain PR #1073 for traceability, do not merge its stale branch. |

No branch was merged, deleted, force-updated, or rebased as part of this checkpoint.

### Capability and security priorities

1. **Desktop memory:** main now has account-bound namespaces, explicit backup/restore consent, descriptor identity checks, and regressions for hard links, replacement races, and disappearance after the initial metadata snapshot. Windows-native reparse-point and ACL enforcement is still not established; do not describe the current POSIX-oriented checks as complete Windows protection.
2. **Agent Skills (#368 / PR #1521):** CLI lifecycle work exists on a long-lived branch, but the remaining acceptance criteria include a shared per-user CLI/desktop registry, provenance-aware list/inspect/update/remove in both surfaces, complete runtime/dependency detection, and Windows/Linux tests. CLI local-owner IDs and desktop authenticated actor IDs are distinct; a flat shared directory would create identity collisions. Design a per-owner registry layout and explicit migration before unifying storage.
3. **Cloud consent (#1610/#1611):** keep remote dispatch fail-closed. A task label or construction-time principal is not a per-invocation authorization envelope. The execution path must carry authenticated human principal, immutable persisted task ID, exact prompt digest, classification, and provider destination through streaming/retries/provider switching, with negative tests for owner/task/prompt/destination mismatch, replay, cancellation and audit failure.
4. **Owner erasure (#1599):** continue reconciling owner-operation fencing and durable erasure with the actual runtime/storage composition. A local memory adapter or a verifier seam alone is not complete account-wide erasure.
5. **Production release:** Windows/Linux packaging, clean-install smoke tests, backup/restore drills, security review, and complete exact-head quality gates remain release blockers.

### Engineering guardrails

- Keep `main` canonical; use temporary branches only for isolated review and reconcile validated work into main without blind merges.
- Do not create new PRs for this recovery effort. Keep existing PRs open/draft until their unique work is either selectively recovered and documented or explicitly superseded.
- Do not close issues based solely on code presence or partial CI.
- Keep AGI/ASI as research objectives measured through reproducible improvements in reasoning, memory retrieval, planning, tool reliability, learning under explicit consent, and resource efficiency. Conversation-driven evolution should update owner-controlled memory/retrieval and feedback records, not silently retrain foundation-model weights.

### Skill-pack parser hardening — selective recovery from PR #1521 — 2026-12-21

Recovered the bounded byte-parser boundary from the open, draft PR #1521
without merging its stale, stacked branch. The mainline changes are:

- `core.skill_packs.read_skill_pack_bytes()` parses the exact bytes already
  read by the caller and never reopens a source pathname. JSON and Agent Skills
  Markdown share the same 64 KiB bound and existing duplicate-key/frontmatter
  validation.
- Agent Skills upstream metadata is preserved in a bounded, validated
  `upstream_metadata` field. This is descriptive metadata only; it does not
  grant tools, lower risk, or authorize execution.
- `read_skill_pack()` opens once, validates the opened descriptor with
  `fstat`, rejects non-regular and multiply-linked files, performs bounded
  descriptor reads, and verifies that the path still names the opened file
  after reading. POSIX uses `O_NOFOLLOW`; Windows reparse-point/ACL protection
  is not established by this portable implementation and remains a release
  requirement.
- `tests/test_skill_pack_installation.py` now covers byte-parser metadata
  preservation, byte-size limits, hard-link rejection, and a pathname
  replacement race between descriptor open and read.

Commits on canonical `main`:
- `fa53750675158d9b3b19fc33d2c73e4dfb07686e` — descriptor-bound parser and
  bounded upstream metadata.
- `e8bce952074d628af4645493aa2f3d13ba981dbb` — parser and race regressions.

GitHub returned no push-triggered workflow runs for the latest test commit
when checked. No local test execution is claimed; exact-head CI is pending or
not yet reported. This does not complete issue #368: owner-aware CLI/desktop
registry convergence, provenance-aware lifecycle operations, full runtime
dependency detection, and Windows/Linux adversarial tests remain outstanding.
PR #1521 remains open and draft; no merge, new PR, or branch deletion occurred.

### Branch reconciliation refresh after skill parser recovery — 2026-12-21

Current-main comparisons were refreshed after the two parser/test commits and the backlog update. These are inventory signals, not merge recommendations:

| Branch | Ahead of main | Behind main | Decision |
|---|---:|---:|---|
| `feature/owner-managed-external-skill-lifecycle-cli` | 312 | 85 | Keep open/draft; selective parser bytes boundary is now recovered. Remaining owner-aware lifecycle and runtime work requires separate dependency review. |
| `feat/wire-installed-skill-packs-into-runtime` | 4 | 991 | Inspect only the two-file registry/test delta; do not merge this stale branch. |
| `phase/100-skill-dependency-compatibility` | 634 | 991 | Too divergent for bulk merge; inspect only current-compatible dependency detection and tests. |
| `phase/101-isolated-skill-environments` | 642 | 991 | Too divergent; sandbox/environment contracts require current security review and trusted host evidence. |
| `integration/conversation-erasure-knowledge-dec19` | 2,756 | 85 | Do not merge wholesale; extract only independently reviewed, missing capabilities. |
| `brain/consent-gated-memory-conversation-integration` | 5 | 85 | Its narrow conversation-memory integration is already selectively recovered; recheck only for unique remaining deltas. |

PR #1521 remains open and draft, head `d55149c03f11eee85e238a8d53df66e8019e1d7b`, based on `security/bind-builtin-trust-to-instance-identity`, not main. It has 6 changed files and 8 commits in its PR metadata. No branch was merged, deleted, force-updated or rebased.

### Skill-pack install publication race — 2026-12-21

A second filesystem race was found in the existing data-only skill-pack installer.
The old sequence checked that the destination did not exist and then used
`os.replace`; another process could create the destination between the check
and replacement, causing its file to be overwritten.

The installer now publishes the fsynced same-directory temporary file with
`os.link(temp, destination)`. Creating a hard link at an existing destination
fails atomically rather than replacing it. The temporary name is removed in the
existing cleanup path. If the filesystem does not support hard links, install
fails closed rather than falling back to a racy overwrite.

Regression test: `tests/test_skill_pack_installation.py` simulates a concurrent
destination creation at the publication boundary and verifies that the
concurrent file remains unchanged and the temporary file is cleaned up.

Commits:
- `23d9eede07c6eb38eb250f9db91dfcdfe3d6f571` — no-replace publication.
- `29daa40bc2c178ee0ed1567f2b48dabc027191da` — collision regression test.

The narrow `feat/wire-installed-skill-packs-into-runtime` branch is 4 commits
ahead and 992 behind current main, with only `skills/registry.py` and
`tests/test_skill_pack_installation.py` in its compare response. The registry
integration is already present on main; its added tests are an older copy and
do not include the newer Agent Skills Markdown and descriptor-bound parser
coverage. No code was transplanted from this stale branch.

### Bounded nested Agent Skills metadata — selective recovery from PR #1604 — 2026-12-21

Recovered only the recursive upstream-metadata validation behavior from the
quality-gate work in PR #1604. The PR is based on a divergent Knowledge Core
integration branch and also changes unrelated provider, readiness, desktop,
and workflow tests; none of those changes were transplanted.

Mainline implementation:
- `core/skill_packs.py` now validates nested upstream metadata recursively.
- Maximum nesting depth is 4; the traversal budget is 256 values; each mapping
  is limited to 32 entries and each list to 20 items.
- Keys use the existing bounded identifier grammar. Strings are limited to
  500 characters, integers to 63 bits, and floating-point values must be finite.
- Only JSON/YAML-compatible scalar, list, and mapping values are retained.
- Imported metadata remains descriptive only; it does not grant tools, reduce
  skill risk, or authorize execution.

Regression coverage in `tests/test_skill_pack_installation.py` exercises
nested metadata preservation, depth and total-node limits, invalid keys,
non-finite numbers, oversized strings/integers, and unsupported values.

Commits on `main`:
- `2d0f92d218d7034d0d129c99b12cfe9142e00fb3` — bounded recursive metadata validator.
- `7a2bc710fc7a7424b30ee1edfed64aa565b9f96b` — nested metadata regression tests.
- `b5e2def68bb06d22e1da57bd7b00a30c73fd458e` — corrected aggregate-node-budget test.

No local Yuki checkout is mounted in this session, and GitHub reported no
push-triggered workflow runs for the final commit when checked. The new tests
have therefore not been executed here and CI is not yet verified. PR #1604
remains open/draft; no merge, new PR, or branch deletion occurred.


### SQLite task-store isolation and cross-platform CI expansion — 2026-12-21

Selective recoveries from open draft PRs #1514, #1517 and #1601 were applied directly to canonical main; no PR was merged and no new PR was created.

**PR #1514 — SQLite parent-directory sidecar protection**
- core/sqlite_file_security.py now checks that the resolved POSIX parent is a directory owned by the current user and has no group/world permission bits before opening the database.
- Unsafe existing parents are rejected without chmod. This intentionally avoids the upstream PR's behavior of changing an arbitrary existing directory to 0700, which could unexpectedly lock down shared locations.
- tests/test_sqlite_file_security.py covers rejection without mutation and successful use of a private parent.
- Commits: 72a46dbab03c4f0b374c3c7ddd0c411c760df646 and 95b93870ef7f4a6babded1449f61089b5838a642.

**PR #1517 — durable agent task database**
- yuki_agent_runtime.TaskStore now uses the shared prepare_private_sqlite_path() security boundary instead of resolving the requested path before validation.
- Added POSIX owner-only mode, symlink rejection and hard-link rejection regression tests in tests/test_yuki_agent_runtime.py.
- Commits: 04ebca8cd896556881668d3a45c9977b720bf60c and 8fc778904399293a307f0e5043e95bd784857480.

**PR #1601 — supported Python compatibility matrix**
- .github/workflows/tests.yml now runs the full unit suite on Python 3.10, 3.11 and 3.12 on Ubuntu, and Python 3.11 on Windows and macOS.
- The existing installed-CLI matrix still covers Python 3.10–3.12 on all three operating systems.
- Commit: 909942caa5b442f07f0eedd55e1b909cb77514ee.

PRs #1514, #1517 and #1601 remain open/draft and unmerged; comments on each record the selective recovery. PR #1513's declarative execution-spec and operational-awareness modules were inspected but not transplanted: the three-file PR adds no corresponding tests or runtime integration in its diff, so it needs an independently tested composition path before recovery.

The current head at the time of this note is 909942caa5b442f07f0eedd55e1b909cb77514ee. Exact-head workflows were queued or pending at the time of observation; no new tests are claimed as passing. No local repository checkout was available for test execution. Windows ACL/reparse-point hardening remains a separate requirement; POSIX parent/file checks do not establish Windows protection.


### Local Ollama readiness redirect protection and SQLite owner regression — 2026-12-21

Selective recoveries from PRs #1526 and #1515 were applied directly to canonical main.

**PR #1526 — readiness probe redirect handling**
- core/readiness.py now constructs its default HTTP opener with a redirect handler that refuses redirects. A local loopback readiness probe therefore cannot be redirected to an arbitrary remote destination.
- Non-200 responses continue to be reported as unavailable; tests cover redirect-handler refusal and an injected HTTP 302 response.
- Commits: 6058b455416cb4a5d4f34f104b427b46aef3b9dd and f0ae55f27fdd82eaff4690d62210c9952e3a8a86.

**PR #1515 — foreign-owned SQLite parent regression**
- Recovered the ownership test concept, not the branch's older permission-tightening expectation. Current main rejects a foreign-owned parent without changing its mode or creating the database file.
- Commit: b0e9c35647c9c769bdb46e6ca81342724311b0f2.

PRs #1515 and #1526 remain open/draft and unmerged. Their comments record the selective recoveries. No new PR or branch deletion was performed. CI for the latest code commits has not yet completed, and no local test run is claimed. The redirect defense applies to the default opener; tests that inject a custom opener are a test seam and must not be used to bypass production policy.


### Operational awareness / execution-spec review and latest CI — 2026-12-21

PR #1513 was inspected but not transplanted. The declarative AgentExecutionSpec has bounded outer fields, but nested input_contract recursion has no explicit depth/node budget before recursive freezing and serialization. The OperationalAwarenessService calls a worker registry's general list_workers() method; its worker-health authorization callback does not itself prove actor-scoped worker visibility. The PR adds no tests or runtime composition changes. Recovery is deferred until recursive budgets, owner-scoped worker summaries, and cross-owner negative tests are present. A review comment records these blockers.

After the readiness and SQLite regression commits, the latest canonical main head is 3d1712014e32ecd274a0eadcdf5aba40ee022af0. Its exact-head push workflow query reports 17 workflows: 3 in progress, 13 queued, and 1 pending; no completed conclusions were returned at observation time. Combined commit status is empty. Earlier runs on intermediate heads were cancelled by subsequent pushes, so they are not evidence of passing tests. No local test execution is claimed.


### Provider setup diagnostics recovered from PR #1500 — 2026-12-21

A narrow subset of PR #1500 was implemented directly on current main without merging the stale application-runtime branch.

- Added core/provider_readiness.py: read-only configuration checks for OpenAI key presence/model selection, Ollama executable/model selection, and Gemini CLI presence. It never displays secret values, makes network requests, initializes providers, or claims authentication/inference verification.
- `yuki doctor` includes provider setup status, sanitizes configuration-load errors, and returns nonzero for invalid provider configuration.
- Added tests/test_provider_readiness.py and CLI integration regression tests.
- Hybrid-provider setup/routing changes were intentionally not recovered: end-to-end request-bound cloud consent is still incomplete, and setup must not imply cloud routing is authorized.
- Commits: e557540d661de212a4e4253beb0cdcd967739193, 16540e18072bda3631031312d038f4518683a930, 012351c80d104824d79432c92b0f1314663048d3, 33dd4e193a57ab5ea0f26ecf06b144f3eeb244ba.
- PR #1500 remains open/draft and unmerged; a comment records the selective recovery. Exact-head CI and local tests are pending/not run in this session.


### Strict provider readiness gate recovered from PR #1505 — 2026-12-21

- Added `yuki doctor --strict` with machine-readable readiness gate fields: mode, passed, stable blocking reason codes, and explicit provider inference verification state.
- Default `yuki doctor` remains informational for first-run onboarding; strict mode blocks when provider setup is incomplete. Invalid configuration blocks both modes.
- The gate remains configuration-only and does not contact providers or claim live inference verification.
- Added CLI parser/behavior regression tests.
- Commits: 00f2f716e0ba2ce443189d18fb04f283822813e1, b5044b152c83b650be180bf39461ff962d980400. PR #1505 remains open/draft/unmerged; comment records recovery.

### Additional PR review — 2026-12-21

- PR #1528 planner initialization depends on `integrated_terminal.py`, which is absent from current main. Its proposed change cannot be applied safely to a nonexistent/stale terminal entrypoint; defer until canonical launcher/runtime ownership is reconciled.
- PR #1529 provider-specific specialist health attribution depends on `automation/provider_health.py` and a selected-provider adapter API that current main does not contain. The branch also supplies a provider ID placeholder (`selected-provider`) in its worker composition, so transplanting only its observer would misattribute health. Defer until the provider health store and manager adapter are designed and tested together.
- Neither PR was merged or transplanted wholesale.


### Skill-pack removal hardening and PR reconciliation — 2026-12-21

- Fixed `remove_skill_pack()` to inspect the named directory entry with `lstat()` and reject symlink, non-regular, and hard-linked targets. The previous implementation resolved the final path before unlinking; a symlink to another file inside the install root could therefore cause deletion of the target rather than the requested link.
- Added regression tests for symlink and hard-link removal attacks, with a safe skip if the host cannot create symlinks.
- Commits: 858119989df514585b8c66a6552989599cb4c9e7, a8bfbd144bd7fa8332ae9a220c87bfb1ef30b577, 1b287785508a32313ef183b50f58b899689820a3.
- PR #1514's chmod-existing-parent approach was rejected; main retains fail-closed rejection of permissive/foreign-owned parents without changing them. PR #1517 task-store hardening and PR #1601 CI matrix are already represented on main; neither stale branch is merged.
- PR #1521's exact-bytes parsing is already on main. Its external catalog/quarantine CLI remains deferred until CLI and desktop account namespaces have an explicit per-owner registry and migration plan.
- Comments added to PRs #1514, #1517, #1521 and #1601; all remain open/draft/unmerged.


### Streaming conversation worker lifecycle recovered from PR #1599 — 2026-12-21

- Recovered only the ASGI streaming lifecycle fixes, not the broad owner-erasure/production-bootstrap PR.
- A full bounded SSE queue can no longer prevent the worker from publishing its terminal sentinel; cleanup evicts queued frames as needed and tolerates an already-closed event loop.
- Disconnect watcher receive failures now signal cooperative cancellation. Direct ASGI request-task cancellation also signals cancellation and awaits the synchronous `asyncio.to_thread` worker before leaving the request scope; cancelling the asyncio task alone cannot stop its thread.
- Added regressions proving disconnect and request cancellation reach the worker callback, join the worker, and clear the active-generation registry.
- Commits: 87cb6e4c426ed58fca8b237ed90cba23c7f07e82, e7cd0d8590ded0cf44d4282d405ab3899423ec57.
- PR #1599 remains open/draft/unmerged. Its Postgres owner-operation fencing, consent erasure and other broad integration work remain deferred pending complete storage/runtime contract review and exact-head CI.


### Mainline and parallel-branch reconciliation audit — 2026-12-21 09:03 UTC

Canonical main was rechecked at `639762f025d0becbc8756124fc47156580fbf406`. The following branch comparisons were run against that exact head; ahead/behind counts are commit ancestry, not a quality score or merge recommendation.

| Branch | Ahead | Behind | Review outcome |
|---|---:|---:|---|
| `api/owner-review-reconciliation-v1` | 425 | 190 | Defer wholesale. Adds a large independent-review/delegation subsystem and extensive changes to conversation and agent-coordinator runtime. Requires bounded schemas, owner-scoped evidence, task fencing, lifecycle and adversarial review before any file-level recovery. |
| `architecture/api-provider-lifecycle-ownership` | 35 | 121 | Defer wholesale. Includes a 600-line alternate terminal entrypoint and a 533-line rewrite of `main.py`; reconcile against the current canonical launcher and packaging contract first. |
| `architecture/canonical-main-entrypoint` | 3 | 121 | Small diff, but its `main.py` and packaging edits overlap the newer canonical runtime. Inspect exact patch and current launcher tests before selective recovery. |
| `brain/api-memory-consent-integration` | 78 | 121 | Defer wholesale. It overlaps owner-memory and runtime work already selectively recovered; API launcher, memory facade and lifecycle additions require owner-bound consent and erasure composition checks. |
| `brain/terminal-memory-consent-gating` | 82 | 121 | Defer wholesale. Similar overlapping memory/runtime changes plus a separate terminal implementation; do not reintroduce stale copies of current mainline behavior. |
| `agents/100-specialist-catalog` | 112 | 121 | Defer wholesale. The specialist catalog is only one piece of a larger provider, memory, runtime and terminal composition. Catalog entries must remain non-executable until validated, authorized and available through the bounded task runtime. |

The branch inventory also contains many additional architecture, brain, security, dependency and design branches. This audit did not merge, close, force-update or delete any branch. The default branch remains the only canonical integration target; useful work is to be transplanted as narrow, reviewed commits directly onto `main`.

**Exact-head CI observation:** the workflow-runs query for `639762f025d0becbc8756124fc47156580fbf406` returned the Yuki quality-gates workflow as `pending` and multiple specialized workflows as `queued`. No passing conclusion was observed. These runs must be refreshed before treating this head as validated.

**Next reconciliation priorities**
1. Preserve the streaming cancellation/join regression fix already on main and obtain exact-head CI results before stacking more runtime changes.
2. Continue the narrow PR #1599 review; do not import broad Postgres erasure work until owner-operation fencing and durable audit semantics are proven end-to-end.
3. Reconcile the small canonical-entrypoint branch against the actual current `main.py` diff and packaging tests; avoid the alternate 600-line terminal implementation until its API and ownership contracts are independently reviewed.
4. Keep cloud inference fail-closed until a fresh owner/task/prompt/destination-bound approval is carried through the actual invocation, retries, streaming and provider switching.
5. Continue the CLI/desktop external-skill registry work only after defining separate per-owner namespaces and a provenance-preserving migration; do not flatten distinct owner identities into one shared directory.

This is an inventory and risk decision, not a claim that the deferred branches are defective. Their unique capabilities remain candidates for selective recovery after their dependencies and tests are reconciled.


## Mainline reconciliation refresh — 22 December 2026

The refreshed canonical `main` contains several capabilities that still appear in open draft PRs, so those PRs are not a reason to re-import duplicate implementations:

- PR #1492's bounded 100-profile specialist catalog is already represented by `automation/specialist_catalog.py` and its tests.
- PR #1513's bounded execution-specification validator and CLI are already represented on `main`.
- PR #1521's external-skill quarantine/catalogue and byte-based parsing path are present in `core/external_skill_catalog.py`, `core/skill_packs.py`, and `yuki_cli.py`.
- Persistent skill invocation review is represented by `core/approved_skill_runtime.py` and `tests/test_persistent_skill_review_boundary.py`; review the remaining PR #1519/#1523 deltas rather than transplanting their dependency stacks.
- PR #1591's conservative release evidence gate and PR #1593/#1589's model-independent intelligence assessment foundation are already represented by `core/production_release_gate.py`, `intelligence/status.py`, and `intelligence/benchmark_catalog.py`.
- PR #1476/#1477's canonical-entrypoint objective is already met by the lightweight `main.py` dispatcher. It lazily dispatches web, desktop, terminal and CLI surfaces; domain composition remains in runtime modules.

The following branches are materially divergent from current main and must not be merged wholesale:

| Candidate branch | Ahead | Behind | Decision |
| --- | ---: | ---: | --- |
| `integration/100-specialist-local-brain` | 13 | 714 | Defer; old main/terminal/runtime changes overlap current launcher and catalog. |
| `integration/approved-specialist-activation` | 392 | 720 | Defer; large activation/event-inbox/provider/memory stack needs dependency-by-dependency recovery. |
| `feat/inference-job-reservation-binding-20261121` | 60 | 827 | Defer; recover only saga invariants against current job and reservation interfaces. |
| `feature/device-agent-client` | 20 | 1,540 | Defer; heartbeat/client/scheduler work has already been selectively adapted to current main. |
| `feat/host-worker-process-manager` | 356 | 788 | Defer; required activation, health and deployment modules are not present on main. |
| `feat/specialist-worker-deployment-composition` | 361 | 788 | Defer; stacked on the process manager and still lacks a production host process adapter. |

PR #1444 and #1445 remain open drafts on a dependency stack. Their process manager deliberately delegates OS isolation to a host adapter and is not itself a production sandbox; do not enable it until the activation/manifest/health stores and a real platform-specific adapter are integrated and tested. PR #1577, #1583, #1589 and #1593/#1595 are likewise not clean, independently mergeable mainline increments. PR #1088 remains a high-risk reservation recovery candidate: inspect and selectively port its durable saga contracts only after checking secret confidentiality, exact reservation-fence binding, migration/recovery semantics and no-replay behavior.

No PR was created, merged, closed, or force-updated, and no branch was deleted. Narrow, compatible fixes continue to land directly on `main`.


## Provider readiness redirect hardening — 22 December 2026

The security change proposed in open draft PR #1526 is already present on canonical `main`: `core/readiness.py` uses a redirect-rejecting urllib opener for the loopback-only Ollama tags probe, rejects non-200 responses, bounds response size and timeout, and never follows a redirect to a remote/metadata endpoint. `providers/ollama.py` independently rejects redirects for model readiness and inference requests.

A further end-to-end regression test was added directly to `tests/test_readiness.py` in commit `9291335`. It starts a local HTTP server that returns a redirect and asserts the readiness probe makes exactly one request to `/api/tags` and never requests the redirect target. This closes a test gap left by testing the redirect handler in isolation. PR #1526 remains an open draft on a dependent security branch; no merge or closure was performed. Exact-head CI is pending.


## Persistent skill execution-boundary hardening — 22 December 2026

Selectively recovered security deltas from open draft PRs #1519 and #1523 directly onto canonical `main`; neither PR was merged or closed.

- `core/approved_skill_runtime.py` now requires a fresh exact-argument one-shot approval at the invocation facade for every reviewed skill, including low-risk skills. The public approval is consumed before dispatch; a private ephemeral approval preserves the shared risk-aware dispatcher contract. Direct facade callers cannot bypass the explicit approval boundary.
- `core/agent.py` persists the human approval into the reviewed runtime for every persistently managed invocation, rather than only skills whose metadata marks them high-risk.
- `skills/registry.py` snapshots exact first-party skill objects at trusted construction time. Late registrations cannot inherit trust by reusing a trusted name. Both the no-runtime agent path and `ApprovedSkillRuntime.manages()` verify exact object identity, so replacing a built-in under its familiar name does not preserve trust.
- `core/plugin_loader.py` is now a fail-closed compatibility shim. It never imports plugin modules in-process. Registry composition rejects enabled executable plugin discovery unless a future manifest-bound approval and isolated execution runtime is provided. Data-only installed packs remain discoverable but are not included in the trusted-instance snapshot.
- Regression coverage was updated for mandatory one-shot invocation approval, late-registration blocking, plugin import refusal and exact built-in instance trust.
- This remains an in-process authorization boundary, not a sandbox. First-party built-ins still execute in the Yuki process; a separate OS-enforced sandbox and a trusted isolated plugin host remain future requirements.
- Commits: `56798f2`, `1e8d4cd`, `84d30ef`, `4c55c02`, `d1158f2`, `a721b26`, `9e3ead0`, `0ce19cb`.
- Exact-head CI must complete before this change is treated as validated. No local test execution or production acceptance is claimed.


### Consent-race regression and reservation-stack refresh — 22 December 2026

- Added `test_consent_revocation_between_commit_and_learning_write_is_fenced` to `tests/test_task_runtime_learning.py`. It forces consent revocation after the task's terminal event commits but before the post-commit learning write, then verifies the old consent epoch cannot record a signal or be backfilled after consent is re-enabled.
- Commit: `c683850005269e68955f477a1a22ed6265071d0c`.
- This supplements the existing owner-resolution, post-commit recovery, idempotency, and consent-generation tests. It does not train or update foundation-model weights; it protects the opt-in structured experience ledger.

**Reservation-bound inference PR review refresh**
- Recompared PR #1087 against current `main`: 60 commits ahead / 846 behind, with changes spanning the API, pairing, reservation, inference-job, and related tests.
- Recompared PR #1088 against current `main`: 289 commits ahead / 846 behind; its 12-file stack contains 3,929 additions and 161 deletions. It is not a small or independently mergeable patch.
- The PR contains useful durable-saga ideas, but the current branch must not be merged wholesale. Port only after reconciling the current encrypted inference-payload contract, keyring lifecycle, owner/device/task/job/reservation/fencing tuple, exact lock order, idempotent crash recovery, lease renewal, terminal release, and revocation behavior. Do not enable reservation-backed dispatch before those acceptance tests pass.
- Issue #576 remains open. No PR was created, merged, closed, or force-updated; no branch was deleted.

**Validation status**
- The latest observed mainline push workflow snapshot for `aab9e6d` had 14 completed successful workflow runs and three pending runs (quality gates, capability contract gate, and native desktop packages). This is not a green full-suite result.
- The new consent-race regression has been committed directly to `main`; its exact-head CI result must be checked separately. No local test execution is claimed.


### Executable-plugin documentation correction and branch refresh — 22 December 2026

- Updated the README plugin section to match the current security implementation: executable in-process Python plugin discovery is retired and fail-closed; `core/plugin_loader.py` is a compatibility shim and `SkillRegistry.defaults()` rejects enabled executable discovery. Installed skill packs are data-only and still pass through the ordinary approval boundary.
- Removed obsolete setup instructions that told operators to enable plugin discovery or use a wildcard trust list. A future executable plugin host requires manifest-bound code identity, persistent per-invocation approval, isolated execution, and security acceptance tests.
- Commit: `6fbccf011c39c7f9c140ec92c1c18eaf4bb107f0`.

**Refreshed open-branch comparisons against `main`**
- PR #1444 host worker process manager: branch is 356 commits ahead / 808 behind; 97 changed files. PR #1445 deployment composition: 361 ahead / 808 behind; 99 changed files. These are a dependent branch stack and must not be merged wholesale; recover narrow lifecycle contracts only after reconciling current activation, health, manifest, and process ownership APIs.
- PR #1073 account-scoped desktop memory: 129 ahead / 849 behind; 18 changed files. Review security semantics against the current owner-memory service before any port.
- PR #1595 preference learning and the #1606/#1608/#1610/#1611 conversation-erasure/cloud-consent stack are heavily divergent from current `main` (the compare API reports 300-file result caps for several of these). They are not safe bulk-merge candidates. Reconcile owner identity, consent, deletion fences, and trusted host composition as one coherent set of contracts.
- Branch comparisons were read-only. No branches were pushed, pulled, deleted, or force-updated. No PR was created, merged, or closed.

**Validation snapshot**
- Latest observed push workflows for `6fbccf0`: most suites were queued or in progress; quality gates were pending, desktop packaging pending, and dependency audit / read-tool integration in progress. No full-green status is claimed.
- The consent-race regression from `c683850` was committed directly to `main`, but its workflow attempt was cancelled by subsequent pushes before it completed. It still needs a non-cancelled exact-head run and an observed passing result.
- No local test execution or production acceptance is claimed.


### Specialist heartbeat lifecycle test and worker deployment branch audit — 22 December 2026

- Added terminal-path assertions in `tests/test_specialist_worker.py` proving the named lease-renewal heartbeat thread is no longer alive after both successful task completion and redacted handler failure.
- The existing worker suite already covers long-running lease renewal, cancellation fencing, blocked renewal with bounded join, renewal outage without false terminal failure, and redacted handler failure. The new assertions close a specific cleanup-observation gap; they do not replace OS-level process supervision.
- Commits: `3daa36f`, `5389220`, `4a8b6f4`.

**PR #1444 / #1445 selective recovery decision**
- Refreshed PR #1444 host-worker branch against `main`: 356 commits ahead / 809 behind. Its 4-file patch introduces `automation/worker_process_manager.py`, but it assumes `AgentActivationRegistry`, activation-bound `SpecialistTaskWorker` construction, `WorkerSupervisor.run_forever`, and health-store supervisor composition that are not present in the current mainline APIs.
- The proposed manager delegates process creation to a host adapter and explicitly does not provide OS isolation itself. Its tests use a fake in-process adapter; these tests cannot establish production process isolation. Do not port this module as a completed deployment feature.
- PR #1445 remains a dependent deployment-composition branch. Recover only after the activation, manifest, health, worker authorization, and host-owned process lifecycle contracts are implemented and tested together against current mainline interfaces.
- No PR was created, merged, closed, or force-updated; no branches were deleted.

**Issue and validation status**
- Issue #558's core heartbeat behavior is already represented on `main`; it remains open pending exact-head cross-platform acceptance and lifecycle edge-case verification.
- Issue #562 remains open: spawned provider process isolation exists, but OS-enforced per-child memory limits, fleet-wide process admission, repeated startup/shutdown acceptance, and complete production composition remain outstanding.
- The latest exact-head CI lookup for `4a8b6f4` had not yet returned workflow runs. No local test execution or production acceptance is claimed.


### Mainline refresh and reservation-bound inference audit — 22 December 2026, 15:28 UTC

**Repository state**
- Canonical branch: `main`.
- Observed main HEAD: `c355c89b9fd2994659b4f8b97a491cae0877666c` (`docs: record capability branch reconciliation scan`).
- The recursive tree confirms the canonical `main.py` entrypoint and the modular `core/`, `automation/`, `api/`, `providers/`, `learning/`, `knowledge/`, `intelligence/`, `skills/`, `ui/`, and `tests/` areas remain present. Preserve lazy dispatch in `main.py`; do not move subsystem implementation into the launcher.
- A branch search returned the first 100 branch names and a continuation cursor. This is a partial inventory, not an exhaustive review of every branch. Reservation-related branch names include the historical reservation-binding, lease-fencing, scheduler, pairing-lock, cancellation, and revocation lines; none was pushed, pulled, merged, deleted, or force-updated during this audit.
- The open-PR search returned 100 recent records. Notable still-open capability families include #1087/#1088 reservation binding and recovery, #1595 consent-gated preference learning, #1606 owner erasure/runtime integration, and #1444/#1445 worker deployment. Their existence is not proof of compatibility or acceptance.

**Exact-head workflow snapshot**
- Push workflows for this HEAD: Yuki quality gates (pending), dependency manifest audit (pending), native desktop packages (in progress).
- Completed successfully in the returned snapshot: execution evidence staging tests, Phase 82 capability contract gate, Phase 93 engineering workflow, workflow engine safety tests, durable workflow store tests, built-in authentication security tests, Phase 91 specialist read-tool integration, Phase 90 authorized task retries, Phase 84 specialist agent coordinator, Phase 85 specialist handler worker, Phase 89 supervised worker recovery, Phase 92 approved workspace changes, Phase 88 authorized read-only tools, and Phase 83 unified task runtime.
- These completed jobs are useful evidence but do not substitute for the still-pending full quality gate, dependency audit, or desktop packaging. The full release gate is not green. The Actions API returned no job records for the overall quality-gate run at the time of this audit; do not infer individual test results from that empty response.
- No local test execution is claimed.

**Issue #576 — reservation-bound inference remains a release blocker**
- Current `core/device_resource_reservations.py` contains a separate SQLite reservation ledger with capacity checks, idempotency, expiry, fencing, renewal/release and active-reservation callback locking.
- Current `core/inference_jobs.py` still persists and fences job claims independently; its job schema and claim result do not bind a reservation ID and reservation fencing generation. The cipher integration is optional at the service constructor; production composition must continue to use the strict encrypted runtime factory and must not silently fall back to plaintext.
- The local inference worker still lacks the complete reservation validator plus coordinated job-lease/reservation-lease heartbeat and dual-fence completion check. The launcher constructs reservation services separately rather than composing a complete reservation-bound inference saga.
- Separate SQLite databases do not provide a cross-database atomic transaction. Do not add partial reservation columns or enable reservation-backed dispatch without a durable operation journal/outbox, idempotent compensation, fixed lock order, startup reconciliation, cancellation/completion/revocation fencing, and crash/race/restart tests.
- PR #1087/#1088 remain source material only. Their reservation lifecycle must be reconciled with current mainline APIs and encryption/key-management requirements; do not cherry-pick the stack wholesale. Preserve the no-automatic-replay rule for uncertain provider work.
- Issue #576 remains open. No PR was created, merged, or closed by this audit.

**Next engineering sequence**
1. Finish the operation-intent/journal contract and versioned migration before binding reservation identity to a job.
2. Implement and test idempotent reserve/bind, cancel/release, complete/release, expiry, device revocation and restart reconciliation against the current two-database lock order.
3. Add worker-side reservation validation, bounded dual heartbeat, and rejection of late results after either fence is lost.
4. Run focused reservation/inference suites and full exact-head Linux/macOS/Windows CI before enabling the path.
5. Continue reviewing the remaining PR/branch inventory by dependency family; prefer narrow recovery and keep all accepted changes directly on `main`.

This audit records repository and workflow evidence only. It does not claim production readiness, complete historical branch coverage, or AGI/ASI capability.


## 22 December 2026 — inference cancellation race hardening and capability branch triage

### Mainline implementation

- Current `main` before this test commit was `607472aa3a0795e4af9f88b8d8afdd12de389454`.
- Commit `ff1a91d79f93e559182204e1e3735e92b53cc495` adds two concurrency regressions to `tests/test_inference_jobs.py`:
  - `test_cancellation_and_completion_race_has_one_terminal_winner` races owner cancellation against a device completion attempt and verifies exactly one terminal state wins, terminal lease fields are cleared, and cancelled work cannot persist a result.
  - `test_cancellation_racing_with_lease_renewal_cannot_resurrect_claim` races cancellation against renewal and verifies the durable final state remains cancelled with no active lease.
- These tests exercise the existing shared SQLite transaction/fencing boundary; they do not implement the reservation saga or claim that concurrency behavior has passed until exact-head CI completes.
- `main.py` was rechecked and remains the lightweight lazy dispatcher. No entrypoint change was needed.

### Exact-head CI for `ff1a91d`

At the latest query:
- Completed successfully: dependency manifest audit, durable workflow store tests, workflow engine safety tests, execution evidence staging tests, and Phase 93 engineering workflow.
- In progress: Phase 83 unified task runtime, Phase 91 specialist read-tool integration, Phase 92 approved workspace changes, Phase 85 specialist handler worker, Phase 90 authorized task retries, Phase 88 authorized read-only tools, Phase 89 supervised worker recovery, Phase 82 capability contract, built-in authentication security, Phase 84 specialist coordinator, and native desktop packages.
- Pending: Yuki quality gates.
- The exact-head workflow set is not green. No local test run is claimed.

### Historical capability PR triage

Exact comparisons were made against the current `main` head. The GitHub compare API caps file details at 300 entries for large stacks, so these are scale/divergence signals, not complete file inventories.

| PR | Head vs main | Assessment |
|---|---:|---|
| #1595 consent-gated preference learning | 1,554 ahead / 752 behind; diverged; 300-file response cap | Do not merge. Its base is an intermediate approval/sandbox branch. Recover individual learning semantics only after checking current `learning/` consent, owner identity, deletion and task-runtime boundaries. |
| #1606 conversation erasure/runtime integration | 2,756 ahead / 752 behind; diverged; 300-file response cap | Do not merge wholesale. It includes valuable reservation, erasure, consent, provider and worker work, but spans security-critical modules and an intermediate base. |
| #1498 shared Brain/application runtime | 1,058 ahead / 752 behind; diverged; 300-file response cap | Do not merge. Reconcile runtime ownership and lifecycle component-by-component; keep `main.py` lazy. |
| #1513 bounded execution specs/awareness | 2 ahead / 746 behind; diverged; 3 files | The bounded execution-spec file is already present and more defensive on main. Its awareness files are candidate source only; the PR adds no tests for them and the service depends on task/worker reader contracts. Do not port without verifying those APIs and adding authorization, bounds, redaction and lifecycle tests. |
| #1519 persistent skill review | 298 ahead / 752 behind; diverged; 103-file response | Do not merge. Its branch is based on an intermediate skill-approval branch; main already has the exact-instance/one-shot authorization boundary. Recover only any missing isolated tests after comparison with current implementation. |

Branch enumeration is paginated; the first two pages have been reviewed as inventory only, not every branch. The branch search returned a further cursor, so no claim of exhaustive branch review is made. No branch was merged, deleted, or force-updated. No PR was created or closed.

### Next safe engineering steps

1. Wait for exact-head cancellation-race CI and inspect failures before adding more lifecycle behavior.
2. Continue reservation saga design only against current encrypted job service and reservation ledger; preserve operation-bound authenticated encryption, exact owner/device/job/reservation/fence tuple, durable intent, reconciliation, dual lease renewal and no replay.
3. Review #1595 and #1606 by bounded dependency groups rather than file-count or PR title.
4. Recover operational-awareness source only after the task-summary and worker-registry APIs, authorization and data-provenance contracts are verified on main.


## Quality-gate regression triage — 2026-12-23

Verified against main `851db625b6152b1e976e40ca05b54af2e075ee08` (workflow run `51243350674`). The quality-gates workflow was still in progress when inspected. Its matrix reported:

- Installed CLI Python 3.11 / Ubuntu: success.
- Installed CLI Python 3.12 / Ubuntu: success.
- Installed CLI Python 3.10 / Ubuntu: success.
- Installed CLI Python 3.10 / Windows: success.
- Installed CLI Python 3.11 / Windows: success.
- Installed CLI Python 3.12 / Windows: success.
- Desktop Qt offscreen smoke / Ubuntu: success.
- Isolated provider process tests / macOS: success.
- Full suite Python 3.11 / Ubuntu: failed.
- Full suite Python 3.12 / Ubuntu: failed.
- Full suite Python 3.11 / Windows: failed; its log download was unavailable during triage.
- Full suite Python 3.10 / Ubuntu: still running at inspection.

The accessible Ubuntu full-suite logs contain multiple test FAIL/ERROR markers, including skill approval/discovery, CLI packaging, desktop backup, device reservations, distributed CPU scheduling, durable task/skill execution, GitHub skill import, inference API and isolated-provider cancellation coverage. The runner received a shutdown/cancellation signal before the final unittest failure summary was emitted. Therefore these markers are not yet sufficient to assign a root cause to every test; do not label them flaky or change expected behavior without reproducing the specific failure and obtaining its traceback. The Windows log artifact was unavailable, so no Windows root cause is asserted.

**Triage action:** treat the full-suite gate as failed/blocked despite successful installed-CLI and desktop smoke jobs. Re-run the failing test groups independently on the affected Python/platform combinations, preserve full traceback artifacts, then fix implementation defects or genuinely platform-specific test assumptions with regression coverage. Do not weaken security assertions or merge stacked PRs to bypass the gate. No code behavior was changed by this triage note.

## 23 December 2026 — specialist audit PR #1541 reconciliation

A fresh comparison of draft PR #1541 against main confirms that its core audit capability is no longer missing:

- `automation/specialist_tool_audit.py` is present on main with bounded append-only SQLite storage, correlated events, hash-chain verification, capacity refusal, payload bounds, and an audited read-tool callback.
- `automation/specialist_read_tool_adapter.py` already composes the audit callback into the authorized read-only workspace tool path.
- `api/specialist_tool_audit.py` and `tests/test_specialist_tool_audit_api.py` are present on main for authenticated, read-only audit access.
- The main Phase 91 workflow already compiles and exercises the newer adapter, ledger, API, and worker surfaces.

PR #1541 is therefore not a safe candidate for wholesale integration: its patch modifies the older `automation/manifest_authorized_read_tools.py` path, which is absent from current main, while current main uses `specialist_read_tool_adapter.py` and the newer authorized-read-tool contract. Recreating the old path would duplicate authorization and audit logic.

**Remaining integration question:** verify whether the current launcher/application composition creates and owns the audit database, injects the same store into the audited specialist handler and authenticated audit API, and closes it through the host lifecycle. The presence of the ledger and API modules alone does not prove they are exposed in a live runtime. Until this is verified and tested, describe the audit API as implemented but do not claim it is mounted in production.

No code behavior was changed in this reconciliation. PR #1541 remains open and unmerged; no PR or branch was created, merged, closed, or deleted.

## 23 December 2026 — reservation saga and conversation deletion branch audit

### Reservation-bound inference PR #1088

A fresh review of the open draft PR #1088 and its current patch confirms that it contains a substantial cross-store reservation saga: durable reserve/bind intents, owner idempotency, cancellation/completion intents, exact reservation/device/job/fencing checks, startup and worker-poll reconciliation, expired-lease recovery, revocation fencing, and crash/race regressions.

It is not safe to merge or transplant wholesale onto current main:

- Current main's `InferenceJobService` has a newer operation journal whose reservation secret and completion result are encrypted with operation-bound AAD; PR #1088's visible patch adds legacy plaintext `result_text` / `error_code` journal columns and an older schema shape. Importing those columns would regress the encrypted-journal contract.
- Current main does not inject a `DeviceResourceReservationService` into `InferenceJobService`; the launcher constructs the reservation ledger separately and supplies it only to `DeviceAgentService`. Reservation-bound job claims, renewals, completions, cancellation and worker polling are therefore not proven end-to-end on main.
- PR #1088 is a large, long-lived stack (229 commits) and its patch spans inference API, runtime, reservation ledger and job state. GitHub currently reports it mergeable, but that is not evidence of semantic compatibility or a passing current-main quality gate.

**Recovery direction:** use #1088 as a behavioral/specification source, not as a merge candidate. Port the smallest missing transitions into the current encrypted operation journal, preserve authenticated encryption and no-plaintext persistence, then add crash-boundary, lock-order, dual-lease and concurrency tests. Do not enable reservation-backed dispatch until those tests and exact-head CI pass.

### Permanent conversation deletion PR #1597

PR #1597 recovers owner-scoped permanent conversation deletion behind a generation-lease barrier, with authenticated DELETE API and linked-history cascade tests. It is draft, targets an intermediate integration base, and GitHub reports it non-mergeable. Review the store transaction and active-generation barrier against current main before selective recovery; preserve explicit cross-store, backup and retention limitations. Do not transplant its API/store changes wholesale.

### Runtime and canonical launcher branch review

The current main `main.py` is already a small lazy dispatcher. The branches `architecture/canonical-main-entrypoint`, `architecture/lightweight-canonical-launcher`, and `brain/main-entrypoint-specialist-wiring` are each heavily behind main and modify the entrypoint; do not replace the current launcher with their historical copies. `brain/local-brain-application-runtime` is also highly divergent and should be treated as a source for isolated contract comparisons only.

No PR was merged or closed, and no branch was created, deleted, or force-updated by this audit.

## 23 December 2026 — specialist deployment and cloud-consent PR reconciliation

### PRs #1445 and #1446 — specialist process deployment

The deployment-composition PR #1445 is not directly portable to current main. Its proposed module imports `automation.worker_process_manager`, `automation.worker_supervisor`, `automation.agent_activation` and `automation.agent_health`, and constructs a `SpecialistTaskWorker` with an activation-registry/heartbeat API that does not match the current mainline worker constructor. Those deployment modules are absent from the current main tree. The patch is therefore a historical architecture proposal, not a safe small merge.

PR #1446's immediate-process-exit check modifies the same absent `automation/worker_process_manager.py` abstraction. Current main has a different worker lifecycle and no such process-manager module. Do not add the old manager solely to apply this check; first define the current host process adapter and readiness contract, then test startup failure and liveness against that implementation.

### PR #1611 — trusted cloud-consent composition

The PR's cloud authorization gateway/principal/policy-revision injection is not missing in its original form on main. Current main has a newer request/task-bound owner-consent enforcement path at the provider boundary (`HybridProvider.generate_for` and provider factory/runtime composition). The PR's older gateway signature should not be transplanted without comparing it to the current consent grant, principal, classification, destination and policy-revision contracts. Preserve the current fail-closed provider boundary; an allowlist or boolean consent flag must never authorize cloud dispatch by itself.

### Current exact-head CI snapshot

At main commit `719e0aa3a8690dc035f414fc7ef82a4c5e00409d`, the overall Yuki quality gate was queued, and desktop packaging plus several focused jobs were still running. Component jobs for dependency audit, workflow store, workflow engine safety, capability contract, authorized read-only tools and built-in authentication had completed successfully. This is a partial snapshot only; it is not a green release gate.

No code behavior changed in this reconciliation. No PR was created, merged or closed, and no branch was deleted.


## 23 December 2026 — exact mainline and legacy-stack refresh

### Canonical head and CI

- Canonical `main` is `01cd3e98404941cd2f6051d1e35cb1e802b71d1b` (`docs: reconcile specialist deployment and cloud consent PRs`).
- The exact-head push query returned 17 workflow runs: 16 completed successfully and the overall `Yuki quality gates` workflow remained pending at run `51250709970`. The native desktop package workflow completed successfully. The overall quality gate is not green until that run completes successfully.
- The current commit changes this backlog document only. No source-code tests were run locally in this environment.

### Reservation-bound inference — issue #576 and PR #1088

Current main has progressed beyond the original issue description: `core/inference_jobs.py` now contains a bounded encrypted reservation-operation journal with durable intent, encrypted reservation-secret/completion payload fields, outcome recording, state transitions, owner-scoped reads and bounded pending-operation scans. The schema rejects the older plaintext journal columns.

The lifecycle is still incomplete and dispatch must remain disabled for reservation-bound execution:
- `InferenceJobService` has no injected `DeviceResourceReservationService` dependency.
- `api/launcher.py` constructs the reservation ledger separately; it is not wired into the inference job service.
- `automation/local_inference_worker.py` renews only the job lease, not the reservation lease.
- Job claims, provider dispatch, completion, cancellation, device revocation and recovery are not yet one end-to-end reservation-fenced saga.
- The worker must continue to reject late results after lease loss and must not automatically replay uncertain provider operations.

PR #1088 remains a draft, mergeable historical implementation with 12 files and a large patch. It is useful as a behavioral reference for reserve/bind, recovery, release and fencing, but its older operation-journal schema includes plaintext completion-result fields and older service interfaces. Do not merge or cherry-pick it wholesale. Port only invariants that fit the current encrypted journal and current worker/runtime contracts, with migration, restart, race and failure tests.

### Specialist audit — PR #1541

Main already contains the hash-chained bounded audit store, audited read-tool adapter, correlated authorization/execution events and authenticated read-only audit API. The remaining gap is application lifecycle composition: `api/launcher.py` does not construct/own the audit store, inject it into trusted worker handlers, or mount the audit API under the same trusted owner/service identity. `api/runtime.py` currently composes conversation APIs but does not own the specialist audit lifecycle. PR #1541 targets an older manifest-authorized read-handler interface; recover the lifecycle and trusted-identity requirements selectively, not the obsolete handler implementation.

### Other reviewed stacks and branch inventory

- PR #1595 (consent-gated preference learning) remains a large, non-mergeable 41-file draft. Current consent-aware learning exists on main; compare individual missing behavior and tests before any port.
- PR #1593 (intelligence assessment/ASI catalog) overlaps the existing mainline `intelligence` package and evidence-based roadmap. Do not duplicate the catalog or make AGI/ASI claims.
- The branch search returned the first 200 branch names across two pages, including many architecture, Brain runtime, audit, feature and dependency branches. These are discovery results, not a full branch audit; high-divergence branches remain source references only. No branch was pulled, force-updated or deleted.

### Integration decision

Keep `main.py` as the lightweight canonical dispatcher. Continue modular composition through runtime factories and owned-resource lifecycles. The next implementation gate is the reservation saga, followed by specialist audit runtime ownership and exact-head cross-platform quality-gate completion. Do not enable remote reservation-backed inference or declare production readiness until their acceptance suites and the overall release gate pass.

No PR was created, merged or closed, and no branch was deleted.


## 23 December 2026 — skill-governance capability gap correction

A direct source-path comparison against current `main` found that the historical skill-governance work needs to be split into two distinct capabilities; treating the entire PR #1592 as already superseded would be inaccurate.

### Existing on main: execution authorization

- `core/approved_skill_runtime.py` exists and requires persistent review for non-built-in skills, exact registered-instance trust for built-ins, and fresh one-shot invocation authorization.
- PR #1519 and the trusted-built-in-dispatch portion of PR #1592 are not safe wholesale merge candidates because their integration lineage and call contracts differ from current main. Preserve the stricter current execution boundary.

### Missing on main: skill-improvement proposal governance

The following source paths from the #1592 lineage are absent on current main (404 on the exact main ref):
- `core/skill_improvement_proposals.py`
- `core/authorized_skill_proposals.py`
- `core/skill_artifact_store.py`
- `core/skill_proposal_evidence.py`
- `core/skill_proposal_promotion_gate.py`
- `api/skill_proposals.py`

The PR's historical description and patch define a separate owner-scoped workflow for proposing skill improvements, storing immutable candidate artifacts, verifying evidence digests, and requiring an independent review before promotion preflight. This is distinct from approving a skill for execution. The old API/runtime composition is tied to an intermediate integration base and must not be copied wholesale.

### Safe recovery requirements

- Recover the metadata-only proposal ledger, immutable artifact staging, evidence verifier and promotion preflight as isolated modules with current private-SQLite path protections and current owner identity.
- Bind submit/read operations to the authenticated owner; bind review/rollback operations to explicit administrative authorization and durable audit.
- Treat a promotion receipt as a handoff only. It must not import, register, activate or execute candidate code.
- Keep rollback fail-closed until it is atomically composed with the trusted registry's revocation mechanism.
- Add cross-owner isolation, malformed/duplicate JSON, evidence path traversal, digest mismatch, immutable artifact, reviewer separation, audit failure, crash durability and Windows/Linux tests.
- Integrate the API only through the current runtime composition and owned-resource lifecycle. Do not add another launcher or bypass `main.py`.

This is a genuine capability gap worth recovering selectively; it is not a reason to merge the non-mergeable draft PR. No source code was changed in this audit, and no PR or branch operation was performed.


## 23 December 2026 — selective recovery of skill improvement governance

### Implementation pushed directly to main

Recovered the isolated skill-improvement governance capability from the useful parts of draft PR #1592, adapting it to the current mainline security helper, authenticated identity service and API runtime rather than merging its divergent branch.

New core modules:
- `core/skill_improvement_proposals.py`: owner-scoped, versioned proposal ledger; bounded rationale/evidence schemas; independent reviewer separation; transactional state transitions; immutable append-only SQLite audit events.
- `core/skill_artifact_store.py`: bounded SHA-256 content-addressed staging, exclusive file creation, fsync durability and re-hashing on reads.
- `core/skill_proposal_evidence.py`: bounded read-only evidence/artifact digest verification under an operator-configured root; rejects traversal, symlinks and non-regular/oversized files.
- `core/skill_proposal_promotion_gate.py`: revalidates the approved base manifest, immutable artifact and evidence digests; returns a verification receipt only and explicitly reports `registered=false`, `activated=false`, `execution_permitted=false`.
- `core/authorized_skill_proposals.py`: derives owner/author/reviewer identity from live `BuiltInAuthService` sessions and enforces the current `workflow:approve` permission for review/operator preflight.

Runtime/API integration:
- `api/skill_proposals.py`: bounded session-authenticated owner-scoped proposal API; rejects duplicate JSON keys, unknown request fields and malformed payloads; review identity is server-derived; rollback route returns 409 until trusted registry revocation can be made atomic.
- `api/runtime.py`: composes the optional API wrapper and validates that the service uses the exact runtime auth instance.
- `api/launcher.py`: creates the ledger, artifact store and evidence root beneath the existing private profile directory, then injects the authorized service into the canonical runtime.
- `main.py` remains unchanged and continues to dispatch the web runtime lazily.

Tests added:
- proposal ledger lifecycle, owner isolation and immutable audit;
- artifact staging, concurrent idempotency and tamper detection;
- evidence traversal/symlink/size rejection;
- promotion digest revalidation and no-activation contract;
- session, role and reviewer separation;
- authenticated HTTP API and disabled rollback route.

A focused GitHub Actions workflow was added for Python 3.11/3.12 on Linux and Windows. At the time of this entry, its four matrix jobs were queued/in progress and no test conclusion had been returned. The full Yuki quality-gates workflow was also pending. These changes are therefore implemented but not yet accepted as passing CI.

### Remaining limitations

- Candidate artifact ingestion is a trusted in-process/operator operation; there is no public upload or self-modification endpoint.
- Evidence must be staged by a trusted operator under the private evidence root.
- An approved proposal is not a trusted skill, is not installed, and cannot execute. The current persistent skill review and per-invocation approval controls remain mandatory.
- Proposal-ledger rollback is not deployment rollback and remains disabled until exact registry revocation is atomically composed and audited.
- The filesystem verifier documents a residual concurrent-mutation limitation; it is not an OS sandbox or a substitute for isolated CI.
- No AGI/ASI capability is claimed; this feature provides a governed mechanism for recording and reviewing proposed skill improvements.

No PR was created, merged or closed; no branch was deleted. The historical #1592 draft remains open and unmerged.


### Validation correction — launcher syntax and matrix results

The first focused workflow attempt exposed a real indentation error in the newly composed `api/launcher.py`; all four matrix jobs failed at the compile step before tests ran. This was corrected in commit `bd48303658e11f4a2d6d17d5375693decf4cd4d9`.

The rerun on that corrected composition completed successfully across all four focused matrix combinations:
- Ubuntu / Python 3.11
- Ubuntu / Python 3.12
- Windows / Python 3.11
- Windows / Python 3.12

Those runs passed module compilation and the proposal ledger, artifact store, evidence verifier, promotion gate, authenticated service and HTTP API tests. This result validates the focused suite at that corrected code head. A further runtime-composition regression test was then added to `tests/test_api_runtime.py`, and the focused workflow was extended to run it. That newer workflow is pending/in progress; its result is not yet claimed. The full Yuki quality gate also remains pending.


## 23 December 2026 — reservation saga re-audit at `06db5c7b2ebd16a76fc99a0c5d2513d2738b8c73`

This section supersedes any earlier broad statement that the reservation operation journal itself is missing. The current mainline already contains a substantial encrypted journal and reservation-ledger primitives; the missing capability is their end-to-end orchestration.

### Existing mainline primitives

- `core/inference_jobs.py`: encrypted `inference_reservation_operations` journal; owner/idempotency uniqueness; operation-bound AAD; encrypted reservation-secret and completion-result payloads; pending provider-outcome persistence; compare-and-set terminal transitions; bounded pending scans; fail-closed schema checks.
- `core/device_resource_reservations.py`: independent reservation ledger; capacity admission; idempotency; fencing; `with_active_reservation` callback guard; device renewal/release; bounded expiry.
- `automation/local_inference_worker.py`: killable provider executor and bounded job-lease heartbeat; reservation heartbeat is not implemented.
- `api/launcher.py`: constructs the reservation ledger separately and does not inject it into `InferenceJobService`.
- `core/device_agent.py`: device revocation invalidates active reservation leases before pairing revocation commits, but does not atomically fence associated inference jobs.

### Historical recovery source

PR #1087 remains open/draft and its head compares with current main as 60 ahead / 972 behind. PR #1088 remains open/draft and compares as 289 ahead / 972 behind. Both are deeply divergent. Their historical saga behavior and race tests are useful design references only; their old journal schema is incompatible with the current encrypted operation journal. Do not merge wholesale or cherry-pick a full historical file.

### Implementation acceptance sequence

1. Add a versioned job-to-reservation binding and validate exact owner, device, task/job identity, reservation ID and fencing generation.
2. Build reserve/bind/reconcile/cancel/complete operations on the existing encrypted journal and reservation ledger, using provider idempotency and authoritative outcome lookup. Never replay an uncertain inference operation.
3. Preserve lock order: pairing/jobs database first, reservation ledger second. Use the active-reservation callback guard around dependent state transitions; do not claim cross-database atomicity.
4. Extend the worker heartbeat to renew both leases. Loss of either fence must cancel/stop provider execution and reject late output.
5. Release or quarantine capacity idempotently on completion, cancellation, expiry and device revocation.
6. Test reserve-before-bind crashes, bind-before-ack crashes, restart reconciliation, duplicate idempotency, stale fences, dual-lease loss, completion/cancel/heartbeat races, revocation, SQLite contention and Linux/Windows/macOS behavior.
7. Keep reservation-backed dispatch disabled until the exact-head acceptance suite passes.

### Validation snapshot

- The focused skill-improvement safety matrix passed on Linux and Windows with Python 3.11 and 3.12.
- The full Yuki quality-gates workflow for this mainline snapshot remained pending; no full-suite pass is claimed.
- Issue #576 was refreshed with this source audit and the implementation acceptance sequence.

No PR was created, merged or closed; no branch was deleted.

## 23 December 2026 — exact-head CI and branch recheck

Rechecked the repository after the reservation source audit. The canonical `main` head at the time of inspection was `d063c9e489c5307b0a7a6e44412786fbc1f4dea9`.

### Exact-head CI snapshot

The push-triggered workflow query returned these completed successes:
- Built-in authentication security tests
- Phase 82 capability contract gate
- Phase 83 unified task runtime
- Phase 84 specialist agent coordinator
- Phase 85 specialist handler worker
- Phase 88 authorized read-only tools
- Phase 89 supervised worker recovery
- Phase 90 authorized task retries
- Workflow engine safety tests
- Durable workflow store tests
- Execution evidence staging tests
- Dependency manifest audit

The following remained pending or queued when checked:
- Full Yuki quality gates (workflow run `51253329800`; job list had not yet materialized)
- Phase 91 specialist read-tool integration (run `51253329937`; Ubuntu and Windows jobs queued)
- Phase 92 approved workspace changes (run `51253329884`; job list had not yet materialized)
- Phase 93 engineering workflow (run `51253329955`; job list had not yet materialized)
- Native desktop packages (queued)

This is a point-in-time status only. No full-suite pass or release acceptance is claimed.

### Branch comparison refresh

Against current `main`:
- Reservation-binding PR #1087 head: 60 commits ahead / 973 behind; 12 changed files.
- Reservation-cancellation PR #1088 head: 289 ahead / 973 behind; 13 changed files.
- Preference-learning branch: 1,554 ahead / 866 behind, with broad runtime and workflow divergence.
- Owner-memory-erasure branch: 1,692 ahead / 866 behind, with broad API/runtime divergence.
- Canonical-entrypoint branch: 3 ahead / 866 behind; only `main.py`, `pyproject.toml` and CLI packaging tests differ in the compare result.

The reservation branches remain specification/test references, not merge candidates. The preference and erasure branches need capability-by-capability comparison against the newer mainline consent, memory and conversation contracts. The small canonical-entrypoint branch still requires patch review before any recovery; its age alone does not establish correctness.

No branch was pulled, force-updated or deleted. No PR was created, merged or closed. Reservation-backed dispatch remains gated off pending end-to-end acceptance.

## 23 December 2026 — owner erasure and conversation deletion reconciliation

### Conversation deletion capability is already on main

Rechecked draft PR #1597 against the exact mainline source rather than treating the PR title as evidence of a missing feature.

Current main already provides:
- Authenticated `DELETE /v1/conversations/{id}`, with the owner derived from the authenticated session.
- Non-disclosing 404 behavior for missing or foreign-owner conversations.
- Transactional `BEGIN IMMEDIATE` deletion guarded by owner identity, generation leases and running generation records.
- Cascading deletion of the conversation's messages, leases and generation records.
- API checks for active in-process generations.
- Tests for authentication, owner isolation, cascade, repeat deletion and active-generation refusal.

The core single-conversation deletion capability from #1597 was selectively recovered earlier (commit `48d803221f53db4347c30c992357b696001d6258`). Do not re-port or merge this portion.

### Remaining gap: account-wide erasure fence

Current `core/conversation_store.py` does not contain the durable owner-work fence or account-wide erasure coordinator proposed by the #1598/#1606 lineage. Current `core/owner_memory_service.py` serializes companion-memory writes and consent changes with a per-owner lifecycle file lock, but disabling memory consent only disables future writes/retrieval; it intentionally does not delete stored memory. That is not equivalent to account-wide erasure.

The #1606 integration branch is a large stacked change set (272 files in the review discussion) and has already been identified as incompatible for wholesale integration. Its owner-fence concept is valuable, but the durable erasure ledger, coordinator, registered-store adapters, API/runtime composition and recovery worker must be reconciled as one explicit lifecycle contract. Do not copy an isolated fence table without a coordinator capable of setting, checking, draining and clearing it safely.

### Required narrow recovery sequence

1. Inventory every owner-scoped data class and artifact: conversations, companion memory, learning/preferences, vector indexes, OAuth/device credentials, skill proposals and generated exports/backups.
2. Define one durable erasure request/epoch ledger with authenticated owner identity, idempotent stages, bounded retries and append-only audit.
3. Establish a write fence at each participating store's own transaction/lock boundary before cleanup begins. Cross-database fencing must not be described as atomic unless a real coordinator protocol proves it.
4. Add store-specific deletion adapters that report counts/digests and verified terminal state; preserve shared keys and other owners' data.
5. Make partial cleanup restartable, and test concurrent writes vs erasure, process crashes, retries, stale epochs, backups/exports and Windows/Linux/macOS behavior.
6. Keep account-wide erasure unadvertised and unavailable until all required stores are registered and the exact-head acceptance suite proves the lifecycle.

### Branch/PR handling

PR #1597 remains open/draft as a historical source; its individual conversation-deletion capability is already on main. PR #1598 remains open as the durable account-erasure ledger source. PR #1606 remains open/draft as a broad integration candidate; it is not a wholesale merge candidate. No PR was created, merged or closed and no branch was deleted.

This is an implementation gap, not an AGI/ASI feature. Long-term adaptive memory must remain owner-controlled, consent-aware and erasable; ordinary conversations do not silently train foundation-model weights.
## 2026-12-23 — reservation-ledger fenced transition primitives

Selective recovery from the behavioral contract in draft PRs #1087/#1088 has started on current main without importing their historical InferenceJobService implementation or schema.

Implemented directly on main:
- DeviceResourceReservationService.renew_active_reservation(...) validates owner, device, task, reservation ID, fencing generation, active status and expiry while holding the reservation-ledger write transaction. It extends the lease without shortening an existing live expiry and executes the dependent callback before commit.
- DeviceResourceReservationService.release_active_reservation(...) applies the same exact identity/fence checks, transitions the reservation to released and executes the dependent callback before commit.
- Callback failure rolls the ledger mutation back. Callers must acquire the shared pairing/jobs database write transaction first, then call these methods, preserving the documented pairing/jobs DB -> reservation ledger lock order. These helpers do not claim distributed atomicity across SQLite databases.
- Added focused regressions for lease extension, renewal rollback, release rollback, wrong task and stale fencing generation.

Commits:
- 2b0067f4f6def98ec46eb01dcfcce3f1078636dd — fenced renewal/release primitives.
- 30175a4b10be9e870e1cbf54ff10970e79f8421b — initial regression coverage.
- c28cfa7933ed5c74857f6ac1c4064cc81518db7b — deterministic clock advance in renewal test.

Validation status: no local test execution is available in this GitHub-only work session. The new tests are not claimed to pass until exact-head CI completes. These primitives are not yet wired into InferenceJobService, the API launcher or local worker. Reservation-backed inference dispatch remains disabled; the encrypted reservation-operation journal and restart reconciler still require lifecycle integration, and the worker must renew both leases and reject late output after either fence is lost.
## 2026-12-23 — reservation fence regression expansion and branch re-audit

Additional tests now cover a successful fenced release, rejection of a released generation, and rejection of renewal after expiry without invoking the dependent callback. These tests complement the prior rollback, lease-extension, wrong-task and stale-fence cases.

Latest main head at this audit: 00e645aef559a77c72c1b32462d3da4685fd3e26.

Exact branch comparisons against main:
- PR #1087 reservation binding branch: diverged, 60 commits ahead / 980 behind.
- PR #1088 cancellation/recovery branch: diverged, 289 commits ahead / 980 behind.
- PR #1606 integration branch: diverged, 2,756 commits ahead / 873 behind.

PR #1606 contains a valuable full lifecycle design (reserved-job creation, journal reconciliation, cancellation/completion recovery, dual-lease renewal, and device-revocation recovery). It is not safe to transplant as a whole: its reservation integration assumes a different reservation-service constructor/binding API and adds legacy intent schemas alongside the current encrypted operation journal. Reconcile the contracts and preserve the current journal's authenticated-encryption/AAD guarantees before porting behavior.

Branch inventory was refreshed independently for reservation (15 matching branches), learning (15), memory (40), erasure (5), and skill (40) naming families. These are candidate inventories, not evidence that every branch is unique or production-ready. Continue comparing capability-by-capability; do not merge by branch name or delete historical branches.

Exact-head CI for 00e645aef559a77c72c1b32462d3da4685fd3e26: dependency manifest, workflow engine safety, execution evidence, Phase 82/83/84/85/88/89/90/91/92/93, authentication and durable workflow runs were queued or pending at the time of refresh. The Yuki quality-gates run was pending. Native desktop packaging was still in progress; Linux package build, Linux smoke test, SBOM and checksums had succeeded, while Windows build/smoke and artifact upload remained in progress/pending. No exact-head full CI pass is claimed.

Remaining work: integrate the journal with job binding/claim/renew/complete/cancel, authenticated reservation creation, stale-operation reconciliation, dual-lease worker heartbeat and revocation recovery. Preserve no-replay semantics for uncertain provider calls. Keep dispatch disabled until exact-head cross-platform acceptance passes.

## 2026-12-23 — exact mainline refresh after reservation fence recovery

Verified repository HEAD: `a266cf8190decdbaedabd2a891bcc4a08e622b33`.

- The exact-head push query returned 17 workflow runs: 14 completed successfully, zero completed failures, two pending (Yuki quality gates and Phase 93), and native desktop packaging still in progress. The Ubuntu desktop package, Linux packaged smoke test, SBOM and checksums succeeded; the Windows package build was still running. The quality-gates run had not exposed jobs when queried. This is not a full release pass.
- The open-PR search returned its 100-result cap, so it is not an exhaustive PR inventory. The reservation, learning and memory branch-name searches returned 15, 15 and 40 candidates respectively; these are inventories, not merge recommendations or evidence of unique capabilities.
- Current main source confirms the encrypted `inference_reservation_operations` journal and its owner/job/idempotency binding, authenticated-encryption payload helpers, outcome persistence and compare-and-set terminal transitions. It also confirms that `InferenceJobService` is not yet constructed with a reservation-service dependency, and `claim_next`, `renew_job_lease`, `complete_job` and `cancel_job` still operate on job state alone.
- `LocalInferenceWorker` renews only the inference-job lease during provider readiness and generation. It does not renew a device-resource reservation lease, so the new fenced reservation callbacks are primitives only; they do not yet establish a dual-lease worker lifecycle.
- The API launcher constructs the reservation ledger separately and passes it to `DeviceAgentService`, but does not inject it into `InferenceJobService`. Reservation-backed dispatch must remain disabled until job/reservation binding, restart reconciliation, cancellation/completion compensation, revocation recovery and dual-lease heartbeat are integrated and tested.
- PR #1595 (consent-gated preference learning) spans conversation/API/runtime, task/workflow stores, hosted/local worker composition, learning stores/services, CLI and extensive regression tests. Compare those paths against current owner consent and learning contracts; do not transplant its broad stack wholesale.
- PR #1598 (durable account-erasure ledger) and PR #1606 (broad erasure/runtime integration) remain source references. Conversation deletion from #1597 is already present on main, but account-wide erasure still requires an owner-wide durable fence, registered store adapters, crash recovery and backup/export handling.
- PR #1541's specialist audit change set includes a manifest-authorized read gateway as well as the audit ledger. Mainline audit primitives alone are not sufficient to enable a disconnected audit API; recover the producer, gateway and host-owned store lifecycle together.
- Issue #496 still blocks phase-serial completeness claims: Phase 154 intent and undocumented historical serials need evidence-based classification. Do not invent missing phase scope or advance phase numbering on assumptions.
- `main.py` remains unchanged and is the lightweight lazy dispatcher. Keep application composition in modular services/runtimes. No local test execution is claimed; no PR was created, merged or closed, and no branch was deleted.

Next implementation slice: make the reservation journal authoritative for a single job-to-reservation binding, then wire one lifecycle transition at a time with exact identity/fence checks and deterministic rollback/reconciliation tests. Do not enable dispatch until both lease authorities are enforced through provider execution and exact-head cross-platform CI passes.

## 23 December 2026 — claim-bound reservation journal fencing

Selective implementation has started on current main without enabling reservation-backed dispatch:

- `InferenceJobService.begin_reservation_operation(..., lease_token=...)` can now bind a reservation intent to the exact live inference-job claim. It verifies the job owner/device, running state, unexpired lease and supplied claim token before recording the intent.
- The journal stores only the SHA-256 lease-token hash in its existing `lease_token_hash` column. The raw lease token is not added to the operation record or public representation.
- Provider reservation outcome persistence and terminal operation transitions re-check that the same job claim remains live and current when a claim-bound operation is used. Expired or superseded claims fail closed.
- Added regressions for lease expiry and claim supersession. Also moved the test module's `unittest.main()` guard to the end: the previous mid-file guard had placed the later indented reservation-journal test methods inside the guard block rather than the test class, making them undiscoverable by normal test collection.

Commits:
- `853251d3d30fb1163a2da6c118e2a7dbb0921ca6` — claim-bound reservation journal fencing.
- `76946453dcfe6dab29cd4a498ac8dd460eb8cae6` — expired/superseded claim regressions.
- `76f220ae0ef0a11b4500e014912ce687e2bd2bc3` — restore regression test class scope.

Issue #576 was updated with the implementation boundary and remaining acceptance work. This is not full reservation saga integration: the API launcher still does not inject the reservation service into `InferenceJobService`, the local worker still renews only the inference-job lease, and reservation-backed dispatch remains disabled. Exact-head workflows for the latest commit were queued/pending at inspection; no local tests or full CI pass are claimed.
## 23 December 2026 — reservation claim-boundary regression expansion

The current-main claim-bound reservation journal received two additional regression cases in commit 50f23c7cf4623336311fb21375de38fe76861554:

- An expired worker claim is rejected before a claim-bound reservation intent can be created.
- The lease-token hash remains absent from operation repr/public serialization.

The earlier test-discovery correction remains in place: the unittest.main guard is at the end of tests/test_inference_jobs.py, so the reservation-journal tests remain members of InferenceJobLeaseFencingTests.

### Historical branch comparison (refreshed 2026-12-23)

- PR #1087 is an open draft with four changed files and is marked mergeable by GitHub. Its useful behavior is reservation binding plus active-fence validation at claim, renewal and completion. Its implementation adds plaintext reservation ID/fencing columns directly to the job row and injects a reservation service into the job service. Do not merge it wholesale: reconcile that binding with the current encrypted operation journal, strict inference payload cipher, current clock injection, and the separate-ledger lock order.
- PR #1088 is an open draft with twelve changed files and stacks cancellation/release/revocation behavior on #1087. It remains a source for terminal compensation and revocation tests, not a safe direct merge.
- PR #1595 (41 files) is a broad consent-gated learning integration and is marked non-mergeable. Reuse its minimal pairwise preference ledger and task-outcome feedback concepts only after reviewing current consent, task runtime and persistence ownership.
- PR #1598 (64 files) and PR #1606 (272 files) are broad erasure integrations; #1598 is non-mergeable at inspection. Recover the durable owner fence, stage ledger and adapter contracts in small pieces; do not copy their launcher/runtime changes as a stack.
- PR #1541 (7 files) contains the correlated audit ledger plus manifest-authorized read gateway and tests. Mainline audit storage alone is not enough; recover producer/gateway/lifecycle as one capability.
- PR #1593 (13 files) is the evidence-based intelligence assessment/catalog source. It is research and evaluation scaffolding, not an AGI/ASI implementation claim.
- PR #1519 and #1592 overlap newer mainline approved-skill runtime and proposal-governance code; compare exact contracts before recovering any remaining tests or behavior.

The open-PR search is capped at 100 results; this list is a targeted review of known relevant PRs, not a complete repository-wide inventory. Current main has not yet wired DeviceResourceReservationService into InferenceJobService or the local worker. The latest test-only commit had no push workflow runs visible at the time of the check. No local tests are claimed as executed. Keep reservation-backed inference dispatch disabled.

### 23 December focused capability recovery audit

Audited against main HEAD `c344605e524580c3066f8268ac236c7e03556020`.
This is a targeted source audit, not an exhaustive review of every open PR or
branch.

#### Consent-gated learning — PR #1595

The useful preference-learning foundation is already present on main:

- `learning/preference_store.py` (blob
  `9157db7734a8749a99b6506e04a102df5d960d454`) implements bounded
  pairwise preference signals and explicitly does not train model weights.
- `learning/service.py` composes owner-scoped consent, experience and
  preference stores.
- `learning/experience_store.py` is already schema-versioned and
  privacy-minimizing.

Therefore, do not copy PR #1595's preference ledger or service wholesale.
The remaining PR patch also changes authentication to single-owner mode,
conversation API contracts, worker/runtime composition, background
reconciliation and CLI wiring. These changes need separate compatibility and
authorization review; in particular, a background owner enumerator must not
become a cross-owner data access path. Next review should compare current-main
consent revocation/deletion semantics with the PR's reconciliation worker,
then add only missing owner-authorized lifecycle behavior and tests.

#### Durable account erasure — PR #1598 and PR #1606

The inspected main paths do not contain
`core/account_erasure_ledger.py` or
`core/account_backup_service.py`; PR #1606's patch shows these are part of
its broader account-erasure/backup integration. PR #1598 remains a 64-file
non-mergeable draft; PR #1606 remains a 272-file draft and spans many unrelated
runtime, API, memory, backup and conversation surfaces.

Do not merge either stack wholesale. The next safe recovery is a narrow
account-owner tombstone/fencing ledger with explicit stage transitions and
bounded recovery, followed by individually reviewed deletion adapters for
conversation, memory, learning, backups and exports. A tombstone must fence
new writes before cleanup begins. Every adapter needs idempotent deletion,
crash recovery, owner isolation and tests for concurrent writes, stale owner
epochs, partial failure and restart. Backup restore must consult the same
durable erasure authority before restoring owner data. Until that exists,
mainline must not claim complete account-wide erasure.

#### Specialist tool audit — PR #1541

Main already contains:

- `automation/specialist_tool_audit.py`, a bounded append-only hash-chained
  audit store and callback factory;
- `automation/specialist_read_tool_adapter.py`, which can build an audited
  read-tool handler;
- `api/specialist_tool_audit.py`, an authenticated read-only API; and
- focused store/API tests.

The inspected `api/launcher.py` has no audit-store or audit-API composition.
The historical PR #1541 adds a manifest-authorized read gateway, producer
correlation and related tests, but the gateway file from that patch is not
present at its historical path on current main. Do not create an empty audit
database/API that is disconnected from worker invocations. Next step is to
trace the current registered specialist handler factory and compose one
lifecycle-owned audit-store instance into the actual trusted producer and
authenticated read API; fail closed if required audit writes fail. Verify
correlation from invocation start through terminal outcome and shutdown
ownership before enabling the route.

#### Branch discovery and handling

Targeted branch searches returned multiple candidate branches under
`learning/*`, `brain/*`, `feat/*memory*`, `privacy/*`,
`integration/*specialist*` and `security/*specialist*`. These are discovery
hints only; they were not all individually diffed in this pass. No branch was
merged, rebased, force-updated or deleted. No PR was created, merged or closed.

#### Current exact-head CI observation

For main HEAD `c344605e524580c3066f8268ac236c7e03556020`, 27 of 28 check
runs had completed successfully at the latest observation. The Windows
unsigned desktop bundle job was still in progress; the Ubuntu desktop bundle
and the other listed checks had succeeded. This is not a final all-green
release result, and no local test execution is claimed.

#### Follow-up recovery — 23 December 2026

A narrow owner-memory erasure operation is now present on main:
`OwnerMemoryService.erase(user)" obtains the per-owner lifecycle lock,
disables that owner's memory consent first, then clears the owner's memory
store. A failed clear leaves consent disabled, so later writes and retrieval
remain blocked; a repeated erase is safe. Regression tests cover isolation
from another owner, write denial after erasure and idempotent repeated erase.

This closes only the local owner-memory store lifecycle. It is **not** the
durable account-wide erasure ledger described above: conversation history,
learning data, backups, exports, external provider data and restore-time
tombstone enforcement still require separately reviewed adapters.

The specialist read-tool argument rejection audit fix and regression tests
were also pushed to main immediately before this memory change. Rejected
malformed, non-JSON and oversized argument attempts now produce bounded
reason-coded audit events without storing submitted argument values.

Do not treat the historical candidate branches as safe to merge. Continue
diffing reservation, erasure, specialist, memory and skill branches against
current main, then port only isolated, compatible changes with tests. No PRs
or branches were created, merged, closed or deleted in this recovery.



## 23 December 2026 — exact-main compatibility refresh

### Inference reservation stack (#1086 / #1087 / #1088)

- Rechecked `feat/inference-job-reservation-binding-20261121` against current `main` at `d529fe3f13aecde54ea2056d06209c68eb55a392`.
- GitHub compare reports the branch as **diverged**, 60 commits ahead and 999 behind, with a merge base far behind current main. Its tree includes substantial historical device-agent, pairing and reservation files that already exist in main but have since evolved. This is not a safe cherry-pick or merge candidate.
- PR #1086 contributes a useful lock-held `with_active_reservation` primitive; PR #1087 adds job claim/renew/complete binding on top. Both are drafts. Their design's pairing/jobs database → reservation ledger lock order remains relevant, but code must be ported against the current encrypted inference journal, current pairing API and current reservation schema.
- Main currently has the authenticated reservation ledger and device agent, but `InferenceJobService` is not yet composed with a reservation service in the canonical launcher. Reservation-backed dispatch must remain disabled until job bind/claim/renew/cancel/complete/revoke and restart reconciliation are implemented together.
- Do not import the old branch's full `core/inference_jobs.py`, `core/device_pairing.py`, `core/device_resource_reservations.py`, or `api/runtime.py` over current main. The compare shows broad divergence, not a small isolated patch.

### Account erasure (#1598 / #1606)

- PR #1598 remains a 64-file draft on `privacy/account-erasure-contract-clean`; PR #1606 remains a 272-file draft on `integration/conversation-erasure-knowledge-dec19`. Neither is approved for merge.
- The #1598 candidate `core/account_erasure_ledger.py` is not present on main. Its stage model, owner scoping, idempotency and explicit worker-fence receipts are useful design material.
- Before porting that ledger, adapt its stage lease persistence: the candidate stores the raw random `lease_token` in SQLite. Mainline inference leases use hash-only fencing; erasure worker leases should likewise store a digest and compare it in constant time rather than persist bearer tokens.
- Its `owner_data_access_guard` serializes backup/restore work against erasure-request creation only when callers explicitly use that guard. It does not automatically fence normal conversation, memory, learning, OAuth or device writes. Do not describe the candidate as a complete account-wide tombstone until every writer and restore path is composed with the same durable authority.
- External OAuth revocation, exports, logs/audit, backups/replicas, remote device wipe, external indexes and restore-time tombstone replay remain deployment-specific adapters/evidence requirements. Preserve the PR's own explicit NOT READY boundary.

### Specialist tool audit (#1541)

- Main has the append-only audit store, audited read-tool adapter, and authenticated read API.
- Current `api/runtime.py` does not accept or compose the audit store/API, and `api/launcher.py` does not create a lifecycle-owned audit store or wire the actual specialist worker producer to it.
- Do not mount the read API with a newly created but unconnected database. First identify the exact production worker handler registry, inject one shared audit store into the trusted producer, then wrap the authenticated API and close the store through the same runtime lifecycle. Audit-write failure must remain fail-closed.

### Validation boundary

- The latest reviewed main SHA for this audit is `d529fe3f13aecde54ea2056d06209c68eb55a392`.
- No historical PR was merged, no branch was deleted, and no new PR was created.
- These are compatibility findings, not evidence that the respective features are complete. Exact-head CI and full lifecycle tests remain required.


## 23 December 2026 — owner-erasure write-fence primitive

- Added `core/owner_erasure_fence.py` and `tests/test_owner_erasure_fence.py` on main.
- The primitive stores SHA-256 digests of owner and request identifiers, creates a permanent idempotent tombstone, and exposes `owner_write_guard`.
- The guard holds a SQLite `BEGIN IMMEDIATE` transaction across one bounded local owner-data operation. Tombstone creation uses the same write lock, so a guarded operation either commits before the tombstone or observes the tombstone and is rejected.
- Tests cover owner isolation, idempotency, tombstone rejection and a two-thread writer/tombstone race.
- This is deliberately **not** represented as complete account erasure. It is not yet injected into conversation, memory, learning, OAuth, device, export, backup/restore or external-index writers. Until every relevant writer and restore path uses the same fence, account-wide write prevention and deletion remain incomplete.
- The historical #1598 stage ledger remains a separate candidate. Its raw stage lease-token persistence must be migrated to hash-only fencing before any stage worker implementation is ported.
- Mainline commits: `49b2d7169be31a2470b772936dc1e436a14a203f` (primitive), `b12693569858b447261a9125d1d7fff2b132f812` (tests).
- No PR was created or merged; no branch was deleted. The GitHub workflow-run lookup returned no runs for the test commit at audit time, and no local test execution was performed.


## 23 December 2026 — reservation saga and historical integration refresh

- Re-inspected exact mainline sources: `core/inference_jobs.py`, `core/device_resource_reservations.py`, `automation/local_inference_worker.py`, `api/inference.py`, `api/launcher.py`, `api/runtime.py`, and specialist audit modules.
- Main already contains an encrypted `inference_reservation_operations` intent journal in `core/inference_jobs.py`. It uses operation/owner/job/kind/field-bound AAD for reservation secrets and completion payloads, owner-scoped idempotency, and SHA-256 job lease-token hashes. This corrects any older blanket statement that no operation journal exists.
- The journal is not yet a complete saga: inference job rows/claims are not reservation-bound; the authenticated inference API has no reserve/bind lifecycle; `LocalInferenceWorker` renews only the job lease; and `api/launcher.py` constructs the reservation service for device-agent capacity/revocation but does not inject it into inference jobs or the local inference worker.
- The reservation ledger remains a separate SQLite database. Maintain pairing/jobs DB → reservation ledger lock order and explicit durable recovery; do not claim cross-database atomicity.
- Reviewed draft PR #1088 and its cancellation/recovery saga contract. Its branch is heavily diverged from current main (current compare: 60 commits ahead, 1,003 behind; 12 changed-file entries returned). Treat it as a design reference, not a merge/cherry-pick candidate.
- Reviewed draft PR #1606 integration branch. It is 2,756 commits ahead and 896 behind current main in the current compare, with a large divergent history. Do not merge wholesale.
- Updated issue #576 with the corrected source inventory and exact remaining integration gaps.
- Exact-main CI snapshot for `20d34cf7af094ac80fb9d1fa604ce04eecdcf825`: 17 workflow runs; 15 completed successfully, 1 in progress (Native desktop packages), and 1 queued (Yuki quality gates). This is not a complete green result.
- No PR created or merged; no branch deleted; reservation-backed inference dispatch remains disabled pending full saga integration and crash/race/restart acceptance.

## 23 December 2026 — exact-main CI and branch-governance refresh

- Revalidated the canonical `main` ref at `17203cf49425bf5dbb2bea94223741b44bbe425e`.
- Exact-head push workflow lookup returned 17 runs: 15 completed successfully, `Yuki quality gates` is pending, and `Native desktop packages` is queued. The head is therefore not fully green; neither pending run is evidence of success.
- The GitHub branch endpoint reports `main` as unprotected, with required status-check enforcement disabled. This is a material release-governance gap: configure branch protection/rulesets and required checks before treating main as a production release gate. This audit did not change repository settings.
- Rechecked open draft PRs #1519 (persistent skill review integration) and #1593 (evidence-based intelligence assessment / ASI research catalog). Both remain open drafts based on the old `integration/...` base rather than current `main`; do not merge or retarget blindly. Review their complete diffs and ancestry against current main, then selectively port compatible changes directly to main under the no-new-PR workflow.
- Specialist audit primitives and the worker factory exist, but the production runtime still needs a confirmed lifecycle-owned audit-store composition and real event producer before an audit API can safely be exposed.
- No PR was created, merged or closed; no branch was deleted; no branch-protection setting was changed. No local tests were run in this environment.

## 23 December 2026 — historical skill and intelligence PR reconciliation

Reviewed the complete patch surfaces and compared the historical heads against current main.

### PR #1519 — persistent skill review at agent execution boundary

- Historical head: `security/enforce-approved-skill-runtime-at-agent-boundary`; base: `security/require-persistent-skill-approval`.
- Current comparison against main is heavily diverged: 298 commits ahead and 898 behind. Do not merge or cherry-pick the branch wholesale.
- The security contract is already present on main in a stronger/current form: `core/agent.py` checks the exact registry-bound `ApprovedSkillRuntime`, obtains a fresh human approval, then requires persistent review and exact-argument one-shot approval for managed skills. `core/approved_skill_runtime.py` verifies current manifest, approval and exact registered instance; `skills/registry.py` snapshots constructor-time trusted built-in instances so later registrations cannot inherit trust by name.
- Conclusion: no code port from #1519 is currently justified by the reviewed patch. Keep the draft open for historical traceability; do not close it or change its base without explicit direction.

### PR #1593 — evidence-based intelligence and ASI research catalog

- Historical head: `intelligence/evidence-catalog-clean`; base: `integration/approval-bound-sandbox-execution-foundation`.
- Current comparison against main is heavily diverged: 1,403 commits ahead and 898 behind. Do not merge or cherry-pick the branch wholesale.
- Current main already contains `intelligence/status.py`, `intelligence/benchmark_catalog.py`, and `docs/INTELLIGENCE_AND_AGI_ROADMAP.md`. The status module is read-only and avoids provider probes; the benchmark catalog defines measurable dimensions without assigning unsupported scores or claiming AGI/ASI.
- The PR's proposed CI workflow change reduces the interpreter matrix to Python 3.11, whereas current project metadata and prior CI design support a wider Python range. Do not port that workflow change without resolving the compatibility and test-sharding tradeoff.
- Conclusion: the core model-independent intelligence catalog and roadmap are already on main; the divergent PR is not a safe merge candidate. Keep open for review/history; do not close or retarget automatically.

### Reconciliation decision

- No new PR created; no existing PR merged or closed; no historical branch deleted.
- No cherry-pick performed because the reviewed core capabilities are already present on main and both heads are substantially divergent.
- Current canonical main before this note: `0d6b2c8a3709d43f0c523a1a8d309f7c46bf575a`.

## 23 December 2026 — reservation saga historical recovery comparison

A targeted comparison was completed against the current canonical main and historical reservation branches. This is a source compatibility audit, not a merge approval.

### Current mainline invariants to preserve

- `core/inference_jobs.py` now contains an encrypted reservation-operation journal with owner-scoped idempotency, authenticated associated data, hash-only job-lease binding, durable provider outcome recording and compare-and-set terminal transitions.
- `automation/local_inference_worker.py` executes providers through `IsolatedOllamaExecutor` and a parent-owned job-lease heartbeat. It discards late provider output after lease loss/deadline and does not automatically replay uncertain operations.
- `api/launcher.py` currently constructs `DeviceResourceReservationService` and injects it into `DeviceAgentService`, but does not inject it into `InferenceJobService` or `LocalInferenceWorker`. Reservation-backed dispatch therefore remains disabled.
- The reservation ledger exposes `with_active_reservation`, `renew_active_reservation` and `release_active_reservation` callbacks. Callers must acquire the pairing/jobs DB transaction first and the separate reservation DB second. These callbacks can couple one local transition under the ordered locks but do not make the two SQLite databases a general distributed atomic transaction.

### Historical recovery candidates

- `feat/inference-job-reservation-binding-20261121`: 60 commits ahead / 1,006 behind current main.
- `feat/inference-reservation-lease-fencing-20261121`: 46 ahead / 1,006 behind.
- `fix/inference-cancel-releases-reservation-20261121`: 289 ahead / 1,006 behind.
- `feat/wi-6u14-p-dispatch-reservation-recovery`: 766 ahead / 981 behind; too broad for wholesale integration.
- Draft PR #1606 (`integration/conversation-erasure-knowledge-dec19`) contains a 150+ file integration candidate, including `core/inference_reservation_scheduler.py`, reservation intent reconciliation/binding in `core/inference_jobs.py`, worker reservation heartbeat tests and lifecycle composition tests. Its head is based on `fix/knowledge-runtime-protocol-contracts-dec19`, not current main.

### Compatibility/security decision

The #1606 candidate demonstrates useful lifecycle semantics: durable reserve intent, idempotency lookup after uncertain provider outcomes, owner/device/job binding, fenced renewal, cancellation/release, bounded recovery and runtime-owned scheduler lifecycle. But its job-service implementation uses an older reservation-intent schema and its worker source predates current main's isolated subprocess executor. Replacing current `core/inference_jobs.py` or `automation/local_inference_worker.py` with those files would regress the current encrypted operation journal and provider isolation. Do not cherry-pick these files wholesale.

Next safe implementation must adapt the lifecycle to the current encrypted journal rather than introduce a parallel plaintext/legacy intent ledger: persist the resource reservation ID and fencing generation against the exact job claim; validate both fences before provider start and result publication; renew both leases during bounded isolated execution; release idempotently on terminal cancellation/completion; and reconcile pending encrypted operations after restart. Preserve pairing/jobs DB → reservation DB lock order. Add migration, dual-lease heartbeat, cancellation/revocation race, stale fence, crash-window, restart and late-result tests before enabling dispatch. Until those pass, do not advertise reservation-backed inference as active.

No historical branch was merged, cherry-picked, retargeted or deleted. No PR was created or closed. No local test run is claimed.
## 23 December 2026 — focused open-PR recovery and runtime wiring audit

This pass checked the current main tree, exact-head push workflows, selected old branches, and open draft PR metadata. It is not a blanket approval of the remaining draft stack.

### Small direct-to-main candidates

- Draft PR #1513 (bounded agent execution specs and operational awareness) adds automation/agent_execution_spec.py, core/awareness.py, and core/proactive_awareness.py. All three modules and the execution-spec tests already exist on current main with expanded implementations. No cherry-pick is needed; the old PR is functionally superseded on main and should remain open until its owner decides how to reconcile the historical draft.
- Draft PR #1514 proposes tightening permissions on an existing SQLite parent directory with chmod(0o700). Current core/sqlite_file_security.py deliberately avoids chmod on caller-owned/shared directories. Applying this patch would reintroduce a potentially destructive permission change to a directory the application may not own. Do not port it. The current helper and its tests remain the authoritative implementation.
- The canonical main.py is already a lightweight lazy dispatcher for terminal, desktop, web and CLI surfaces. Historical main-entrypoint branches are substantially behind current main and do not justify replacing the dispatcher.

### Older runtime and feature branches

- Brain conversation/memory and specialist-intent branches were compared against current main. Their histories are divergent (hundreds of commits behind); the narrow consent-gated conversation candidate's runtime file is already represented on main. Do not merge their launchers or runtime trees wholesale.
- The open draft stack includes specialist governance/audit, owner erasure/OAuth, cloud consent, preference learning, trusted skills, production release evidence, and knowledge integration. Their bases are mostly historical integration branches rather than current main. Each must be reviewed as a bounded feature against current main before any direct port; a PR title or branch existence is not proof of current compatibility.
- The existing PRs remain untouched: no PR created, merged, closed, retargeted or force-updated; no branch deleted.

### Current implementation blocker and CI

- The inference reservation operation journal remains encrypted and idempotent, but the production launcher does not yet compose reservation binding and dual-lease renewal into the isolated inference worker. Reservation-backed dispatch must remain disabled until that lifecycle and its crash/revocation/race tests are implemented.
- Exact push workflows for main e5dc0cc44d8d365c53573475227215fade0a0eef: 15 completed successfully, one pending (Yuki quality gates), and one in progress (Native desktop packages). This is not a fully green exact-head result.
- No local test run was performed in this pass. No new PR was created. No production-readiness claim is made.
## 23 December 2026 — learning, skill governance, OAuth erasure and cloud-consent PR audit

This pass compared draft PRs #1592, #1595, #1608 and #1611 with the exact current main runtime and module tree. Findings below distinguish code already integrated from capabilities that remain absent or deliberately disabled.

### PR #1592 — skill improvement proposals

- The core proposal ledger, immutable artifact store, evidence verifier, promotion gate and owner-authenticated API already exist on main: core/skill_improvement_proposals.py, core/skill_artifact_store.py, core/skill_proposal_evidence.py, core/skill_proposal_promotion_gate.py, core/authorized_skill_proposals.py and api/skill_proposals.py.
- Current api/launcher.py constructs the stores and service, then passes skill_proposal_service into build_conversation_runtime. Current api/runtime.py validates that the service uses the exact configured auth service and mounts AuthenticatedSkillProposalAPI.
- The safety boundary is intentionally proposal-only: candidate artifacts are not imported, executed, registered or activated. The old PR's runtime wiring is already present on main; no wholesale import is justified.

### PR #1595 — consent-aware preference learning

- Main already contains learning/consent.py, learning/experience_store.py, learning/preference_store.py and learning/service.py. The API/runtime launcher composes OwnerLearningService and the authenticated learning API.
- The historical PR also proposes automation/learning_reconciliation.py and automation/learning_reconciliation_supervisor.py, plus a maintenance lease and task-runtime integration. Those reconciliation worker modules are absent from main. Do not claim background reconciliation or offline model training is active.
- Preference/experience capture is structured, consent-controlled application data. It is not continuous foundation-model weight training. Any future reconciliation worker must be lifecycle-owned, bounded, idempotent, auditable and disabled by default until its lease/recovery tests pass.

### PR #1608 — host-owned OAuth erasure

- Main has owner-scoped OAuth connection metadata, encrypted credential-vault/authorization primitives, and an authenticated owner-initiated disconnect API. It does not contain core/oauth_erasure_service.py or the candidate account_erasure_ledger.py.
- The PR proposes a durable provider-revocation attempt journal and runtime composition fenced to the exact conversation store. This is not equivalent to ordinary disconnect: uncertain remote revocation outcomes must not be retried automatically, and local credential deletion must be verified before declaring erasure complete.
- The candidate is based on the historical conversation-erasure integration branch. Do not merge its launcher/runtime files wholesale. First adapt the service to the current owner tombstone/write-fence authority and verify the current OAuth vault/registry contracts, then add restart and ambiguous-outcome tests.

### PR #1611 — trusted cloud provider consent

- Current providers/hybrid.py explicitly disables cloud dispatch: allowlisted cloud tasks raise until authenticated, one-shot, task-bound owner consent is enforced at the provider boundary. providers/factory.py documents the same fail-closed behavior.
- The historical PR proposes threading a cloud authorization gateway, principal and policy revision through local-brain, Yuki and provider runtimes, including provider-switch reconstruction. Current main does not expose that gateway contract in the provider runtime, so the PR cannot be safely reduced to changing HybridProvider alone.
- Keep cloud inference disabled on main until a current-main authorization/consent contract can bind the exact owner, task classification, prompt digest, destination, policy revision, expiry and one-shot consumption at dispatch. Task allowlists and booleans are not consent.

### Exact-head CI snapshot and next safe work

- Main head at audit start: fb642943acb0b4140550d2970eff5ba9476d5697. Its push workflows showed 8 completed successes, 8 in progress and 1 pending; no failures were reported in that snapshot. This is not a fully completed CI run.
- The highest-value integration work is now the reservation-backed inference lifecycle in issue #576, followed by adapting durable OAuth erasure to the current owner fence and adding the missing consent-gated learning reconciliation only after current-main lifecycle contracts are established.
- No PR was created, merged, closed or retargeted; no branch was deleted. No local tests were run in this pass. Production readiness is not claimed.


## 23 December 2026 — current-main reservation lifecycle and CI refresh

- Revalidated canonical `main` at `84436b2b0cc46a38bf90f9f0da834c1d3e73e770`. The immediately preceding documentation commit is the only change in that commit; this refresh inspected the current implementation files and workflow runs.
- Exact-head push workflow snapshot: 17 runs total — 12 completed successfully, 4 in progress (Phase 85 specialist handler worker, Phase 89 supervised worker recovery, Phase 91 specialist read-tool integration, and Native desktop packages), and 1 pending (Yuki quality gates). The head is not fully green; pending/in-progress jobs are not successes.
- Reviewed the first 200 branch-search results and the current open-PR search results. The repository retains a large historical branch/PR backlog, much of it based on old integration branches. Branch existence or an open draft is not evidence of compatibility. No branch was merged, deleted, or force-updated, and no PR was created, merged, closed, or retargeted.
- Refreshed issue #576 against current main. The encrypted reservation-operation journal is present in `core/inference_jobs.py`, and the resource ledger exposes fenced reserve/validate/renew/release operations. However, inference-job rows and claims still have no persisted reservation binding; `LocalInferenceWorker` renews only the job lease; and `api/launcher.py` constructs the reservation service separately from the inference worker/job lifecycle. The separate SQLite databases still require a durable saga and explicit recovery; no cross-database atomicity is available.
- The current worker uses an isolated provider executor and rejects late results after job-lease loss. Preserve that isolation and no-replay behavior. Do not inject a partial reservation callback or enable dispatch until both fences are validated before execution and completion, both leases are renewed, cancellation/revocation release is idempotent, and crash/restart/race tests cover the full lifecycle.
- The highest-value safe next step remains a narrow, versioned reservation saga adapted to the current encrypted operation journal and isolated worker—not a wholesale merge of historical PR #1088/#1606 or their older worker/runtime files. Maintain pairing/jobs DB → reservation DB lock order and explicitly reconcile ambiguous provider outcomes without replay.
- No local tests were run in this pass. Exact-head CI is still in progress as listed above. Production readiness is not claimed.


## 23 December 2026 — reservation-stack branch compatibility recheck

- Canonical `main` is now `7d8d0eacac591792e6ef459e1e66bf95e26fea26` (docs-only refresh commit). The current implementation still confirms that `InferenceJobService` has no reservation ID/fencing-generation columns or reservation-service dependency, `LocalInferenceWorker` heartbeats only the inference claim, and `api/launcher.py` composes the resource ledger separately from inference jobs.
- Re-audited the historical reservation stack PRs #1084–#1088. The stack is internally layered (#1088 → #1087 → #1086 → #1085 → #1084), but its newest head `9eec350b48be4ea1797a8f28be7fb1f108b47c52` is **289 commits ahead and 1,010 commits behind** current main. Its mergeability flag is not compatibility evidence. The exact-head push snapshot for that candidate contains three successful workflow runs and a cancelled Yuki quality-gates run; this is not acceptance evidence for current main.
- PR #1088 describes a substantial durable saga: reservation intent, owner-scoped idempotency, bind/renew/complete/cancel/release/reconcile, crash-window recovery, lease-token hashing, device-revocation journaling and no-replay semantics. Those are valuable behaviors to port selectively, but the candidate replaces core inference, device-agent, pairing, API and test contracts from a much older base. Do not merge or cherry-pick the stack wholesale.
- The current-main port must preserve the newer encrypted `inference_reservation_operations` journal (including AAD-bound encrypted reservation secret/completion payloads), isolated subprocess provider executor, current claim-token semantics and existing pairing/jobs DB → reservation DB lock order. Before any dispatch is enabled, port and test job reservation binding, exact fence validation at claim/renew/complete, dual-lease heartbeat, durable cancel/revoke/complete recovery, idempotent release, startup reconciliation, ambiguous provider outcome handling and stale-result rejection.
- The #1084–#1088 stack remains open and draft; no PR was created, merged, closed or retargeted and no branch was moved or deleted. No local tests were run in this pass. Main's exact-head push snapshot currently has 12 successful runs, 3 in progress (Phase 85, Phase 91 and Native desktop packages) and 1 pending (Yuki quality gates); it is not fully green. Production readiness is not claimed.


## 23 December 2026 — privacy, learning, specialist-audit and release-gate PR recheck

- Canonical `main` at audit time: `d6665074e64f2354b190971e9ec899d3b7abc803`. Its exact-head push snapshot returned 17 workflows: 15 completed successfully, 1 pending (Yuki quality gates) and 1 in progress (Native desktop packages). The head is not fully green until both remaining workflows finish successfully.
- Rechecked draft PR #1598 (durable account-erasure ledger), #1599 (owner-memory erasure/security bootstrap), #1600 (local OAuth erasure adapters), #1595 (consent-gated preference learning), #1541 (specialist invocation audit), #1593 (intelligence evidence catalog) and #1591 (production release gate). Their heads remain on the older `integration/approval-bound-sandbox-execution-foundation` or other historical integration lineages. Against current main their branch comparisons are diverged, with 904 commits behind main; candidate heads range from 448 to 1,871 commits ahead. Several PRs are marked non-mergeable. The small changed-file counts on #1600/#1591 do not make their full branch ancestry safe to merge.
- #1598 is especially broad (64 files, about 10.4k additions) and crosses authentication, conversation, memory, learning, knowledge, OAuth, device pairing, backups, desktop UI and runtime composition. It is not a narrow ledger port. Recover only individually verified components after checking current-main contracts and migration/restart behavior. Preserve hash-only owner tombstones and lease-token digests; do not store raw erasure lease tokens. A tombstone ledger alone cannot claim account-wide erasure until all normal writers, backups/restores, exports, replicas and remote providers honor the same durable fence.
- #1599 includes a useful direction for routing consent status changes through the owner memory service, but also changes memory APIs, streaming behavior, dependency extras and security bootstrap. Current main already composes `OwnerLearningService` and has owner-memory erasure primitives; do not replace the current API/service contracts wholesale. Any PostgreSQL operation coordinator needs explicit deployment opt-in, transaction-boundary tests and parity with the current SQLite owner-fence semantics.
- #1600's `delete_owner` methods are local row deletion only. Its own documentation correctly says this does not revoke remote OAuth grants and does not enforce the active-work fence. Treat these as candidate adapters, not an erasure workflow. Remote revocation must occur through pinned provider transports while credentials are still available, and ambiguous outcomes must remain pending rather than being blindly retried.
- #1595 proposes a bounded, consent-aware reconciliation worker and maintenance lease. Current main's learning service is already composed, but the reconciliation worker/supervisor is not. Recover only after validating explicit owner consent, idempotent bounded work, lease ownership, shutdown, restart and no foundation-model weight-training claims. Conversation-driven improvement remains owner-controlled memory/preferences/retrieval and evaluation feedback, not automatic foundation-model retraining.
- #1541's audit ledger and #1593's evidence-based intelligence catalog are useful candidates, but their PR heads are far behind current main. Main already has specialist read-tool authorization/audit primitives and read-only intelligence status/benchmark catalog. First close runtime producer/lifecycle wiring gaps; do not mount an empty audit API or present planned ASI research as achieved capability. #1591's release-gate idea is also already represented by `core/production_release_gate.py`; reconcile evidence contracts rather than duplicate the gate.
- No PR was created, merged, closed or retargeted, and no branch was moved or deleted. No local tests were run. These are compatibility/audit findings, not feature acceptance or a production-readiness claim.


## 23 December 2026 — exact-main refresh and issue #576 implementation boundary

- Re-read the live default branch. Canonical `main` is `4e827ee6807a9449da7c1aa0e2477dce8a91822e` (`docs: audit privacy learning and specialist recovery PRs`). The commit changes only this backlog document; no runtime source changed in that commit.
- Exact-head push workflows for `4e827ee6807a9449da7c1aa0e2477dce8a91822e`: 17 total, 15 completed successfully, 1 pending (Yuki quality gates), and 1 in progress (Native desktop packages). This is not a completed exact-head release gate.
- Rechecked `main.py`: it remains an import-safe, standard-library lazy dispatcher for terminal/standby, desktop, web and CLI. Keep it as the canonical launch point; domain services and application composition remain in their modules.
- Re-read `core/inference_jobs.py`, `core/device_resource_reservations.py`, `automation/local_inference_worker.py` and the current issue #576. Main has an encrypted, owner-scoped `inference_reservation_operations` journal with AAD-bound secret/result payloads and hash-only job-lease binding. However, the `inference_jobs` row/claim still has no persisted reservation ID or reservation fencing generation; the worker heartbeats only the job lease; and `api/launcher.py` constructs the reservation ledger separately from inference job/worker composition.
- The worker's isolated subprocess executor, bounded deadline, parent-owned job-lease heartbeat, late-result rejection and no-automatic-replay behavior are current safety invariants. Do not regress them by importing the older worker from PR #1088/#1606. The two SQLite stores are not a distributed transaction; retain pairing/jobs DB → reservation DB lock order and use an explicit durable saga/reconciler.
- Refreshed open-PR/branch discovery. The visible PR inventory still includes historical capability drafts such as #1519, #1593, #1595, #1606 and #1390, alongside dependency automation. The first branch-search page contains many old feature/audit/architecture branches; this is a partial inventory, not a full branch-by-branch diff audit. Existing PRs and branches were not modified.
- No source-code change was made in this pass because a partial reservation binding without dual-fence validation, idempotent compensation, restart reconciliation and race tests would create an unsafe dispatch path. No local tests were run. No PR was created, merged, closed or retargeted; no branch was deleted. Production readiness is not claimed.

**Next code acceptance slice for #576:** implement and test the versioned job↔reservation binding and provider outcome saga against the current encrypted journal; validate both fences before provider start and completion; renew both leases during isolated execution; make cancellation/revocation release idempotent; reconcile crash windows without replaying uncertain inference; then wire the exact same reservation service through launcher/runtime composition. Keep dispatch disabled until exact-head cross-platform tests and release gates pass.


## 23 December 2026 — Brain/runtime branch recovery and live issue #576 recheck

Canonical `main` was re-read at `f57edd7d80b25f4421e2466a0e56f29c91bc3cba` (`docs: refresh exact-main reservation integration audit`). This pass compared 14 Brain/runtime branches against current main and refreshed open capability PRs, issue #576 and exact-head CI.

### Exact-head CI snapshot

For `f57edd7d80b25f4421e2466a0e56f29c91bc3cba`, 17 push workflows were returned: 15 successful, one pending (`Yuki quality gates`) and one in progress (`Native desktop packages`). This is not a completed release gate.

### Brain/runtime branch comparison

All 14 inspected branches are divergent and roughly 900 commits behind main. They are recovery sources, not merge candidates.

- Narrow consent-gated conversation integration `brain/consent-gated-memory-conversation-integration`: 5 ahead / 906 behind; changes only conversation application/service and their tests. This is the narrowest candidate for a focused behavior-level port, after comparing current memory consent/provenance APIs.
- `brain/main-entrypoint-specialist-wiring`: 2 ahead / 906 behind; changes only `main.py` (+57 lines). Do not transplant without confirming the current lazy-dispatch contract and entrypoint tests.
- Memory/consent runtime branches (`brain/api-memory-consent-integration`, `brain/owner-memory-context-backend`, `brain/memory-context-provenance-integrity`, `brain/terminal-memory-consent-gating`) each touch overlapping conversation, memory, API, provider lifecycle and terminal code. Several replace hundreds of lines in `main.py` (current main is intentionally a lightweight dispatcher); recover individual service contracts, not their launcher rewrites.
- `brain/dedicated-runtime-service`, `brain/local-brain-application-runtime`, `brain/idempotent-plan-submission` and `cli/brain-command-surface` share broad runtime/launcher changes and are 44–107 commits ahead but 906 behind. Their overlapping APIs need a single current-main composition contract before any port.
- `agents/brain-specialist-intent-routing` is 118 ahead / 906 behind and includes a 347-line specialist-catalog change plus runtime and memory changes. Compare against current `automation/specialist_catalog.py` and approval contracts before recovering intent routing; profiles alone do not authorize execution.
- `integration/canonical-launcher-with-hosted-brain` (611 ahead / 906 behind) and `integration/local-brain-approved-specialists` (591 ahead / 906 behind) carry large control-plane, API, workflow and specialist changes. Do not merge wholesale.
- `integration/100-specialist-local-brain` is 13 ahead / 900 behind and changes launcher, specialist catalog, terminal and CLI packaging. The current mainline specialist catalog already has bounded profiles; only missing verified runtime behavior should be ported.

### Current open capability PR inventory

The refreshed open PR search includes owner preference learning, owner erasure/conversation integration, specialist audit ledger, secure worker deployment/process manager, 100 specialist profiles, task-bound approvals, hosted/local Brain runtime composition, specialist activation, plan idempotency, canonical launcher, trusted skill dispatch, permanent conversation deletion, cloud consent, Knowledge Core and improvement proposals. Their presence does not establish that they are safe or current. Continue to compare each head to main and inspect its actual patch/tests before deciding what to port. No PR was created, merged, closed or retargeted in this pass.

### Issue #576 source-of-truth correction

The live issue #576 records the current mainline encrypted inference payload implementation: chunked authenticated encryption, encrypted prompt/result columns, transactional legacy-row migration, strict OS-keyring runtime factory and web launcher integration. This corrects older stale issue text that said current main lacked payload encryption. The remaining #576 gap is reservation binding and dual-fence lifecycle: persisted reservation ID/generation, validation before execution, dual heartbeat, dual-fenced completion, idempotent release on terminal/cancel/revocation, restart reconciliation, and crash/race tests. Preserve no-replay semantics and the separate-SQLite durable saga boundary.

### Work performed and guardrails

This pass was inspection-only; no runtime source changes were made because branch diffs show substantial overlapping launcher/runtime rewrites and no local test execution is available through this GitHub-only workflow. No PR or branch was modified. Do not claim 100 specialist profiles are 100 live autonomous processes, and do not claim AGI/ASI capability. Continue to treat everyday learning as consent-controlled owner memory/retrieval and feedback, not silent foundation-model weight updates.

**Recommended next narrow recovery:** inspect and port the five-commit consent-gated conversation service behavior onto current conversation/memory interfaces with tests, independently of the much larger historical runtime branches. In parallel, implement #576 as a separately reviewed durable saga; do not enable reservation-backed dispatch until both acceptance suites and exact-head release gates pass.


## 23 December 2026 — authenticated conversation memory composition gap

A direct source-level follow-up to the narrow Brain branch audit found a more actionable integration gap than copying the historical branch:

### Already present on current main

- `companion/memory.py` contains bounded local memory storage, hashed-owner consent state, and a consent-aware context adapter. Consent defaults to disabled.
- `core/owner_memory_service.py` provides authenticated-owner scoped CRUD, explicit consent changes, erase semantics (revoke first, then clear), and `context_for_owner(owner_id)`.
- `core/memory_context.py` builds bounded, explicitly untrusted memory context.
- `core/conversation_service.py` already accepts `memory_for_owner`, retrieves context only after owner/version/replay checks, and does not query memory for rejected or replayed turns.
- `core/conversation_application_runtime.py` already accepts and forwards a `memory_for_owner` callback.

### Missing composition on current main

- `api/runtime.py` does not accept an `OwnerMemoryService` and calls `build_conversation_application_runtime` without `memory_for_owner`.
- `api/launcher.py` does not construct an `OwnerMemoryService` or `MemoryConsentStore` for the authenticated web runtime.
- The current API wrapper stack has learning controls, but no authenticated memory-consent/CRUD API wrapper; `api/conversations.py` does not expose memory settings.
- Consequently, the service-level memory feature and owner-scoped service exist, but the authenticated web conversation path does not use them.

### Historical branch disposition

`brain/consent-gated-memory-conversation-integration` (5 ahead / 906 behind) is not a complete runtime integration. Its core conversation service/runtime changes substantially overlap current main, which already contains those callback seams and replay-order protections. Do not merge or cherry-pick the branch. Its useful tests are design references; the actual next change belongs in current API composition and authenticated memory controls.

### Required narrow implementation

1. Add an authenticated memory API wrapper with strict bounded JSON bodies and owner identity derived exclusively from `BuiltInAuthService.resolve_session`; never accept owner IDs from payloads.
2. Expose consent status and explicit opt-in/out, bounded list/add/delete, and explicit erase. Keep missing consent disabled; disabling consent must stop retrieval/writes without pretending stored memories were erased.
3. Construct one `MemoryConsentStore` and `OwnerMemoryService` under the private desktop profile root in `api/launcher.py`; pass that exact service through `api/runtime.py`.
4. Wire `memory_for_owner=owner_memory_service.context_for_owner` into the shared conversation application runtime. Ensure the memory service/store lifecycle is closed or remains file-backed with no leaked handles.
5. Add tests for unauthenticated requests, cross-owner isolation, consent default-off, opt-in/out, memory erase, malformed/oversized requests, no memory access on replay/rejected turns, and API composition/lifecycle.
6. Verify API wrapper ordering so memory routes are intercepted before the base conversation API without bypassing existing authentication or error handling.

No source code was changed in this pass. This is a confirmed composition gap from direct inspection, not a claim that memory is already enabled in web conversations. No local tests were run. No PR was created, merged, closed or retargeted; no branch was modified. Keep the feature disabled by default until the authenticated API, tests and lifecycle wiring land together.


## 23 December 2026 — authenticated memory API composition implemented on main

The previously documented authenticated-memory composition gap has now been addressed directly on current `main`, using the existing `OwnerMemoryService` and conversation callback contract rather than importing either legacy PR wholesale.

### Mainline changes

- Added `api/memory.py` with an authenticated ASGI wrapper for consent status/changes, bounded owner memory listing and creation, individual deletion, and explicit full erase.
- The wrapper resolves identity only through `BuiltInAuthService.resolve_session`; it rejects missing or duplicate Authorization headers and never accepts an owner identifier in request data.
- Consent defaults off. Memory writes require consent; opting out blocks retrieval/writes but does not silently erase saved entries. Full erase revokes consent before clearing owner entries.
- `api/runtime.py` accepts one `OwnerMemoryService`, wires its `context_for_owner` callback into the shared conversation application runtime, and mounts the authenticated API wrapper.
- `api/launcher.py` constructs one consent store and owner memory service under the private desktop profile root and injects the same service into both the API and conversation context.
- Added `tests/test_api_memory.py` for authentication, default-off behavior, owner isolation, opt-in, deletion, erase, duplicate authorization headers and oversized bodies; extended `tests/test_api_runtime.py` to verify API and conversation callback composition.

### Historical PR disposition

- PR #1511 contains an earlier authenticated CRUD/API composition attempt and is stacked on older runtime work. Its useful behavior has been selectively reimplemented against current `OwnerMemoryService`; do not merge the stacked branch wholesale.
- PR #1486 contains earlier consent/runtime wiring and an older memory-context factory. Current `main` already has the newer owner service and context callback, so only its useful default-off/explicit-consent behavior is retained.
- The historical `brain/api-memory-consent-integration` branch is substantially divergent from current `main` (78 commits ahead, 913 behind at inspection); no merge or cherry-pick was performed.

### Validation status and remaining work

The code and tests are committed, but no local test runner is available in this workflow. Exact-head GitHub Actions were observed queued/pending immediately after the test commit; no pass result is claimed. Follow the exact-head quality gate and add an explicit launcher-composition regression test if the existing launcher suite does not already cover the newly constructed service. Continue to verify no memory lookup occurs for replayed or rejected conversation turns. No PR was created, merged, closed or retargeted; no branch was modified.


A follow-up review also recovered the useful empty-query safety fix from the older consent/runtime work: `MemoryContextAdapter` now returns no entries when the query has no searchable tokens, before reading the memory file. This prevents punctuation/one-character prompts from receiving unrelated recent memories. Regression coverage was added to `tests/test_owner_memory_service.py`.


## 23 December 2026 — encrypted owner-memory storage hardening

A production-security review of the newly composed authenticated memory API found that the underlying `OwnerMemoryService` defaulted to plaintext JSON files. The existing `EncryptedMemoryStore` already provided AES-256-GCM with an OS-keyring-held key and fail-closed behavior, but it was not selected by the web launcher. This has now been corrected on `main`:

- `OwnerMemoryService` accepts an internal store factory, validates that it returns a `MemoryStore`, and uses an encrypted filename when a secure factory is configured.
- `api/launcher.py` now supplies `EncryptedMemoryStore` with a stable owner-specific keyring account derived from the SHA-256 owner namespace. The OS keyring is the only key source; there is no plaintext fallback.
- The conversation context adapter is lazy: when consent is disabled it returns no entries without attempting to open/create a key or encrypted store. Enabling consent verifies that encrypted storage can be initialized before persisting the enabled state.
- Added `tests/test_owner_memory_encrypted_storage.py` for ciphertext-at-rest and disabled-context/no-keyring behavior.
- API-level unit tests that instantiate `OwnerMemoryService` without a store factory exercise the compatibility/default test backend; production web composition is the encrypted path. Do not interpret those unit fixtures as proving production plaintext storage is acceptable.

The implementation is still awaiting exact-head CI. OS keyring availability and key backup/recovery remain deployment prerequisites; losing the key makes ciphertext unrecoverable by design. The wider PR #1599 contains distributed owner-operation fencing, Postgres consent coordination, conflict resolution, storage routing and many other changes. Only the narrowly compatible encrypted-store composition was recovered here; do not merge that large divergent branch wholesale. No PRs were created, merged, closed or retargeted.


## 23 December 2026 — selective quality-gate regression fixes from PR #1602

A renewed review of PR #1602 compared its patch against the current canonical `main`. The nested upstream skill metadata validator and nested-metadata regression coverage were already present on `main`; they were not duplicated. The following small test-contract corrections were selectively applied directly to `main`:

- `tests/test_specialist_worker_factory.py`: provider-manager test double now accepts the explicit `allow_cloud` keyword passed by the production worker factory.
- `tests/test_predictive_operational_intelligence.py`: expected count now reflects the implementation's documented 200-input cap applied before validation (the two invalid rows consume two input slots).
- `tests/test_yuki.py`: corrupt task JSON is asserted to fail closed and remain byte-for-byte unchanged, rather than being treated as an empty task list.
- `tests/test_remote_inference_client.py`: fake transport now exposes the integer lease and authenticated renewal protocol required by the local inference worker constructor.

The previous inference clock-read regression was also fixed in `core/inference_jobs.py`: `list_jobs()` now validates the injected timezone-aware clock consistently with other service operations.

These are narrow ports, not a wholesale integration of PR #1602. No PR was created, merged, closed or retargeted. The current commit's exact-head CI is pending; tests have not been run locally in this workflow, so no pass is claimed.


## 23 December 2026 — selective CI deduplication recovery from PR #1423

- PR #1423's 19-workflow patch was reviewed against current main. Its branch is 19 commits ahead / 1,006 behind, so it was not merged or cherry-picked wholesale.
- The narrow concurrency-group behavior was selectively applied to the same 19 workflow files on main: groups now distinguish the pull-request source repository and source branch, preventing duplicate push/PR runs for the same source branch while preserving workflow isolation.
- Existing `cancel-in-progress` values were preserved exactly; in particular, `.github/workflows/tests.yml` retains its current `false` setting rather than being changed to match the older branch's claim.
- PR #1423 remains open and unmerged. The resulting main head is `292f13e601c088d7cd2d2e11f8abfb08bc447e36`. Exact-head Actions were newly queued/pending at the time of this note; no test pass is claimed.
- PR #1429 recurring schedules was reviewed but not ported: its branch compares as 71 ahead / 1,005 behind and changes 29 files, including scheduler persistence/runtime, API, UI, deployment and test changes; it also deletes `tests/test_execution_receipt_store.py`. Reconcile its current contracts and test deletion before considering a narrow recovery.
- No PR was created, merged, closed or retargeted; no branch was deleted. No local tests were run.


## 23 December 2026 — selective skill invocation approval recovery

- Reviewed `feat/atomic-skill-launch-intent` (21 commits ahead / 1,780 behind main) and the narrower `feat/skill-invocation-approval-binding` (7 ahead / 1,780 behind). Neither branch was merged.
- The canonical manifest validator already exists on main and is byte-identical to the manifest file on the reviewed branch. The missing independent capability was the persistent one-shot approval and launch-intent state machine.
- Selectively added `core/skill_invocation_approval.py` and `tests/test_skill_invocation_approval.py` to main. The SQLite store now uses `prepare_private_sqlite_path` rather than relying on a late chmod, so private-parent, regular-file, symlink and hard-link checks are shared with other sensitive stores.
- The binding includes authenticated actor, tenant/task/invocation IDs, manifest/artifact/runtime/entrypoint digests, canonical argument digest, staging digest, capability/resource constraints and bounded read/write grants. Issuance requires `workflow:approve`; authorization consumes one exact, unexpired, current-revision approval and persists a unique launch intent. Restart recovery marks interrupted launches uncertain; it never replays them.
- Scope boundary: this module authorizes metadata only. It is not wired into the launcher/durable skill worker, does not launch a process or enforce a sandbox, and does not prove staged content hashes. External/untrusted skills remain non-executable through this addition. Isolated execution still requires a separately reviewed executor and end-to-end integration tests.
- No local tests were run. Exact-head GitHub Actions are the acceptance check; no pass is claimed. No PR was created/merged/closed/retargeted and no branch was deleted.

- Follow-up hardening before acceptance: the returned one-shot approval bearer is now validated as URL-safe token material and SHA-256 hashed before persistence; launch-intent references store only that digest. Added a regression test asserting the raw bearer is absent from the approval table.

## 23 December 2026 — refreshed mainline and historical integration review

Source comparison baseline before this documentation-only commit: `d691954c923f4e498bda078d03e87025ab851316`. The review below is a source/branch assessment, not a merge or release approval. The audit record itself is committed on the resulting main head.

### Focused PR comparisons against current main

- PR #1429 (recurring schedules): 71 commits ahead / 1,034 behind; 29 changed files. Its patch spans recurrence rules, durable scheduling, API, UI and deployment, and removes `tests/test_execution_receipt_store.py`. Do not merge wholesale; preserve the existing execution-receipt coverage and recover the scheduler as a separately reviewed feature with migration, time-zone/DST, idempotency and restart tests.
- PR #1593 (intelligence assessment / ASI research catalog): 35 commits ahead / 968 behind. The current mainline already contains `intelligence/status.py`, `intelligence/benchmark_catalog.py` and `docs/INTELLIGENCE_AND_AGI_ROADMAP.md`; the roadmap already translates learning, memory, speed, decision quality, problem solving, creativity and human benefit into measurable evidence. No duplicate intelligence catalog or AGI/ASI claim should be added merely to recover the branch.
- PR #1602 (quality-gate fixtures and skill metadata): 1,710 commits ahead / 968 behind; 300 changed files. This is a heavily stacked integration lineage, not a safe direct merge.
- PR #1599 (owner-memory erasure/security bootstrap): 1,692 commits ahead / 968 behind; 300 changed files. Review individual erasure stages against current owner-write fences, memory consent and encrypted storage; do not merge the stack wholesale.
- PR #1519 (persistent skill review at agent boundary): 298 commits ahead / 968 behind; 103 changed files. Current main has persistent one-shot skill invocation approval metadata, but not an isolated executor wired to consume it. Keep untrusted skill execution disabled until the executor, staged-artifact verification and worker boundary are integrated.
- PR #1552 (specialist invocation audit): 462 commits ahead / 968 behind; 154 changed files. Recover only after identifying the actual worker event producer and composing one lifecycle-owned audit store shared by worker and authenticated API; avoid a disconnected audit database/API.

### Reservation lifecycle — issue #576

The current mainline contains the encrypted, idempotent reservation-operation journal and isolated provider execution with a parent-owned job-lease heartbeat. It still does not persist reservation ID plus fencing generation on the inference job/claim, renew both job and reservation leases, validate the reservation before provider start and result publication, or release the reservation idempotently on terminal/cancel/revocation. The web launcher constructs the reservation service separately from the inference-job service.

The historical reservation-binding branch compares as 60 commits ahead / 1,075 behind. It is a divergent reference, not a safe merge candidate. Keep reservation-backed dispatch disabled. The implementation must preserve pairing/jobs database → reservation ledger lock order, use the encrypted journal for a durable separate-database saga, reconcile crash windows without replaying uncertain provider work, and pass the crash/race/revocation/restart acceptance cases in issue #576.

### Entry-point and technology policy

`main.py` remains a lightweight canonical dispatcher; runtime composition belongs in domain/runtime modules. Python remains the control plane, TypeScript the UI, and Rust/C++/CUDA/Triton/JAX/Mojo/MAX are optional implementation tools only when a measured bottleneck or concrete platform requirement justifies them. No mandatory accelerator dependency should be added without a tested fallback and reproducible benchmark.

No PR was created, merged, closed or retargeted; no branch was deleted. No local tests were run in this review. Exact-head GitHub Actions remain the acceptance source; component presence and documentation are not production-readiness evidence.



## 23 December 2026 — exact-main follow-up review and incompatible stacked PR check

The latest verified mainline commit at the start of this review was `5174de7e2670fff743afa2891509658512d7f3c5`. The source files were re-fetched from `main` before making this assessment.

### Reservation lifecycle source re-check (issue #576)

- `core/inference_jobs.py` contains the encrypted reservation-operation journal, but `inference_jobs` still has no persisted reservation ID/fencing generation, and the `InferenceJob` dataclass has no reservation binding.
- `begin_reservation_operation` can bind an intent to a live job lease hash; `record_reservation_operation_outcome` and `transition_reservation_operation` enforce that job-claim hash while recording the provider result. They do not make the reservation ledger and jobs database atomic.
- `DeviceResourceReservationService` exposes lock-held `with_active_reservation`, `renew_active_reservation`, and `release_active_reservation` operations. These are useful primitives, but their callbacks and the separate SQLite ledger must be composed with a durable saga and one documented lock order.
- `automation/local_inference_worker.py` currently renews only the job lease in its heartbeat thread. It does not own or validate a reservation identity/fence before provider execution or before publishing the result.
- `api/launcher.py` constructs the reservation service for the device-agent runtime but builds the inference-job service separately; there is no shared reservation-aware inference worker lifecycle in launcher/runtime.
- Therefore no reservation-backed inference dispatch is enabled. Do not add only reservation columns or a one-sided heartbeat: the migration, exact-claim binding, dual-fence checks, dual heartbeat, terminal release, revocation and restart reconciliation must land as one acceptance-tested lifecycle. Preserve pairing/jobs DB → reservation ledger lock order and never replay an uncertain provider operation.

### Additional open-PR compatibility check

PR #1570 (`Fix specialist provider health failure accounting`) is an open draft based on `integration/shared-application-skill-runtime`, not current `main`. Its patch expects an `observed()` handler wrapper, an injected `probe`, and a `health_store` outcome API. Current `automation/specialist_worker.py` instead builds handlers that call `provider.is_available()` directly and has no matching `observed()`/probe/health-store contract. Its test patch also changes an unrelated malformed-NUL-input outcome assertion. Do not cherry-pick the patch onto main as-is; first reconcile provider health ownership and metrics semantics with the current worker contract, then write tests against that contract.

### Branch and PR inventory snapshot

- The open-PR search returned its 100-result page limit; this is at least 100 open PRs, not a complete inventory.
- Branch search returned two pages (200 branch names) and a continuation cursor, so the branch inventory is larger than 200. Namespaced families include architecture, Brain/memory, CI, security-audit, specialist/agent execution, knowledge/retrieval, device/inference and documentation branches.
- This is an inventory signal, not permission to merge. Branches remain unchanged unless a specific patch has been compared against current main and passes the relevant contracts.
- No PR was created, merged, closed, retargeted or converted; no branch was created, updated or deleted. No local tests were run in this review. Exact-head GitHub Actions remain the validation source; no production-readiness claim is made.


## 23 December 2026 — deeper source comparison of reservation cancellation branch

A fresh file-level comparison was performed between current `main` and the head of PR #1088 (`9eec350b48be4ea1797a8f28be7fb1f108b47c52`). This supersedes any inference that the branch is a drop-in patch.

### Current main contracts verified

- `core/inference_jobs.py` currently has 593 lines and uses encrypted inference input/result columns plus the encrypted `inference_reservation_operations` journal. The journal rejects legacy plaintext `result_text` and `reservation_secret` columns rather than silently accepting them.
- `InferenceJob` currently has no `reservation_id` or reservation fencing generation fields. The operation journal can record a reservation identity/fence, but that is not the same as binding the active job claim to it.
- Current `claim_next`, `renew_job_lease`, and `complete_job` enforce the job lease hash only. `cancel_job` transitions the job and clears its job lease but does not release a reservation through a durable reservation saga.
- `automation/local_inference_worker.py` renews only the job lease while the isolated provider operation runs.
- `api/launcher.py` constructs `DeviceResourceReservationService` for the device-agent runtime; it does not inject a shared reservation service into an `InferenceJobService`/worker lifecycle.
- `main.py` remains the lazy dispatcher for terminal, desktop, web and CLI. Keep application composition in runtime modules.

### PR #1088 is not safe to merge wholesale

- The PR branch adds reservation ID/fence columns to `InferenceJob`, dual-fence worker operations, cancellation/completion/expiry journals, recovery and device-revocation integration. These are useful lifecycle requirements.
- Its branch schema includes plaintext `result_text` and plaintext reservation operation fields. Current main explicitly enforces encrypted operation payload columns and rejects that legacy schema. The branch implementation also uses a different service API and runtime composition.
- The branch is materially divergent and stacks multiple historical reservation/revocation changes. Do not cherry-pick the whole `core/inference_jobs.py` or replace the current encrypted service with it.
- Recover the lifecycle invariants in small, separately reviewed changes while retaining current authenticated encryption, token-hash-only persistence, exact claim binding, bounded recovery, and fail-closed behavior. Add migration and restart/race tests before any dispatch enablement.

### Next acceptance sequence

1. Version and migrate the current encrypted schema to persist reservation ID and fencing generation on the job claim.
2. Bind the operation journal to the exact job claim and reservation tuple; reject stale/mismatched generations.
3. Implement a single reservation-aware worker lifecycle with dual-fence validation before provider start and result publication, plus dual heartbeat.
4. Make cancellation, completion, lease expiry and device revocation release capacity through durable, idempotent operations.
5. Reconcile crash windows before accepting worker traffic; never replay uncertain provider execution.
6. Prove the shared database lock order (pairing/jobs DB → reservation ledger), failure rollback behavior, bounded recovery, and concurrent claim/cancel/complete/revoke races.
7. Keep reservation-backed inference dispatch disabled until the complete acceptance suite passes.

No code was copied from PR #1088 in this review. No PR or branch state was changed. No local tests were run; exact-head CI remains unverified.


## 23 December 2026 — focused open-PR recovery review and exact-head CI refresh

This review uses the current canonical main commit `c2e07d9acdf861822f40a4cc09f6d76d30e4b1d3`. It is a selective compatibility assessment; open PR state is preserved.

### Open PRs inspected

- **#1429 recurring schedules** — open, 29 changed files, 2,654 additions / 85 deletions, GitHub reports not mergeable. The earlier review found the patch removes execution-receipt tests and carries a broad scheduler/API/UI integration. Do not merge wholesale; recover recurrence rules and durable scheduling only after DST, missed-run, idempotency, restart and authorization tests are independently reconciled.
- **#1595 consent-gated owner learning** — open draft, 41 changed files, 4,135 additions / 87 deletions, not mergeable. The patch is a broad integration across task runtime, workflow persistence, learning reconciliation, auth, launcher and supervisor lifecycle. Current main already has the owner learning service and task-runtime pieces, but consent semantics and reconciliation must be checked against the live APIs before porting. Do not copy the stack or silently train model weights from conversation data.
- **#1606 owner-erasure/citation runtime integration** — open draft, 272 changed files, 42,068 additions / 971 deletions, mergeable according to GitHub metadata. Mergeability is not compatibility or security approval. This branch bundles cloud consent/routing, device client, memory erasure, inference encryption, runtime and other changes. Current main already has encrypted inference and memory primitives; inspect each missing lifecycle invariant separately. Do not merge the 272-file stack.
- **#1541 specialist invocation audit** — open draft, 7 changed files, 641 additions / 58 deletions, mergeable according to GitHub metadata. It adds a durable audit store and read-tool adapter integration. Main has related audit primitives, but production composition still needs one lifecycle-owned store shared by the actual worker producer and authenticated API. Do not create a disconnected store/API.
- **#1577 canonical launcher / Brain runtime** — open draft, 14 changed files, 735 additions / 1,691 deletions, not mergeable. It changes launcher/runtime architecture substantially. Preserve current lightweight `main.py`; reconcile the modular runtime composition rather than replacing the entrypoint or importing the large stack.
- **#1583 approved specialist activation** — open draft, 5 changed files, 104 additions / 8 deletions. It expects hosted-specialist runtime/health-store contracts that must be checked against current worker construction before selective recovery.
- **#1476/#1477 launcher history** — both remain open drafts and are not mergeable. They document the migration toward a canonical dispatcher and modular terminal runtime; current `main.py` already remains the lightweight dispatcher. Avoid duplicating or reverting that architecture.

### Current-main implementation facts rechecked

- Inference prompts/results and reservation-operation secrets/results are encrypted when production composition supplies the initialized OS-keyring-backed cipher; missing keys fail closed.
- The reservation operation journal is durable and encrypted, but it is not yet a complete cross-database saga: the job row/claim is not bound to a reservation ID and fencing generation.
- The local inference worker renews only the job lease. Reservation validation and renewal are not coupled to provider start, result publication or terminal release.
- The web launcher constructs the reservation service for device-agent APIs, but does not inject a reservation-aware inference lifecycle.
- Specialist audit and skill approval primitives exist in separate modules; capability presence does not prove the actual worker/runtime consumes them.
- `main.py` stays a dispatcher. Python remains the orchestration/control plane; TypeScript is the UI; Rust/C++/CUDA/Triton/JAX/Mojo/MAX remain optional until a measured workload justifies them.

### Exact-head Actions snapshot

For `c2e07d9acdf861822f40a4cc09f6d76d30e4b1d3`, the push workflow query returned:
- Yuki quality gates: pending.
- Phase 89 supervised worker recovery and native desktop packages: in progress.
- Phase 82–85, Phase 88, Phase 90–93, workflow engine safety, durable workflow store, dependency manifest audit, execution evidence staging, built-in authentication and specialist read-tool integration: completed successfully in the returned run snapshot.

This is not a green release gate while quality gates remain pending and desktop/worker jobs are still running. No local test run is claimed.

No PR was created, merged, closed, retargeted or converted. No branch was created, updated or deleted. No production-readiness claim is made.


## 23 December 2026 — workflow JSON canonicalization hardening and learning PR reconciliation

### Code change on main

- `automation/workflow_store.py` now serializes persisted workflow definitions and terminal results with `json.dumps(..., allow_nan=False)`.
- Python's default JSON encoder otherwise emits `NaN` and `Infinity` tokens, which are not valid RFC 8259 JSON and can produce non-portable or inconsistent persisted task records.
- `tests/test_workflow_store.py` now covers NaN, positive infinity and negative infinity in both workflow definitions and terminal results, including asserting that rejected input does not create a workflow or transition a running task.
- This is input/persistence hardening only; no workflow state or execution semantics were changed.

### Learning integration status correction

A current-main source inspection confirms that the useful core of PR #1595 is already selectively present:
- `learning/service.py` includes consent-epoch fencing, owner lifecycle locking, pairwise preferences, deterministic recommendation-only scoring and erasure of both learning ledgers.
- `automation/task_runtime.py` captures owner identity through the host-injected resolver, records only structured terminal outcomes, and exposes bounded, explicitly authorized `reconcile_learning_events`.
- `automation/workflow_store.py` has owner-digest keyed reconciliation cursors with compare-and-swap and bounded ordered event paging.
- `yuki_cli.py` exposes an explicit bounded `learning reconcile --limit` command without initializing a provider.
- This is an operator-invoked maintenance pass, not a background scheduler or continuous learning loop. The older PR's broad worker/supervisor/auth/launcher changes are not required to duplicate these existing mainline capabilities.

### Historical PR and branch snapshot

- PR #1429 remains open against main, 29 files, 2,654 additions / 85 deletions, GitHub reports not mergeable.
- PR #1541 remains open draft against a non-main integration base; 7 files, 641 additions / 58 deletions.
- PR #1606 remains open draft against a non-main integration base; 272 files, 42,068 additions / 971 deletions. GitHub's mergeable flag is not a compatibility or security approval.
- PR #1577 remains open draft against a non-main integration base; 14 files, 735 additions / 1,691 deletions, not mergeable.
- PR #1583 remains open draft against a non-main integration base; 5 files, 104 additions / 8 deletions.
- PR #1088 remains open draft against its reservation-binding feature branch; 12 files, 3,929 additions / 161 deletions. It remains a design reference only because it predates the current encrypted job/operation contract.
- Branch inventory has at least 300 names across three pages, with a continuation cursor beyond the third page. No branch was changed or deleted.

### Validation and boundaries

- The source and regression-test files were re-fetched from main after the commits.
- The push workflow query for the test commit returned no runs at query time; combined status checks were empty. No local test execution is claimed.
- No PR was created, merged, closed, retargeted or converted. No branch was created, updated or deleted.
- No AGI/ASI claim is made; local learning remains explicit-consent, structured-signal retrieval/strategy analysis, not automatic foundation-model weight training.


## 23 December 2026 — reservation operation claim binding tightened

### Mainline code change

- `core/inference_jobs.py`: provider-facing reservation intents of kind `reserve`, `bind` and `renew` now require a live job-claim token at creation. A missing token fails with `reservation_operation_requires_live_job_claim`.
- `tests/test_inference_jobs.py`: added a regression asserting an unclaimed reservation intent is rejected before any journal row is created. Existing journal tests now create provider-facing intents through a helper that acquires and reuses a live claim for the job; explicit stale/superseded claim tests continue to pass the original token directly.
- The operation journal still stores only encrypted reservation secrets/completion results and a hash of the lease token. The change does not add a job-row reservation ID/fencing-generation binding, dual heartbeat, provider dispatch gate, or release/recovery saga.

### Remaining issue #576 acceptance gaps

- Persist the reservation ID and reservation fencing generation on the exact job claim.
- Validate both fences before provider start and before result publication.
- Renew the job and reservation leases as one worker heartbeat lifecycle.
- Release reservation idempotently on completion, cancellation, revocation and failed preflight.
- Reconcile pending operation intents after restart without replaying an uncertain provider operation.
- Compose one reservation-aware worker lifecycle into the launcher/runtime, and keep dispatch disabled until race/restart acceptance tests pass.

### Branch and PR boundary

Current branch search focused on inference work found historical reservation and worker branches including `feat/inference-job-reservation-binding-20261121`, `feat/inference-reservation-lease-fencing-20261121`, `fix/inference-cancel-releases-reservation-20261121`, and multiple claim/no-replay branches. They remain divergent recovery references; no branch was pulled into main or deleted. PR #1088 remains open against its historical reservation-binding base and is not safe to merge wholesale.

### Validation

The modified source and test files were fetched again from main. Exact-head Actions and status checks must be inspected before considering this change validated. No local test execution or passing CI result is claimed. No PR was created, merged, closed, or retargeted.


## 23 December 2026 — CI correction and inference branch re-audit

### CI regression-test correction

- GitHub Actions for commit `63d67b0de9959d08805bd1c98855a043f8a17c58` exposed a shared test-fixture defect: `test_non_finite_numbers_are_rejected_before_workflow_persistence` passed a dictionary as a workflow step argument, but the public workflow schema correctly requires NUL-free text. The test therefore failed at step validation before reaching the bounded JSON serializer.
- Updated `tests/test_workflow_store.py` to test `_bounded_json` directly for NaN, positive infinity and negative infinity. The terminal-result tests continue exercising the public store transition path.
- This changes the test boundary, not the production validation rules.

### Historical inference branch comparison

Compared each branch against current `main` (commit `63d67b0de9959d08805bd1c98855a043f8a17c58`):
- `feat/inference-job-reservation-binding-20261121`: 60 ahead / 1,088 behind; divergent.
- `feat/inference-reservation-lease-fencing-20261121`: 46 ahead / 1,088 behind; divergent.
- `fix/inference-cancel-releases-reservation-20261121`: 289 ahead / 1,088 behind; divergent and very broad.
- `fix/inference-claim-fencing`: 28 ahead / 1,801 behind; divergent.
- These are not safe merge candidates. Current main has since evolved encrypted inference payloads, the isolated provider executor and other claim/no-replay protections. Recover only reviewed invariants and tests.

### Remaining inference lifecycle boundary

- Current `InferenceJobService` and `DeviceResourceReservationService` use separate SQLite databases. The reservation journal records encrypted intent/outcome data and a hash of the claim token, but job rows do not yet persist reservation ID/fencing generation.
- The local worker renews only the job lease; it does not yet own a paired job+reservation heartbeat lifecycle.
- Job cancellation and result completion are not yet composed with idempotent reservation release under a durable cross-store recovery protocol.
- Do not enable reservation-backed provider dispatch until dual-fence validation, cancellation/revocation release, restart reconciliation and race tests are integrated.

### Validation

- The CI logs showed the same malformed test fixture failing several suites; the test was corrected on main in commit `62c51ec8e9621e930f906f9b90bfa4242727b74e`.
- Fresh Actions for that exact commit are required to establish whether the correction resolves the failures. No test pass is claimed yet.
- No PR was created, merged, closed, retargeted or deleted. No branch was deleted.


## 23 December 2026 — exact-head CI and reservation lifecycle refresh

### Mainline and CI snapshot

- The inspected mainline head at the start of this refresh was `0430f8a62214b65eff1ee6118bed35ad6275df43`.
- Exact-head push Actions included successful runs for workflow-engine safety, durable workflow-store, built-in authentication security, Phase 88 authorized read-only tools, execution evidence staging, Phase 92 approved workspace changes, Phase 83 unified task runtime, Phase 85 specialist handler worker, Phase 91 specialist read-tool integration, Phase 90 authorized task retries, Phase 84 specialist coordinator, Phase 82 capability contracts, Phase 93 engineering workflow and dependency manifest audit.
- The overall Yuki quality-gates run was still pending at inspection time; native desktop packaging was still in progress. These results do not establish a fully green release gate. The quality-gates run had not yet exposed jobs to the job-list query.
- No local test runner was executed in this session. Do not infer a full test pass from component workflow successes.

### Current issue #576 source audit

Fresh mainline source inspection confirms:

- `core/inference_jobs.py` now includes the encrypted reservation-operation journal, authenticated encryption for reservation secrets and completion payloads, and hash-only binding of the exact job-lease credential to provider-facing `reserve`, `bind` and `renew` intents. Creation of those provider-facing intents rejects a missing job-claim token.
- The inference job row and returned claim still do not persist a reservation ID plus reservation fencing generation as part of the job's authoritative claim state.
- `core/device_resource_reservations.py` has a separate SQLite ledger and exposes callback-under-fence helpers for active reservation validation, renewal and release. These helpers preserve the documented pairing/jobs database → reservation ledger lock order; they do not create a cross-database atomic transaction.
- `automation/local_inference_worker.py` renews the job lease, but does not own a paired job+reservation heartbeat or validate the reservation fence before provider start and result publication.
- `api/launcher.py` constructs the reservation service separately from the inference-job service. `api/runtime.py` composes the inference API but does not inject a shared reservation-aware worker lifecycle.
- Completion, cancellation and device revocation are not yet tied to idempotent reservation release and durable restart reconciliation. A pending/uncertain provider operation must never be replayed merely because a process restarted.

Therefore issue #576 remains open and reservation-backed provider dispatch must remain disabled. Do not add reservation columns or a dispatch shortcut until a versioned migration, encrypted durable saga/outbox, exact dual-fence checks, paired heartbeat, idempotent compensation/release, bounded restart reconciliation and crash/race tests are implemented together.

### Historical branch inventory refresh

- A targeted GitHub branch search for `inference` returned 34 matching branch names and a continuation cursor. The historical reservation-binding, reservation-fencing, cancellation/release, claim-fencing and no-replay branches remain candidates for invariant-level review only.
- No wholesale branch merge was attempted. The earlier ahead/behind comparisons remain the basis for treating the reservation branches as divergent rather than safe fast-forward candidates.
- The open PR inventory still includes substantial stacked work (for example #1606, #1595, #1541, #1577 and #1088). Review and recover small compatible invariants; do not infer that GitHub's mergeable metadata proves runtime, security or migration compatibility.

### Change and validation boundary

- This refresh records verified CI and source findings only; it does not claim issue #576 is fixed.
- No PR was created, merged, closed or retargeted. No branch was created, moved or deleted.
- No production-readiness or AGI/ASI capability claim is made. Consent-aware memory/learning and measurable research milestones remain the practical implementation boundary.

## 23 December 2026 — exact-head workflow and legacy reservation PR review

### Verified mainline snapshot

- Current mainline source was inspected at commit `3612d15a0c1f4521f42fd70d9c916e570b87beb4`.
- Exact-head push Actions returned successful component runs for durable workflow storage, Phase 82 capability contracts, Phase 83 unified task runtime, Phase 84 specialist coordinator, Phase 85 specialist worker, Phase 88 authorized read tools, Phase 89 supervised recovery, Phase 90 authorized retries, Phase 91 specialist read tools, Phase 92 approved workspace changes, Phase 93 engineering workflow, workflow-engine safety, built-in authentication, dependency audit and execution-evidence staging.
- The overall Yuki quality-gates workflow remained pending; native desktop packages remained in progress. This is not a green release gate and does not prove all supported platforms pass.
- No local test suite was executed during this refresh.

### Reservation issue #576 — current source and historical PR #1088

- Re-fetched `core/inference_jobs.py`, `core/device_resource_reservations.py`, `automation/local_inference_worker.py`, `api/launcher.py` and `api/runtime.py` from main.
- The encrypted operation journal is present, but job rows still lack authoritative reservation ID/fencing-generation binding.
- The worker renews only the job lease. It does not validate the reservation fence before provider start or result publication, nor renew both leases in one lifecycle.
- Launcher/runtime still do not inject one shared reservation-aware coordinator. The job store and reservation ledger remain separate SQLite databases.
- PR #1088 contains useful lifecycle concepts (reserve intent, reservation binding, cancellation/revocation compensation and bounded reconciliation), but its historical patch introduces plaintext `result_text` in the operation journal and predates the current encrypted operation schema. It also changes multiple API, pairing, device-agent and runtime contracts together. Its draft/mergeable metadata is not sufficient evidence of compatibility. Treat it as a design reference; do not merge or cherry-pick wholesale.
- The current safe implementation sequence remains: versioned job schema migration; bind exact reservation ID and fencing generation to the exact job claim; persist encrypted saga intent/outcome before cross-store effects; enforce jobs-first then reservation-ledger lock order; dual-fence validation before provider start and result publication; paired heartbeat with bounded cancellation; idempotent exact-fence release; bounded restart reconciliation that never replays uncertain provider calls; and crash/race/migration tests.
- Keep reservation-backed dispatch disabled until that complete acceptance path is integrated.

### Other historical PR checks

- PR #1541 remains a useful specialist-audit reference, but its handler-level audit changes do not alone prove that the actual worker producer, authenticated API and lifecycle share one audit-store instance.
- PR #1429 remains a broad recurring-scheduler stack. Its patch changes the full-suite test command from unittest discovery to pytest and introduces many scheduler/API/UI files; do not import it wholesale without reconciling the repository's supported test runner and validating DST, timezone, idempotency, restart and authorization behavior.
- No PR was created, merged, closed, retargeted or converted. No branch was changed or deleted.
- This is a source/CI audit update only; no issue is marked resolved and no production-readiness or AGI/ASI capability claim is made.

## 23 December 2026 — full inference branch comparison against current main

### Branch comparison

Compared all 34 branches returned by the targeted `inference` branch search against main at `db09fead40e07c06638ed93a0c18dbf7c6054d33`. Every comparison is divergent; none is a fast-forward candidate. The branch families are old by hundreds to more than two thousand commits and include overlapping historical API/runtime changes.

Selected comparison results:

| Branch family | Ahead | Behind | Changed files | Recovery decision |
|---|---:|---:|---:|---|
| `feat/inference-job-reservation-binding-20261121` | 60 | 1,093 | 12 | Review invariants only; no wholesale merge |
| `feat/inference-reservation-lease-fencing-20261121` | 46 | 1,093 | 12 | Review invariants only; no wholesale merge |
| `fix/inference-cancel-releases-reservation-20261121` | 289 | 1,093 | 13 | Too divergent; preserve encrypted current contracts |
| `feat/inference-lease-renewal-after-no-replay-20261121` | 12 | 1,093 | 6 | Inspect tests/contracts before any port |
| `feat/local-inference-worker-v2` | 7 | 1,784 | 5 | Current worker has since evolved; compare behavior, not commits |
| `fix/inference-expired-lease-no-replay-main-20261120` | 2 | 1,093 | 2 | Its terminal-expiry behavior is already represented in main |
| `fix/inference-expiry-terminal-main-20261121` | 6 | 1,093 | 4 | Main already has terminal expiry and stronger regression coverage |
| `fix/084-reject-duplicate-inference-auth-headers` | 2 | 1,068 | 2 | Duplicate Authorization rejection and tests are already on main |
| `feat/inference-worker-central-authorization` | 163 | 1,068 | 49 | Broad divergent stack; no wholesale merge |
| `feat/remote-inference-firewall-transport` | 289 | 1,732 | 85 | Broad divergent stack; no wholesale merge |
| `roadmap/daemon-messaging-skills-native-inference` | 93 | 2,125 | 90 | Historical product architecture; audit individual capabilities only |

The remaining worker, remote-client, HTTP API, telemetry, resource-aware scheduling and provider-runtime branches were also divergent, generally between 7 and 67 commits ahead and 1,732–1,806 behind. The three audit-only branches each contain one documentation commit and are 1,068 commits behind. No branch was pulled, updated, deleted or force-pushed.

### Confirmed selective recovery already present on main

- `api/inference.py` rejects duplicate Authorization header fields rather than accepting proxy-dependent credential coalescing.
- `tests/test_inference_api.py` includes duplicate-header rejection and exact-single-header acceptance coverage.
- `core/inference_jobs.py` marks expired running jobs terminal with `lease_expired`, clears lease authority and does not automatically replay uncertain provider work.
- `tests/test_inference_jobs.py` covers terminal expiry, no replay, expired-claim renewal rejection, and explicit retry through a new auditable job identity.
- These findings mean the two small historical fixes above are already represented in current main; no duplicate port is needed.

### Validation and scope

- Mainline source and test files were compared with the two small historical branches to verify the behavior is present, not inferred from branch names.
- Exact-head CI for `db09fead40e07c06638ed93a0c18dbf7c6054d33` had the overall quality gate pending and native desktop packaging in progress. Component successes do not constitute a release pass.
- The 34-branch comparison is scoped to branches returned by the inference search, not the entire repository branch inventory.
- No PR was created, merged, closed, retargeted or converted. No branch was modified or deleted. Issue #576 remains open; reservation-backed dispatch remains disabled.


## 23 December 2026 — latest mainline inference and CI refresh

### Mainline snapshot

- Verified `main` at `ef7318e38e565ad3680c90eea6f9e5ed23dbd8d5`.
- `main.py` remains a lightweight lazy dispatcher for terminal, desktop, web and CLI surfaces. Keep domain logic in modular packages; do not turn the entrypoint into a monolith.
- Freshly fetched the current `core/inference_jobs.py`, `core/device_resource_reservations.py`, `automation/local_inference_worker.py`, `api/launcher.py`, `api/runtime.py` and `tests/test_inference_jobs.py`.

### Issue #576 implementation boundary

- The inference-job store and pairing service share one SQLite database; the resource reservation ledger is deliberately separate.
- The current inference job schema still has no authoritative reservation ID plus reservation fencing generation bound to the exact job claim.
- The worker heartbeat renews only the job lease. The worker does not validate a reservation fence before provider start or before result publication.
- The reservation service exposes fenced active-reservation callbacks, renewal and release helpers. Those helpers do not make two SQLite files atomically commit.
- The launcher constructs the reservation service independently; the shared reservation-aware worker lifecycle is not yet composed into the launcher/runtime.
- Completion, cancellation and revocation still need to be integrated with exact-fence idempotent release and bounded restart reconciliation.
- Therefore reservation-backed provider dispatch remains disabled. Do not add a partial schema/dispatch shortcut. Preserve jobs DB -> reservation ledger lock order, encrypted saga payloads, and no replay after uncertain provider execution.

### Exact-head Actions

For `ef7318e38e565ad3680c90eea6f9e5ed23dbd8d5`, the following component runs were completed successfully: dependency manifest audit, execution evidence staging, durable workflow store, workflow engine safety, Phase 82 capability contracts, Phase 83 unified task runtime, Phase 84 specialist coordinator, Phase 85 specialist handler worker, Phase 88 authorized read-only tools, Phase 89 supervised worker recovery, Phase 90 authorized task retries, Phase 91 specialist read-tool integration, Phase 92 approved workspace changes, Phase 93 engineering workflow, built-in authentication security and native desktop packages.

The overall `Yuki quality gates` run (ID `51288932610`) was still pending when inspected; its job list was not yet available. This is not a complete CI pass or release acceptance. No local test suite was executed during this refresh.

### Historical branch comparison against current main

Fresh comparisons confirmed these candidates are divergent, not fast-forwardable:

| Branch | Ahead | Behind | Changed files | Decision |
|---|---:|---:|---:|---|
| `feat/inference-job-reservation-binding-20261121` | 60 | 1,094 | 12 | Review individual invariants/tests only |
| `feat/inference-reservation-lease-fencing-20261121` | 46 | 1,094 | 12 | Review individual invariants/tests only |
| `fix/inference-cancel-releases-reservation-20261121` | 289 | 1,094 | 13 | Too broad/divergent for wholesale recovery |
| `feat/inference-lease-renewal-after-no-replay-20261121` | 12 | 1,094 | 6 | Review behavior against current encrypted contracts |
| `feat/local-inference-worker-v2` | 7 | 1,785 | 5 | Historical worker/supervisor ideas; compare tests, do not merge |

The reservation branches share merge base `e808d18b16eef1ce6c6f60233c407a79cb369e36`; worker-v2 has merge base `57619f9ee888c7c0ab5dbaaf3d5b8dfe90c36c8c`. The branch search's next page returned no further inference matches. No branch was changed, merged, deleted or force-pushed.

### Change boundary

- This entry records a source/CI/branch audit; it does not claim issue #576 is fixed.
- No PR was created, merged, closed, retargeted or otherwise modified.
- No local test pass, production readiness, AGI or ASI capability is claimed.


## 23 December 2026 — current main refresh (12:56 UTC+04)

### Exact repository state

- The live Git ref reports `main` at `3fc171c0e95200d6ee43b120fd67cf8d00e54067`. This supersedes the earlier `ef7318e` snapshot in this document.
- `main.py` remains a lightweight lazy dispatcher for terminal, desktop, web and CLI surfaces. Keep feature/domain logic modular and preserve this entrypoint contract.
- Fresh source reads reconfirmed the reservation integration boundary in `core/inference_jobs.py`, `core/device_resource_reservations.py`, `automation/local_inference_worker.py`, `api/launcher.py`, and `api/runtime.py`.

### Reservation lifecycle source findings

- Pairing and inference jobs share one SQLite database; the resource reservation ledger is a separate SQLite database. Do not describe this as a single-store transaction.
- The reservation service provides `with_active_reservation`, `renew_active_reservation`, and `release_active_reservation` helpers. They hold the reservation-ledger transaction around a callback and require callers to acquire pairing/jobs authority first. This is a lock-order/fencing aid, not a distributed atomic commit.
- The worker constructor currently accepts the job service, device token and provider map; it has no reservation-service dependency. Its heartbeat renews only the job lease.
- The inference job schema/claim object still has no persisted reservation ID and reservation fencing generation. The launcher constructs the reservation service separately, and the conversation runtime signature has no reservation-aware worker coordinator parameter.
- The operation journal records encrypted intent/outcome material, but it is not yet a complete worker-bound saga: it does not by itself bind a durable reservation fence to the claim, gate provider start/result publication, renew both leases, release on every terminal path, or reconcile uncertain cross-store outcomes.
- Keep reservation-backed inference dispatch disabled until a versioned migration, durable saga/reconciler, dual-fence worker lifecycle, exact-fence release and crash/race tests are integrated.

### Current exact-head Actions snapshot

For `3fc171c0e95200d6ee43b120fd67cf8d00e54067`, component workflows reported successful for workflow-engine safety, dependency manifest audit, execution evidence staging, durable workflow store, built-in authentication security, Phase 82, Phase 83, Phase 84, Phase 88, Phase 89, Phase 90, Phase 91, Phase 92 and Phase 93. At inspection time, `Yuki quality gates` (run 51291412585) was pending and `Native desktop packages` (run 51291412624) was in progress. This is not a complete CI pass or release acceptance. No local tests were run in this session.

### Branch and PR handling

- The targeted inference branch search returned 34 matching branch names and a continuation cursor. These are historical candidates for individual invariant/test review, not automatic merge candidates. No branch was changed or deleted.
- PR #1088 remains a design reference only because its historical journal contract is incompatible with the current encrypted operation journal; do not merge or cherry-pick it wholesale.
- PR #1541 still requires one lifecycle-owned audit store shared by the real worker producer and authenticated API before its audit path is complete.
- PR #1595 and PR #1429 remain broad divergent stacks; recover only isolated behavior after reconciling current runtime, consent, authorization and test-runner contracts.
- Issue #576 remains open. No PR was created, merged, closed, retargeted or otherwise modified.

This is a source/CI/branch audit update, not an implementation-complete milestone. It makes no production-readiness or AGI/ASI capability claim.


## Mainline source and historical PR refresh — 2026-12-23 (commit `35ece6d5264aa93a5517304fae1074c434354f5d`)

### Current exact-head CI snapshot

A fresh query against the exact `main` head found the overall `Yuki quality gates` workflow still pending and `Native desktop packages` still in progress. The following component workflows had completed successfully at query time: dependency manifest audit, execution evidence staging, durable workflow store, workflow engine safety, Phase 82 capability contract, Phase 88 authorized read-only tools, Phase 89 supervised worker recovery, Phase 90 authorized task retries, Phase 91 specialist read-tool integration, Phase 92 approved workspace changes, Phase 93 engineering workflow, built-in authentication security, Phase 83 unified task runtime, Phase 84 specialist agent coordinator, and Phase 85 specialist handler worker. Component successes do not substitute for the pending full quality gate or desktop packaging. No local tests were run as part of this refresh.

### Inference reservation source verification

Current `main` has an encrypted inference payload and operation-intent journal foundation, but not a complete reservation-aware execution lifecycle:

- `InferenceJobService` has encrypted input/result storage and encrypted reservation-operation intent/outcome primitives. Its job row and claimed `InferenceJob` still have no authoritative reservation ID plus fencing generation binding.
- `begin_reservation_operation` requires the exact live job lease for reserve/bind/renew intents; the journal remains a persistence primitive and does not itself call the reservation ledger or coordinate the complete saga.
- `DeviceResourceReservationService` has callback-under-fence helpers for active validation, renewal and exact-fence release. These acquire the reservation ledger after the caller has acquired the pairing/jobs transaction; they do not create atomic commits across the two SQLite databases.
- `LocalInferenceWorker` renews the job claim during bounded provider execution but has no reservation validator or reservation heartbeat.
- `api/launcher.py` creates the reservation service separately; `build_conversation_runtime` does not compose a reservation-aware worker lifecycle.

Therefore reservation-backed dispatch remains disabled. Do not add partial reservation columns or a direct reserve call to `claim_next`. The next implementation must include a versioned binding migration, durable reserve/bind/release saga and recovery, exact job-plus-reservation fence checks before provider start and result publication, paired heartbeat, idempotent terminal release, revocation handling, and crash/race/restart tests. No cross-database atomicity claim is valid.

### Historical PR triage refresh

- PR #1087 (`feat(inference): bind job claims to resource reservation fences`) is a four-file, 149-addition narrow historical change, but it is based on a non-main feature branch. Its concepts require reimplementation against the current encrypted journal and lock-order contracts; do not merge the branch directly.
- PR #1088 (`fix(inference): release resource reservation on job cancellation`) is a 12-file, 3,929-addition draft stacked on PR #1087. Its large diff includes lifecycle/API/worker changes and must not be merged or cherry-picked wholesale. Reuse only reviewed invariant-level behavior after checking every crash window against current main.
- PR #1541 still needs the real specialist worker event producer and authenticated API to share one lifecycle-owned audit store; a disconnected audit database/API is not sufficient.
- PR #1595 remains a broad 41-file consent-learning stack; recover only isolated behavior after reconciling current consent, auth, workflow and memory contracts.
- PR #1602 contains bounded nested skill metadata validation and quality-gate fixture changes; the validator behavior is already present on main, so avoid duplicating it.
- PR #1603 remains a broad Knowledge Core stack; current-main tests and APIs are the compatibility authority, not its historical branch assumptions.
- PR #1598 remains a broad account-erasure stack. Its lease-token persistence and cross-store restore/reconciliation requirements need review before any selective port.

No PR was created, merged, closed, retargeted or otherwise modified. No branch was moved or deleted. Issue #576 remains open. This refresh is an audit record, not an implementation-complete milestone; it makes no production-readiness or AGI/ASI capability claim.


## Inference reservation identifier contract hardening — 2026-12-23

Pushed directly to `main` in:
- `547076e417c474ce38e36a6b7bac28eb2ce908af` — validate reservation IDs in the inference operation journal.
- `67301e86bc768713baf9e0db225367dfeeef0d57` and `5e8d5f5ba1dbb9ee6395c041c98607c360e537df` — align reservation fixtures with the reservation ledger's canonical identifier format and add malformed-ID regression coverage.

The reservation ledger generates `secrets.token_hex(16)` IDs and its fence helpers accept exactly 32 lowercase hexadecimal characters. The inference journal previously accepted arbitrary non-empty strings up to 256 characters in both `record_reservation_operation_outcome` and `transition_reservation_operation`. Both entry points now enforce the ledger's canonical 32-character lowercase hexadecimal contract, so malformed provider outcomes fail before being persisted as apparently valid reservation identities.

This is a contract-validation fix only. It does not bind reservation IDs/fencing generations to inference job rows, add a dual-fence worker, coordinate cross-database transactions, or enable reservation-backed dispatch. Issue #576 remains open and dispatch must remain disabled until its full lifecycle acceptance criteria pass. The exact-head push workflow query for `5e8d5f5ba1dbb9ee6395c041c98607c360e537df` returned no workflow runs at query time; no local test execution is claimed.

Historical branch comparison against current `main` reconfirmed that `feat/inference-job-reservation-binding-20261121` is 60 ahead / 1,102 behind, `feat/inference-reservation-lease-fencing-20261121` is 46 ahead / 1,102 behind, and `fix/inference-cancel-releases-reservation-20261121` is 289 ahead / 1,102 behind. The learning and specialist-audit candidate branches are also divergent. No branch is a fast-forward candidate in this sample; no branch or PR was modified, merged, or deleted.
## Focused branch and exact-head CI refresh — 2026-12-23

Canonical `main` was verified at `8831c8f8fd106651d9ff3d04231ee1e0a8f3b901`.

### Consent-gated conversation memory branch

Compared `brain/consent-gated-memory-conversation-integration` against current `main`:

- The branch is 5 commits ahead and 999 behind; it is divergent and is not a fast-forward candidate.
- Its owner-scoped `memory_for_owner` callback is already present in current `core/conversation_service.py` and is accepted by current `core/conversation_application_runtime.py`.
- Current main has since moved to the shared `ResourceLifecycle` implementation, including cleanup-on-composition-failure and retryable cleanup semantics. The historical branch uses a simpler local `_closed` flag and direct store close, so importing it would regress lifecycle handling.
- The inspected branch test coverage does not establish a missing capability that justifies a selective code port. Keep current main; no branch changes or merges were made.

### Exact-head Actions snapshot

For commit `8831c8f8fd106651d9ff3d04231ee1e0a8f3b901`, the push-triggered workflow query returned successful completed runs for dependency manifest audit, workflow engine safety, execution evidence staging, durable workflow store, Phase 93 engineering workflow, Phase 88 authorized read-only tools, Phase 82 capability contract, Phase 83 unified task runtime, built-in authentication security, Phase 89 supervised worker recovery, Phase 85 specialist handler worker, Phase 84 specialist agent coordinator, Phase 92 approved workspace changes, and Phase 91 specialist read-tool integration.

At the same query, Phase 90 authorized task retries was pending; native desktop packages and the overall Yuki quality gates were in progress. This is a partial CI result, not a full green release gate. No local test execution is claimed.

Issue #576 remains open. Reservation-backed inference dispatch remains disabled pending the complete encrypted saga, durable outbox/recovery, dual-fence worker lifecycle, and crash/race acceptance matrix. No PR was created, merged, closed, or retargeted; no branch was moved or deleted.
## Reservation receipt recovery gap — 2026-12-23

Fresh inspection of `core/inference_jobs.py` and `tests/test_inference_jobs.py` found an additional issue #576 crash window:

- `begin_reservation_operation()` persists a claim-bound, encrypted operation intent with the original job lease-token hash.
- `record_reservation_operation_outcome()` and `transition_reservation_operation()` both call `_assert_operation_claim_live()`.
- A provider reserve/bind/renew may succeed, then the job claim may expire before the provider receipt is persisted. The receipt write is rejected as `job_lease_expired_or_not_owned`, leaving the pending operation without the reservation ID/fencing generation required for compensation.
- This fence is correct for stale worker authority and must not simply be removed. The missing capability is a separate trusted reconciliation path that obtains the provider outcome by the original idempotency key, verifies the exact live reservation in the reservation ledger, persists the verified receipt under the jobs-DB-then-ledger lock order, and idempotently releases/quarantines orphaned capacity without restoring the old job claim or replaying inference.
- Required tests include provider success before receipt persistence, claim expiry during provider call, reconciler restart/replay, conflicting receipt, expired/released reservation, cancellation/revocation races, and concurrent reconciliation.

The finding was recorded in issue #576 in a follow-up comment (GitHub comment ID `7986819308`). No source code or PR state was changed in this audit. Reservation-backed dispatch remains disabled.

## Follow-up audit — 2026-12-23: expired-claim reservation receipt recovery and scheduler PR

### Reservation operation journal: confirmed current-main contract

A fresh source inspection of `core/inference_jobs.py`, `core/device_resource_reservations.py`, `automation/local_inference_worker.py`, `api/launcher.py`, and `api/runtime.py` confirms:

- `begin_reservation_operation` persists encrypted, idempotent intent and binds reserve/bind/renew intents to a SHA-256 hash of the live job lease token.
- `record_reservation_operation_outcome` verifies canonical 32-character lowercase-hex reservation IDs, positive fencing generations, immutable replay identity, and the original live job claim via `_assert_operation_claim_live`.
- `transition_reservation_operation` also requires the original claim to remain live. `list_pending_reservation_operations` provides a bounded scan (1–100), but there is no trusted stale-claim reconciliation entry point.
- Therefore, if a provider operation succeeds and the worker claim expires before the receipt is committed, the ordinary worker-facing API correctly refuses the stale write but cannot recover the provider outcome. Removing that check would restore stale worker authority and is not an acceptable fix.
- The launcher currently constructs the reservation ledger separately from the encrypted inference job service. The worker's heartbeat renews the job claim, not a coupled reservation lease. The reservation-aware worker path is not ready to be enabled.
- The reservation ledger's callback-under-fence methods are the intended primitive for validating/renewing/releasing a known reservation under its ledger write lock. They do not create a transaction spanning the separate jobs and reservation SQLite databases.

### Required reconciler contract before implementation can be enabled

1. A distinct trusted reconciler must use the original durable provider idempotency key to query authoritative operation outcome. It must not replay an uncertain reserve/renew/provider mutation.
2. It must verify the provider receipt against the reservation ledger: owner, device, stable task/job binding, canonical reservation ID, fencing generation, active/expiry state, and any required reservation secret.
3. It must persist a verified receipt through a reconciler-only journal transition that does not grant the expired worker claim new authority. Preserve jobs-database-then-reservation-ledger lock ordering; do not hold a jobs transaction across provider/device RPC.
4. If the job is terminal, cancelled, or revoked, the reconciler must idempotently release or quarantine the verified reservation and durably record the outcome. It must never restore a claim, re-run inference, or publish a late result.
5. Add deterministic tests for provider-success/receipt-write crash, claim expiry during provider call, reconciler restart/replay, conflicting receipts, missing/expired/released ledger rows, cancellation/revocation races, and concurrent reconciliation.
6. Keep reservation-backed dispatch disabled until dual-fence validation, heartbeat/renewal, terminal release, startup recovery, and the complete race/restart acceptance suite are integrated through one launcher/runtime-owned lifecycle.

### Recurring automation PR #1429: selective-port decision

PR #1429 (`feat(automation): add timezone-aware recurring schedule rules`) remains open and is 71 commits ahead / 1,067 behind current `main` in the latest comparison. Its candidate includes recurrence rules, a durable occurrence/job store, bounded scheduler worker, idempotent workflow dispatch, approval-gated workflow definitions, service settings, health snapshots, and UI/API integration. The patch also removes `tests/test_execution_receipt_store.py` (73 lines), so the branch is not a safe merge candidate. Recover only the recurrence/domain contracts into current architecture and preserve the existing execution-receipt tests and workflow authorization boundaries.

No source implementation or dispatch behavior was changed by this audit. No PR was created, merged, closed, or retargeted; no branch was moved or deleted.

## Follow-up audit — 2026-12-23: specialist audit composition and recurring scheduler branches

Fresh inspection at canonical main `c48f95f76c090e7650af7e377ea9be3318929fb7` confirms that the specialist audit recovery is further along than the earlier PR #1541 note:

- Main already contains `automation/specialist_tool_audit.py`, the bounded append-only hash-chained SQLite ledger with integrity verification and fail-closed capacity behavior.
- Main also contains `automation/specialist_read_tool_adapter.py` and `build_audited_read_tool_specialist_handler`, which route workspace read attempts through the audit callback. The associated adapter and ledger tests are present.
- Main does not contain PR #1541's `automation/manifest_authorized_read_tools.py` dependency, and `api/launcher.py` does not currently construct a specialist worker or an audit-store lifecycle for the authenticated web runtime. The audit ledger/adapter therefore must not be described as a fully deployed specialist audit control plane.
- PR #1541 remains an open draft (7 changed files, 641 additions / 58 deletions in the current PR view). Its manifest gateway and host composition are dependency-bearing; do not copy its patch wholesale. Next work should compare its gateway against current `automation/authorized_read_tools.py`, then compose one lifecycle-owned store with an authenticated service principal, explicit workspace boundary, and owner-authorized read API. Do not mount an audit endpoint that exposes global event history to arbitrary authenticated users.
- The Phase 91 specialist read-tool integration workflow for the current main head completed successfully. This is evidence for that workflow only, not proof that a hosted specialist worker is active or that the full quality gate has passed.

PR #1429 recurring scheduler review:

- The open PR currently changes 29 files (+2,654 / -85) and includes recurrence rules, durable recurring-job storage, dispatch/scheduler services, health, authenticated API and UI work.
- Its patch also changes the general unit-test command from unittest discovery to pytest, and includes unrelated authentication/header handling changes. These changes need independent justification and regression coverage before any selective port.
- The scheduler remains a candidate for selective domain recovery, not a merge candidate. Port recurrence/timezone/DST/idempotency contracts only after checking current `automation/` and UI surfaces, and preserve the existing durable workflow execution-receipt tests and authorization boundaries.

Exact-head Actions snapshot at this audit:
- 17 push workflows observed: 15 completed successfully, one Yuki quality-gates workflow remained pending, and native desktop packages remained in progress (Ubuntu package job succeeded; Windows package job was still running).
- The quality-gates run had not exposed jobs when queried. Recheck before release decisions; do not call this a full-green run or production sign-off.

No PR was created, merged, closed or retargeted; no branch was deleted. No local test execution is claimed.

## Follow-up audit — 2026-12-23: current branch divergence, memory candidate, and release controls

Fresh audit against canonical `main` at `3725a21a9b841423341c04b72721fde2fcc93de4`:

### Branch comparison snapshot

Comparisons use current `main` as base; ahead/behind counts are commit divergence, not a merge-safety score.

- `feat/inference-job-reservation-binding-20261121`: 60 ahead / 1,110 behind; 12 changed files in the comparison summary, including job, pairing, reservation, API and tests. Not a fast-forward candidate.
- `fix/recoverable-resource-reservations`: 37 ahead / 1,823 behind; broad pairing, device-agent, client, reservation and test changes. Not a merge candidate.
- `feat/specialist-worker-deployment-composition`: 361 ahead / 1,069 behind; broad API/workflow surface. Do not merge wholesale.
- `feat/specialist-worker-fleet-lifecycle`: 380 ahead / 1,069 behind; broad API/workflow surface. Do not merge wholesale.
- `feat/specialist-audit-operations-api`: 476 ahead / 1,069 behind; broad API/workflow surface. Do not merge wholesale.
- `brain/consent-gated-memory-conversation-integration`: 5 ahead / 1,003 behind; four changed files. Direct source comparison shows current main has already superseded its older manual resource-close logic with `ResourceLifecycle`, and its tests contain later context-separation and lifecycle coverage. No cherry-pick is justified from this branch snapshot.
- `feat/authenticated-memory-context-integration`: 38 ahead / 1,749 behind; broad memory/API changes. Review individual invariants only.
- `feat/reservation-aware-scheduler`: 30 ahead / 1,823 behind; broad runtime, worker, device and memory changes. Not a merge candidate.
- One queried recovery branch name could not be resolved by GitHub compare; no inference about its contents is made.

### Current exact-head CI snapshot

For `3725a21...`, 17 push workflows were returned:
- 9 completed successfully.
- Phase 85 specialist worker, Phase 89 supervised worker recovery, Phase 90 authorized retries, Phase 91 specialist read tools, Phase 84 coordinator, Phase 92 approved workspace changes and native desktop packages remained in progress; their Ubuntu jobs had succeeded where completed, while Windows jobs were still running.
- Yuki quality gates remained pending with no jobs exposed at query time.

These are component workflow results only. No overall quality-gate pass or production sign-off is claimed.

### Repository release controls

The branch metadata returned by GitHub reports `main.protected=false` and `required_status_checks.enforcement_level=off`. The connected GitHub integration denied the branch-protection endpoint with HTTP 403, so this session cannot configure required checks or protection rules. Repository administration must enable protection and required CI checks before production release. The latest commit metadata also reports an unsigned commit.

No source files were changed in this audit; no local tests were executed. No PR was created, merged, closed or retargeted, and no branch was deleted.


## Mainline reconciliation update — 2026-12-23 (specialist and learning composition audit)

**Verified base before this documentation update:** `3d29f10549d2a94af703a707955453aa455813e2`.

### Specialist audit PR #1541 — components present, host composition incomplete

Fresh source inspection confirms current `main` now contains:
- `automation/specialist_tool_audit.py`: bounded SQLite append-only hash-chained audit ledger, integrity verification, capacity refusal and a fail-closed callback for authorized read tools.
- `automation/specialist_read_tool_adapter.py`: explicit read-only tool bridge that requires the audit store and trusted principal resolver.
- `api/specialist_tool_audit.py`: authenticated, read-only audit API with operator permission checks, bounded pagination, correlation lookup and integrity/status endpoints.
- Focused store/API/worker-factory tests and the specialist worker factory.

However, the current production web composition is not complete:
- `api/launcher.py` does not instantiate a lifecycle-owned `SpecialistToolAuditStore`, does not create the specialist task runtime/coordinator/worker, and does not inject an audited read-tool handler.
- `api/runtime.py` does not wrap the application with `AuthenticatedSpecialistToolAuditAPI`.
- `automation/specialist_worker_factory.py` only constructs a worker; its own contract says the caller must separately start it. There is no demonstrated host-owned start/stop lifecycle in the launcher.
- Consequently, the API and callback building blocks are not evidence that production specialist tasks are running with correlated audit. Keep the hosted specialist execution surface disabled until one lifecycle owns the store, authenticated API, task runtime, registered worker, trusted principal resolution, worker supervision, cancellation and graceful shutdown. Add launcher/runtime integration tests, audit fail-closed tests through the actual worker path, and restart/shutdown coverage before enabling it.

PR #1541 remains open/draft and based on a divergent integration branch. Its core audit components are already present on main; do not merge the branch. The remaining work is host composition and end-to-end lifecycle verification, not another copy of the ledger.

### Intelligence assessment PR #1593

The read-only `intelligence/status.py`, `intelligence/benchmark_catalog.py`, CLI dispatch in `yuki_cli.py`, and nine unscored capability dimensions are present on main. They explicitly make no AGI/ASI claim and do not promote models or permissions from scores. PR #1593 is therefore not a missing-feature merge candidate; compare only for a demonstrated test/documentation gap.

### Owner preference learning PR #1595

Main contains pairwise preference storage, consent-gated service methods, aggregate-only authenticated preference endpoints, advisory strategy recommendations, and launcher/runtime composition. Main also has consent-epoch fencing in the learning service/task reconciliation path. PR #1595 is a 186-commit divergent draft and must not be merged wholesale. Verify any claimed missing CLI or erasure surface against the actual current command handlers and tests before selectively porting it.

### Recurring schedule PR #1429

The recurring-schedule branch remains a separate 71-commit draft with a substantial scheduler/store/worker stack. It is not a safe fast-forward candidate. Before selectively recovering recurrence code, inspect the exact changed files and retain current execution-receipt tests; require IANA timezone/DST behavior, idempotent occurrence creation, bounded catch-up, lease fencing, restart recovery, authorization and failure-injection tests. A scheduler must enqueue approved workflow definitions only; it must not auto-approve consequential actions.

### Current exact-head validation snapshot

For base commit `3d29f10549d2a94af703a707955453aa455813e2`, the push event returned 17 workflows: 14 completed successfully, Yuki quality gates remained pending, and native desktop packaging remained in progress. No completed failure appeared in this snapshot, but it is not a full-green release or production sign-off. No local test run is claimed.

`main.py` remains the import-safe lazy dispatcher; retain that boundary. No PR was created, merged, closed or retargeted, and no branch was deleted. The next source-code slice should be the specialist audit/worker host lifecycle, but only after the complete trusted principal and worker-supervision contracts are wired and tested together.


## Follow-up PR diff audit — 2026-12-23 (exact open draft metadata)

Fresh PR metadata and patch inspection against current main:

- **#1541 — correlated specialist tool audit:** open draft, 12 commits / 7 files, based on `integration/manifest-authorized-specialist-tools`, not main. The patch changes `automation/manifest_authorized_read_tools.py` to require a manifest activation registry and audit store, and its tests exercise that gateway. Current main's simpler `specialist_read_tool_adapter.py` is not equivalent to manifest-scoped effective grants. The audit ledger/API present on main therefore do not prove that PR #1541's manifest authorization contract is integrated. Recover the manifest gateway only together with its activation/grant dependencies, and then wire one host-owned store through the authenticated API and actual worker lifecycle. Do not bolt the ledger onto the current adapter and call it equivalent.
- **#1595 — owner preference learning:** open draft, 186 commits / 41 files, based on a divergent sandbox-execution branch. Its current diff also touches hosted specialist runtime, learning reconciliation supervisors, maintenance leases, authentication mode, desktop backup/restore and account-erasure tombstones. This is not merely a missing preference API. Main already has preference storage/service/API; the remaining diff must be split by lifecycle and security dependency. Do not port its large launcher/runtime/backup changes as one patch.
- **#1593 — intelligence assessment:** open draft, 35 commits / 13 files, based on the same divergent branch family. Main already has the benchmark/status modules and CLI. Its patch also changes the repository-wide test matrix from Python 3.10–3.12 to Python 3.11 and adds sharding. That CI change is a separate performance/coverage decision; do not inherit it as a side effect of recovering the already-present intelligence catalog. Retain supported-version coverage unless measured resource limits and compatibility policy justify a deliberate matrix change.
- **#1429 — recurring scheduler:** remains a broad scheduler draft, not a direct-main change. Its prior patch removes `tests/test_execution_receipt_store.py`; preserve that test and its execution-evidence contract in any selective recovery.

### Engineering decision

No source patch from these PRs is safe to apply as a standalone commit on this audit alone. The specialist stack needs manifest grants + activation + audit + authenticated host lifecycle; the learning/erasure stack needs account-wide deletion ordering, maintenance fencing and backup/restore tombstone semantics; scheduler recovery needs durable occurrence idempotency and timezone/DST/restart evidence. The next code change should be made only after those contracts are inspected in the current mainline modules and a focused integration test can prove the complete path.

No PR state or branch was changed. No tests were run locally.


## Mainline integration update — 2026-12-23 (authenticated audit API composition)

Commits on `main`:
- `3cc28d3` mounts `AuthenticatedSpecialistToolAuditAPI` as the outer HTTP wrapper in `api/runtime.py`. The wrapper delegates non-audit routes and ASGI lifespan traffic to the existing application stack and uses the exact configured `BuiltInAuthService`.
- `1f57893` creates the persistent `SpecialistToolAuditStore` at the private desktop profile root in `api/launcher.py` and passes it into runtime composition.
- `0871272` adds runtime composition regression tests for the mounted wrapper, exact store/auth wiring and invalid-store rejection.

This closes the previously identified gap where the authenticated audit API existed but was not reachable through the composed application. It does **not** activate hosted specialist execution. No trusted host principal resolver, manifest activation/grant registry, worker supervisor or application-owned worker start/stop lifecycle has been composed. The read-tool worker path remains disabled; the audit API is read-only and requires the existing authenticated user's `agents:read` permission.

Exact-head GitHub check-runs for `0871272d98521f9136d2de34654f5ef7d1c649b4` were still queued/in progress when inspected; no CI pass is claimed and no local test run was performed.

### Current branch comparison (against main)

- `brain/consent-gated-memory-conversation-integration`: 5 commits ahead, 1,009 behind; small conversation-memory integration delta, suitable for a focused contract review, not a merge.
- `feat/recurring-schedule-rules`: 71 ahead, 1,075 behind; adds scheduler stack but removes `tests/test_execution_receipt_store.py`. Preserve the receipt contract and rebase/reimplement only after reviewing all recurrence code.
- `privacy/account-erasure-contract-clean`: 1,871 ahead, 1,009 behind; too divergent for wholesale integration.
- `integration/specialist-tool-audit-ledger`: 448 ahead, 1,009 behind; includes manifest authorization, activation, worker process and event infrastructure dependencies absent from the narrow API composition commit. Do not cherry-pick its launcher/runtime as a unit.
- `architecture/canonical-main-entrypoint` remains an old branch; current `main.py` already provides lazy dispatch for terminal, desktop, web and CLI. Keep the canonical entry point lightweight.

No PR was created, merged, closed, retargeted or deleted. No branch was deleted or force-updated.


## Mainline branch and legacy-PR re-audit — 2026-12-23 (current main e7a70d3)

This review rechecked current source and selected open PR/branch candidates against canonical main `e7a70d38f2dad824faf2ff20ce32354aabea22d4`. It is a targeted security/runtime review, not a claim that every historical branch has been exhaustively ported.

### Mainline wins over stale narrow branches

- PR #1514 / branch `security/private-sqlite-parent-permissions` is 3 commits ahead / 1,004 behind and changes only SQLite parent-directory permissions plus tests. Its original patch chmods an existing caller-owned directory to 0700. Current main has the safer policy: create new private directories, but reject an existing permissive or foreign-owned parent without mutating it. Current main also tests refusal and sidecar containment. Do not port the older chmod behavior.
- PR #1513 / branch `integration/restore-bounded-agent-awareness` is 2 commits ahead / 1,004 behind. Current main already contains the bounded execution-spec and awareness modules, with stricter JSON depth/node/string limits, metadata validation and operational awareness. The branch is not a safe merge candidate.
- The old manifest-authorized specialist branches remain very divergent: `security/manifest-authorized-specialist-read-tools` is 444 ahead / 1,010 behind; `integration/manifest-scoped-specialist-authority` is 431 ahead / 1,010 behind. Their activation and manifest-gateway files are absent from main. Recovering those modules still requires their catalog, activation/grant registry, authorization semantics and host lifecycle as one tested dependency slice; do not cherry-pick a single gateway or compose an untrusted principal.
- PR #1512 persistent skill review and its later agent-boundary successor are highly divergent (289 and 298 commits ahead respectively). They are not candidates for branch integration. Review only the narrow current-main invocation boundary and tests before any further source change.
- PR #1429 recurring automation remains 71 ahead / 1,076 behind. Its changed-file set still includes removal/modification of the existing execution-receipt test contract. No scheduler code was ported in this pass.
- Owner-erasure branches remain extremely divergent (PR #1599 branch 1,692 ahead; PR #1598 branch 1,871 ahead). No launcher/runtime/backup stack was copied; token hashing, durable deletion ordering, writer fencing, restore tombstones and remote revocation must be reviewed as separate invariants before composition.

### Open work and CI snapshot

- GitHub's current open-issues endpoint returned no standalone open issues in the first 100 entries; the entries were open draft pull requests. This is not a claim that no older/paginated issue exists.
- Open draft PRs #1540/#1539 contain the missing manifest gateway and activation foundations, but their base chain is deeply divergent. PRs #1541 and #1550–#1555 layer audit, operator controls, UI and deployment on top. These are recovery references, not a merge queue.
- Exact-head push workflows for `e7a70d38...`: specialist audit/read-tool integration, supervised worker recovery, authorized retries, native desktop packaging and the Yuki quality-gates workflow were not all complete at inspection. Completed component workflows included execution-evidence staging, workflow-engine safety, dependency-manifest audit, coordinator, durable workflow store, authorized read-only tools, built-in authentication, capability contract, engineering workflow, specialist handler worker and unified task runtime. No full-green quality-gate or production sign-off is claimed.
- GitHub reports `main.protected=false`. Required branch protection/status checks are therefore not enforced by the repository at this snapshot; repository administration must enable them before release.

### Decision

No stale branch was merged or cherry-picked. No PR was created, merged, closed or retargeted; no branch was deleted or force-updated. No source code was changed in this re-audit. Hosted specialist execution remains disabled until trusted principal derivation, manifest-scoped grants, audit-through-worker enforcement, host-owned worker start/stop and cancellation/restart tests are integrated on main. Keep `main.py` as the lightweight composition/dispatch entry point.


## Mainline security fix — reject ambiguous specialist-audit credentials (2026-12-23)

- Hardened `api/specialist_tool_audit.py` so its bearer-session resolver accepts exactly one Authorization header. Duplicate headers (including differently cased names) and whitespace-padded tokens now fail authentication rather than silently selecting one value.
- Added `tests/test_specialist_tool_audit_api.py` coverage for duplicate and whitespace-padded Authorization headers.
- Commits: `ee15a92ddb532bceedc782180a96f4d118507ab9` (API fix), followed by `8a959057bd81e5f11326655bc63c51e9098ee4c3` (regression tests).
- The latest main SHA was verified as `8a959057bd81e5f11326655bc63c51e9098ee4c3`. The push-workflow query returned no runs at the time of inspection; tests have not been executed locally in this session. No CI pass is claimed.

### Specialist manifest recovery review — PRs #1532, #1533, #1534, #1539, #1540

- PR #1532 adds the self-contained versioned `AgentManifestStore` and tests. Its manifest approval is deliberately metadata governance only; it does not install handlers or grant execution permissions.
- PR #1533 adds authenticated catalog API composition; PR #1534 adds activation lifecycle; PR #1539 narrows resolved activation authority to the exact approved manifest grants; PR #1540 adds the per-read manifest-authorized gateway. These are a dependency chain, not independent cherry-picks.
- PR #1540's gateway requires both `AgentActivationRegistry` and `AgentManifestStore`, plus host-trusted `ToolPrincipal` creation. Those catalog/activation modules and the authenticated API/lifecycle composition are absent from main. The gateway's effective principal is recomputed before each tool operation, and its underlying read adapter still needs the mainline audit callback wired to the exact host principal.
- PR #1539's latest patch corrects an important least-privilege issue: resolved permissions/capabilities must be narrowed to the immutable manifest grant, not returned as the broader host binding ceiling. Preserve this fix if the activation module is selectively recovered.
- The PR chain remains highly divergent from current main. The base of PR #1540 is the manifest-authority integration branch, and the branch comparison reports 436 commits ahead / 1,013 behind. The diff includes many unrelated runtime, desktop, Brain, knowledge and worker changes. No cherry-pick or merge was made.
- **Decision:** recover the catalog → authenticated governance API → activation/revocation → manifest-scoped read gateway → audited worker host as one coherent vertical slice, with migration and lifecycle tests. Do not enable worker execution until the host derives a trusted principal from the authenticated application context and starts/stops the worker through the owned runtime lifecycle.


## Mainline verification and legacy recovery update — 2026-12-23 (main adf6ca27)

This addendum supersedes older HEAD references above where they describe the current branch. Historical entries remain unchanged as a record of prior inspections.

### Verified mainline state

- Canonical `main`: `adf6ca27b270ad13b71885b127643c7d0834c9a8` (parent `8a959057bd81e5f11326655bc63c51e9098ee4c3`).
- `main.py` remains a lightweight lazy dispatcher for terminal, desktop, web and CLI. Do not move domain composition into the entry point.
- The specialist audit API is mounted by `api/runtime.py` and backed by the launcher-owned persistent SQLite audit ledger. The API rejects duplicate Authorization headers (including case variants) and whitespace-padded bearer tokens; regression coverage is in `tests/test_specialist_tool_audit_api.py`.
- `SpecialistToolAuditStore` opens and closes a SQLite connection per operation; it does not retain a long-lived connection requiring a separate shutdown hook.
- The existing audited read-tool adapter requires an injected `ToolPrincipal` resolver and a trusted-principal validator. There is no safe host-derived per-task principal binding in the current web launcher. Do not provide a constant, task-derived, or model-derived principal to make the adapter appear integrated.

### Legacy PR check: Ollama readiness redirect hardening

- PR #1526's redirect-rejection behavior and regression coverage are already present on current main in `core/readiness.py` and `tests/test_readiness.py`. Main additionally validates endpoint/timeout inputs and bounds the model-list response to 1 MB.
- PR #1526's head is 336 commits ahead and 1,014 behind current main, with a broad unrelated diff. No merge or cherry-pick is needed; do not reintroduce its stale branch.
- This is an example of a useful legacy security fix already selectively recovered. Preserve the mainline implementation and tests.

### Specialist worker integration remains a release blocker

The following dependencies are still not composed on main:

1. Versioned specialist manifest catalog and immutable approval state.
2. Authenticated governance API and explicit activation/revocation registry.
3. Per-operation manifest-grant narrowing (including PR #1539's least-privilege correction).
4. Trusted host principal derivation from the authenticated application context.
5. Manifest-authorized read gateway connected to the fail-closed audit callback.
6. Worker supervisor owned by application lifespan, including cancellation, restart and graceful shutdown behavior.
7. End-to-end tests proving spoofed principals, revoked grants, audit write failure, cancellation and restart all fail closed.

PRs #1532, #1533, #1534, #1539 and #1540 remain a dependency chain and are not safe independent cherry-picks. The old PR/branch stack is highly divergent; selectively reimplement the contracts against current main and preserve its newer runtime/authentication invariants. Until this slice is complete, hosted specialist read-tool execution remains disabled.

### Exact-head CI snapshot

For `adf6ca27b270ad13b71885b127643c7d0834c9a8`, the push workflow query showed successful component runs for workflow-engine safety, durable workflow storage, execution-evidence staging, unified task runtime, supervised worker recovery, built-in authentication, capability contracts, approved workspace changes and authorized read-only tools. Engineering workflow, specialist read-tool integration, quality gates, authorized retries, specialist handler worker, specialist coordinator, dependency-manifest audit and native desktop packaging were still pending or in progress in the returned snapshot. No failed run appeared in that response, but this is not a full-green CI result. No local test run was performed in this session.

### Guardrails

- No PR was created, merged, closed or retargeted; no branch was deleted or force-updated.
- No broad branch merge is authorized by this audit. The open PR list is paginated, so this pass is not a claim that every open PR, issue or branch has been exhaustively reviewed.
- Keep everyday learning consent-controlled and owner-scoped through memory/retrieval and feedback. Do not claim foundation-model weights are retrained from conversations.
- AGI/ASI remain research aspirations, not demonstrated product capabilities. Track concrete, benchmarked improvements in reasoning, memory retrieval, planning, reliability, latency, privacy and human oversight.


## Mainline update — owner memory intelligence and legacy PR refresh (2026-12-23)

**Verified main HEAD at this update:** `72a73f969b5d74cce8143d7329a33f52b5ba0a5a`.

### Selective memory-intelligence recovery

Recovered the safe, read-only duplicate/conflict analysis idea from the historical memory-intelligence branches, adapted to the existing owner-scoped encrypted memory store rather than importing the old collective vault:

- `companion/memory_intelligence.py` detects normalized exact duplicates, high lexical-overlap candidates and heuristic contradictions. Input is capped at 50 records and findings contain identifiers, not memory text.
- `core/owner_memory_service.py` exposes `insights()` under the owner's lifecycle lock. Consent is checked before and after the bounded read; revoked/disabled owners receive no findings.
- `api/memory.py` exposes authenticated `GET /v1/memory/insights`; identity comes from the verified session, not request parameters.
- `tests/test_owner_memory_service.py` and `tests/test_memory_intelligence.py` cover duplicate detection, contradiction hints, consent revocation, non-mutation and bounded inputs.
- `docs/OWNER_SCOPED_HYBRID_MEMORY.md` documents the contract.

These are advisory heuristics, not semantic truth. They do not edit, merge, delete or promote memories. Every finding requires human review. The feature analyzes at most the latest 50 owner memories; it is not a background memory-maintenance worker.

### Refreshed legacy PR decisions

- **PR #1593 — intelligence/AGI/ASI roadmap:** the mainline already contains `docs/INTELLIGENCE_AND_AGI_ROADMAP.md`, `intelligence/status.py` and `intelligence/benchmark_catalog.py`. These explicitly avoid AGI/ASI claims and define measurable evaluation dimensions. The PR remains draft and mergeable=false; its CI workflow changes and tests must be reconciled separately. No wholesale merge.
- **PR #1595 — consent-aware preference learning:** mainline already has the authenticated owner learning service/API, consent epochs and advisory recommendations. The PR remains draft and divergent; inspect only concrete missing tests or surfaces.
- **PR #1429 — recurring schedules:** branch comparison is 71 ahead / 1,148 behind at this refresh. Its diff deletes `tests/test_execution_receipt_store.py`; preserve that mainline contract and review DST, bounded catch-up, idempotent restart and scheduler lifecycle before any selective port.
- **PR #1445 — specialist worker deployment:** branch comparison is 361 ahead / 1,148 behind. Its composition imports absent activation/health/process-manager modules and expects constructor seams not present on main. Do not merge wholesale or add compatibility shims. Keep hosted specialist execution disabled pending a coherent trusted-principal, manifest-grant, audit and lifespan integration.
- **PR #1599 — owner erasure/security bootstrap:** remains draft. Its same-UID filesystem race and Windows destructive-cleanup limitations are explicitly documented in the PR. It is not complete account erasure; writer fences, durable coordinator evidence, Windows-safe cleanup, backups and other data domains remain separate blockers.
- **PR #1606 — owner erasure/runtime integration:** remains a broad draft integration candidate, not an approved merge. Preserve the focused mainline inference-payload encryption and review its key custody, migration, restore and erasure dependencies independently.

### Exact-head CI snapshot

For `72a73f969b5d74cce8143d7329a33f52b5ba0a5a`, GitHub Actions had just queued the exact-head push workflows. The quality-gate workflow and component jobs were pending/queued; no test pass is claimed for the newly added memory-intelligence tests. Recheck exact-head workflow results before relying on this feature in a release.

No PR was created, merged, closed or retargeted, and no branch was deleted. `main.py` remains the lightweight lazy dispatcher; memory analysis is composed through the existing owner-memory service and authenticated API.


## Mainline reconciliation — 2026-12-23 (latest exact-head review)

**Verified canonical main commit:** `cfd97c6b2e6d4f46adb4b5089e70d9a794f05604`.

### Current runtime and CI evidence

- `main.py` remains the import-safe, lightweight lazy dispatcher for terminal, desktop, web/API and CLI. The fetched source is unchanged in shape: domain composition stays in service/runtime modules.
- `api/launcher.py` constructs `DeviceResourceReservationService` and the encrypted `InferenceJobService` separately. It does not yet inject a reservation-aware job lifecycle into the worker/runtime.
- `core/inference_jobs.py` now contains an encrypted durable reservation-operation journal with owner/idempotency binding, operation kinds, hashed original job-lease credentials, provider reservation identity/fencing-token recording, encrypted reservation secrets/completion receipts, compare-and-set terminal transitions, and a cancellation release-intent enqueue. Cancellation fails closed if reserve/bind/renew is unresolved and has no durable reservation identity.
- This is meaningful saga groundwork, **not** a complete reservation executor/reconciler. No provider executor is wired into launcher/worker, no bounded startup reconciler is composed, no dual job+reservation lease heartbeat exists, and no reservation validation fences inference dispatch/completion. The provider outcome recorder documents a trusted-adapter caller contract, but the code inspected here does not itself cryptographically authenticate a provider response. Do not treat a job-lease token as provider attestation. Keep reservation-backed dispatch disabled.
- Issue #576 remains open and records the complete crash/race/dual-fencing acceptance requirements. Preserve the separate SQLite transaction boundary; do not claim cross-database atomicity or automatic replay.
- Exact-head push workflow snapshot for `cfd97c6...`: 17 runs observed; 14 completed successfully, Yuki quality gates remained pending, and native desktop packages remained in progress. No completed failure appeared in this response, but this is not a full-green quality gate or release acceptance.

### Refreshed open PR candidates (first 100 search results)

- **#1429 recurring schedules:** open; preserve the execution-receipt test contract removed by its legacy diff. Review DST, catch-up, restart idempotency, tenant authorization and scheduler lifecycle before selective recovery.
- **#1445 specialist-worker deployment:** open draft. Its stated host composition is still dependent on activation, health and process-manager seams. Do not enable hosted execution without trusted host principal derivation, manifest-scoped grants, audit-through-worker enforcement and app-owned start/stop lifecycle.
- **#1595 consent-aware preference learning:** open draft; the core owner-scoped preference/consent capability is already present on main. Compare only concrete missing tests/surfaces; no foundation-model weight training is implied.
- **#1593 intelligence/ASI assessment:** open draft; main already has the benchmark catalog and capability status surfaces. Retain evidence-based reporting; AGI/ASI remain research aspirations, not product claims.
- **#1599/#1606 owner erasure:** open drafts; neither branch should be treated as complete account erasure. Require durable writer fences, ordered deletion across all stores/credentials/backups, restore tombstones and platform-safe cleanup.
- **#1602 quality-gate fixtures:** open draft. Its fixture and bounded skill-metadata changes should be checked against exact-head failures and applied narrowly; do not weaken runtime authorization or fail-closed behavior.
- **#1423 CI deduplication** and **#1427 host-preflight** remain open; #1427's core execution-boundary preflight has already been selectively recovered on main. Review exact remaining diff before deciding if anything is missing.

### Branch and backlog inventory limits

- The open-PR search returned its 100-result cap; it is not exhaustive. Older PRs require additional date/number-partitioned searches.
- Branch discovery has paginated through 300 branch names and returned another continuation cursor. Many branches remain uninspected by diff; branch names alone do not establish recoverable code. Continue comparing candidates to current main in dependency groups rather than merging whole historical branches.
- Standalone open issues include #576 reservation/job binding, #558 specialist lease renewal, #562 inference deadlines/worker lease renewal, #561 stale-worker fencing, #568 atomic capacity reservation, #573 fractional CPU placement, #570 cgroup quota handling, #367 desktop packaging, and #368 safe Agent Skills installation. These remain issue-level work; this inventory does not claim all issue acceptance criteria are satisfied.

No PR was created, merged, closed or retargeted. No branch was deleted or force-updated. No local test run is claimed. Keep `main.py` lightweight and keep production release blocked until exact-head quality gates, desktop platform acceptance, security review, fresh-install and recovery drills pass.


## Acceptance evidence update — 2026-12-23 (specialist worker and desktop)

**Code head evaluated:** `cfd97c6b2e6d4f46adb4b5089e70d9a794f05604`.

- Issue #558 (specialist task lease renewal) was revalidated against `automation/specialist_worker.py` and `tests/test_specialist_worker.py`. Coverage includes long-running handler renewal, renewal errors, blocked storage renewal with bounded worker shutdown, cancellation, host shutdown and expiry-recovery races. The exact-head **Phase 85 specialist handler worker** workflow passed on both `windows-latest` and `ubuntu-latest`; compile, worker, coordinator, task-runtime, workflow-store and workflow-engine safety steps all passed. Issue #558 was closed as completed with the scope and verification caveat recorded in the issue.
- The exact-head **Native desktop packages** workflow passed on Windows and Linux. Both platform jobs built unsigned desktop bundles, ran their platform smoke-test step, generated environment SBOMs and SHA-256 checksums, uploaded artifacts, and the provenance-attestation job succeeded. Artifacts were `yuki-desktop-windows` and `yuki-desktop-linux`; they expire 14 days after creation. These are CI artifacts, not signed public installers or a production release.
- The exact-head **Yuki quality gates** workflow was cancelled. The completed component workflows do not substitute for the repository-wide quality gate or fresh-install/recovery acceptance. Desktop issue #367 remains open for signed/release distribution and the remaining documented acceptance criteria.
- Specialist worker lease-heartbeat correctness is now separately verified; the distinct PR #1445 host deployment composition remains blocked on trusted manifest activation/grants, host-owned process management, audited tool routing and app-lifespan lifecycle. Closing #558 does not enable hosted specialist execution.

No PR was created or merged. No branch was deleted. Keep production release blocked until repository-wide quality gates and all release acceptance evidence complete.

## Reservation saga implementation checkpoint — 2026-12-23 (fresh main inspection)

**Canonical main head at inspection:** `24efb459c769d9ca729fc48abb38979f5453f8db`.

### Current code verified

- `core/inference_jobs.py` now contains an encrypted reservation-operation journal colocated with pairing/job state. `begin_reservation_operation` requires a live job-lease token for reserve/bind/renew, verifies owner/job/device binding and current lease, stores only the lease-token hash, and encrypts reservation secrets and completion payloads with operation-bound AAD.
- Provider reservation identity is accepted only for reserve/bind/renew pending operations, with exact original job claim token, owner, operation identity, reservation ID and positive fencing token. Late persistence/acknowledgement is a recovery record only and does not revive job execution. Conflicting identities/fences are rejected.
- Terminal journal transitions are compare-and-set and require a fenced reservation identity for completed provider operations. Cancellation enqueues a release intent but fails closed while reserve/bind/renew remains unresolved without a known provider identity.
- The existing `LocalInferenceWorker` still renews only the inference-job lease. It does not acquire/bind/renew/validate a resource reservation, and launcher composition still has not wired a reservation saga into inference execution.

### Why dispatch remains disabled

The journal is a durable intent/outcome record, not a provider adapter or saga coordinator. There is still no integrated trusted provider executor, no authenticated/correlated provider response proof at the adapter boundary, no bounded dual-store reconciler, no dual job+reservation lease heartbeat, no exact-fence release/quarantine path, and no startup/polling lifecycle composition. Pairing/jobs and reservation state use separate SQLite databases; use a documented lock order and idempotent recovery, never claim distributed atomicity. Keep reservation-backed inference dispatch disabled and issue #576 open.

### Legacy branch/PR decision

Fresh comparison of `fix/inference-cancel-releases-reservation-20261121` against current main reports 289 commits ahead / 1,194 behind, with a broad 13-file change set. PR #1088 remains draft. Its design describes useful saga invariants (durable intent before ledger mutation, stale-operation reconciliation, orphan release, cancellation recovery and dual-lease renewal), but it predates current mainline encrypted payload and journal contracts. The branch is a design/reference source only; do not merge or cherry-pick wholesale. Port and test invariants against current APIs one bounded vertical slice at a time.

### Exact-head CI snapshot

For `24efb459...`, at the time of inspection: workflow engine safety, execution evidence staging, dependency manifest audit, built-in authentication security tests, durable workflow store tests, and authorized read-only tools had completed successfully. The Yuki quality-gates workflow was pending; Phase 90 retries, Phase 82 capability contract, Phase 85 specialist worker, Phase 89 recovery, Phase 83 task runtime, Phase 91 read-tool integration, Phase 93 engineering workflow, Phase 84 coordinator, desktop packaging were still in progress, and Phase 92 workspace changes was queued. This is not a full-suite pass.

No PR was created or merged and no branch was deleted. Next implementation slice should be the bounded reconciliation service and its crash-point tests, without enabling provider dispatch until dual-fence enforcement is integrated into the worker and launcher.

## Branch and PR re-audit — 2026-12-23 (16:13 UTC)

Refreshed repository state:
- Default branch remains `main`; HEAD at audit time: `aa64afc5edc53f8325c361aa7737237e059307dc`.
- GitHub branch listing returned its first 100 entries; this is a page, not proof that the repository has only 100 branches.
- Open-PR listing returned its first 100 entries. No PR was created, merged, closed, retargeted, or force-updated during this audit.
- `main.py` remains a small lazy dispatcher for terminal, desktop, web/API and CLI. Do not move application/domain logic into it.

Selected legacy branch comparisons against current `main` (GitHub compare endpoint; counts are commits unique to each ref, not a merge recommendation):
- `integration/cloud-consent-provider-composition-dec19`: 1,892 ahead / 1,088 behind.
- `fix/quality-gate-skill-and-desktop-contracts`: 1,710 ahead / 1,088 behind.
- `learning/preference-feedback-clean`: 1,554 ahead / 1,088 behind.
- `intelligence/evidence-catalog-clean`: 1,403 ahead / 1,088 behind.
- `integration/activation-gated-provider-health-workers`: 601 ahead / 1,088 behind.
- `integration/canonical-launcher-with-hosted-brain`: 611 ahead / 1,088 behind.
- `agents/100-specialist-catalog`: 112 ahead / 1,088 behind.

These are divergent historical stacks, not fast-forward updates. Do not merge or push their branch heads into `main`. Recover only reviewed, missing vertical slices after comparing individual files and tests against current mainline contracts. In particular, the 100-specialist branch rewrites `main.py` substantially; preserve the current lightweight dispatcher.

Current open PR queue includes newer cloud-consent composition (#1611/#1610), owner-erasure and knowledge/runtime integration (#1608/#1606/#1604/#1603), quality-gate fixes (#1602), consent-aware learning (#1595), intelligence evidence (#1593), trusted skills (#1592), production release evidence (#1591), specialist activation (#1583), and canonical Brain launcher integration (#1577). Their bases form stacked historical integration branches; review each against `main` before any selective recovery. No wholesale merges are authorized by this audit.

Inference reservation findings reconfirmed:
- `core/inference_jobs.py` already has a bounded pending-operation scan (1–100) and tests for its bound; do not duplicate this API.
- `core/device_resource_reservations.py` exposes callback-based active/renew/release fence operations. Its documented lock order requires the pairing/jobs transaction first and reservation ledger second.
- `automation/local_inference_worker.py` still renews only the job claim; it does not yet carry a reservation identity/fence or renew the reservation lease.
- The journal outcome writer's original job-claim credential is not, by itself, cryptographic proof of a provider response. A trusted correlated adapter and application-owned saga/reconciler remain required before dispatch can be enabled.
- Keep reservation-backed dispatch disabled; do not claim cross-database atomicity or automatic replay.

CI snapshot for exact HEAD `aa64afc5edc53f8325c361aa7737237e059307dc` at 16:13 UTC:
- Completed successfully: Phase 88 authorized read-only tools, Phase 93 engineering workflow, workflow engine safety, durable workflow store, dependency manifest audit, Phase 82 capability contract, execution evidence staging, built-in authentication security, Phase 89 supervised worker recovery, Phase 92 approved workspace changes, Phase 84 specialist coordinator, Phase 83 unified task runtime, Phase 91 specialist read-tool integration.
- Still running/pending at snapshot: Native desktop packages (in progress) and Yuki quality gates (pending).
- These results are for the exact documented HEAD only; do not infer full-suite or release readiness from the successful focused workflows.


## Descriptor-safe workspace reads — selective recovery (2026-12-24)

Draft PR #1574 contained a useful narrow security improvement but was based on a highly divergent integration branch (596 ahead / 1,123 behind at the comparison snapshot). The descriptor-relative read/list/search implementation was selectively ported to main in commits `001a41b` and `cfa3e1f`; the branch itself was not merged.

Mainline-specific audit correlation IDs and rejected-input audit records were preserved. Added pinned root descriptors, no-follow traversal, hard-link rejection, strict JSON argument validation, bounded listing/search, actual-byte accounting and a 32-level search depth cap. Regression coverage includes symlink-swap and external hard-link cases.

The adapter fails closed on platforms lacking the required OS primitives. Verify lifecycle ownership and explicit close at every construction site before any hosted specialist enablement. This port does not enable provider tool access or supersede manifest-scoped grants, activation rechecks, trusted service principals or the specialist audit ledger. CI acceptance is pending on the exact mainline commit.


## Mainline reconciliation update — 2026-12-24

**Verified canonical main HEAD before this documentation update:** `0eb2582f2164d909489b8d047de543d7acd5da7a`.

This is a focused reconciliation of selected high-impact open drafts and active issue/CI state. It is not an exhaustive review of every PR, branch, or file.

### Capabilities already represented on main

- **PR #1492 — 100 bounded specialist profiles:** current `automation/specialist_catalog.py` and related runtime/tests already contain the 100-profile catalog and bounded capability routing. Keep the profiles as catalog metadata mapped to bounded worker families; do not create 100 permanently running autonomous model processes. The open draft is not a reason to merge its branch wholesale.
- **PR #1593 — evidence-based intelligence assessment:** current `intelligence/status.py`, `intelligence/benchmark_catalog.py`, their tests and CLI surfaces are already present. Keep assessment evidence-based; unmeasured dimensions must remain unassessed and no AGI/ASI achievement claim is justified.
- **PR #1591 — conservative production release gate:** current `core/production_release_gate.py`, tests and CLI entrypoint are already present. The gate correctly remains conservative; source presence is not production acceptance evidence.

### Partially represented; integration remains incomplete

- **PR #1595 — owner preference learning:** main has owner-scoped preference storage/service, consent-aware experience and insight components, authenticated learning API, and bounded CLI operations. The old draft's supervisor/reconciliation additions must not be copied blindly: current web/API composition still lacks a trusted host-owned task-runtime lifecycle and owner-enumeration contract for a reconciliation supervisor. Preserve consent epochs, owner authorization, structured-only data, and no automatic model-weight updates.
- **PR #1583 — specialist activation/provider health:** specialist worker and audit primitives exist, but hosted specialist execution must remain disabled until trusted principal resolution, manifest grants, worker lifespan ownership, cancellation/shutdown, revocation fencing and audit-path enforcement are composed and tested.
- **PR #1577 — compute backend:** evaluate its CPU similarity backend only against the current retrieval/memory interfaces and measured workload benefit. Do not add CUDA, Triton, JAX, C++, Mojo or MAX merely for technology coverage; keep optional accelerators behind capability detection and reproducible benchmarks.
- **PR #1088 — reservation-bound inference:** its historical branch remains a design reference, not a safe merge. Current API claim path calls the job store directly; the worker renews the job lease but not the resource reservation. Build a host-owned durable saga with exact job/device/reservation/fencing binding, paired lease renewal, cancellation/revocation compensation, crash recovery and stale-result rejection. Do not assume atomicity across separate SQLite databases.

### Open issue priorities

- **#576:** reservation-aware inference dispatch is the critical safety integration; keep reservation-backed dispatch disabled until the complete saga and acceptance tests exist.
- **#368:** finish end-user desktop skill management, shared packaged CLI/Desktop registry, runtime/dependency discovery, and Windows/Linux lifecycle/security acceptance. Existing Markdown import path protections should be preserved.
- **#562 / #561:** preserve exact claim fencing and monotonic lease-deadline behavior; complete platform shutdown and lifecycle acceptance.
- **#570 / #573:** fractional CPU millicore reporting and scheduler consumption are already represented in current main with focused regression coverage; keep issues open until exact-head CI and supported-platform verification are evidenced.
- **#568:** do not treat capacity publication as proof that dispatch reserves capacity atomically.

### CI snapshot and release posture

At the time of this audit, 17 push-triggered workflow runs were associated with the verified pre-update main SHA: 15 queued and 2 pending. No completed pass or failure was available in that snapshot. This documentation-only commit will trigger the repository's normal push workflows; its new-head status must be checked separately.

No tests were run locally in this pass. No PR was created, merged, closed or retargeted; no branch was deleted. Yuki is not declared production-ready.

### Architecture and implementation policy

Keep `main.py` as a lightweight, import-safe composition/dispatch entrypoint. Implement business logic in modular services and connect them through explicit application-runtime composition. Conversation-driven adaptation should update owner-controlled memory, retrieval and approved strategies under consent; it must not silently retrain foundation-model weights. Use native/accelerator languages only where profiling, isolation requirements and maintenance cost justify them.


## Fresh main/legacy-stack reconciliation — 2026-12-24 (second pass)

**Canonical main HEAD verified:** `8751ade1506d36a729923e42332d7b3411df43bd`.

This pass refreshed the branch comparisons, reviewed inference worker and isolated-provider implementation, and checked the exact-head Actions queue. It does not claim an exhaustive audit of every file or all pages of repository PRs/branches.

### Exact-main CI state

The Actions API returned 17 push-triggered workflow runs for the exact HEAD above. All 17 were queued at the observation time; no completed result was available. This is neither a pass nor a failure. No local tests were executed in this pass.

### Historical branch comparison against main

GitHub compare results show these branches are divergent, not fast-forward candidates:

| Branch | Commits ahead | Commits behind | Decision |
|---|---:|---:|---|
| `fix/inference-cancel-releases-reservation-20261121` | 289 | 1,296 | PR #1088 design reference only; no wholesale merge |
| `agents/brain-specialist-intent-routing` | 118 | 1,189 | Intent-routing slice already selectively recovered; no branch merge |
| `integration/activation-gated-provider-health-workers` | 601 | 1,189 | Review missing authorization/lifecycle slices individually |
| `learning/preference-feedback-clean` | 1,554 | 1,189 | Highly divergent; no wholesale merge |
| `fix/quality-gate-skill-and-desktop-contracts` | 1,710 | 1,189 | Highly divergent; compare individual quality/skill changes |
| `integration/classified-cloud-consent-dec19` | 1,880 | 1,189 | Stacked cloud-consent lineage; no wholesale merge |

Counts are unique commits reported by GitHub's compare endpoint, not file-level integration estimates or a merge recommendation. One requested historical branch name, `integration/hosted-brain-production-launcher`, was not resolvable at audit time; no replacement branch was inferred.

### Inference and process isolation review

Fresh reads of `core/inference_jobs.py`, `core/device_resource_reservations.py`, `api/inference.py`, `automation/local_inference_worker.py`, `providers/isolated_ollama.py` and their focused tests reconfirm:

- The current job store has encrypted reservation-operation intent/outcome journaling and exact job-lease renewal with monotonic deadline checks.
- The ASGI worker claim route still calls `jobs.claim_next(token)` directly. It is not a reservation-aware dispatch coordinator.
- The local inference worker renews the exact job claim only; it does not bind or renew a resource reservation.
- The isolated Ollama executor uses a spawned child and bounded IPC/deadline/cancellation, but explicitly does not enforce OS-level child memory limits or fleet-wide quotas.
- The focused isolated-provider tests already cover spawn-start failure endpoint cleanup, child exit without result, terminate-to-kill escalation, timeout, cancellation and subclass rejection. Do not duplicate those tests without identifying a new uncovered failure mode.

Therefore issues #576, #562 and #568 remain open. Keep reservation-backed dispatch disabled. Next safe implementation requires a trusted host-owned reservation adapter/coordinator, exact owner/device/job/reservation/fencing binding, paired lease renewal, bounded cross-store saga reconciliation and crash/race acceptance tests. Separate SQLite stores do not provide cross-database atomicity.

### Skill, specialist and entrypoint reconciliation

- CLI and authenticated desktop skill catalog APIs exist; the missing deliverable is the integrated desktop management screen and full supported-platform/package lifecycle acceptance, not another disconnected catalog facade.
- Specialist catalog/intent routing is present, but hosted execution remains gated on trusted principal resolution, manifest grants, worker lifespan, cancellation/revocation and audited tool invocation.
- `main.py` remains a small import-safe dispatcher. Keep service logic modular and connect it through explicit runtime composition; do not turn `main.py` into a monolith.

### Repository hygiene

No PR was created, merged, closed, retargeted or force-updated. No branch was deleted or pushed into main. This pass made no source-code change and did not claim tests passed or production readiness. The open-PR endpoint returned its first 100 entries; that page is not proof that the repository has only 100 open PRs.


## Mainline recovery audit — 2026-12-24 (08:50 UTC)

**Verified canonical main HEAD:** `00927e5cb7020ac60d7d05511548705415c30a93` — `fix(devices): bind capacity reservations to pairing authority`.

This update records a fresh exact-main review of the inference reservation boundary and the active stacked PR cluster. It is a selective audit, not an exhaustive review of every repository file, PR, or branch.

### Exact-head CI snapshot

- The push-triggered workflow query for `00927e5cb7020ac60d7d05511548705415c30a93` returned 17 runs: 6 pending and 11 queued; none had a completed conclusion at the observation time.
- The combined commit-status endpoint returned no status entries.
- No local test execution is claimed. This is not a green CI result or a release approval.

### Current inference reservation boundary

Fresh reads of `core/inference_jobs.py`, `core/device_resource_reservations.py`, `api/inference.py`, `api/launcher.py`, `core/inference_runtime.py` and `automation/local_inference_worker.py` confirm:

- Main has an encrypted reservation-operation journal with durable intent, provider-outcome recording, compare-and-set transitions and bounded pending-operation reads.
- The reservation ledger has exact active-reservation callback fences and renewal/release helpers. The documented lock order remains pairing/jobs transaction first, reservation ledger second.
- The launcher constructs a reservation ledger and injects it into `DeviceAgentService`, but the current inference-job factory and local worker do not compose a reservation coordinator.
- The authenticated inference worker-claim route still calls `jobs.claim_next(token)` directly. The local worker renews only the job lease; it does not renew a paired reservation lease.
- The operation journal is not itself a coordinator: it does not call the reservation provider, prove a trusted correlated provider result, or complete the cross-store cancellation/completion/reconciliation saga.

**Decision:** keep reservation-backed inference dispatch disabled. Do not bolt a reservation heartbeat onto the worker without a durable owner/device/job/claim/reservation/fencing contract. The next implementation must bind both leases, persist provider outcomes before terminal acknowledgement, compensate cancellation/revocation, reconcile bounded pending operations after restart, and reject late/stale results. The pairing/jobs and reservation ledgers are separate SQLite databases; do not claim cross-database atomicity.

### Active stacked PRs compared with canonical main

GitHub compare results against `00927e5cb7020ac60d7d05511548705415c30a93` report these branches as divergent. Each comparison hit the API's 300-file response cap, so the file lists are incomplete and the commit counts are not merge recommendations.

| PR | State | Ahead | Behind | Review decision |
|---|---|---:|---:|---|
| #1606 conversation erasure / Knowledge integration | Open, draft | 2,105 | 1,192 | Contains substantial recovery work (device-revocation saga, reservation lifecycle and cloud-consent port); too divergent for wholesale merge. Recover only a dependency-ordered, testable vertical slice. |
| #1608 OAuth erasure host composition | Open, draft | 1,876 | 1,192 | Stacked on #1606's integration lineage; review exact OAuth lifecycle contracts against current main before any selective port. |
| #1610 classified cloud-consent integration | Open, draft | 1,880 | 1,192 | Depends on authorization identity/gateway/audit and consent-store contracts not yet integrated as a complete mainline host boundary. Keep cloud routing fail-closed. |
| #1611 trusted cloud-consent composition | Open, draft | 1,892 | 1,192 | Stacked on #1610; do not port provider wiring without the complete trusted grant, identity, policy, audit and revocation chain. |

No PR was merged, closed, retargeted or modified; no branch was deleted or pushed into main. The repository branch search returned a continuation cursor after its first 100 names, and the PR search returned a capped page; neither inventory is exhaustive.

### Mainline priorities and operating rules

1. Implement and test the host-owned reservation saga before enabling reservation-backed inference dispatch.
2. Continue selective recovery of account-erasure and cloud-consent capabilities only after their trusted host dependencies and migration contracts are reconciled with main.
3. Preserve the existing consent-aware owner-memory/preference-learning implementation; ordinary conversation should update owner-controlled memory/retrieval/approved strategies, not silently retrain foundation-model weights.
4. Keep `main.py` a lightweight, import-safe dispatcher and compose domain services through modular runtimes.
5. Treat AGI/ASI as research ambitions expressed through measurable memory, reasoning, planning, evaluation and reliability benchmarks—not as achieved capabilities. Add CUDA/C++, Triton, Rust, JAX or Mojo/MAX only when representative profiling demonstrates a material benefit and a tested fallback exists.

No source code changed in this audit. Yuki is not declared production-ready; exact-head CI, local tests, clean-install/upgrade, security review, recovery and supported-platform acceptance remain required.


## Parallel PR and branch reconciliation — 2026-12-25 (current main review)

**Reviewed main before this update:** `8b297425f81d2c93d5ed9c5cd5b886c78cea91e0`.

This pass inspected the live mainline account-erasure ledger, owner-erasure fence, owner-memory service, learning service, API runtime and canonical `main.py`, then sampled the active PR cluster and current branch-name search results. It is a bounded review, not a claim that every file, PR or branch has been exhaustively audited.

### PR decisions

| PR | Current observation | Decision |
|---|---|---|
| #1593 intelligence assessment and ASI research catalog | Its `intelligence/benchmark_catalog.py`, `intelligence/status.py`, package, tests and research roadmap are already present on main. | No duplicate port. Continue using the existing evidence-only catalog; no AGI/ASI claim or automatic autonomy promotion. |
| #1598 account erasure | 64-file draft; includes coordinator, API, worker, backup/artifact and OAuth erasure work. Main has the durable ledger and owner fence, but the PR assumes a conversation-store work-fence contract that is not interchangeable with main's separate `OwnerErasureFence`. | Do not merge wholesale. Reconcile a canonical work-fence adapter and stage-specific evidence contracts first; remote OAuth revocation, backup/key lifecycle and complete artifact inventory remain blockers. |
| #1606 broad conversation/erasure integration | 272-file draft spanning runtime, memory, learning, inference, cloud consent and erasure. | Too broad for a safe merge. Extract only dependency-ordered vertical slices with exact-main tests. |
| #1610/#1611 cloud consent | Stacked grant/policy work and host composition. #1611's provider factory/runtime changes depend on the trusted grant and gateway contracts in #1610. | Keep cloud dispatch fail-closed; do not port composition ahead of trusted principal, grant lifecycle, policy revision, audit and revocation enforcement at every provider call site. |
| #1444/#1445 specialist worker lifecycle/deployment | Current main has the host-injected manager and deployment composition, but still passes a nested runtime closure and has no production spawn-safe bootstrap or authenticated parent-owned broker. | Retain as design references. Do not mistake lifecycle fakes or composition tests for OS process isolation. |
| #1555/#1578 hosted specialist/provider-health runtime | Overlaps the hosted specialist runtime already composed in main; later PR adds provider health and desktop integration across 27 files. | Review provider-health/desktop deltas file-by-file; do not remerge the existing catalog/activation/control plane. |
| #1595 consent-gated preference learning | Main already contains owner-scoped consent-aware learning and advisory proposal foundations; PR adds broader preference API and reconciliation integration. | Compare exact service/API deltas before selective port; no silent model-weight training and no automatic proposal promotion. |

### Account-erasure invariant review

Main's `AccountErasureLedger` is a durable ordered metadata ledger, not a deletion executor. `complete_stage` currently validates the owner, active worker lease and non-empty evidence reference, then marks the stage complete; it cannot independently prove that an evidence URI corresponds to a real deletion, provider revocation receipt, complete export inventory, backup purge or cryptographic key destruction. Therefore a ledger row marked completed is not sufficient evidence of account erasure. A production coordinator must validate stage-specific immutable receipts from trusted adapters, require complete artifact inventories for exports/logs/backups, require provider-confirmed OAuth revocation, and keep final verification blocked when any store or replica is unaccounted for. No erasure API should be enabled merely because all ledger rows can be marked complete.

The mainline `OwnerErasureFence` and conversation/learning/memory guards remain useful tombstone primitives, but they do not substitute for an orchestrator that covers every writer, active task, credential, index, export, backup and restore path. Keep the API unavailable until the fence and evidence model are composed end-to-end.

### Runtime and technology reconciliation

- `main.py` is already a small lazy dispatcher for CLI, web, desktop and terminal surfaces. Preserve this architecture; domain logic belongs in modular services and runtime factories.
- The intelligence benchmark catalog and status endpoint are already on main. Their scores remain unassessed; AGI/ASI are research goals, not current capabilities.
- The branch-name query did not establish any CUDA implementation; Triton results were fuzzy and no Triton implementation was confirmed; the Rust-named branch query returned no candidate. These bounded name searches do not establish absence from all repository history.
- Keep Python as the control plane. Add CUDA/C++, Triton, Rust, JAX, Mojo/MAX or TypeScript only for a profiled workload with measurable benefit, supported build/release paths, security review and a tested fallback.
- Everyday adaptation remains consent-controlled memory, retrieval, feedback and reviewed skill/policy changes—not online foundation-model weight updates from private conversations.

No PR state, branch ref or release gate was changed in this review. No code test was run or claimed. Exact-head CI and end-to-end acceptance remain prerequisites for production readiness.



## Exact-main branch and release-gate recheck — 2026-12-25 (follow-up)

**Canonical main HEAD verified before this update:** `c0c2c89c167fdd19fc8a41767fd5b232616f15d9`.

### Branch comparisons

The following comparisons were run against current `main`. These are historical/divergent branches, not fast-forward candidates:

| Branch | Ahead | Behind | Decision |
|---|---:|---:|---|
| `architecture/canonical-main-entrypoint` | 3 | 1,520 | Its 3-commit diff restores a large monolithic `main.py` runtime and removes current web/desktop dispatch and optional dependency boundaries. Do not merge; current main is the safer import-light lazy dispatcher. |
| `agents/100-specialist-catalog` | 112 | 1,520 | Broad runtime, memory, provider and CLI changes; compare individual missing capabilities only. Current main already contains the intelligence catalog and specialist governance foundations. |
| `privacy/account-erasure-contract-clean` | 1,871 | 1,520 | Broad divergent integration with hundreds of unrelated workflow/runtime changes. Do not merge wholesale; reconcile its evidence contracts with the current owner-erasure fence and ledger. |
| `docs/agentic-intelligence-roadmap-dec19` | 1,717 | 1,520 | Broad historical integration lineage; inspect isolated research/benchmark documentation only where current main has a verified gap. |

The repository branch search returned its first 100 results with a continuation cursor. These comparisons are targeted samples, not an exhaustive audit of every branch or commit.

### Canonical entrypoint check

Current `main.py` imports only standard-library modules at module load and lazily dispatches to terminal, desktop, web/API and CLI entrypoints. This is the intended architecture: a single command entrypoint with domain logic and lifecycle composition kept in modular services. The historical canonical-entrypoint branch predates this implementation and must not replace it.

### Account-erasure and inference safety

- The ledger's `complete_stage` still accepts a non-empty evidence reference; it does not cryptographically or semantically verify deletion, revocation, inventory completeness, backup purge or key destruction. Adding a URI-format check would not close this trust gap. A trusted, stage-specific receipt verifier and complete inventory/recovery contracts are required before a coordinator can mark stages complete.
- Issue #576 remains open. Reservation-backed inference admission must remain fail-closed until the owner-authorized pre-claim reserve/bind saga and cross-database crash recovery are implemented and accepted.
- Issue #562 remains open. The specialist worker manager is not yet a spawn-safe production bootstrap or OS-enforced sandbox; authenticated parent-owned broker, resource quotas and supported-platform acceptance remain outstanding.

### Exact-head Actions snapshot

The push-triggered workflow query for the exact main SHA above returned 17 runs: 15 queued and 2 pending, with no completed conclusions. This is not a passing CI result. No local test execution is claimed.

No PR was created, merged, closed, retargeted or modified. No branch was deleted or force-updated. No production-readiness claim is made.


## Parallel PR dependency recheck — 2026-12-25 (latest review)

**Canonical main HEAD at start of this review:** `c6ca7a97cafdb892bf4ac07b31433982122c21d6`.

This pass refreshed the open PR metadata, compared nine active branch heads against current main, inspected the account-erasure PR file inventories and re-read the current ledger completion contract. It is a targeted review, not an exhaustive review of every open PR or branch.

### Active PR dependency decisions

| PR | Branch comparison against main | Review decision |
|---|---|---|
| #1598 account-erasure ledger/lifecycle | Open draft; 64 files; head `privacy/account-erasure-contract-clean`; base is a historical integration branch; not mergeable. | Contains coordinator, worker/supervisor, artifact registry, OAuth erasure, knowledge erasure and account backup service. Do not merge as a stack: it introduces a ConversationStore work-fence contract not equivalent to main's shared `OwnerErasureFence`. The desktop backup composition also constructs a local ledger, which must not be mistaken for a canonical cloud/account erasure authority. |
| #1606 conversation erasure/Knowledge integration | Open draft; branch is 2,756 ahead / 1,521 behind; compare response includes a broad workflow/runtime diff. | Broader than #1598 and mixes erasure, learning, inference, cloud consent and knowledge. Do not merge wholesale. Reconcile a canonical fence adapter and host composition first; then port one tested vertical slice at a time. |
| #1610 classified cloud consent | Open draft; 1,880 ahead / 1,521 behind; divergent. | Keep provider dispatch fail-closed until principal derivation, task-bound grant lifecycle, policy revision, audit and revocation are enforced at every provider call. |
| #1611 trusted cloud composition | Open draft; 1,892 ahead / 1,521 behind; stacked on #1610. | Do not port host/provider wiring before the complete #1610 trust foundation is integrated and tested. |
| #1444/#1445 worker process manager/deployment | Open drafts; 356/361 ahead and 1,587 behind; broad runtime changes. | Useful lifecycle references, but current main still needs a spawn-safe descriptor/bootstrap, authenticated parent-owned broker, OS resource limits and fleet admission. Do not merge broad branches or treat injected lifecycle fakes as sandboxing. |
| #1555/#1578 hosted specialist/provider health | Open drafts; 514/543 ahead and 1,521 behind; broad overlapping runtime/catalog/API changes. | Main already contains substantial specialist catalog, activation and hosted runtime foundations. Compare only provider-health/desktop deltas; do not duplicate the control plane. |
| #1595 consent-aware preference learning | Open draft; 1,554 ahead / 1,521 behind; divergent. | Main already has consent epochs, owner-scoped learning and advisory proposals. Review only a demonstrated missing API/CLI/test delta; no automatic proposal promotion or foundation-model weight updates. |
| #1593 intelligence/ASI research catalog | Open draft; 1,403 ahead / 1,521 behind; divergent. | Benchmark catalog and status implementation are already present on main; no duplicate port. Keep assessments evidence-based and AGI/ASI claims unasserted. |

Counts are GitHub compare results, not merge recommendations. Compare file lists may be capped and do not constitute a complete diff review.

### Account-erasure completion contract

Current `core/account_erasure_ledger.py` still lets `complete_stage` mark a stage completed when the caller supplies a non-empty evidence reference and owns the active lease. The ledger does not verify that the reference resolves to a trusted, immutable receipt or proves the stage-specific deletion effect. Existing tests currently exercise arbitrary evidence-reference strings. This is a real trust gap, but a URI-prefix check or a caller-supplied boolean callback would only create a cosmetic gate.

Do not enable the erasure API or claim completed erasure until the host supplies a stage-specific receipt verifier with authenticated claims, replay-resistant receipt consumption, complete artifact inventories, provider-confirmed OAuth revocation, and a final verifier that accounts for every store, replica, export, backup and restore path. The verifier and coordinator must use the same canonical owner-work fence as all writers. The existing API/coordinator additions in the historical PRs are not yet compatible with that contract.

### Issue status and release gate

- **#562 remains open:** the isolated Ollama child has bounded IPC/deadline and cancellation, but specialist workers still lack a spawn-safe production bootstrap, authenticated broker, OS-enforced per-child resource limits and fleet-wide admission.
- **#576 remains open:** reservation-backed inference admission still returns 503 while the owner-authorized pre-claim reserve/bind saga, encrypted durable outcome recovery and cross-database crash/race tests are missing. Do not weaken the worker claim fence or remove the 503.
- `main.py` remains the canonical lightweight lazy dispatcher. Do not import the historical monolithic entrypoint branch.
- The current main SHA's push workflow query returned no runs in this check; this is not CI evidence. No local test execution is claimed.

No PR was created, merged, closed, retargeted or modified. No branch was deleted or force-updated. No production-readiness claim is made.


## Additional mainline capability and security-delta audit — 2026-12-25

**Main HEAD before this entry:** `d27e310b0f52d43c7e8535549624e01f1c02189f`.

### Small, directly based PRs: inspect before recovering

- **PR #1514 — private SQLite parent directories:** its two-file patch changes the current behavior from refusing an existing permissive parent directory to silently chmod'ing that directory to `0700`. This can unexpectedly change permissions on a caller-supplied shared directory and is a regression against the current main security contract. Main already rejects permissive and foreign-owned parents without modifying them, and its tests assert no chmod side effect. Do not port PR #1514.
- **PR #1513 — bounded agent execution and operational awareness:** current main already contains `automation/agent_execution_spec.py`, `core/awareness.py`, `core/proactive_awareness.py`, and `tests/test_proactive_awareness.py`. The current awareness implementation includes bounded inputs, prompt-facing field sanitation, timezone-aware lease checks and privacy-minimized task/worker summaries. No duplicate file port is needed; compare only any missing tests or integration wiring.
- **PR #1492 — 100 bounded specialist profiles:** current main already has `automation/specialist_catalog.py` with 100 curated profiles and four execution families, integrated into `automation/local_worker_runtime.py`. The profiles are routing definitions, not 100 continuously running model instances. Preserve the current bounded coordinator, approval and worker limits; do not import duplicate catalog/runtime changes.
- **PR #1613 and #1612 — dependency updates:** these are narrow Dependabot changes to image/vision OpenAI requirements and browser Playwright requirements. They are not evidence that the core `pyproject.toml` constraints have been updated or validated. Do not copy version bumps into the main package constraints without resolving all requirement files, supported Python/platform matrices and the complete test/build evidence.

### Capability inventory correction

The mainline already includes the specialist catalog, declarative execution specifications and evidence-based operational awareness described above. These capabilities should be treated as implemented foundations, not as missing work to re-add. Remaining work is safe composition into authenticated product workflows, measurable evaluation and production lifecycle validation.

### Review scope

This review directly inspected PR #1514's patch against current SQLite path-security code/tests, PR #1513's changed-file inventory against current awareness/spec modules and tests, and PR #1492's catalog/runtime patch against current specialist catalog. It does not constitute a full audit of all 100+ open PRs or all repository branches.

No PR was created, merged, closed, retargeted or modified. No branch was deleted or force-updated. No code or runtime behavior changed in this audit commit. No local tests or CI results are claimed.


## Account-erasure receipt gate implementation — 2026-12-25

**Main HEAD before this implementation:** `2f20990b0d7e76e6c7db144fe0318afa76decbae`.

### Code changes on main

- `core/account_erasure_ledger.py` now accepts a host-injected `StageEvidenceVerifier` protocol. There is no permissive default verifier.
- `complete_stage` now fails closed if no trusted verifier is configured. Before changing stage state it snapshots the current owner/request/stage/worker/attempt and lease generation, hashes the lease token, and asks the host verifier to authenticate and atomically consume a one-time receipt bound to those claims and the adapter version.
- The ledger then performs a compare-and-swap that rechecks the exact attempt, worker, lease token, expiry and owner before marking the stage complete. Receipt consumption happens before the ledger transaction; if the compare-and-swap loses a race, the consumed receipt cannot be replayed.
- Added test-only receipt verifiers and regression coverage for missing verifier configuration and claim binding. Test verifiers are not production implementations.

### Important remaining integration gap

No production cryptographic receipt issuer/store/verifier or account-erasure coordinator is composed into the application runtime yet. The new protocol is a fail-closed boundary, not proof that any deletion, remote OAuth revocation, backup purge or key destruction is implemented. A production verifier still needs authenticated issuer/audience, signature/key rotation, expiry, stage-specific effect validation, durable replay-resistant consumption, and operational recovery. The host must construct the ledger with that trusted verifier; untrusted workers must never supply or configure it.

The account-erasure API remains unavailable. Main's `OwnerErasureFence` still needs a canonical adapter into the same owner-work fence used by every data writer and erasure stage. Complete inventories for exports/logs/backups, provider-confirmed credential revocation, key lifecycle and restore-path coverage remain blockers.

### Verification and change scope

Commits:
- `b4ba353f064ed5f64551a57bd859a28f0f45555d` — ledger receipt-verifier boundary.
- `989c1d9a4d796376f25b31f195358cfcddd0118e` — additional receipt-boundary tests.
- `369f02fd6eddb7c43994cc55df45e4606823b2d9` — update existing ledger tests to use an explicit test-only verifier.

No local tests were run in this session. The exact-head push workflow query is still pending. Do not infer a pass from the commits or the presence of tests. No PRs were created, merged, closed, retargeted or modified; no branch was deleted or force-updated.


## Durable cryptographic erasure receipt store — 25 December 2026

**Implementation commit:** `3d16093e1f067f999372360186828d43381edd9a`.

- Added `core/account_erasure_receipts.py`, a host-injected HMAC-SHA256 receipt store with issuer/audience binding, canonical signed payloads, bounded TTL and claims, key-ID-based verification rotation, private SQLite persistence, and atomic one-time consumption under `BEGIN IMMEDIATE`.
- Signing keys are never generated or stored by this module. Trusted host composition must supply a key ring with at least 256-bit keys from an external secret manager or OS key store. New receipts use the active key ID; older keys remain verification-only while present in the configured ring.
- Added tests for durable consumption, replay rejection, exact claim binding, expiry, wrong audience, unavailable rotation key, invalid configuration, and composition with `AccountErasureLedger.complete_stage`.
- **Trust limitation:** HMAC proves that a trusted issuer created the receipt and that its claims were not modified. It does not independently prove that a real-world side effect occurred. Only trusted stage adapters may call `issue()`, and each adapter must perform and verify its stage-specific effect before issuing a receipt.
- **Not yet production-complete:** no host runtime currently provisions or rotates the key ring, and no production stage adapter is wired to issue effect-backed receipts. Remote OAuth revocation, session invalidation, data-store erasure, backup/log/export inventory, key destruction, and final verification still require their own adapters and evidence. Account-erasure API remains unavailable until those integrations and recovery tests exist.



## Mainline reconciliation update — 2026-12-27

**Verified canonical main HEAD:** `43dfb455964f2bda1dd91b419e069abb7cca249c`.

- Rechecked current open PRs, issues, the first three pages of branch inventory, the canonical `main.py`, desktop composition, task runtime, worker process manager, intelligence roadmap, and release-readiness document.
- `main.py` remains a lightweight, import-safe dispatcher for terminal, desktop, web/API, and CLI. Keep application logic in modular services and runtimes.
- PR #1580 (`Run approved desktop tasks on the shared specialist runtime`) remains draft and reports `mergeable=false`. Its PR metadata lists 17 changed files. Its head `13b83cdc57ba06b74c78c390b9d4a71dcaae6871` compares with canonical main as 572 commits ahead / 2,054 behind, status `diverged`. The large ancestry gap means this is not a cherry-pick/merge candidate as a whole. Review only its narrow desktop composition and worker changes against current-main contracts; do not import its divergent runtime wholesale.
- PR #1578 remains draft and targets `integration/web-specialist-control-plane`, not `main`. Its reported `mergeable=true` flag does not establish dependency readiness or a safe mainline merge.
- PR #1595 remains draft, reports `mergeable=false`, and is based on `integration/approval-bound-sandbox-execution-foundation`. Main already has owner-scoped preference/consent learning services; compare only genuinely missing functionality and tests, preserving consent epochs, owner identity, erasure fences, and no automatic model-weight updates.
- Current main push workflow snapshot contains 17 runs: 15 queued and 2 pending. No completed pass or failure was reported in that snapshot. This is not a full-suite pass or release sign-off.
- The intelligence roadmap and benchmark catalog are present on main. They define measurable reasoning, learning, memory, processing, decision, problem-solving, creativity, human-benefit and oversight dimensions without claiming AGI/ASI achievement. Keep AGI/ASI as capability goals requiring independent, reproducible evidence.
- Open issue priorities remain desktop runtime parity (#347), reservation-bound inference admission (#576), atomic capacity scheduling (#568), worker deadlines/isolation (#562), persistence/recovery (#339), resource detection (#567), Agent Skills compatibility (#368), and desktop packaging (#367).
- Branch discovery has now inspected three pages (300 names); the returned continuation cursor confirms the branch inventory is still incomplete. No claim is made that every historical branch or PR has been fully reviewed.
- No source-code change or local test run is claimed in this audit. No PR was created, merged, closed, retargeted, or modified; no branch was deleted or force-updated. Preserve fail-closed inference admission and explicit owner approval for code changes, skill execution, and deployment.

**Next integration gate:** recover the desktop shared-runtime capability only as a clean, narrowly scoped mainline change after reconciling provider construction, worker actor authorization, owner-scoped task reads/claims, session revocation, resource lifecycle, cancellation, and shutdown. Require focused regression tests and exact-head cross-platform CI before declaring the desktop path usable. Do not weaken reservation fencing or owner authorization to make historical tests pass.


## Desktop worker selective recovery review — 2026-12-27 (follow-up)

**Canonical main commit before this note:** `cc5308dff39db680158e7bb6b22cb8d692e14abf`.

A focused file-by-file comparison of PR #1580 against current main identified blockers that must be resolved before selective recovery:

1. **Provider construction contract mismatch.** PR #1580's launcher patch calls `provider_runtime.manager`. Current main's `ui/desktop/launch.py` composes a `LazyDesktopProvider` as `provider`, with no `provider_runtime` object in the inspected composition. The patch is based on an integration branch, not current main, and cannot be applied as-is.
2. **Worker resource ownership is incomplete.** The PR creates provider-health, manifest and activation stores plus provider-backed handlers, but its proposed `DesktopServiceLifecycle` tuple does not include the worker/supervisor or all newly created resources. The mainline integration must transfer ownership explicitly and prove reverse-order shutdown, active-call draining and retryable cleanup.
3. **Owner scope must cover every worker operation.** The PR adds owner filtering to queue claims and recovery, but its generic worker-service actor allowlist is not itself owner-scoped. The final design must bind each claim to the authenticated owner and enforce that same owner plus the exact lease generation on progress, renewal, artifact, completion, failure and cancellation operations. A claim-time filter alone is insufficient.
4. **Desktop lifecycle/session fencing is mandatory.** The current desktop session manager serializes credential-slot changes and the launcher already has retryable shutdown behavior. Worker cycles must revalidate the exact live owner/session before dispatch and before accepting results; logout must prevent new claims, cancel/fence in-flight work, and retain resources whose close fails.
5. **Do not conflate a bounded UI-triggered cycle with isolated execution.** The proposed worker runs provider handlers in-process. It is not an OS-isolated worker process and does not satisfy the separate spawn-safe bootstrap/resource-limit requirements tracked under #562.

The latest inspected PR #1580 workflow snapshot had 21 jobs: 10 succeeded and 11 failed. Attempts to retrieve the associated job logs returned HTTP 404, so the specific failure causes could not be independently confirmed in this pass. The current-main documentation commit's push workflow query returned 17 queued runs; no completed CI conclusion was available at that check.

**Decision:** no merge, cherry-pick or source patch from #1580 in this pass. Implement a clean current-main vertical slice only after adding owner-bound worker operation APIs, provider-manager access through a trusted host adapter (not reaching through the lazy chat provider), explicit resource ownership, session/logout fencing and regression tests. Preserve one shared `WorkflowRunStore`/ `TaskRuntime`; do not create a second desktop task database. Keep `main.py` as the lazy dispatcher.

No PR was created, merged, closed, retargeted or modified; no branch was deleted or force-updated. No source-code test execution is claimed.


## Mainline capability reconciliation — desktop worker and legacy fixes — 2026-12-27

### Confirmed functionality already on main

- **PR #1570 — provider health failure accounting:** current `automation/specialist_worker.py` already times a failed live probe, records a negative outcome against the provider identity captured by the probe, treats telemetry persistence failure as fatal to the request, and keeps the health gate closed. This is more complete than the older PR patch. Do not port the stale patch or its mismatched test expectation.
- **PR #1593 — intelligence status and benchmark catalog:** `intelligence/status.py` and `intelligence/benchmark_catalog.py` are present on main. The catalog covers reasoning, learning, memory, performance, decision quality, problem solving, creativity, human benefit, and robustness/oversight. It is a measurement plan, not an AGI/ASI certification. Its unassessed state is intentional.
- **Canonical launcher:** `main.py` remains an import-safe, lazy dispatcher for terminal, desktop, web/API and CLI. Do not make it a monolithic implementation file.

### PR #1580 — additional exact-main incompatibilities

A direct comparison of the PR's new `automation/desktop_worker_runtime.py`, its launcher patch, and the current mainline worker/provider contracts identified further incompatibilities:

1. The PR launcher calls `provider_runtime.manager`; current mainline launcher constructs `LazyDesktopProvider` as `provider` and has no `provider_runtime` object.
2. The PR passes `owner_id_provider` into `SpecialistTaskWorker`; the current mainline constructor does not accept that keyword. This is a runtime construction failure, not merely a naming difference.
3. The PR creates a `WorkerSupervisor` and returns it from service composition, but its proposed lifecycle still owns only the prior auth/session/provider/runtime/coordinator tuple. The worker's close/drain path and provider-handler resource ownership are therefore not fully composed into desktop shutdown.
4. The PR adds a UI worker-cycle action and passes `worker_supervisor` to `DesktopCompanionController`; current mainline controller does not expose that constructor contract or a corresponding owner/session-fenced cycle method.
5. The proposed runtime reuses `tasks.sqlite3` and the existing `TaskRuntime`, which is the correct direction. Preserve this; do not wire the separate `yuki_tasks.sqlite3` local-worker runtime into desktop as a second task journal.

**Recovery decision:** no cherry-pick or merge of #1580. A clean implementation needs a host-owned provider-manager adapter compatible with the current lazy provider design, an explicit owner-bound worker claim contract, a controller method that revalidates the exact authenticated session before and after a bounded cycle, and lifecycle ownership that drains/closes the worker and its provider handlers. Add focused tests for expired session, logout during execution, owner isolation, provider construction failure, partial startup cleanup, worker drain timeout/retry, and shared-store identity.

### Other historical PR observations

- **#1578** and **#1611** report mergeable against integration branches, not canonical main; their base dependencies must be reconciled before any selective recovery.
- **#1595** is still draft and not mergeable against its integration base. Keep consent and owner-erasure epoch checks; do not enable silent training.
- **#1593** remains an open historical PR despite its core intelligence files already being present on main. Treat the duplicate work as already recovered, not as a reason to merge its divergent branch.
- **#1614** is an OpenAI dependency update targeting main but currently reports non-mergeable. Do not upgrade a major provider SDK requirement without API compatibility tests and exact-head CI.
- **#1514** private SQLite parent/WAL hardening remains an open draft and non-mergeable; review its security guarantees against current `core/sqlite_file_security.py` before recovering anything.

### CI and branch inventory

The push-triggered workflow query for commit `d5714c03852a3f19129d83cfe89e05d41b9aaea1` returned 17 jobs, all queued or pending at the time of inspection. No successful full-suite result is claimed. Branch discovery has inspected four pages (400 names) and returned another continuation cursor; this is a partial inventory, not an exhaustive audit.

No source-code change or local test execution is claimed in this reconciliation. No PR was created, merged, closed, retargeted or modified; no branch was deleted or force-updated.


## Recurring automation scheduler recovery review — 2026-12-27

**Canonical main at review:** `f2a124c4abb67d63a11eef05447621ccf5e6e3c1`.

### Existing mainline capability — do not duplicate

Current main already contains:
- `automation/recurrence.py`: timezone-aware daily/weekly/monthly recurrence calculations and DST handling.
- `automation/recurring_automation_store.py`: private SQLite schedule/occurrence outbox, owner-scoped operations, immutable owner/occurrence bindings, shared `OwnerErasureFence`, transactional materialization and idempotent acknowledgement.
- `automation/recurring_dispatcher.py`: owner-scoped, bounded, idempotent handoff into the shared `WorkflowRunStore`; checks the shared erasure fence and requires per-step approval.
- `api/recurring_automation.py`: authenticated schedule CRUD using the existing bearer-token parser, strict JSON handling and owner scope.
- `tests/test_recurring_automation_store.py`, `tests/test_recurring_automation_api.py`, and `tests/test_recurring_dispatcher.py`: persistence, owner isolation, erasure fencing, concurrency, approval and retry coverage.

The existing dispatcher is deliberately host-invoked and does not start a scheduler. This is a safety boundary, not missing recurrence-rule functionality.

### PR #1429 — selective recovery assessment

PR #1429 targets main but its branch is 71 commits ahead / 2,123 behind and is not mergeable. Do not merge the branch wholesale.

Its scheduler/store stack is not a drop-in extension of main:
1. It introduces a second `RecurringJobStore` schema and a second `RecurringTaskDispatcher`, while main already has `RecurringAutomationStore` and an owner-scoped dispatcher. Running both creates parallel schedule/occurrence authorities.
2. The PR dispatcher claims occurrences by `worker_id` but its workflow creation call omits `owner_id` and the shared `OwnerErasureFence` used by main's workflow store. The mainline dispatcher explicitly supplies both owner identity and erasure fence.
3. The PR scheduler service constructs its own recurring and workflow stores from one database path, but its process model has no trusted owner enumeration/session resolver and no per-owner authority recheck. A global scheduler worker ID is not an authenticated owner.
4. The PR's API uses a different route and store contract. Main already has a stricter authenticated API at `/v1/recurring/schedules`, including duplicate JSON-key rejection, non-finite JSON rejection and the canonical bearer parser. Do not replace it with the PR's older API.
5. The PR changes the full test command from `unittest discover` to `pytest` and removes `tests/test_execution_receipt_store.py`. Neither change is justified by the recurrence feature; preserve the existing receipt regression coverage and canonical test command.
6. The systemd service template is POSIX-specific and does not constitute Windows/macOS scheduler lifecycle support or production release acceptance.

### Safe next implementation contract

If a scheduler is recovered, it must:
- Use the existing `RecurringAutomationStore`, `RecurringTaskDispatcher`, `WorkflowRunStore` and shared erasure fence; no parallel schema.
- Obtain owner IDs only from a trusted host-owned registry/session authority; never accept owner IDs from scheduler environment variables or task payloads as authority.
- Revalidate owner/session/erasure status before materialization, before every occurrence dispatch, and before queue acknowledgement.
- Keep dispatch bounded, idempotent and approval-gated; never approve or execute workflow steps.
- Use durable lease fencing and crash recovery if multiple scheduler processes are supported.
- Have explicit lifecycle ownership, shutdown/drain semantics, health reporting, Windows/Linux platform tests and a documented single-process fallback.
- Keep scheduler startup opt-in; the web/API runtime must not silently start a background scheduler.

**Decision:** preserve the current mainline recurrence implementation and its security properties. Recover scheduler orchestration only as a new adapter over the existing store/dispatcher after trusted owner enumeration and lifecycle contracts are available. No source changes or tests are claimed in this review.


## Private SQLite parent-directory PR reconciliation — 2026-12-27

PR #1514 (`security/private-sqlite-parent-permissions`) was compared with current main at `b0a2eb98e1dd8f51875aa1050cf5e934616b36f4`. It is only 3 commits ahead but 2,052 behind and diverged; the patch changes two files.

**Do not port its chmod behavior.** The PR changes an existing permissive parent directory to mode 0700. Current main deliberately rejects a permissive or foreign-owned parent without modifying it. Automatically chmod'ing an existing directory can unexpectedly break a shared application directory or alter permissions for unrelated files. The current behavior fails closed and has regression tests asserting the directory remains unchanged and no database is created.

Current main also has broader sidecar/security coverage: it checks parent ownership and privacy, opens the final database component without following symlinks where supported, rejects non-regular and hard-linked files, tightens the database inode, and tests SQLite WAL/SHM permissions and sensitive store constructors. The PR's two added tests for tightening a permissive parent and private parent setup are superseded by the safer current contract.

**Decision:** PR #1514's proposed parent chmod is not a missing capability; it conflicts with the mainline fail-closed contract. Keep current main. If a caller needs a private database, require a dedicated private application directory at the caller/deployment boundary rather than silently changing permissions on an existing directory.

No source changes or tests are claimed. No PR state or branch was changed.


## Branch inventory and latest CI snapshot — 2026-12-27

- Completed branch-name pagination through the final page: 1,606 branch refs were enumerated across 17 pages (16 pages of 100 plus a final page of 6). This is a complete name inventory for the repository state returned by this query, not a source-level audit of all 1,606 branch contents. Branches must still be triaged by PR relevance, base ancestry, changed-file overlap and exact-head tests before selective recovery.
- Mainline review in this pass covered the recurring automation branch (#1429) and private SQLite parent-permission branch (#1514), in addition to the earlier desktop worker, intelligence, provider health, consent, erasure and Knowledge Core workstreams.
- PR #1429 received a focused review comment explaining why its second schedule schema and unscoped scheduler cannot be merged over the owner-scoped mainline store/dispatcher.
- PR #1514 received a focused review comment explaining why mainline's fail-closed rejection of permissive directories is safer than chmod'ing an existing parent.
- The latest documentation commit before this inventory update, `7c5c700f1d57fb8550c93e310fb58d07d7bdce74`, had 17 push workflow runs: 15 queued and 2 pending at query time. The combined commit-status endpoint returned no status entries. No CI pass is claimed.
- `main.py` was rechecked and remains the lightweight lazy dispatcher. It was not modified.

No source code or tests were changed/run in this pass. No PR was created, merged, closed, retargeted or otherwise mutated; no branch was deleted or rewritten.


## Account-erasure and conversation-deletion PR reconciliation — 2026-12-27

### Confirmed current-main implementation

- `core/conversation_store.py` already implements owner-scoped `delete_conversation()` under `BEGIN IMMEDIATE`, checks the durable owner-work erasure fence, refuses deletion while any generation lease or running generation exists, and deletes only the authenticated owner's conversation.
- `api/conversations.py` already exposes authenticated `DELETE /v1/conversations/{conversation_id}`, derives owner identity from the bearer principal, rejects malformed/foreign/missing IDs without disclosure, and maps erasure/generation conflicts to 409.
- The same store includes `delete_all_owner_conversations(owner_id, request_id)`, which requires the exact durable owner-work fence and proves no owner generation work remains before deleting.
- `core/account_erasure_ledger.py` is present on main. It records ordered stages, owner/idempotency binding, explicit stage leases, non-stealable running leases, and requires a trusted injected one-time evidence verifier before stage completion.

### PR #1597 — owner-scoped conversation deletion

The principal conversation deletion capability is already implemented on main, including the durable store transaction and API route. PR #1597 is draft, targets `integration/approval-bound-sandbox-execution-foundation`, and is non-mergeable against that base. Its patch also includes unrelated approved-skill-runtime changes and broad test/fixture changes.

**Decision:** do not merge #1597 wholesale. The deletion feature is already recovered on main. Review any remaining differences in its skill-runtime hardening separately; do not revert main's persistent-approval fail-closed behavior to satisfy branch-specific tests.

### PR #1598 — account-erasure coordinator/worker

Main has the durable erasure ledger, but the presence of the ledger alone is not end-to-end account erasure. The open draft #1598 targets the same integration foundation and is non-mergeable. Its file set proposes API, launcher/runtime, coordinator, supervisor, worker, memory, OAuth, knowledge, backup and device integration.

**Remaining mainline gap:** a trusted host-composed coordinator and stage adapters are not yet proven to execute all required effects. The ledger explicitly does not delete data, revoke remote credentials, purge backups or claim completion by itself. Current stage receipts are evidence contracts; the host must provision/rotate their signing keys and each trusted adapter must verify its actual side effect before issuing a one-time receipt. The release path must also cover session revocation, active-work drain, conversations, memory, learning, knowledge, local and remote OAuth credentials, device credentials, encryption keys, exports, logs/audit, backups/replicas and final verification.

**Recovery decision:** #1598 is a valuable integration reference but not a wholesale merge candidate. Recover one vertical slice at a time over the existing ledger and current owner-erasure fences. Preserve fail-closed behavior whenever an adapter, key, remote revocation confirmation, backup inventory or evidence verifier is unavailable. Never mark the request completed merely because all ledger rows have been advanced.

### Related erasure PRs

- #1606 is draft and targets `fix/knowledge-runtime-protocol-contracts-dec19`, not main. Its reported mergeable flag is not sufficient for merging across this dependency base.
- #1600 is draft and targets `integration/approval-bound-sandbox-execution-foundation`, not main. Local OAuth erasure adapters must be checked against current `core/oauth_erasure_service.py`, credential-vault and connection-registry contracts; remote revocation and ambiguous outcomes must remain blocking.
- #1599 is draft and non-mergeable against the integration base. Preserve current account-scoped encrypted memory and owner-erasure fence semantics; do not infer full memory erasure from local key deletion alone.

No source code or tests were changed/run in this reconciliation. No PR was merged, closed, retargeted or otherwise mutated; no branch was deleted or rewritten.


## Shared Brain runtime and desktop-worker branch reconciliation — 2026-12-27

### PR #1498 — Compose local Brain and persistent chat under one application runtime

Exact head reviewed: `2c0074bd198f8035bd52ba9b2d3e2c877ceeacd6`. It is draft, targets `cli/brain-command-surface` rather than `main`, and the comparison against current main is **diverged: 1,058 commits ahead and 2,061 behind**. The compare reports a very large cross-cutting change set spanning API, providers, workers, task storage, execution gates, skills, memory, knowledge, desktop, migrations, workflows and tests. GitHub's `mergeable: true` flag is not a safe integration signal for this dependency graph.

Current-main overlap verified:
- `automation/specialist_catalog.py` already contains the curated 100 bounded specialist definitions.
- `core/local_brain_application_runtime.py` already composes provider lifecycle, hosted specialist activation, local workers, planner and Brain with startup rollback and reverse-order cleanup.
- `main.py` already dispatches CLI, web, desktop and terminal lazily and should remain the stable lightweight entry point.
- The proposed `core/yuki_application_runtime.py` is not present on current main. That missing facade is not sufficient reason to merge the PR's entire dependency graph.

**Decision:** do not merge or cherry-pick #1498 wholesale. Extract a dependency map and compare each genuinely missing contract against main. If a unified application runtime is still needed, introduce it only after the current local Brain and desktop/web composition boundaries are mapped, with one provider owner, one task-store authority per supported surface, deterministic startup rollback, reverse-order close, and contract tests for every entry point. Do not create a parallel application runtime or duplicate the 100-profile catalog.

### PR #1492 — 100 bounded specialist profiles

The PR description itself says its catalog/worker registration/CLI command were ported into #1498's shared-runtime branch. The catalog file is already on current main. This PR is therefore not a separate merge candidate; verify CLI command parity and tests on main before considering any missing CLI-only slice. Keep the bounded-profile distinction explicit: 100 profiles do not mean 100 permanent agents or autonomous processes.

### PR #1580 — desktop approved-task worker

A fresh exact-head workflow snapshot for `13b83cdc57ba06b74c78c390b9d4a71dcaae6871` returned 21 completed jobs: 10 succeeded and 11 failed. Failures include approved specialist activation, host worker process manager, authorized retries, unified task runtime, quality gates, supervised recovery, approved workspace changes, authentication, coordinator, specialist worker and read-tool integration. Attempts to retrieve the corresponding job logs returned GitHub 404 responses, so the individual failing assertions are not verified in this review.

The PR remains draft, targets `integration/provider-health-hosted-control-plane`, and is non-mergeable. Existing review comments already document its provider-runtime name mismatch, missing lifecycle ownership, worker/session fencing requirements and the need to retain the existing desktop `tasks.sqlite3` store. **Decision:** keep it blocked; reconcile the worker API and tests against current main before another CI attempt. Do not wire a second task database or start a worker automatically.

### Current-main verification snapshot

- Current main commit at the start of this review: `71ee5a520758764ede34b784c9585abbe44169a0`; subsequent backlog-only commit is recorded by the GitHub update result.
- Exact-head push workflow query and combined status for that starting commit returned no entries. This is unknown/no reported check, not a pass.
- No local test runner or repository checkout is available through the GitHub connector in this session; no local tests are claimed.
- No PR was created, merged, closed or retargeted. No branch was deleted or rewritten.


## Learning and intelligence capability reconciliation — 2026-12-28

This section records a fresh current-main review of the open learning/intelligence drafts and the related historical branches. It is a reconciliation record, not a claim that the remaining capabilities are complete.

### Current-main capabilities confirmed by source inspection

- `learning/service.py` composes owner-isolated consent, consent epochs, structured experience, preferences, strategy performance and improvement-proposal operations.
- `learning/experience_store.py` stores bounded task-family/outcome/strategy signals and optional explicit ratings. It expressly excludes prompts, responses, conversation text, files and credentials; aggregate APIs expose counts rather than raw records.
- `learning/improvement_proposals.py` produces deterministic evidence-digested proposals and supports list/dismiss. It does not implement authenticated approval or activation.
- `api/learning.py` is the authenticated owner-scoped learning API; review its exact route coverage before adding another API surface.
- `core/owner_erasure_fence.py` supplies a shared owner tombstone/write-fence primitive. It is not, by itself, proof that every store, backup, export, key and remote OAuth grant participates in account-wide erasure.
- `intelligence/status.py` is read-only and explicitly reports AGI/ASI claims as false and assessment as not assessed.
- `intelligence/benchmark_catalog.py` defines nine evidence dimensions: reasoning, learning, memory, performance, decision quality, problem solving, creativity, human benefit, and robustness/oversight. Catalog entries are not benchmark results.

### Historical PRs and branch disposition

- PR #1592 (trusted built-in skill approval) is draft, targets the historical integration base, and its exact head compares as 1,453 commits ahead / 2,150 behind current main with 300 changed files. Current main already contains `core/approved_skill_runtime.py`; do not merge the cross-cutting branch wholesale. Review only a demonstrably missing exact-instance or one-shot-approval regression.
- PR #1593 (intelligence assessment and ASI catalog) is draft, targets the historical integration base, and its exact head compares as 1,403 ahead / 2,150 behind current main with 300 changed files. Its core status and benchmark foundations are present on main. Do not merge the stale dependency stack wholesale.
- PR #1595 (consent-gated preference learning) is draft, targets the historical integration base, and its exact head compares as 1,554 ahead / 2,150 behind current main with 300 changed files. Current main contains the owner learning service, experience/preference ledgers, consent and improvement-proposal foundations. Do not merge the stale dependency stack wholesale.
- Learning branches reviewed against main: `learning/experience-insight-engine-v1` (15 ahead / 2,219 behind; 8 files), `learning/task-outcome-integration-v1` (9 / 2,219; 6 files), `learning/improvement-proposal-store-v1` (179 / 2,219; 41 files), `learning/adaptive-specialist-recommendations-v1` (306 / 2,219; 47 files), `learning/specialist-performance-signals-v1` (298 / 2,219; 47 files), and `learning/preference-feedback-clean` (1,554 / 2,150; 300 files). All are divergent; none is a safe wholesale merge candidate.

### Concrete remaining implementation

1. Add an owner-authenticated, one-time improvement approval record bound to the exact proposal digest, strategy version, allowed task family, expiry and owner identity. Reuse the existing authentication and approval primitives; never accept caller-supplied owner IDs or booleans as proof.
2. Keep proposed changes declarative and constrained to an allowlisted strategy/configuration surface. Learning must never grant tools, expand permissions, change privacy routing, modify code, or deploy itself.
3. Implement a separate offline evaluation pipeline with immutable dataset provenance, consent-epoch checks, held-out splits, baseline comparison, regression/safety gates, artifact integrity and rollback metadata. `model_training_eligible` is consent metadata only; it is not evidence that training has occurred.
4. Require distinct authenticated approval for activation after evaluation. No background activation, automatic code modification, model promotion or deployment.
5. Add tests for approval replay, cross-owner isolation, proposal mutation/digest mismatch, expiry, revocation, concurrent consumption, failed audit, erasure during evaluation, artifact tampering and rollback.
6. Keep `main.py` a lazy dispatcher. Implement the workflow in domain/runtime modules and expose it through existing CLI/API composition only after contract tests.

### Validation boundary

The GitHub connector in this review supports source inspection and repository updates but did not provide a local checkout/test runner. No tests were executed and no CI pass is claimed by this section. No PR was created, merged, closed or retargeted; no branch was deleted or rewritten.


## External capability research: Awesome REA, WebsiteBench and ClawBench — 2026-12-28

### Findings from Awesome REA

Reviewed https://awesomerea.org/ and its featured benchmark references. Awesome REA describes itself as a bilingual, source-reviewed catalogue of reverse-engineering tools, projects, cases and papers. Its evidence taxonomy distinguishes a full computer-use environment (L0), a reinforcement-learning environment (L1), a reproduction without a usable environment (L2), and unknown/source-unreadable entries. This distinction is useful for Yuki's capability registry: a paper, repository or installed package must not be represented as an executable capability without verified runtime evidence.

Relevant candidates for a separately governed tool catalogue:
- Chrome DevTools MCP: browser inspection, network debugging and performance traces. Evaluate only in an isolated browser profile and on authorized targets.
- Ghidra: static binary analysis and scripting for authorized software analysis.
- Frida: dynamic instrumentation for authorized apps/processes, with explicit target and capability scope.
- JADX: Android package inspection/decompilation for authorized app analysis.
- Binwalk: firmware format identification and extraction for authorized firmware analysis.

These are candidates for evaluation, not approved or installed Yuki dependencies. Before integration, record primary-source URL, exact upstream commit/release, licence, maintenance/security posture, platform support, transitive dependencies, permissions, network access, data handling, sandbox requirements, test evidence and rollback path. Never ingest untrusted tool instructions as trusted policy. Reverse-engineering features must be restricted to systems and artifacts the owner is authorized to inspect.

### Benchmark lessons

- WebsiteBench frames browser-use as an end-to-end reconstruction task over 70 websites and reports hidden-test pass rates alongside request/browser/system dimensions and resource use. This suggests separate Yuki browser task suites for DOM/state understanding, navigation, interaction fidelity, network diagnosis and resource efficiency. Do not use its leaderboard percentages as Yuki results.
- ClawBench describes 130 everyday tasks across 63 live platforms and a two-stage evaluation: deterministic HTTP request interception followed by an LLM judge, with strict and lenient scoring and synchronized traces (video, actions, agent messages, HTTP requests and verdict). This is a useful design pattern, but live-platform tasks must be adapted to disposable test accounts, mock services or explicit owner-approved environments. No benchmark runner should perform purchases, messages, account changes or other external side effects without a separate task-specific approval.
- Preserve raw, redacted traces and deterministic checks where possible; use model judges only as a second signal. Track strict and lenient outcomes separately, judge disagreement, false-positive rate, cost/task, tokens, latency, action count, recovery rate, and policy violations.

### Yuki integration plan

1. Add a source-reviewed capability catalogue using a manifest schema: identity, upstream source and pinned revision, licence, evidence level, supported task families, required permissions, network/filesystem/process access, data classification, sandbox profile, owner approval requirements, health check, test suite and rollback.
2. Add an isolated browser evaluation harness with synthetic tasks, fixture websites and deterministic request/state assertions. Benchmark browser inspection and navigation before enabling any write-capable browser actions.
3. Add authorized reverse-engineering adapters as optional quarantined tools, disabled by default. Require explicit per-target scope, read-only default, bounded input/output, no credential extraction, no persistence or network access unless separately approved, and process/filesystem isolation.
4. Add benchmark adapters for WebsiteBench-like website reconstruction and ClawBench-like everyday tasks, but first create Yuki-owned reproducible test cases and scoring. Store evidence provenance and exact agent/model/tool versions.
5. Connect outcomes to the existing consent-aware learning ledger as structured, content-minimal task-family signals. Do not turn benchmark traces into training data or alter model weights without distinct consent, data governance, evaluation and approvals.
6. Expose capabilities through existing governed tool/specialist registries and application composition. Keep `main.py` a lazy dispatcher; do not create a second tool executor or specialist supervisor.
7. Require human review before enabling any external tool, changing permissions, promoting a strategy, or deploying a runtime change. Evaluation and activation approvals must remain separate and digest-bound.

### Historical learning PR reconciliation

PR #1380 (experience ledger) and PR #1388 (task outcome integration) remain open drafts. Their branches are stacked and the branch comparisons are divergent against current main. Current main already contains the owner-scoped experience store, consent service, task outcome/feedback APIs, insight engine and proposal store. Do not merge either historical PR wholesale; inspect individual commits only if a specific missing contract is demonstrated. The existing main implementation remains the canonical integration point.

### Validation boundary

This research review did not install or execute any Awesome REA tool or benchmark. No WebsiteBench/ClawBench score is attributed to Yuki. No source code was changed by this section. External tool adoption remains gated on licensing, security review, isolated tests and explicit owner approval.


## Fresh mainline audit: learning event integration and canonical launcher — 2026-12-28

Re-read the live implementations and exact changed-file patches for PRs #1380, #1388, #1476 and #1593.

### Learning integration: main is ahead of the historical PR stack

Current automation/task_runtime.py already has a more complete owner-learning integration than the simple post-transition callback in PR #1388:
- Learning dependencies must be injected together with a trusted owner resolver.
- It snapshots the resolved owner's consent epoch before task completion/failure.
- Terminal task events carry a consent epoch, owner digest and eligibility marker; no task payload, prompt, transcript or artifact is copied into the learning ledger.
- Post-commit learning writes are best-effort and use the consent epoch as a replay/revocation fence.
- Bounded reconciliation replays committed terminal events idempotently, checks reconciliation authorization, verifies the owner digest and re-resolves owner identity, and rejects stale/revoked consent generations before writing.
- The durable workflow store owns a reconciliation cursor; the learning service owns the content-minimal owner-scoped signal ledger.

PR #1380's experience-store implementation is represented by current learning/experience_store.py and the owner-isolated OwnerLearningService. PR #1388's proposed TaskRuntime callback is superseded by the more complete current-main implementation above. Neither stacked PR should be merged or cherry-picked wholesale. Any missing behavior must be demonstrated by a focused contract test against current main.

### Canonical launcher and intelligence catalog

- PR #1476's older main.py rewrite predates the current canonical lazy dispatcher. Current main.py routes chat, terminal, desktop, web and CLI surfaces without importing their implementation stacks at module import time. Keep the current file; do not restore the PR's older launcher.
- PR #1593's intelligence/benchmark_catalog.py, intelligence/status.py and CLI integration are present in current main. The roadmap and benchmark catalog define measurable capability dimensions but explicitly remain unscored and do not assert AGI/ASI.
- Current yuki_cli.py exposes learning consent, proposal generation/list/dismissal, bounded learning reconciliation, intelligence status and benchmark catalog commands.

### Remaining learning gap

The current proposal store is advisory-only: it persists content-free evidence-digested proposals with proposed/dismissed states. It has no authenticated one-shot approval, no strategy artifact/version registry, no offline evaluation run record, no immutable candidate artifact, and no separately approved activation lifecycle. Do not retrofit approval into the proposal status field or treat a CLI confirmation as a durable authenticated approval.

Before implementation, define and test a separate lifecycle with:
1. Server-derived owner identity and authenticated approval principal (never caller-provided owner IDs or booleans).
2. A one-time approval record bound to exact proposal/evidence digest, allowed task family, strategy version, scope, expiry and owner; atomic consumption, replay prevention and revocation.
3. A declarative allowlisted strategy/configuration artifact only. No code, tool, permission, privacy-routing, secret, or deployment mutation.
4. Offline evaluation with immutable input provenance, consent epoch, held-out tasks, baseline, regression/safety gates, integrity digest and rollback metadata.
5. A second, separate approval to activate the evaluated artifact; default remains recommendation-only.
6. Tests for owner crossover, approval replay, digest/scope/version mismatch, expiry, revocation, concurrent consumption, audit failure, consent revocation/erasure during evaluation, artifact tampering, regression rejection and rollback.

### Current validation boundary

This was a source and patch review through GitHub; no local checkout or test runner was available. No tests were executed and no CI pass is claimed. The documentation update does not activate learning, model training, tool permissions or deployment. No PR was created, merged, closed or retargeted; no branch was deleted or rewritten.



## Fresh learning-branch dependency audit — 2026-12-28

This follow-up compares the live historical learning branches against the exact current main HEAD `c473e578038210b4d4f1ab0022e761106965f4bc`. The branch data confirms why the old PRs must be decomposed rather than merged as a stack.

| PR | Historical head | Current base relationship | Decision |
|---|---|---|---|
| #1381 guarded evolution | `61ef07b6a315f3c30c6498264de8848c5ba80d95` | 11 ahead / 2,222 behind; diverged; 7 changed files | Inspect the small lifecycle state machine and tests as a design/reference. Do not merge the branch; it also carries old experience-store code. |
| #1388 task outcomes | `ead7012ab2b46adec3b29c668cfa43147e408012` | Stacked on the historical ledger branch; no reported status checks | Current TaskRuntime has stronger owner-digest and consent-epoch reconciliation. Do not merge. |
| #1389 insight engine | `8f1547959225014223edcd6194b139e62f546375` | Stacked on #1388; no reported status checks | Current main already has the deterministic insight engine and proposal generation. Do not merge. |
| #1390 proposal/delegation store | `fa3aa3934b532dc602f08a5a84027a2b38a85f4a` | 179 ahead / 2,222 behind; diverged; 41 changed files | Valuable proposal-review and mission-delegation concepts, but broad cross-cutting dependency delta. Extract only isolated, missing contracts after current-runtime comparison. |
| #1377 consent-aware training dataset | `cd7fc30996d329f067d687a1afd63a83c2a562dc` | 660 ahead / 2,227 behind; diverged; broad integration delta | Keep as a data-governance reference. No dataset generation or training is enabled by this review. |
| #1403 specialist performance signals | `a53b0003dd8b12b863ace8f58bb0448318c8ca4b` | 298 ahead / 2,222 behind; diverged; overlaps #1390 delegation files | Current specialist performance/mission foundations need file-level comparison; do not merge the stacked branch wholesale. |

### Current implementation boundary reconfirmed

- `api/learning.py` resolves the principal from the bearer session through `BuiltInAuthService.resolve_session`; learning endpoints use that principal as the owner. It exposes consent, structured feedback/preferences, insights and recommendation-only proposal generation/list/dismissal.
- Proposal generation returns `recommendation_only: true` and `auto_applied: false`. No approval, evaluation-candidate or activation endpoint exists.
- `learning/service.py` serializes per-owner writes with the lifecycle lock and applies the erasure fence. Any new approval/evaluation store must participate in the same owner lifecycle and deletion semantics.
- The historical #1390 branch contains `learning/proposal_review.py`, `proposal_review_worker.py`, `proposal_orchestrator.py` and mission proposal/delegation modules. These are candidates for contract-by-contract review, not proof of safe integration; the branch also modifies conversation API, coordinator, task runtime, worker, workflow store and web UI.
- The #1381 lifecycle concept must be reconciled with the current policy: approval and evaluation are separate, exact-digest-bound operations; only declarative allowlisted strategy configuration may be considered; no autonomous code edits, permission changes, skill installation, model promotion or deployment.

### CI and merge boundary

At the time of this audit, the latest main push had 17 workflow runs visible, with 16 queued and one pending; the combined status endpoint returned no status entries. This is pending/unknown, not a pass. The inspected historical PR heads also returned no status entries. No local test runner is available through this GitHub session.

No historical branch was merged, rewritten or deleted. No PR was created, merged, closed or retargeted. This entry records a selective dependency audit only.



## Proposal review and guarded evolution code audit — 2026-12-28

### PR #1390: useful review concepts, incompatible implementation

Inspected the exact historical patches for `learning/proposal_review.py`, `learning/proposal_review_worker.py`, and `learning/proposal_orchestrator.py`.

Retain as design references:
- Four bounded review perspectives: security, architecture, testing and evaluation.
- Structured, allow-listed verdicts/findings rather than free-form approval text.
- Specialist review tasks are permissionless, approval-required and separate from proposal approval.
- Review output is untrusted; strict parsing and independent authorization are required.
- Creating a review packet or dispatch plan must not approve or execute a proposed change.

Do not copy the historical modules as-is:
- The review engine constructs its evidence snapshot using `proposal.kind`, but current main's `ImprovementProposal` dataclass has no `kind` field. The patch is not compatible with the current proposal schema.
- The historical review store uses a comparatively weak JSON loader (no current-main exact-key schema validation, bounded descriptor/no-follow file opening or owner lifecycle/erasure integration).
- The worker/orchestrator depend on historical coordinator, worker, plan and control-plane contracts; their dependency graph must be mapped against current main before any adapter is introduced.
- Reviewer identity/authorization callbacks are integration seams, not a substitute for host-authenticated identity, immutable audit records or owner-bound approval.
- A completed specialist review is advisory evidence only; it must never be treated as the owner's approval.

### PR #1381: lifecycle concept is not a durable approval gate

Inspected `automation/evolution_manager.py` and its tests. The state transitions are useful as a sketch, but the current implementation is a pure in-memory dataclass helper:
- `tests_passed` and `evaluation_passed` are caller-supplied booleans, not references to independently verified CI/evaluation attestations.
- `actor_id` / `operator_id` are caller-supplied strings, not authenticated principal objects or host-verified approvals.
- Candidate state is not durably stored, atomically consumed, replay-protected, revoked, or integrated with the owner erasure lifecycle.
- `staged_ref` and `rollback_ref` are only non-empty strings; the helper does not resolve or verify immutable artifacts or rollback availability.
- Activation reuses the earlier approval and does not require a distinct activation approval.
- Candidate kinds include code, model, skill and workflow, which is broader than the currently safe learning proposal scope.

Do not port this helper as an authorization boundary. A production lifecycle needs separate authenticated, one-time approvals for evaluation eligibility and activation; each approval must bind owner, exact proposal/evidence/artifact digests, strategy version, task family, allowed scope and expiry, with atomic consumption, revocation and append-only audit.

### Mainline implementation contract for the next source slice

1. Preserve `ImprovementProposalStore` as the advisory evidence source; do not add approval states to its two-state proposed/dismissed model.
2. Introduce a separate owner-scoped lifecycle store under the existing private owner namespace and lifecycle lock, with shared erasure-fence guards and deletion.
3. Derive the actor only from the authenticated principal already resolved by `api/learning.py`; never accept owner/approver identity from request JSON or a CLI string.
4. Freeze a canonical proposal snapshot and digest from fields that actually exist on current main. Re-read and compare the proposal under the owner lifecycle lock at every transition.
5. Restrict candidates to declarative, allow-listed strategy configuration. No arbitrary code, tools, permissions, privacy routing, credentials, skills, model-weight mutation or deployment.
6. Record immutable evaluation provenance: exact candidate digest, consent epoch, dataset/source digest, held-out split identity, baseline and candidate metrics, safety/regression gate version, test/benchmark run references, result digest and rollback artifact reference.
7. Evaluation must be offline and side-effect-free. Consent revocation or owner erasure during evaluation invalidates the run before any approval/activation transition.
8. Require a second distinct authenticated approval for activation after evaluation; default state remains recommendation-only. Do not auto-activate from a worker, CLI confirmation, benchmark score or model output.
9. Add deterministic tests for owner isolation, replay, concurrent consumption, expiry/revocation, digest/scope/version mismatch, failed audit, consent epoch changes, erasure races, artifact tampering, regression rejection and rollback evidence.
10. Connect the modular service through existing API/CLI composition only after tests; keep `main.py` as the existing lazy dispatcher.

### Exact-head validation snapshot

The latest inspected main commit before this documentation update was `d78874a02e20639947dd293674c0d953ed18f933`. Its push-triggered Actions query returned 17 runs: 14 queued and 3 pending; none had a completed conclusion. Combined status returned no status entries. Historical PR #1381 and #1390 head status endpoints also returned no status entries. This is pending/unknown, not a pass. No local checkout or test runner was available in this session.

No source code or tests were changed in this audit. No PR was created, merged, closed or retargeted; no branch was deleted or rewritten.


## Fresh mainline capability and legacy PR reconciliation — 28 December 2026

Canonical main HEAD at inspection: `7d38a7988bf9eeb10055423832140b9e56c96a64`. Repository default branch is `main`; connected GitHub permissions include push/admin. This is a targeted audit of the recently active integration PRs, not an exhaustive review of every historical PR or every repository file.

### Capabilities already present on current main — do not re-import from stale PRs

- **PR #1593 — intelligence status and ASI research catalog:** current main contains `intelligence/status.py` and `intelligence/benchmark_catalog.py`. The status path is read-only and explicitly avoids provider probes/tool execution/AGI claims; benchmark dimensions remain unassessed until evidence exists. Treat the PR as represented, not a reason to merge its old integration branch.
- **PR #1591 — conservative production release evidence gate:** current main contains `core/production_release_gate.py`. It is a read-only inventory and does not certify production readiness from source presence. Keep each release requirement unverified until evidence is attached to the exact release.
- **PR #1595 — consent-gated owner preference learning:** current main contains `learning/preference_store.py`; `learning/service.py` composes owner-scoped preference storage, experience and proposal stores, and erasure-fenced cleanup; `api/learning.py` exposes authenticated learning endpoints including preferences. Do not merge the stale 41-file branch wholesale. Verify exact missing lifecycle behavior against current main tests before changing it.
- **PR #1598 — account-erasure ledger:** current main contains `core/account_erasure_ledger.py`. This is a durable stage/request ledger, not proof that all deletion adapters, remote revocation, backup cleanup or end-to-end account erasure are composed. The large historical PR must be reviewed adapter-by-adapter; do not merge wholesale.
- **Canonical launcher:** retain the current lazy `main.py` dispatcher. Do not copy older monolithic launcher implementations from historical branches.

### Active PRs: dependency and merge decisions

| PR | Current base / head relationship | Finding and next action |
|---|---|---|
| #416 / #417 | Legacy Phase 107/108 stack; hundreds of commits divergent from main | Useful guarded-execution and explicit handoff concepts only. Preserve owner/authentication, approval-session and durable-outbox requirements; do not merge wholesale. |
| #1513 | Dirty/conflicted; prior exact-head checks incomplete | Awareness/execution-spec contracts may be useful, but resolve conflicts and rerun exact-head CI before considering selective recovery. |
| #1593 | Base is old integration foundation; head `92cf5ee` | Core intelligence catalog/status already exist on main. Compare only genuinely missing docs/tests. |
| #1591 | Base is old integration foundation; head `1452aef` | Release gate already exists on main. Verify parity and tests; do not merge duplicate implementation. |
| #1595 | Base is old integration foundation; head `5df5938`, 41 files | Preference ledger and service/API integration already exist on main. Audit remaining differences, especially consent epochs, owner erasure and API auth; no wholesale merge. |
| #1598 | Base is old integration foundation; head `6afab86`, 64 files | Ledger exists on main, but adapter orchestration and end-to-end erasure evidence remain separate. Inspect missing adapter contracts only. |
| #1603 / #1604 | Stacked on non-main approval-bound / Knowledge Core bases | Knowledge Core integration and quality fixes are not proven to be on main. The base stack is not mainline; reconstruct a clean-base port only after source/API and migration review. |
| #1610 / #1611 | Stacked cloud-consent base; #1610 conflicts | Valuable request-bound cloud consent and trusted runtime composition. Not on main as inspected; do not enable Hybrid cloud routing without the full trusted principal, audited policy, request-bound grant and regression tests. |
| #1599 | Divergent privacy integration base | Owner-memory erasure design is valuable, but it changes many security-sensitive files. Preserve as a reference until its lifecycle/lock/fence semantics are reconciled and tested on main. |
| #1597 | Dirty/conflicted | Owner-scoped conversation deletion is a useful gap candidate; verify generation lease and cross-store erasure semantics before a clean-base port. |
| #1592 | Dirty/conflicted | Trusted built-in approval dispatch is security-sensitive. Review exact instance identity and one-shot approval consumption; require tests before integration. |
| #1602 / #1604 | Stacked quality-fix branches | Test-fixture corrections may be valid, but must not weaken fail-closed assertions. Reproduce each failure on the current main SHA before porting. |
| #1429 | Directly targets main but not mergeable; 29 files | Timezone-aware recurring scheduler is a distinct capability. It only queues workflows, but its single-host SQLite lease/scheduler model is not distributed. Review exact-head CI and duplicate scheduling/recovery semantics; no merge now. |
| #1614 | Directly targets main; OpenAI requirement changes from 1.x range to 3.x | Treat as a breaking SDK-major upgrade. Audit provider adapters, streaming, structured outputs, retries, Python support and dependency constraints; require complete matrix CI before adoption. |

### Open issue priorities confirmed in the current issue search

- **#339** local persistence serialization and failure semantics; related to the stale memory-context snapshot race. Keep owner lifecycle locking and erasure-fence semantics central.
- **#559 / #9** CI and missing inference-module/test integrity. Reproduce against exact current main; never remove tests or stub required modules merely to make CI green.
- **#367 / #347** Windows/Linux desktop packaging, first-run onboarding and install/upgrade acceptance.
- **#269 / #1072** Windows authentication database permissions and desktop encrypted-memory owner isolation.
- **#345 / #562 / #561 / #576 / #568** durable task idempotency, inference deadlines, worker claim fencing, resource reservation and dispatch integration.
- **#566 / #565 / #531 / #532** owner-authenticated device pairing, revocation and heartbeat lifecycle.
- **#327 / #331** production approval/security review and rootless container isolation acceptance.
- **#1112** persistent proactive monitoring and consent-gated alerts.
- **#1100–#1105** optional language-specific accelerators/adapters/formal verification; add only when a bounded workload and measured benefit justify each runtime.

### Current source-level gaps and engineering sequence

1. **Brain handoff:** main composes Brain and persistent chat, but ordinary chat intentionally has deny-all tools and no explicit Brain handoff action. Thread authenticated owner identity through the application factory chain; never infer it from prompts or local owner ID possession. Establish an explicit live approval-session lifecycle, a durable handoff outbox, stable request/digest idempotency and forced approval for all conversational subtasks.
2. **Memory snapshot race (#339):** snapshot retrieval currently precedes the later context guard. Introduce one owner-lifecycle snapshot API with consent/erasure generation and revalidation before model dispatch. Avoid nested acquisition of the same cross-process lifecycle lock and avoid holding SQLite write transactions across remote inference.
3. **Knowledge Core:** current `knowledge/__init__.py` is only a local indexing helper entry point; the inspected expected Knowledge Core service/API modules were not found at the queried paths. Reconcile #1603's migrations, schema, authorization, citations and storage against main before porting.
4. **Cloud inference:** queried mainline paths do not contain the proposed cloud-consent service modules. Keep cloud fallback disabled until #1610/#1611's trusted gateway/principal/policy dependencies and request-bound grants are cleanly integrated and tested.
5. **Erasure:** current main has the ledger and learning cleanup primitives, but the existence of a ledger does not prove a complete coordinator, provider revocation receipts, device/key deletion, exports/logs/backups cleanup or verified terminal completion.
6. **CI/CD:** require exact-head full quality, dependency/security, migration, packaged-install, Windows/Linux acceptance and release checks. Queued/pending/no-status results are not passes. Keep signed distribution and install/upgrade acceptance separate from unsigned developer bundles.
7. **AGI/ASI capability program:** implement and measure memory retrieval quality, consent-aware adaptation, reasoning/task success, planning reliability, tool correctness, calibrated uncertainty, creativity, latency/resource efficiency, robustness and human benefit. Benchmarks do not grant permissions. Conversation-based improvement means consented memory/preferences/evaluation—not silent foundation-model weight updates. No achieved AGI/ASI claim.

### Verification and mutation boundary

- The audit read current-main source files, PR metadata/diffs and the first two pages of branch search results. It did not inspect every repository branch or every open/closed PR; the branch inventory is larger than the sampled pages.
- No local checkout or test runner was available through this GitHub session. No tests were run.
- PRs #416, #417, #1513 and the reviewed integration PRs were not merged, closed, retargeted or rewritten. No branches were deleted.
- No new PR was created. This update is documentation-only; source integration remains gated on reproducible tests and exact-head CI.


## Branch divergence checkpoint — 28 December 2026 (page 3)

A fresh compare against canonical `main` confirms that the recently active legacy PR branches are not small deltas from today's tree. GitHub compare results:

| PR | Branch | Ahead | Behind | Status |
|---|---|---:|---:|---|
| #1429 | `feat/recurring-schedule-rules` | 71 | 2,235 | Diverged |
| #1614 | `dependabot/pip/openai-gte-3.76.0-and-lt-4.0` | 1 | 381 | Diverged |
| #1593 | `intelligence/evidence-catalog-clean` | 1,403 | 2,169 | Diverged |
| #1591 | `ops/production-release-gate-clean` | 1,374 | 2,169 | Diverged |
| #1595 | `learning/preference-feedback-clean` | 1,554 | 2,169 | Diverged |
| #1598 | `privacy/account-erasure-contract-clean` | 1,871 | 2,169 | Diverged |
| #1603 | `integration/knowledge-core-reconciled-dec19` | 1,668 | 2,169 | Diverged |
| #1611 | `integration/cloud-consent-provider-composition-dec19` | 1,893 | 2,169 | Diverged |
| #1599 | `privacy/owner-memory-erasure-clean` | 1,692 | 2,169 | Diverged |

The compare endpoint caps the returned per-file list for very large comparisons; counts are the authoritative metadata returned for these refs. In particular, #1593/#1591/#1595/#1598 already have important corresponding primitives on current main, so their high ahead counts are not evidence that the full feature is missing. Reconcile actual source contracts and tests, not branch commit counts.

The branch search has now been paged through the first 500 results. Later pages expose substantial additional desktop/onboarding/voice, local inference, worker lease, MCP/OAuth, memory backup, owner-scoped workflow, persistent agent/session/provider, and companion-runtime work, in addition to agent authorization, sandbox, device/inference, conversation, annotation and research branches. This remains a sampled/paginated inventory, not an assertion that every branch or every closed PR has been inspected. Continue remaining branch pages and group by capability/dependency before any migration decision.

**No branch was merged, rewritten, deleted or retargeted.** The purpose of this checkpoint is to prevent stale branch ancestry from contaminating the current mainline.


## Runtime follow-up: memory lock scope and inference recovery — 28 December 2026

### Newly confirmed memory/erasure lock-scope hazard (#339)

A line-level read of current `core/owner_memory_service.py`, `core/owner_erasure_fence.py` and `core/conversation_service.py` adds a second concern to the previously documented stale-snapshot race:

- `LazyOwnerMemoryContext.context_guard()` acquires the per-owner lifecycle file lock, then enters `OwnerErasureFence.owner_read_guard()`.
- `owner_read_guard()` opens SQLite and executes `BEGIN IMMEDIATE`, yielding while the guard remains active.
- `ConversationService._reply_unleased()` holds `context_guard()` around `agent_loop.run()`, which can perform remote model inference and tool rounds.
- The fence's own contract explicitly says not to hold its SQLite write guard around network calls or long-running jobs.

Therefore the current conversation path can retain a SQLite write transaction for the duration of model execution. This is a concrete lock-scope/code-path finding, not a reproduced deadlock or data-loss incident. A fix must separate short tombstone admission checks from the long-lived lifecycle/read lease, while ensuring tombstone creation and consent revocation still fence any not-yet-dispatched memory snapshot. Do not simply remove the erasure check or release all guards before dispatch. Required tests: deterministic pause between snapshot and provider dispatch; revoke/erase/re-enable; tombstone race; two concurrent owners; long provider call does not retain a SQLite write transaction; lock timeout/recovery; provider failure releases every lease. Never hold SQLite `BEGIN IMMEDIATE` across inference.

### Inference/device capability recovery (#559, PRs #534–#538)

Current main contains all six files named by issue #559:
- `core/device_pairing.py`
- `core/inference_jobs.py`
- `automation/local_inference_worker.py`
- `automation/remote_inference_client.py`
- `tests/test_local_inference_worker.py`
- `tests/test_remote_inference_client.py`

This confirms the original missing-import diagnosis is stale. The issue remains open for exact-main test evidence and end-to-end device/provider acceptance.

The old inference chain is not a clean mainline patch: PR #534–#537 are closed but their feature branches compare as 19–26 commits ahead and 2,991 behind current main; PR #538 is open and its branch compares 67 ahead / 2,991 behind. The compare file lists span conversations, runtime composition, device pairing, scheduler, durable task engine, memory and evaluation. Do not merge these branches wholesale or assume the closed PRs were integrated into main. Compare the current main implementations and tests against narrowly scoped protocol/security requirements before porting anything.

### Exact-main CI snapshot for latest docs commit

Latest documentation commit at this checkpoint: `a168c84b2e33c8295a7e228c9c3cf7179c94c157`. Its push workflow query returned 17 runs: 16 queued and 1 pending; combined status returned zero entries. This is not a passing CI result. No local checkout/test runner was available and no tests were executed in this session.


### #1599 memory-context candidate: snapshot plus renewable use lease (targeted review)

A direct read of PR #1599's head (`6c0f7b22d2768b03f08b3a98eefbfc5ec16a13df`) found a concrete candidate design for the current mainline memory issue:

- `OwnerMemoryContextAdapter.context_snapshot()` reads consent, matching entries and conflict metadata through one short coordinator operation.
- `context_use_scope()` obtains a renewable owner-bound distributed lease. The PR's `ConversationService` enters this scope before snapshot retrieval and retains it through provider execution; lease loss is folded into cancellation and checked before and after model execution.
- This avoids holding the current mainline SQLite `BEGIN IMMEDIATE` erasure read transaction across inference.

This is a design reference, not a port recommendation yet. PR #1599 is draft, based on `integration/approval-bound-sandbox-execution-foundation`, with 62 changed files and 323 commits; its PostgreSQL coordinator, migrations, pool lifecycle, runtime composition and recovery paths form a coherent dependency set. A partial copy of the adapter or context lease would create a false safety boundary.

Before a clean-main port, require deterministic tests for atomic snapshot/consent, drain-vs-lease acquisition, revoke/erase waiting for prior leases, cancellation on renewal failure, guaranteed release on all exception paths, no SQLite write transaction across inference, owner/generation token binding, coordinator outage/restart, expired/stale worker, drain timeout and Windows erasure behavior. Keep the PR draft until exact-head CI, schema/migration review and independent security review pass. Review comment added to #1599 (GitHub comment ID `8138541807`).

No source code was changed in this pass. This narrows the next source implementation to an explicit adapter contract and clean-base dependency plan rather than an untested guard rewrite.


### Fresh exact-main checkpoint — memory dispatch fence and branch reconciliation (28 December 2026)

Current audited main head: `45429f62ee3837a02adf65453b8a7207742d41aa`. The canonical `main.py` remains a 311-line lazy dispatcher; persistent chat/application composition stays in `core/yuki_application_runtime.py`.

**Confirmed memory lifecycle risks in current source:**

- `ConversationService.reply()` materializes `build_memory_context_system_text()` before entering `LazyOwnerMemoryContext.context_guard()`. The guard later checks only the current consent Boolean. A snapshot taken before consent revocation/erasure can therefore survive a revoke → erase → re-enable sequence and be admitted when the guard sees consent enabled again. This is a code-path race identified by inspection, not a reproduced exploit.
- `context_guard()` holds the owner lifecycle file lock and then `OwnerErasureFence.owner_read_guard()`. That guard runs SQLite `BEGIN IMMEDIATE` until exit. `ConversationService` holds it across `agent_loop.run()`, including remote inference/tool rounds, despite the fence contract explicitly prohibiting write-guard use around network calls or long jobs.
- Do not fix by merely moving `context_entries()` under the guard: that method reacquires the same lifecycle file lock. Do not remove the guard without replacing tombstone/admission fencing.

Safe target: short atomic memory snapshot with an opaque consent/erasure generation; revalidate that exact generation at provider dispatch; revoke/erase/re-enable invalidates old snapshots; a separate renewable owner context-use lease fences destructive lifecycle transitions without retaining SQLite write transactions across inference; lease loss cancels execution and prevents result persistence. Issue #339 now contains this fresh finding and deterministic acceptance requirements (comment `8138657330`).

**Fresh historical branch comparison:**

- #1513 / `integration/restore-bounded-agent-awareness`: only 2 commits ahead but 2,167 behind current main. All three implementation files (`automation/agent_execution_spec.py`, `core/awareness.py`, `core/proactive_awareness.py`) and their three corresponding test modules are already present on current main. The PR is superseded by mainline content; do not merge its divergent branch. A factual reconciliation comment was added (comment ID `8138667009`); PR state was left unchanged. Exact-main Actions remain queued/pending, so test success is not yet established.
- #1599 / `privacy/owner-memory-erasure-clean`: 1,692 ahead / 2,173 behind current main and 62 PR files; its PostgreSQL coordinator/security bootstrap must not be wholesale merged.
- #1600 / `privacy/oauth-local-erasure-adapters-clean`: targets an old integration base. Its two local `delete_owner()` adapters already have mainline equivalents per the existing account-erasure audit; the PR is not a reason to reintroduce duplicate code.
- #416/#417 remain stacked on old Phase 106/107 bases. Their guarded execution and conversation bridge designs remain useful references, but their own descriptions acknowledge missing shared outbox/transaction reconciliation; no wholesale merge.

The repository search currently returns 34 open issues and 100 open PR results in the latest query window. Branch enumeration is paginated; this checkpoint is not a claim that every branch or every PR has been individually audited.

**CI evidence:** the exact current main SHA returned zero push workflow runs and zero combined status entries at lookup time. No tests were executed locally. Do not interpret absence of checks as success. No PRs were created, merged or closed and no branches were rewritten.


### Device-agent credential custody — focused mainline review (28 December 2026)

Inspected current `core/device_agent_client.py` and `tests/test_device_agent_client.py`. The existing client already enforces HTTPS for non-loopback endpoints, uses Authorization headers, bounds request/response data, avoids exposing server response bodies in errors, and persists heartbeat sequence state with an inter-process lock and private-file checks.

The remaining gap is not device pairing API availability: it is client credential custody. The client entrypoint reads `YUKI_DEVICE_TOKEN` directly from the process environment and has no device-specific OS credential-store adapter or rotation/re-enrollment workflow. The repository declares optional `keyring` dependencies for web/production storage/desktop, but this client does not consume them. Environment injection is not equivalent to native credential custody. Do not add plaintext token files or silent fallback to config storage.

Safe implementation contract: injected credential-provider protocol; explicit Windows Credential Manager, macOS Keychain and Linux Secret Service/libsecret backends only when genuinely available; fail closed when secure custody is unavailable; environment override only as explicit headless/development mode; namespace by server origin/device identity; explicit rotation/re-enrollment/deletion; never log or persist bearer tokens in sequence/config state. Test locked/unavailable backends, origin mismatch, rotation, deletion, token redaction and packaged Windows/Linux behavior. Issue #566 has this focused finding and acceptance checklist (comment `8138685467`). No implementation or tests are claimed.

The desktop release issue #367 explicitly limits supported desktop platforms to Windows and Linux; macOS credential-backend research must not be mistaken for a macOS desktop support commitment. Native keychain support is relevant only if Yuki later defines a supported non-desktop client target.


## Fresh continuation checkpoint — device identity and agent branch review (28 December 2026)

**Canonical launcher and current composition rechecked:** `main.py` remains a small lazy dispatcher. `core/yuki_application_runtime.py` composes persistent chat, owner-scoped memory and Local Brain while keeping application tools deny-all. The ordinary chat path still has no explicit authenticated Brain handoff; this is a deliberate safety boundary, not proof that conversational task delegation is complete.

**Memory lifecycle implementation remains the highest-priority source blocker (#339):** current `core/conversation_service.py` builds the consented memory prompt before it enters the later `context_guard()`. The guard checks current consent but does not compare an immutable snapshot generation. In addition, the current guard nests the owner lifecycle file lock with `OwnerErasureFence.owner_read_guard()`, whose SQLite `BEGIN IMMEDIATE` transaction remains open while `agent_loop.run()` executes. Do not patch by deleting the guard, moving retrieval inside it (which would reacquire the same lifecycle lock), or retaining the SQLite transaction across inference. The implementation target remains a short atomic snapshot + opaque consent/erasure generation, exact generation revalidation immediately before provider dispatch, and a separately renewable owner context-use lease with cancellation/result-persistence fencing on lease loss. PR #1599 is still only a design reference: its 62-file/323-commit branch is deeply divergent and its coordinator, migrations, runtime and recovery contracts must be reviewed as one subsystem.

**Device identity candidate reviewed — PR #714 / `feat/device-ed25519-identity-registry`:**

- Current `main` already has owner-authenticated bearer pairing, persistent rate limits, heartbeat and revocation primitives. PR #714's branch is 14 commits ahead / 2,929 behind main; its isolated candidate adds `core/device_identity.py`, tests and documentation.
- The candidate adds owner/device-bound single-use Ed25519 proof-of-possession challenges, canonical domain-separated transcripts, public-key-only persistence, and atomic invalidation on bearer-device revocation. It is explicitly experimental and is not wired into the API/client.
- Its `owner_confirmed=True` parameter is a caller-supplied boolean and is not a sufficient production authorization proof. The PR also lacks native private-key custody, authenticated owner approval UI/API, rotation/recovery, request-signature verification, known-answer vectors and real-device interoperability.
- A focused review was added to issue #566 (comment `8138751867`). Recommended path: clean-base optional adapter, host-verified approval capability bound to owner/device/fingerprint/expiry, secure native key custody, then replay-safe request authentication and rotation/revocation tests. Keep bearer pairing as the active mechanism until the entire chain is validated. No PR/branch state changed.

**Agent branch sampling:** targeted comparisons show `feat/agent-capability-orchestrator` is 3 ahead / 2,922 behind; `feat/agent-lease-renewal-coordination` is 7 ahead / 3,043 behind; `feat/agent-runtime-security` is 28 ahead / 2,176 behind; and `feat/agent-workforce-registry` is 951 ahead / 2,888 behind. These are not safe wholesale merge candidates. Main already has `automation/agent_coordinator.py`, `automation/task_runtime.py`, `automation/workflow_store.py`, bounded plans and worker approval/session checks. Compare candidate contracts and tests individually; do not replace current approval/session or lease fencing with old branch APIs. The 100 specialist profiles remain routing entries, not 100 continuously executing autonomous agents.

**Validation and mutation boundary:** latest previously verified main commit before this documentation update was `8721b28be6760070ea0ed3d7442b79a92174bcf4`. Its push workflows were queued/pending when queried (17 runs: 15 queued, 2 pending); combined status returned no entries. No local test runner was available; no tests were executed and no passing CI is claimed. No PR was created, merged, closed, retargeted or rewritten; no branch was deleted or rewritten. This is a documentation reconciliation, not production-readiness certification.


## Exact-main memory lifecycle review — 28 December 2026

Fresh source inspection confirms the memory race and lock-scope issue described in issue #339 (new review comment `8138787597`).

- `core/conversation_service.py` calls `build_memory_context_system_text(memory, user_text)` before it persists the user message and before it enters `memory.context_guard()`. The builder independently reads `context_enabled`, `context_entries` and contradiction metadata. Later, the provider call is protected only by a fresh boolean `memory_enabled` check; no snapshot generation is carried or compared.
- `core/owner_memory_service.py` implements `LazyOwnerMemoryContext.context_guard()` by acquiring the owner's `.lifecycle` file lock and then `OwnerErasureFence.owner_read_guard()`. The lazy adapter's `context_entries()` and `contradiction_candidates()` independently acquire the same lifecycle file lock.
- `core/owner_erasure_fence.py` implements `owner_read_guard()` with SQLite `BEGIN IMMEDIATE` and yields while that transaction remains open. `ConversationService` holds the guard around synchronous `agent_loop.run()`, potentially spanning remote inference and tool rounds.

**Security consequence:** a prompt can contain a pre-erasure memory snapshot, then observe consent re-enabled at the later boolean guard. This stale-generation interleaving is inferred from source and requires deterministic reproduction tests; it is not reported as an observed production exploit.

**Safe fix contract:** atomically snapshot consent + retrieved entries + conflict metadata with an opaque monotonic owner generation; bind the generation to the prompt; revalidate it immediately before provider dispatch; and use a distinct renewable owner context-use lease to coordinate revoke/erase with long-running inference. Lease loss must cancel execution and prevent answer/result persistence. Do not move retrieval inside the current guard without eliminating nested lifecycle-lock acquisition; do not hold SQLite `BEGIN IMMEDIATE` over provider/network/tool execution. Conversation generation leases and memory context-use leases remain distinct.

**Deterministic acceptance suite:** revoke → erase → re-enable between snapshot and dispatch must reject the stale marker; concurrent toggles and restart must preserve generation monotonicity/fail closed; lease loss must cancel and block result persistence; owner isolation must hold; no nested lifecycle lock and no SQLite write transaction across inference.

PR #1599 was freshly compared at 1,692 commits ahead / 2,177 behind main, with a 62-file cross-cutting delta. Treat as design evidence only; no wholesale merge. No source code was changed in this checkpoint because this connector session cannot execute the required deterministic concurrency tests or full suite. Do not claim the fix is implemented.


## Fresh exact-main checkpoint — inference reservation cancellation reconciliation (28 December 2026)

**Canonical repository state:** default branch remains `main`; latest main commit observed is `13e0d1228d1ceb40a6cef7caa27ef61d3c49abdc`. The current `core/inference_jobs.py` blob is `02994e74ea6384c89e6f2522f6b794625f396389`.

### PR #1088 review — do not merge the historical stack wholesale

PR #1088 (`fix/inference-cancel-releases-reservation-20261121`) remains open/draft, with 229 commits and 12 changed files. It targets the historical `feat/inference-job-reservation-binding-20261121` base, not current `main`. Its head is `9eec350b48be4ea1797a8f28be7fb1f108b47c52`; GitHub reports mergeable, but that only describes its own base relationship and is not evidence of safe integration with current main.

A focused comparison of the PR's `core/inference_jobs.py` patch against current main shows that the mainline has already implemented a distinct durable terminal-release protocol:

- `cancel_job()` commits the terminal cancellation and encrypted reservation-release intent in the same pairing/jobs SQLite transaction through `_enqueue_terminal_reservation_release()`.
- `reconcile_pending_reservation_releases()` processes bounded pending release operations and validates owner, device, job/task, reservation ID, fencing token and terminal job state before acknowledging the ledger release.
- The current tests include atomic journaling for a known reservation, idempotent reconciliation, ledger identity mismatch rejection, unresolved reservation outcome fail-closed behavior, cancellation/completion race, and cancellation/lease-renewal race.

The PR's branch describes a broader alternative saga covering reservation binding, completion, cancellation, device revocation, lease renewal, expiry recovery and startup/poll reconciliation. Its API names and journal schema differ from current main (`operation_type`/completion-result journal versus main's `operation_kind`/encrypted terminal-release journal). Copying only the PR's cancellation or journal methods would create competing protocols. The correct next step is a test-by-test contract comparison of the remaining reservation bind/complete/revoke/expiry paths, then narrow clean-main fixes only where a current-main regression is demonstrated. Keep PR #1088 draft; do not merge its 229-commit historical stack based solely on GitHub's mergeable flag.

### Exact-head CI snapshot

For `13e0d1228d1ceb40a6cef7caa27ef61d3c49abdc`, the push workflow query returned 17 runs (15 queued and 2 pending in the observed snapshot); combined commit status returned no entries. This is not a passing CI result. No local checkout/test runner was available in this session and no tests were executed. No source code was changed by this checkpoint.

**Mutation boundary:** no PR created, merged, closed, retargeted or rewritten; no branch rewritten or deleted. Continue prioritizing issue #339's memory snapshot/lease lifecycle and exact-main CI before any release claim.


## Fresh exact-main checkpoint — memory context admission and lease design (28 December 2026)

### Current mainline source contract

The current `core/conversation_service.py` blob is `a2713d9ec3b7f073a2ccae2eea449eef5030a290`; `core/owner_memory_service.py` is `fce8fa6024d89c2375444e4c465b637e26992801`; and `core/owner_erasure_fence.py` is `c2e26fb7ae9327b6123767e49b906fba15e91f34`.

Exact source inspection confirms the issue #339 risk path:

1. `ConversationService._reply_unleased()` calls `build_memory_context_system_text(memory, user_text)` before it enters `memory.context_guard()`.
2. The shared builder independently reads `context_enabled`, `context_entries()` and contradiction metadata. The owner adapter's individual calls each take their own lifecycle/owner read locks; they do not form one atomic snapshot.
3. Later, `context_guard()` acquires the owner `.lifecycle` file lock and then `OwnerErasureFence.owner_read_guard()`. It yields the *current consent boolean*, not a generation token bound to the already-retrieved prompt snapshot.
4. `owner_read_guard()` starts SQLite `BEGIN IMMEDIATE` and holds the write transaction until the context manager exits. The conversation guard surrounds synchronous `agent_loop.run()`, so this transaction can remain open across remote inference and tool rounds.

The stale-snapshot interleaving is a source-level race hypothesis, not a reproduced exploit: snapshot generation G is retrieved; consent is revoked and memory erased; consent is re-enabled at generation G+1; the older turn enters the guard and observes only `enabled=True`, while retaining the G prompt. Separately, long inference under `BEGIN IMMEDIATE` can block unrelated erasure-fence writers.

### PR #1599 — useful architecture, not a safe cherry-pick

A fresh patch review confirms PR #1599 proposes a coherent direction: one `context_snapshot()` reads consent, retrieved entries and conflict metadata under a single short operation fence; a separate renewable `context_use_scope()` holds a context-use lease during downstream model use; consent transitions close admission and drain prior-generation scopes before persistence/reopening; and conversation execution checks lease loss before dispatch and persistence. This is materially closer to the needed contract than the current-main boolean guard.

However, PR #1599 is a 62-file cross-cutting draft against a historical non-main base, not an isolated memory fix. It introduces a new operation-coordinator abstraction, context transition/drain APIs, PostgreSQL consent/gate coordination, worker/runtime changes, storage routing/health composition, audit and erasure behavior, and broad API/test changes. The patch itself labels the owner-fence verifier transitional and distinguishes local open-store tracking from a distributed fence. Those components require their own security and failure-mode review; the design must not be treated as production-ready merely because the patch exists.

### Required clean-main implementation contract

- Replace separate builder reads with one immutable owner memory snapshot: `enabled`, bounded entries, conflict metadata, and opaque monotonic generation / admission epoch. No raw owner identity or secret lease token in prompt/log output.
- Bind that exact snapshot generation to a renewable owner context-use lease. Acquire atomically against the generation; revocation, erasure, and re-enable must advance the epoch and drain or invalidate all older-generation uses.
- Keep database transactions short. Never hold SQLite `BEGIN IMMEDIATE`, a filesystem lifecycle lock, or another write lock over provider/network inference.
- Revalidate generation and lease immediately before provider dispatch and before persisting assistant output. Lease renewal failure, generation mismatch, tombstone, or owner mismatch cancels execution and prevents answer/result persistence. Propagate cancellation into streaming/provider calls where supported.
- Make transition recovery fail closed after process death, timeout, database failure, or uncertain consent persistence. Reopening admission must be an explicit reconciled transition, not inferred from a boolean.
- Preserve the existing conversation generation lease as a separate concurrency control; do not conflate it with memory-context admission.

### Deterministic acceptance tests before source merge

1. Retrieve a unique marker at generation G; revoke, erase, and re-enable to G+1 before dispatch; assert the old marker never reaches the provider.
2. Race snapshot acquisition against revocation repeatedly; every result must be either a valid G lease that revocation drains or a denied/stale snapshot—never an unleased stale prompt.
3. Revoke during active inference; assert the selected policy (drain or cancel) is enforced, no G+1 dispatch uses G context, and no forbidden result is persisted.
4. Simulate lease renewal loss, provider cancellation, process restart, coordinator/database failure, timeout, and consent write failure; all paths must fail closed and release/reconcile leases.
5. Prove no SQLite write transaction or owner lifecycle file lock is held during provider/network calls; include a second-owner concurrency test to rule out global blocking.
6. Verify owner A cannot retrieve or use owner B's snapshot, generation, lease, conflicts, or tombstone state.
7. Verify idempotent transition replay, concurrent enable/disable ordering, monotonic epochs across restart, and no nested acquisition of the same lifecycle lock.

**Decision:** use PR #1599 as a design/reference source for a narrowly scoped, clean-main implementation; do not merge or cherry-pick the historical stack. No source patch is made in this checkpoint because this environment cannot execute the required concurrency, crash-recovery and full regression tests. Issue #339 remains the tracked implementation blocker; no completion claim is made.


## PR #1599 renewable context-use scope review — 2026-12-28

A fresh source-level comparison was performed against canonical `main` and the `privacy/owner-memory-erasure-clean` branch. This is an implementation review, not a merge or runtime test result.

- Current `main` still calls `build_memory_context_system_text(memory, user_text)` before entering `memory.context_guard()` in `core/conversation_service.py`. The memory builder independently reads consent, entries, and contradiction metadata. This preserves the stale-snapshot/re-enable race described above.
- The PR branch adds `OwnerMemoryContextAdapter.context_snapshot()`. Its implementation reads consent, matching entries, and conflict metadata inside one short owner-operation lease/protected operation. The branch's `core/memory_context.py` consumes that snapshot as a single result rather than independently reading those three values.
- The PR branch adds `context_use_scope()`: it acquires a durable context lease in a short PostgreSQL transaction, renews it using separate short transactions, signals renewal failure, and releases it after the model-use scope. The coordinator does not hold a PostgreSQL transaction open across model inference. The conversation integration enters this scope before snapshot construction, passes lease loss into cancellation, checks loss after inference, and refuses to persist a result after observed lease loss.
- The coordinator's context gate closes new admissions and drains leases before consent transition. Renewal is allowed for an already admitted lease while the gate is draining, so the transition waits for active use rather than silently invalidating an in-flight request.
- **Important unresolved boundary:** lease expiry alone cannot prove a partitioned or stalled worker has stopped using a prompt already received. The PR's own lifecycle notes identify the need for downstream generation enforcement. A production implementation must bound provider-call duration, propagate cancellation, fence every subsequent provider/tool dispatch and final persistence against the admitted generation, and test a worker that loses coordinator connectivity while inference continues. Do not claim instantaneous revocation from lease expiry alone.
- The branch's own lifecycle document still records gaps in strict production authorization/audit composition, controlled restart recovery, multi-system erasure, API disconnect/stream cancellation verification, and real PostgreSQL process/failover testing. Its source and test files are useful references, not evidence that those deployment paths are production-ready.
- Branch comparison against current `main` is highly divergent (1,692 commits ahead / 2,180 behind); it is not a safe wholesale merge or cherry-pick base. Relevant inspected blobs: coordinator `be99d31f00ae53faf8e5262302af4a70352c7526`, owner-memory service `b5f9df856febedb674ed57a2f94f1056a4084f13`, conversation service `6ce1c429aaffb81596c4929fcb03582742e4c134`, memory-context builder `6fa60809abc30f57dfcbda689d0841b5d46a5905`, and operation-fencing tests `6758eb56fed72d76989df059dcc2d53189311fdd`.

**Decision:** preserve the clean-main approach: port the snapshot/lease contract and focused tests only after a clean-base implementation can be run against deterministic race, lease-loss, process-restart, PostgreSQL, provider-cancellation, and owner-isolation tests. Do not adopt the branch's full history. No PR was created, merged, closed, retargeted, or rewritten; no branch was deleted.


## Inference backlog reconciliation — 2026-12-28

A fresh clean-main check reconciled the open issue titled **“fix(ci): restore missing inference modules required by checked-in tests”** with the current repository state:

- `core/device_pairing.py`, `automation/local_inference_worker.py`, `automation/remote_inference_client.py`, `tests/test_local_inference_worker.py`, and `tests/test_remote_inference_client.py` are all present on `main`.
- The issue body itself records a later audit in which these modules and tests had already been restored. Treat the original “missing module” diagnosis as stale; do not re-add duplicate modules or remove the tests. The issue still needs exact-head CI confirmation before it can be considered resolved.
- The old `feat/local-inference-worker-v2` branch adds an `InferenceWorkerSupervisor` and focused tests, but current `main` already contains `automation/inference_worker_supervisor.py` and its richer authenticated-worker implementation. The mainline supervisor validates numeric bounds including non-finite values, serializes `run_once`, and is explicitly host-lifecycle managed. Do not overwrite it with the older seven-commit branch; compare any genuinely unique tests only.
- The broader reservation-cancellation branch is 289 commits ahead and 2,288 behind current main, with broad changes across inference jobs, API runtime, device pairing and reservation persistence. The smaller reservation-binding branch is also divergent. Neither is safe to merge wholesale. Recover only after a clean-base diff and crash-window tests against current stores.
- The old authenticated inference API branch is 18 commits ahead and 2,980 behind. Remote transport/firewall branch is 289 ahead and 2,927 behind. Their security boundaries and API contracts require selective review, not a bulk merge.

**Disposition:** the module-presence issue is no longer a valid reason to recreate files; exact-head cross-platform CI remains unverified. Preserve current mainline worker supervisor and inference lease fencing. No issue was closed and no PR/branch mutation was performed as part of this reconciliation.

## Canonical-main integration audit — 2026-12-28 (follow-up)

Audit base: `89addf87ffbec12b0f5d0cbf208b1cb17ed53558`. This entry records verified source/PR comparisons; it does not assert that the repository is production-ready.

### Runtime identity and approval composition

- `core/yuki_application_runtime.py::build_yuki_application_runtime()` constructs the Brain runtime before calling `load_or_create_local_owner_id(workspace)`.
- `core/local_brain_application_runtime.py::build_local_brain_application_runtime()` does not accept or forward `owner_actor_id` or `approval_session_id` to the worker factory.
- `automation/local_worker_runtime.py::build_local_worker_runtime()` already supports both trusted host inputs, but defaults to `LOCAL_OPERATOR_ACTOR` and generates a new approval session when none is supplied.
- `core/brain_runtime.py` submits plans under the worker runtime's actor identity. Consequently, persistent conversation owner identity and Brain worker identity are not currently composed from one trusted host session.
- Corrective contract: resolve the authenticated owner and create a host-controlled approval session before Brain construction; propagate them through typed factory parameters; never derive either from model output, prompt text, workspace config or untrusted request fields. The local owner UUID is an identifier, not an authentication credential. Hosted/API composition must use an authenticated principal.
- Do not connect ordinary chat to `BrainRuntime.create_plan()` directly. A future handoff requires durable request identity, conversation/owner binding, canonical task digest, one-time approval, replay protection, crash recovery and authorization checks at each side-effect boundary. Keep the current deny-all chat tool default until this contract exists.

### Historical PR reconciliation

- PR #1499's specialist intent-routing patch is already represented in current `automation/specialist_catalog.py`: `SpecialistIntentPlanner` and ordered intent rules are present, with current-main tests. Do not copy its branch over main.
- PR #1611's cloud-consent changes have already been selectively integrated into the current provider/application composition. Its comparison against current main is extremely divergent (1,893 commits ahead and 2,185 behind in the inspected comparison); no wholesale merge is justified.
- PRs #1598 and #1599 remain large historical erasure/security candidates. Their concepts and tests must be reconciled individually against current owner-erasure, memory-consent and artifact-registry contracts; no blanket merge or branch rewrite.
- PRs #1480 and #1491 overlap the current dedicated Brain and local application runtime implementations. Inspect only unique residual behavior, not their historical compositions.
- Branch/PR search results are paginated/capped. This is a targeted audit, not an exhaustive review of every remote ref.

### Open production blockers revalidated

- Issue #339: the current conversation path can materialize memory before the later consent guard, creating a consent-generation/snapshot race. The guard also spans provider inference/tool rounds while holding the owner lifecycle lock and SQLite `BEGIN IMMEDIATE`. Do not remove the guard without replacing it with a bounded generation-bound snapshot/lease, cancellation and pre-dispatch/pre-persistence validation. Add deterministic revoke/re-enable, erasure-during-inference, hung-provider, lease-expiry, late-result, renewal-failure and cross-owner tests.
- Issue #576: exact reservation-generation worker fencing is present, but the owner-authorized queued-job reserve/bind admission saga remains missing. Preserve fail-closed HTTP 503 admission until durable intent, idempotent provider outcome recording, exact reservation binding and crash recovery are implemented.
- Issue #562: the narrow isolated Ollama executor is not a general specialist worker process boundary. The specialist manager still needs a spawn-safe child bootstrap, authenticated IPC, parent-owned task/lease broker, OS-enforced resource limits and real cross-platform process tests.
- Issue #345: durable task idempotency/lease foundations are present, but skill execution remains in-process; do not enable general autonomous side-effecting execution before isolated execution, actor-attributed audit and independent security review.

### Intelligence capability direction

The current `docs/INTELLIGENCE_AND_AGI_ROADMAP.md` already defines measurable capability dimensions and a staged delivery sequence. Continue implementing consented preference learning, verified task-outcome feedback, owner-isolated memory, evidence-grounded planning, specialist routing, calibrated decisions, creativity evaluation and performance benchmarks. Everyday conversation can improve personalization through retrieval and versioned preference/feedback systems; it does not imply automatic foundation-model weight training. Treat AGI/ASI as evaluated capability targets, not claims or permission to bypass safety controls. Introduce CUDA, Triton, Rust, JAX, C++, Mojo/MAX or TypeScript only when profiling and product requirements justify them.

### Verification and repository actions

- Exact-head workflow snapshot for the audit base: 17 push runs observed; 12 queued, 5 pending, 0 completed. Combined status returned no entries. No passing CI claim is made.
- This entry is documentation-only. No runtime source was changed, no tests were executed, and no PR was created, merged, closed, retargeted or rewritten. No branch was deleted.
- Keep `main.py` as the lazy entry-point/dispatcher; keep implementation in modular packages and compose supported services through the application runtime.

## Follow-up historical capability reconciliation — 2026-12-28

This pass reviewed additional open historical PRs against the current canonical source. These are selective recovery decisions, not a claim that every remote branch has been exhaustively inspected.

### PR #1429 — timezone-aware recurring automation

- The recurrence calculation capability is already on `main`; the current `automation/recurrence.py` matches the historical deterministic rule module.
- Current main has the owner-scoped `automation/recurring_automation_store.py`, authenticated `api/recurring_automation.py`, and `automation/recurring_dispatcher.py` integrated with the shared `OwnerErasureFence` and `WorkflowRunStore`.
- The historical PR adds a parallel `RecurringJobStore` schema, API and scheduler service. Its dispatcher does not carry the schedule owner into workflow creation or share the current erasure-fence contract. The branch is divergent and GitHub reports it non-mergeable.
- Historical PR-head CI also had a dedicated recurrence suite pass but the quality gate failed during test collection due to imports absent on that old branch. That is not evidence about current-main CI.
- Decision: preserve the stronger current-main owner-scoped implementation. Do not merge the historical store/API/dispatcher. If scheduler hosting is still missing, implement a narrow host-owned scheduler adapter over the current store and dispatcher with trusted owner enumeration, owner/session/erasure revalidation, idempotent enqueue, health and graceful shutdown.

### PR #1492 — 100 specialist profiles

- Verified current `automation/specialist_catalog.py` contains 100 profile tuples across the four execution families. Current tests cover the catalog and intent routing; current CLI exposes catalog inspection.
- The profiles are bounded task-routing definitions, not 100 always-running model instances. They share a limited number of execution families and existing approval/concurrency controls.
- Decision: capability already recovered on main. Do not duplicate the catalog or replace current worker activation/provider-health composition with the older branch.

### PR #1545 — POSIX specialist worker fleet

- The historical branch adds a readiness handshake and real POSIX fork adapter, but the adapter requires a single-threaded main-thread bootstrap and forks live runtime/worker callables.
- That is not a portable solution for threaded API/desktop hosts or Windows, and the branch does not itself prove OS-enforced resource limits, filesystem isolation, secret isolation or parent-owned authorization/lease brokering.
- Current main already has bounded worker launch descriptors, authenticated/replay-fenced IPC primitives and a host-injected process manager, but the spawn-safe child bootstrap and parent-owned operation broker remain integration work.
- Decision: do not merge the fork-based branch. Build and test an allowlisted `spawn` child bootstrap that reconstructs dependencies in the child; keep database, task, lease, approval and result authority in the parent broker. Require process-level tests on supported platforms and OS resource/security enforcement before enabling specialist process deployment.

### PR #1614 — OpenAI SDK major-version dependency update

- The PR changes optional image/vision manifests from `openai>=1.68,<3.0` to `openai>=3.76.0,<4.0`. This is a major SDK compatibility change, not a routine patch update.
- Existing PR discussion records exact-head quality-gate failures and a branch substantially behind/diverged from current main. The manifest audit alone does not validate the image/vision adapters against SDK 3.x.
- Decision: do not merge. Require a current-base dependency update, supported-Python/platform matrix, and focused image, vision, provider, streaming and tool-call compatibility tests before reconsideration.

### Current-main entry point and verification

- `main.py` remains a 64-line lazy dispatcher. Keep it as the single launcher; do not move domain implementations into it.
- The 17 workflow runs queried for the audit base are not evidence of a completed green run; this pass did not execute local tests.
- No source code was changed in this follow-up. No PR was created, merged, closed, retargeted or rewritten, and no branch was deleted.


## Follow-up branch and learning reconciliation — 2026-12-28

This pass compared selected long-lived branches against canonical `main`, inspected the current learning implementation, and rechecked the push workflows for the current audit commit. It is a targeted reconciliation, not an exhaustive review of every remote branch or open PR.

### Learning outcome integration — already represented on main

- Current `main` contains `learning/experience_store.py`, `learning/service.py`, and `tests/test_task_runtime_learning.py`.
- `ExperienceStore` records bounded structured task outcomes rather than conversation transcripts. It validates schema, consent metadata, timestamps, duplicate source-event identifiers, secrets, and local file boundaries.
- `OwnerLearningService` scopes experience, preference and improvement-proposal stores by owner and integrates the shared erasure fence. `TaskRuntime` resolves learning attribution from the persisted task owner rather than the worker identity; focused tests cover this distinction and disabled local-learning consent.
- The branch `learning/task-outcome-integration-v1` is only 9 commits ahead but 2,256 behind current `main`. Its core experience-store and task-runtime learning capability is already represented in mainline. Do not merge its historical branch. Compare any unique test coverage individually.
- This is structured, consented personalization and strategy feedback, not automatic foundation-model weight training. Keep model-training consent separate from local learning and do not describe recorded outcomes as a training corpus.

### Historical branch comparisons

- `feat/approval-broker-worker-integration`: 115 commits ahead / 3,007 behind, diverged. It contains potentially relevant approval credential broker, authenticated task service and inference worker concepts, but the branch is not a safe merge base. Recover only narrowly scoped contracts after comparing against current worker IPC, task authorization, replay fencing and owner identity.
- `feat/host-worker-process-manager`: 356 ahead / 2,253 behind, diverged, with a broad API, scheduler, worker and recurring-automation rewrite. Do not merge wholesale. Current main already has newer owner-scoped stores and worker primitives; selectively inspect unique process lifecycle tests and spawn-safe bootstrap behavior.
- `brain/idempotent-plan-submission`: 107 ahead / 2,187 behind, diverged. Its historical `main.py` expansion and application composition are superseded by the current lazy dispatcher and shared application runtime. Do not restore the monolithic entry point. The remaining owner/session and durable handoff gap is tracked in the canonical-main integration audit above.

### Current workflow observation

- A fresh query of the 17 push workflow runs associated with `7be538237e7d9b1fa51e77ee73c7e6b6af0179ad` still returned queued or pending states, with no completed conclusions at the time of this check. This is not a green CI result; no local test runner was available in this pass.
- The latest repository search returned 100 open PR results (the query limit) and 34 open issues. Branch searches also returned paginated results. These are bounded observations, not exhaustive counts of all repository work.
- No PR was created, merged, closed, retargeted or rewritten; no branch was deleted or rewritten. This update is documentation-only and records no runtime implementation completion.


## Owner-to-Brain identity handoff audit — 2026-12-28

A focused source-and-test review revalidated the remaining integration gap in the current application composition. This entry records the concrete call chain so the implementation can be completed against explicit identity and approval contracts rather than passing an owner identifier as if it were authentication.

- `core/yuki_application_runtime.py`: `build_yuki_application_runtime()` currently constructs `brain_runtime_factory(...)` before calling `load_or_create_local_owner_id(workspace)`. The persistent local owner ID is then passed to memory and conversation composition, but not to the Brain/worker factory.
- `core/local_brain_application_runtime.py`: `build_local_brain_application_runtime()` accepts cloud authorization context and an erasure fence, but does not accept or forward a trusted local owner principal or approval-session credential to `build_local_worker_runtime()`.
- `automation/local_worker_runtime.py`: the worker factory supports `owner_actor_id` and `approval_session_id`, but defaults to the shared `local-operator` actor and generates a fresh random approval session when omitted. Its own docstring correctly requires these values to come from a trusted host session, never prompts, request bodies or workspace configuration.
- `core/brain_runtime.py`: plan creation is attributed to the worker runtime's configured operator actor. It does not currently provide a conversation-bound durable request handoff, replay fence or explicit per-subtask approval contract.
- `tests/test_yuki_application_runtime.py` and `tests/test_local_brain_application_runtime.py`: composition fixtures currently use a fixed `local-operator` actor and do not assert trusted owner/session propagation. Add regression coverage for the host-authenticated principal, approval-session lifetime, owner isolation, startup rollback and rejection of untrusted identity inputs before enabling conversational Brain dispatch.


### Fresh authentication lifecycle detail — 2026-12-28

The current worker approval session is hashed at construction and checked against an in-process digest; logout or account-session revocation does not invalidate it. The built-in auth service on main can resolve opaque bearer sessions, revalidate persisted session hashes, serialize task-approval checks against revocation, and record revocation events in a durable outbox. The safe implementation must pass a typed host-owned session adapter into the worker runtime and consult the live authentication/revocation boundary at privileged execution, without exposing bearer tokens to model context or task payloads.

Current application composition starts the Brain before loading the local conversation owner scope; the local Brain builder accepts no host-session parameter and does not forward one to the worker factory. Existing composition tests cover lifecycle and cloud-principal forwarding but not local login/logout, expiry/revocation during execution, owner mismatch, replay or conversation-to-task handoff. Do not patch only the call order or pass the persisted owner UUID as authentication. Add the typed contract, host lifecycle and regression tests together, then run the supported CI matrix before enabling task execution from chat.

### Required implementation boundary

1. Resolve the owner identity before constructing dependent services, but do not treat the persistent owner UUID as proof of authentication.
2. Obtain a typed, host-authenticated local principal and approval session from a trusted desktop/CLI host boundary. Hosted/API paths must use the authenticated request principal. Never accept actor/session identity from model output, prompt text, ordinary request bodies or workspace configuration.
3. Propagate that trusted context through the application and Brain factories into the worker runtime; remove the shared-operator fallback from production application composition while preserving any explicitly isolated test fixtures.
4. Before connecting a conversation to plan creation, add a durable idempotent handoff bound to owner, conversation, request ID, exact task digest and approval-session generation, with replay protection and crash recovery. Side-effecting subtasks require separate explicit one-time approval; task execution and deployment remain distinct approvals.
5. Keep conversational tool dispatch deny-all until the handoff and authorization tests pass. A UUID reorder alone is not a security fix.

### Related historical PR review

- PR #1498 remains an open draft with 953 commits and 301 changed files. Its broad historical composition is not a safe substitute for the narrow owner/session handoff above; current-main source already contains the shared runtime, but the trusted context is not propagated.
- PR #1599 remains an open draft and GitHub reports it non-mergeable. Its PostgreSQL owner-operation and memory-erasure work needs contract-by-contract comparison with current SQLite/local owner services, consent-generation semantics and deployment configuration. Do not bulk-merge the divergent security rewrite.
- The repository search returned the first 100 open PRs and branch search returned a paginated first page; the wider backlog still requires pagination and targeted review. No claim of exhaustive review is made.

### Verification and next gate

- Current-main source and focused composition tests were inspected through GitHub. Tests were not executed locally in this environment.
- The 17 push workflow runs associated with commit `5d8b678aaaffea772c118c3899b37a61d8ae88c1` were queued at the time of this audit; no completed passing result is claimed.
- No source code was changed in this pass. Do not enable conversational Brain execution until the trusted principal/session handoff, durable request binding and regression tests are implemented and verified on the exact main commit.


## Exact-head specialist, desktop and Knowledge Core PR recheck — 2026-12-28

This review fetched the current PR metadata, recent discussion and exact-head GitHub Actions runs for selected open capability branches. A green subset of jobs or GitHub's `mergeable` flag is not treated as release approval. The review is targeted, not exhaustive.

### PR #1583 — approved specialist activation

- Exact head checked: `0f5a44a44c888deb6dd774cc75b16b6354072eac`; 18 workflow runs, with failures in authentication, worker recovery, quality gates, read-tool integration, coordinator, workspace changes, unified task runtime, specialist handler worker, event inbox and hosted control plane.
- Current main already composes `build_hosted_specialist_runtime()` into `build_local_brain_application_runtime()`, passing the shared activation registry, agent-health store and provider-health store to local workers. The worker validates and installs the activation registry; tests cover shared stores and inactive-by-default behavior.
- Decision: capability is already reconciled on main. Do not merge the stale five-file integration patch or its divergent base.

### PR #1581 — bounded specialist results

- Exact head checked: `6bf67ffa6463968b795d33d2acc4407d2870d54d`; bounded-result validation passes, but the exact-head run also fails the quality gate and multiple worker, coordinator, task-runtime, authentication and workspace integration workflows.
- Current main's `automation.agent_coordinator` already uses enabled registered specialists, explicit capability/permission allowlists, dependency-state checks and bounded dependency output with an untrusted-data boundary. The legacy `core.agent_orchestration` implementation is not a safe replacement.
- Decision: preserve the current coordinator; inspect only any uniquely additive result-validation tests against current contracts. No wholesale merge.

### PR #1592 — trusted skill approval and improvement governance

- Exact head checked: `612eab3d7d297c0eda30ecbac1d5dce1e7ce62fb`; 27 workflow runs. Skill proposal safety, approved activation, owner memory security, specialist manifest catalog and several other focused suites pass, but authentication, task runtime, durable workflow store, event inbox, coordinator, handler worker, retries, recovery and quality gates fail.
- Current main already captures the exact trusted built-in instances in `ApprovedSkillRuntime`, checks object identity, applies risk-based one-shot approvals and rejects replacement instances. The proposed constructor keyword wiring is incompatible with current main and must not be copied.
- The separate human-reviewed skill-improvement proposal/evidence/artifact lifecycle remains a selective-recovery candidate; it must be integrated against current authenticated owner, durable audit and approval contracts, not the stale API/launcher stack.
- Decision: no wholesale merge. Treat the trusted built-in dispatch behavior as already present on main; validate any unique proposal-governance modules independently.

### PR #1580 — desktop specialist worker

- Exact head checked: `13b83cdc57ba06b74c78c390b9d4a71dcaae6871`; 21 workflow runs. Several basic storage/workflow checks pass, but specialist activation, process manager, retries, unified task runtime, quality gate, worker recovery, workspace changes, authentication, coordinator, handler worker and read-tool workflows fail.
- Current-main review also found provider lifecycle mismatch, missing worker authorization composition, disconnected duplicate manifest/activation stores, absent lifecycle ownership/close behavior, and insufficient owner binding for worker reads and mutations.
- Decision: do not merge the desktop worker branch. Reconstruct a narrow desktop integration over the actual mainline provider owner, task authorizer, canonical governance stores, authenticated owner context and lifecycle. Keep execution explicit and user-triggered.

### PR #1603 — Knowledge Core reconciliation

- Exact head checked: `824675ac4749fa85675ddf693b81d3512930ab3e`; 26 workflow runs. Specialist manifest, activation, task runtime, coordinator, worker recovery, authentication, consent-aware learning and several focused checks pass. Hosted control plane, authentication abuse regressions, durable event inbox, inference payload encryption, canonical launcher composition and overall quality gate fail.
- The PR is based on the approval-bound sandbox integration branch, not canonical main, and contains 32 files. GitHub's mergeable flag does not establish base compatibility or production readiness.
- Decision: retain as a candidate for file-by-file comparison. Do not merge until its migration lineage, storage contracts, authenticated API, launcher dependencies and failing exact-head workflows are reconciled against current main.

### PR #1585 — approval-bound sandbox foundation

- The selected PR is a large historical integration (1,019 commits and 299 changed files). Its exact-task digest, one-shot approval and isolated execution ideas are relevant, but the branch is not an acceptable bulk-merge unit. Keep sandbox execution disabled until current-main runtime, immutable image policy, OS isolation, audit and exact-head security acceptance are independently verified.

### Branch inventory and capability measurement

- Branch search was paginated through the first 200 names; additional pages remain. This does not enumerate or validate every remote branch.
- `docs/INTELLIGENCE_AND_AGI_ROADMAP.md` already defines model-independent architecture principles, consented learning, a capability scorecard and a staged delivery sequence. Its explicit non-claim boundary remains correct: no persona prompt, agent count, memory store or speedup proves AGI/ASI.
- Keep the capability scorecard tied to versioned benchmarks: reasoning/calibration, learning transfer, memory retrieval and deletion, p50/p95 performance, decision quality, verified problem-solving, creativity and measurable human benefit. Benchmark improvements must never grant permissions or autonomy.

### Verification and repository actions

- All workflow results above belong to the exact PR head SHAs stated in this section; they are not current-main CI results.
- No local tests were executed in this environment. No source changes were made by this audit.
- No PR was created, merged, closed, retargeted or rewritten. No branch was deleted or rewritten.



## Application-to-Brain launch and identity boundary recheck — 2026-12-28

A fresh source review traced the actual terminal and chat entry points on canonical main rather than treating the application factories as proof that all surfaces share one authorization context.

### Verified composition

- `main.py` remains a lightweight lazy dispatcher. `python main.py chat` enters `run_local_chat()`; the default/standby terminal enters `integrated_terminal.main()`. Keep the launcher as a dispatcher, not a monolithic application.
- `integrated_terminal._build_terminal_brain_components()` builds one `YukiApplicationRuntime` and borrows its provider, workers and `BrainRuntime`; it does not create a second provider/worker lifecycle.
- The terminal exposes `/brain plan` and `/brain status`. Planning persists bounded specialist subtasks through `BrainRuntime.create_plan()`; the terminal explicitly reports that required approvals and execution remain in the supervised dashboard.
- Ordinary conversation continues to call the conversation service with `tools=[]`. Do not connect ordinary chat turns directly to `BrainRuntime.create_plan()` or specialist dispatch.
- `build_local_worker_runtime()` currently defaults to the process-local `local-operator` actor and creates a fresh random approval-session token when no session is supplied. Its factory documentation correctly requires host-supplied actor/session values to originate from a trusted host session for desktop/API use.
- `load_or_create_local_owner_id()` explicitly documents its persistent UUID-like value as a non-secret local ownership identifier, not an authentication credential. It must not be reused as proof of an authenticated human principal.

### Remaining integration boundary

- `build_yuki_application_runtime()` constructs the Brain runtime before loading the persistent local conversation owner ID, and it does not pass a trusted local host principal or approval-session object into the Brain factory.
- `build_local_brain_application_runtime()` does not accept or forward a typed host principal/session to `build_local_worker_runtime()`; the worker therefore uses its local-process defaults in the current local composition.
- This does not justify replacing the worker actor with the local owner ID. The owner ID is not authentication. A proper bridge needs a host-created, typed local principal/session (and a separate authenticated principal for hosted requests), explicit session lifetime/revocation, exact-task approval binding, and durable request handoff/replay protection before conversational Brain execution is considered.
- Keep chat tools deny-all and specialist execution behind the supervised approval boundary until the bridge and its regression tests exist. Local terminal trust and hosted/API authentication must remain distinct trust models.

### Validation and branch inventory

- Current main source and composition tests were fetched from GitHub; tests were not executed locally in this environment.
- The push workflow snapshot for main commit `d81b436baee10bf57214b4c3fdcdb07ce1c50ae2` still showed 17 runs queued or pending when rechecked. No passing result is claimed.
- Branch search has now been paginated through the first 400 branch names; a continuation cursor remains, so the branch inventory is still incomplete.
- No source code was changed in this pass. No PR was created, merged, closed, retargeted or rewritten. No branch was deleted or rewritten.



## Focused PR validation refresh — 2026-12-28

A further exact-head review checked the current shared-runtime, launcher, memory, execution-contract, learning and intelligence-assessment candidates. These are targeted findings, not a complete review of all open PRs.

### PR #1498 — shared local Brain and chat application

- Exact head: `2c0074bd198f8035bd52ba9b2d3e2c877ceeacd6`; base: `cli/brain-command-surface`; 301 changed files.
- Exact-head pull-request workflow snapshot: 35 successful runs and one failed `Yuki quality gates` run.
- The PR's broad integration is not suitable for wholesale merge. Current main already contains the shared `YukiApplicationRuntime` composition and keeps chat tools deny-all; the trusted owner-to-Brain identity/session handoff remains incomplete.
- Decision: preserve the current mainline composition and recover only narrowly scoped, independently validated additions. Do not merge its divergent base or bulk 301-file diff.

### PR #1477 — lightweight canonical launcher

- Exact head: `cd04fc62019b2d26749f14625705d00cf0e62675`; base: `main`; four changed files.
- Exact-head workflow snapshot: 16 successful runs and one cancelled run; no failed run was returned.
- This is a focused candidate, but the cancelled job, draft status and current-main overlap still require review of the exact diff and packaging behavior before any integration.
- Decision: retain for focused review; no merge in this pass.

### PR #1511 — authenticated owner-scoped memory API

- Exact head: `132c43531e9638b939d95f0b1f4e18a97fb08c71`; base: `integration/application-owned-approved-skills`.
- Exact-head workflow snapshot: 12 successful, three failed and one cancelled run. Failures include specialist read-tool integration, specialist handler worker and supervised worker recovery.
- Its authenticated owner scoping and consent-gated CRUD are useful, but the stacked base and failing integration checks prevent merging as-is.
- Decision: preserve the owner-from-verified-session design; reconcile its small surface against current main's memory service and fix its dependency/test failures before considering a clean-base port.

### PR #1513 — bounded agent execution contracts and awareness

- Exact head: `ebd5808912393c58e29473820bc888b21d21c1aa`; base: `main`; three changed files.
- Exact-head workflow snapshot: 16 successful runs and one cancelled run; no failed run was returned.
- The declarative execution-budget contract and read-only awareness projection are plausible additive capabilities. They do not themselves enforce runtime budgets or authorize execution.
- Decision: candidate for focused code and test review; no merge in this pass.

### PR #1595 — consent-gated owner preference learning

- Exact head: `5df5938e7f1898f3522e524bccfee82470e76343`; base: `integration/approval-bound-sandbox-execution-foundation`.
- No workflow runs were returned for the exact head at review time.
- The proposal's data minimization and separation of local-learning consent from model-training eligibility are useful. It must be rebased/reconstructed against canonical main's owner-learning and erasure contracts and receive exact-head CI before integration.
- Decision: not validated; no merge.

### PR #1593 — evidence-based intelligence assessment

- Exact head: `92cf5ee5a17913202460ae06d17cd6bb2f469bc1`; base: `integration/approval-bound-sandbox-execution-foundation`.
- No workflow runs were returned for the exact head at review time.
- Its read-only capability catalog and explicit unassessed score state align with the existing intelligence roadmap. It must be compared with current main's CLI and benchmark catalog before a clean-base integration.
- Decision: not validated; no merge.

### Current-main CI and branch inventory

- The push workflow snapshot for `d81b436baee10bf57214b4c3fdcdb07ce1c50ae2` returned 17 runs: the quality gate and native desktop package jobs were queued; the other 15 jobs were cancelled. No passing current-main quality-gate result is claimed.
- Branch inventory pagination has advanced through the first 400 branch names. A continuation cursor remains; this is not an exhaustive branch audit.
- No source-code changes or test executions were made in this pass. No PR was created, merged, closed, retargeted or rewritten. No branch was deleted or rewritten.



## Owner-to-Brain factory contract recheck — 2026-12-28

A fresh exact-main source read of the application, Brain and worker factories confirms the identity handoff gap and narrows the safe integration requirements.

### Current call sequence

- `core/yuki_application_runtime.py::build_yuki_application_runtime()` calls `brain_runtime_factory(...)` before `load_or_create_local_owner_id(workspace)`.
- The owner ID loader's own contract explicitly says its value is a local conversation-scope identifier, not an authentication credential.
- `core/local_brain_application_runtime.py::build_local_brain_application_runtime()` does not accept a trusted owner principal or approval-session object and does not forward either to the worker factory.
- `automation/local_worker_runtime.py::build_local_worker_runtime()` accepts `owner_actor_id` and `approval_session_id`, but defaults to `LOCAL_OPERATOR_ACTOR` and generates a fresh approval-session token when omitted. Its docstring requires desktop/API hosts to derive these inputs from an authenticated session, never prompts, request bodies or workspace configuration.
- Fresh current-main inspection confirms the worker hashes the supplied approval-session string and compares it in constant time against an in-process fixed digest. That is a per-runtime fence, not a revocable account-session check. `core/auth.py::BuiltInAuthService` already exposes `resolve_session()`, `is_session_hash_active()`, `authorize_task_execution()` and `revoke_session()`, including a durable revocation outbox. The missing work is to compose/adapt this existing service into the host and worker lifecycle rather than invent another password/session store.
- `core/authorization.py::Principal` is a typed authenticated identity contract, but the existing Brain composition only uses it for optional cloud-provider authorization. It is not yet a host-authenticated local task principal or an approval credential.

### Required implementation boundary

1. Define a host-issued local operator session/principal contract whose constructor/issuer is owned by the trusted CLI/desktop host. Do not construct it from the persisted owner UUID, prompt text, config or arbitrary command-line arguments.
2. Bind that host session to the local owner scope and an explicit approval-session lifecycle. Session creation, expiry, revocation and logout must be owned by the host.
3. Pass the typed session through `YukiApplicationRuntime` -> `LocalBrainApplicationRuntime` -> `build_local_worker_runtime()`; reject missing or mismatched context for any owner-facing task operation. Preserve a deliberately restricted non-interactive/read-only mode where no authenticated session exists.
4. Introduce a durable conversation-to-task handoff only after the session contract exists. Bind owner, conversation, request/idempotency ID, canonical task digest, policy revision and approval-session generation. Reject replay, stale generation, cross-owner access and mismatched task digests.
5. Require a separate explicit, one-time approval for each side-effecting subtask. Test execution, code modification, deployment and self-upgrade require separate scopes/approvals; no autonomous promotion.
6. Keep chat tool execution deny-all and worker cycles manually initiated until the above contract, durable audit linkage, recovery semantics and regression tests are complete.

### Validation boundary

- Current composition tests construct fake worker runtimes and verify provider/lifecycle composition; they do not establish an authenticated host session or a conversation-to-task authorization handoff.
- The persistent owner UUID is not authentication proof. Simply moving its lookup earlier or passing it as `owner_actor_id` would not close the security gap.
- No source change or test execution is claimed in this review. The safe next implementation is the trusted host session contract and its factory-level tests, not direct chat-to-Brain dispatch.


## Mainline reconciliation refresh — 2026-12-28

This pass rechecked the exact PR heads, current launcher/package contracts, branch inventory and current-main push workflows.

### PR #1513 — bounded execution specs and operational awareness

- Exact head: `ebd5808912393c58e29473820bc888b21d21c1aa`; current base: `main`; three changed files: `automation/agent_execution_spec.py`, `core/awareness.py`, and `core/proactive_awareness.py`.
- The branch contains bounded, immutable declarative execution specs and a read-only operational-awareness projection. The spec explicitly states that declared budgets are not runtime enforcement and do not grant permissions.
- The awareness service delegates task owner scoping to the task runtime and requires a separate worker-health authorization callback. It must be composed only with trusted, already-authorized readers.
- The PR's three-file change set does not include dedicated tests for these new modules. Although the branch contains a proactive-awareness test file, it is not part of the PR diff; no exact-main regression coverage is established by that fact.
- Exact-head workflows returned 16 successful runs and one cancelled quality-gate run. No failing run was returned, but this is not a complete green validation.
- The original three modules are now present on canonical main, with current-main hardening beyond the original PR patch: `automation/agent_execution_spec.py` enforces structural JSON depth/node/string bounds; `core/awareness.py` and `core/proactive_awareness.py` reject control/format characters and bound operational summaries. Focused tests `tests/test_agent_execution_spec.py` and `tests/test_proactive_awareness.py` are also present. PR #1513 is therefore superseded for these files; do not merge its stale branch or duplicate the implementation. Runtime budget enforcement remains the task runtime's responsibility.

### PR #1477 — lightweight canonical launcher

- Exact head: `cd04fc62019b2d26749f14625705d00cf0e62675`; base: `main`.
- Current main already has a richer lazy dispatcher for chat, standby/terminal, desktop, web and CLI, with `yuki = "main:main"` packaging and packaging/dispatch tests.
- The PR's older launcher scope is therefore superseded by the current main contract. Decision: do not merge; retain only any isolated test or packaging correction that demonstrates a current-main regression.

### Current-main validation and branch inventory

- The push workflows for `439a6d9306238e34cf31bbc4a0f939932e7d0417` were rechecked: 17 runs were still queued or pending at the time of this pass. No passing quality-gate result is claimed.
- Branch pagination has advanced through the first 1,300 returned names. The continuation cursor remains; this is not an exhaustive branch audit.
- Current `main.py` and `pyproject.toml` were fetched and confirm the lightweight launcher and installed `yuki` command. No launcher change is needed based on the reviewed PR.
- No source-code changes or test executions were made in this pass. No PR was created, merged, closed, retargeted or rewritten. No branch was deleted or rewritten.


## Isolated self-upgrade proposal candidate — 2026-12-28

Reviewed `production/phase136-isolated-self-upgrade-pipeline` against canonical main.

- Branch head is four commits ahead and 3,167 behind main; the branch changes only `automation/self_upgrade_pipeline.py`, its focused test file and a phase note. It is not a merge candidate.
- The proposal builder is deliberately proposal-only: it creates a bounded deterministic SHA-256 manifest, accepts only explicitly allow-listed paths, caps file/count/total sizes, excludes sensitive path patterns, and marks review/tests required while hard-disabling promotion. It does not write files, launch tests or execute subprocesses.
- The branch test file covers deterministic digests, allow-list enforcement, sensitive paths, duplicate paths, malformed digests/NUL content and count bounds. No exact-head workflow evidence was returned in this review.
- Canonical main already exposes compatible `FileChange`, `ToolInputError`, trusted `ToolPrincipal`, and `ApprovedWorkspaceChanges.apply()` contracts. The latter rechecks existing file digests and requires trusted principal, `workspace:write`, digest-bound explicit approval and audit before applying changes.
- The proposal builder is not itself authorization, an OS sandbox, test isolation or deployment permission. Any future integration must keep code modification, test execution, and deployment/self-upgrade as separate explicit one-time approvals. Test execution must run in a disposable environment with no production credentials or network privileges; no autonomous commit, merge or promotion.
- Decision: preserve as a strong, narrow RSI safety candidate for a clean-base port with current-main tests and a verified isolated test runner. Do not merge the stale branch or claim the pipeline is implemented.

No source code or tests were changed or run in this review.



## Chronological legacy PR recovery audit — 2026-12-28

A second PR search sorted by creation time (first 100 results) exposed the original PR series, including PRs #1–#102. This is a bounded oldest-page sample, not a complete all-PR review. The repository also has 34 currently open issues in the latest issue search. The branch inventory pagination was previously completed through its final cursor (1,606 branch names returned); branch existence alone is not evidence that a branch should be merged.

### Exact-head checks on original PR candidates

- PR #1, `feat/production-readiness-foundations`, exact head `487ad43e0b8898e72ee8616d17fdd18f1fae5c12`: open draft, 70 changed files, base `main`, GitHub reports non-mergeable. Too broad and stale for wholesale integration.
- PR #2, `phase-3/resilience-foundation`, exact head `9bd314c682c9c965a355e78a2498ee45f742d6a4`: open draft, four files, GitHub reports non-mergeable. Compare its resilience/self-healing contracts with current recovery and worker supervision before any clean-base recovery.
- PRs #3–#6 are stacked on prior phase branches (#3 on #2's branch, #4 on #3, #5 on #4, #6 on #5). Their mergeability flags do not make them safe for main; reconcile each feature independently against current persistence, memory, research and orchestration services.
- PR #7, exact head `53e1f1b1021f291a4eb920b8458796b138bdb62a`: six commits ahead and 3,334 behind main; four changed files covering readiness and competitive-gap documentation/tests. Compare unique checks against the current production-readiness and intelligence roadmaps.
- PR #8, exact head `7aff1b7734a49f4c7092972b855d30469ae16ec6`: three commits ahead and 3,334 behind main; three changed files. Its 120-role catalogue and ten-role council are declarative. The PR explicitly distinguishes role profiles from running model workers and dispatches only to explicitly registered handlers. Current main already has a bounded specialist-profile/coordinator architecture; recover only missing role taxonomy or useful tests, not the stale dispatcher.
- PR #13, exact head `79c2d8927e1a34af75c63034c60c828590cc5e62`: four commits ahead and 3,334 behind main; three changed files. It adds a standalone SQLite queue with atomic claims, leases, retries and cancellation, while explicitly not executing tools or granting permissions. Current main has a durable workflow/task store; perform a contract-by-contract gap review before deciding whether any queue semantics remain missing. Do not introduce a second competing persistence authority.
- PR #17, exact head `fdb083a9c7e5f0fba09d8735cb0edbb8a37e6a14`: open, 65 changed files, 16 commits ahead and 3,334 behind main, GitHub reports non-mergeable. It is a broad older runtime rewrite; inspect isolated fixes only.
- PRs #14–#16 and #18–#21 continue the old phase chain (queue integration, worker lifecycle, CI and approval execution) with bases on preceding PR branches. They require clean-base extraction and current-main regression coverage, not chain merging.

### Mainline and governance evidence

- The chronological search returned the first 100 oldest PRs; it does not establish that every historical PR has been inspected. The most recently updated open-PR search independently returned 100 records. Continue in bounded pages/queries and record exact head SHAs before reviewing patches.
- The latest main ref remained `766621ee69e044338ead02e2e892e41e10e68550`; GitHub reported the `main` branch as not protected.
- The latest push workflow snapshot for that SHA contained 17 queued runs. No passing quality gate or production certification is established by queued runs.
- Do not enable branch protection blindly without confirming required checks, bypass policy, maintainers and release workflow; the unprotected default branch is a release-governance gap to resolve.
- No PRs were created, merged, closed, retargeted or rewritten in this audit. No branch was deleted or rewritten. No source code or tests were changed or run.

### Recovery rule

Old PRs are a feature archive, not a merge queue. For each candidate: pin the exact head, compare it to current main, inspect the actual patch and dependencies, identify functionality already present, extract only a missing bounded capability, add tests on a clean main base, execute the relevant tests and full required CI, and preserve explicit approvals and fail-closed security boundaries. Keep main.py as the canonical lightweight entry point; implementation remains in modular packages.


## Awareness and execution-contract reconciliation — 2026-12-28

A fresh canonical-main read confirms that the bounded execution-spec and operational-awareness recovery from PR #1513 is already integrated and has subsequently been hardened. The same three modules and focused tests are present on main. PR #1525 is a later stacked duplicate of this capability, based on `security/compose-persistent-skill-runtime`, not main; its mergeability flag is not a reason to merge the stack. Keep both candidates out of the merge path unless a demonstrable missing behavior is isolated against current main.

- Main contains `automation/agent_execution_spec.py`, `core/awareness.py`, `core/proactive_awareness.py`, `tests/test_agent_execution_spec.py`, and `tests/test_proactive_awareness.py`.
- The current-main execution-spec implementation adds bounded JSON depth, node-count and string validation beyond the original PR #1513 patch. Awareness rejects control/format characters and minimizes task/worker data; it remains read-only and non-authoritative.
- The current main commit `7bf2fffb41291ef0bc203d00efc7e0b91f0648e6` now has 17 push-triggered workflow runs queued in the latest snapshot. Queued is not passing; no CI pass or production certification is claimed.
- Issue #559's original missing-module diagnosis is stale: all four inference modules it lists are present on main. It remains open pending current cross-platform quality gates and end-to-end inference acceptance.
- Issue #576 documents the remaining reserve/bind admission coordinator, crash recovery, ambiguous provider outcomes, cross-database recovery and fault-injection acceptance. Keep admission fail-closed until those contracts are proven.
- No PR was merged, closed, retargeted or rewritten; no branch was deleted or rewritten. No source-code changes or test execution were made in this pass.


## Trusted local authentication recovery candidate — 2026-12-28

Reviewed `production/phase97-auth-session-retention` and its open PR #271 against current main.

- Branch comparison: 20 commits ahead, 3,171 behind main; it is a stale, heavily divergent stack and must not be merged wholesale.
- PR #271 is an open draft based on `production/phase96-auth-storage-hardening`, not main. Its description explicitly depends on PR #270 and says fresh CI/security review is not yet verified. The branch's aggregate diff includes `.gitignore`, `core/auth.py`, `core/cli_auth.py`, auth docs, storage/retention/CLI tests and `yuki.py`; PR #271 itself reports only three changed files. Treat the branch comparison and PR change set as different scopes.
- The branch's `BuiltInAuthService` is a useful candidate: PBKDF2 password hashing, SQLite account/session records, opaque random bearer tokens with only SHA-256 token digests persisted, bounded session expiry, revocation, account disablement, login lockout, and bounded retention cleanup. Its storage helper checks file type, owner and restrictive POSIX permissions.
- `workflow_principal_resolver` resolves a session from a trusted transport-extracted token and creates an `AuthenticatedPrincipal` for the workflow-approval subsystem. This is not yet the current core `Principal` contract or a host-issued local worker session. Do not pass a bearer token through prompts, model context, logs or task payloads.
- `authenticate_local_cli` interactively bootstraps the first administrator or logs in and returns an `IssuedSession`. The current main launcher does not compose this service, and the helper's existence does not establish a verified login/logout lifecycle in the actual desktop/CLI runtime.
- Integration must reconcile account identity with the existing local owner scope, adapt permission semantics explicitly, keep bearer secrets in a host-only credential boundary, revoke on logout/shutdown, enforce expiry/revocation at each privileged operation, and pass a typed host session through YukiApplicationRuntime -> LocalBrainApplicationRuntime -> worker factory. Persisted owner UUID remains a scope key, never authentication proof.
- Before source recovery: review prerequisite PR #270 and the exact auth-storage diff, verify its exact-head CI/security reviews, port only the auth service contracts onto current main, add cross-owner/replay/expiry/revocation/permission-escalation and lifecycle tests, and run the complete supported CI matrix. Keep chat tool execution deny-all and task workers manually initiated until then.

Decision: retain this branch as the strongest identified local-auth foundation, but do not merge or retarget PR #271 and do not claim authenticated local task execution is implemented. No source files/tests changed or run in this review.


## Fresh recovery audit — 2026-12-28 11:35 UTC

Reviewed against canonical `main` at `8b3db6faea1c0dc54adcc358eac4dfd0b272bf98`. This is a recovery triage record, not a merge authorization.

### Intelligence and learning PRs

- **PR #1593** (`intelligence/evidence-catalog-clean`, head `92cf5ee5a17913202460ae06d17cd6bb2f469bc1`) is draft and targets the obsolete `integration/approval-bound-sandbox-execution-foundation` base. Compared with current main, GitHub reports 1,403 commits ahead / 2,199 behind (diverged); no exact-head pull-request workflow runs were returned. Its principal additions are `intelligence/benchmark_catalog.py`, `intelligence/status.py`, CLI wiring, tests, and `docs/INTELLIGENCE_AND_AGI_ROADMAP.md`. Current main already contains the intelligence status implementation and benchmark/roadmap foundation; the main `intelligence/status.py` blob differs from the PR branch and has additional provider/status safeguards. Do not merge or cherry-pick this stacked branch. Recover only a demonstrably missing test or behavior after a focused diff against main.
- **PR #1595** (`learning/preference-feedback-clean`, head `5df5938e7f1898f3522e524bccfee82470e76343`) is draft on the same obsolete integration base, 1,554 commits ahead / 2,199 behind (diverged); no exact-head pull-request workflow runs were returned. It adds a pairwise preference ledger, learning reconciliation supervisor, maintenance leases, API/runtime/CLI integration, and tests. Current main already has `learning/preference_store.py`, owner-scoped `OwnerLearningService` preference recording/summary/deletion, learning consent checks, and CLI learning commands. The main preference store and service differ from the PR versions and must remain canonical. Audit the reconciliation supervisor and lease additions as isolated capabilities before considering any port; do not import the PR's broad integration wholesale.

### Account-erasure / inference integration

- **PR #1606** (`integration/conversation-erasure-knowledge-dec19`, head `96eacbaa6c8d3a213689472cc05d0b3edcfd6700`) is draft, targets stale `fix/knowledge-runtime-protocol-contracts-dec19`, and compares 2,756 commits ahead / 2,199 behind current main (diverged; comparison capped at 300 files). Exact-head Actions returned 40 runs: 38 success, one failure (Yuki quality gates), and one cancelled learning run. A green majority is not a passing gate. The 272-file/42k-line change set spans account erasure, cloud consent, device revocation, reservations, learning, and runtime composition; preserve the mainline encrypted inference schema and current service authorities. Do not merge. Extract individual missing capabilities only after per-file current-main parity, exact-head CI, security review, and restart/cross-owner tests.

### Authentication chain

- **PRs #268 → #270 → #271** are a stacked local-auth chain (CLI authentication, auth database path hardening, session retention). Each branch is based on its predecessor; all are draft. Their exact branch workflows report 15/15 success, but their shared comparison to current main is 3,174 commits behind, so the green historical runs do not validate current-main integration. Main already has `core/auth.py` and the local auth/session primitives reviewed in the earlier sections of this backlog. Do not merge or retarget the stale chain. Reuse only missing, independently reviewed retention or platform-hardening behavior after comparing against the current auth implementation and adding current-main tests.

### Recurring automation and open production gates

- **PR #1429** remains 71 commits ahead / 2,265 behind main and is not mergeable. Its old recurring store/dispatcher duplicates current `automation/recurrence.py`, `automation/recurring_automation_store.py`, and `automation/recurring_dispatcher.py`; it also removes `tests/test_execution_receipt_store.py`. Current main has the recurrence persistence and dispatch primitives but deliberately does not start a scheduler. The remaining work is a supervised host adapter with trusted owner enumeration, live auth/erasure rechecks, per-occurrence approvals, durable lease fencing, bounded catch-up, restart recovery, and opt-in startup.
- **Issue #576** remains the inference admission blocker: a trusted owner-authorized reserve/bind coordinator and crash-safe resolution of uncertain provider outcomes are still missing. Keep inference admission fail-closed; do not infer that resource planning or a reservation API alone makes dispatch production-ready.
- Other open acceptance gates reconfirmed: #345 (isolated durable task execution and audit linkage), #1072 (account-scoped desktop encrypted memory/backup), #568 (atomic resource reservation integration), #562 (OS resource limits and worker composition), #327 (isolated upgrade worker evidence), #367 (Windows/Linux package and release smoke tests), and #559 (current-main cross-platform CI evidence; original missing-module diagnosis is stale).

### Branch and release policy

Keep `main` as the only canonical integration target. A branch being mergeable, a historical branch workflow passing, or a large commit count is not sufficient evidence. No PR was created, merged, closed, retargeted, or force-updated during this audit. No feature branch was changed. Do not claim AGI/ASI capability: expose measurable, independently validated intelligence functions and label unassessed dimensions honestly. Keep model-weight training disabled unless separately consented, governed, and independently evaluated.


## Fresh runtime and branch audit — 2026-12-28 12:10 UTC

Canonical main was re-read at `956a549fc4489816a19b4b7f4415c4b0539a704c`. This audit inspected the canonical entry point, local Brain composition, worker construction, local owner identity, auth service, inference admission route, six older PRs, and two pages (200 entries) of branch inventory. The branch listing is paginated and this is not an exhaustive inventory.

### Local authentication-to-worker handoff (production blocker)

Current main already has the necessary authentication primitives in `core/auth.py`:

- `authenticate()` issues an opaque bearer token while storing only its SHA-256 digest.
- `resolve_session()` checks expiry, revocation and disabled-user state.
- `is_session_hash_active()` rechecks a persisted session digest.
- `authorize_task_execution()` linearizes task approval with session revocation under a database write transaction and verifies the authenticated user matches the task owner.
- `task_permission_authorizer()` and `workflow_principal_resolver()` provide live session-bound authorization adapters.

The missing part is composition, not another authentication database:

- `core/yuki_application_runtime.py::build_yuki_application_runtime()` loads or creates the local conversation owner ID before constructing memory and Brain services, but does not establish an authenticated local operator session.
- `core/local_owner_identity.py::load_or_create_local_owner_id()` explicitly documents that its stable ID is not an authentication credential and is not accepted from network requests.
- `core/local_brain_application_runtime.py::build_local_brain_application_runtime()` currently has no trusted host principal/session adapter parameters and calls the worker factory without authenticated owner/session inputs.
- `automation/local_worker_runtime.py::build_local_worker_runtime()` defaults to `LOCAL_OPERATOR_ACTOR` and generates a fresh in-process approval-session token when the host omits one. Its approval-session validator checks that local token hash, not the live auth-session database. This is suitable only for the explicitly bounded local operator harness; it is not proof of a logged-in owner for an API/desktop host and cannot observe auth logout/revocation.

**Do not** fix this by treating the persistent local owner UUID as a credential, trusting a model/task/request-supplied actor, or passing a bearer token through prompts/task payloads. Implement a typed host-owned session adapter: authenticate the operator at the host boundary, bind the authenticated principal to the local owner namespace, keep the opaque token outside model/task data, derive only the digest for authorization, and revalidate expiry/revocation at each privileged execution boundary. Carry a typed authorization context through YukiApplicationRuntime → LocalBrainApplicationRuntime → worker/task runtime. Separate one-time approvals for task side effects, tests, source writes, and deployment. Add tests for login/logout, expiry/revocation before and during execution, cross-owner mismatch, replay, approval digest mismatch, and startup/close lifecycle. Keep chat tool execution deny-all and workers manually invoked until these tests and exact-head CI pass.

### Inference admission remains intentionally closed

Current `api/inference.py` requires the exact reservation service and encrypted reservation journal, but its production create-job route returns `503 reservation_bound_admission_unavailable` while reservation enforcement is configured. Existing worker-claim-bound reserve/bind/renew journaling cannot be repurposed as a pre-claim API without weakening the claim fence. Issue #576 remains blocked on a distinct owner-authorized host coordinator with trusted server-side resource policy, durable encrypted reserve intent and provider outcome, stable idempotency, exact reservation ID/generation binding, and cross-database crash/cancel/revocation reconciliation. Preserve the 503 until concurrency and fault-injection tests cover every external/local commit boundary and exact-head CI passes.

### Historical PR / branch disposition

- **#1486** (`brain/api-memory-consent-integration`) and **#1511** (`integration/authenticated-memory-api`) remain draft and stacked on historical parent branches. Their reported mergeable state does not prove compatibility with current main. Reconcile authenticated memory CRUD/consent behavior against the current `OwnerMemoryService`, conversation context and API auth composition; do not merge out of order.
- **#1512 → #1519** are a dependent persistent-skill-review chain. #1519 depends on #1512; both are draft and based on `integration/application-owned-approved-skills`. Preserve the default-deny review boundary. Verify current main's `ApprovedSkillRuntime` wiring and exact registered-object/provenance checks before porting anything; this is not a safe independent merge sequence.
- **#1380 → #1388** are the earlier consented experience-ledger chain. #1380 targets an old main SHA and is not mergeable; #1388 is stacked on #1380. Current main already has the owner-scoped preference store and learning service, but task-outcome reconciliation and consent lifecycle must be checked for exact parity rather than importing the old ledger implementation wholesale.
- Two branch pages (200 branch entries) were inspected. Relevant historical candidates include local auth, Brain/launcher composition, inference reservation, learning and specialist capability branches. This is a paginated sample, not an assertion that every remote branch has been audited.

### Entry-point and implementation policy

Current `main.py` is 64 lines and remains a lazy dispatcher for chat, standby/terminal, desktop, web and CLI. Keep this architecture: the entry point selects a surface; domain packages own implementation and composition. Python remains the orchestration layer. Add Rust/CUDA C++/Triton/JAX/C++/Mojo/MAX/TypeScript only for a measured subsystem need with reproducible benchmarks and a maintained build/test matrix; language count is not a capability metric.

AGI/ASI goals should be represented as evaluated capabilities (generalization, calibration, memory provenance/deletion, planning success, tool reliability, latency/resource efficiency, creativity usefulness, robustness and human outcomes). No current status command, persona, agent count or model selection establishes AGI/ASI. Everyday improvement should use explicit preference/outcome learning and retrieval; model-weight training remains separately consented, offline-evaluated and disabled by default.

No source code was changed in this audit. No PR was created, merged, closed or retargeted, and no branch was modified. Mainline push workflows were queued/pending at inspection; no completed CI pass or local test execution is claimed.

## Follow-up capability reconciliation — 2026-12-28

Canonical `main` was rechecked after the 12:10 UTC audit. This pass focused on skill governance, specialist activation, authenticated task handoff, cloud consent, and historical branch reuse.

### Capabilities verified on current main

- `core/local_brain_application_runtime.py` composes the hosted specialist activation registry and shared agent/provider health stores into `build_local_worker_runtime()`.
- `automation/specialist_worker.py` resolves the active manifest-backed handler after claiming work and revalidates authorization immediately before handler/provider side effects.
- `tests/test_local_worker_runtime.py` exercises exact handler identity, shared activation/health stores, inactive-by-default behavior, and explicit local learning reconciliation lifecycle.
- `core/approved_skill_runtime.py` checks exact constructor-time trusted built-in identity, persistent review for imported skills, one-shot invocation approvals, current manifest identity, and audit preflight.
- `core/local_brain_application_runtime.py` already accepts and forwards cloud authorization gateway, principal and policy revision to the provider runtime. This confirms part of PR #1611's proposed wiring is present; it does not establish that every other file in that PR is redundant.

### Remaining critical runtime gap

The owner-to-Brain authorization gap remains unresolved on current main:

- `core/yuki_application_runtime.py` constructs the Brain runtime before loading the persistent local owner ID.
- `core/local_brain_application_runtime.py` does not accept a typed host-authenticated local operator session and does not pass `owner_actor_id` / `approval_session_id` to the worker factory.
- `automation/local_worker_runtime.py` therefore retains its bounded local-operator defaults when no trusted host session is supplied. Its in-process approval-session digest is not linked to live `BuiltInAuthService` logout, expiry or revocation.
- Existing `core/auth.py` already has persisted session resolution, active-session checks, task authorization and revocation primitives. The next implementation must compose those into a host-owned typed session lifecycle, not introduce a second authentication store or reuse the owner UUID as a credential.
- Keep ordinary chat tools deny-all and worker execution manually supervised until the authenticated handoff, replay fencing, one-time approval and revocation tests are implemented and exact-head CI passes.

### Historical PR and branch decisions

- PR #1583's specialist activation/provider-health composition is already reconciled into current main. Its historical branch is not a merge unit.
- PR #1592's trusted built-in skill dispatch is already represented by the current `ApprovedSkillRuntime`; its broader proposal-governance capabilities have also been recovered selectively. Do not merge the stale cross-cutting stack.
- PR #1611's cloud-authorization gateway parameters are present in the current local Brain runtime. Review the remaining provider/runtime changes individually before deciding whether any unique behavior is missing.
- PR #1610 remains a non-mergeable, broad request-bound cloud-consent candidate. No wholesale import; compare its consent-store semantics and tests against current authorization and inference boundaries first.
- Three branch inventory pages yielded 300 names and a continuation cursor, so the inventory is not exhaustive. Five targeted branches were compared against main: `feat/conversation-principal-propagation` (462 ahead / 2,947 behind), `feat/approval-credential-broker` (102 / 3,021), `feat/claim-bound-approval-broker-v2` (253 / 2,950), `feat/atomic-delegation-revocation-fence` (132 / 2,283), and `feat/agent-trusted-action-dispatch` (431 / 2,947). All are diverged; inspect isolated contracts only, not branch histories.
- No PR was created, merged, closed, retargeted or converted. No branch was modified or deleted.

### Verification boundary

This was a source and history reconciliation pass through GitHub's repository interface. No local checkout or test runner was available in this session; no tests are claimed as run or passed. No source-code change is claimed by this audit. The authenticated task handoff remains a production blocker, and the existing fail-closed behavior must remain in place until it is closed with regression coverage and exact-head CI evidence.

## Fresh production-gate source review — 2026-12-28

### Conversation memory snapshot and erasure lease — Issue #339

Re-read current-main blobs during this pass:
- `core/conversation_service.py` (`a2713d9ec3b7f073a2ccae2eea449eef5030a290`)
- `core/owner_memory_service.py` (`fce8fa6024d89c2375444e4c465b637e26992801`)
- `core/owner_erasure_fence.py` (`c2e26fb7ae9327b6123767e49b906fba15e91f34`)
- `core/json_file_store.py` (`f8abdacff66d0928f2ca4adf239d82c68d7d2f31`)
- `tests/test_conversation_service.py` (`2eba2b2fa0c5c6d6e5963b14e276d1498467ce57`)

Current call sequence still materializes `memory_text` before entering `memory.context_guard()`. The later guard checks current consent, not the generation under which that snapshot was retrieved. A revoke/erase/re-enable interleaving can therefore make a pre-erasure snapshot appear eligible under newly enabled consent. Separately, `LazyOwnerMemoryContext.context_guard()` holds the owner `.lifecycle` file lock and `OwnerErasureFence.owner_read_guard()` over the full `agent_loop.run()` call. `owner_read_guard()` uses SQLite `BEGIN IMMEDIATE`, so provider latency and tool rounds can hold a write transaction. This conflicts with the erasure-fence contract that forbids holding its write guard over network calls or long-running jobs.

Do not fix this by simply removing the guard, moving retrieval inside it (nested lifecycle file locking can deadlock), or keeping SQLite `BEGIN IMMEDIATE` around inference. Required design: short atomic snapshot acquisition with opaque consent/erasure generation; a bounded, separately fenced context-use lease with absolute expiry; exact generation validation immediately before each model/tool dispatch and before result persistence; revoke/erase invalidates old snapshots and leases; provider cancellation/deadline and late-result rejection. Add deterministic revoke/erase/re-enable, tombstone-vs-dispatch, blocked-provider/no-write-transaction, cross-owner, lease expiry, renewal failure and crash-recovery tests. No source patch or reproducer was run in this pass.

### Inference and worker acceptance — Issues #559, #562, #568, #576

- Issue #559's missing-module diagnosis is stale: the named inference modules and test files are present on `main`. Its latest recorded CI analysis identifies test-fixture corrections, not reasons to relax production contracts: complete the exact three-field provider response fixture; capture the returned fake process rather than reading a nonexistent context attribute; make Windows worker fixtures satisfy `lease_seconds > provider.timeout + 15`; and release/join the heartbeat thread before temporary-directory cleanup. Full Windows evidence remains incomplete because the captured run was cancelled. No local tests were run here.
- Issue #562's narrow local Ollama spawned-provider boundary is implemented, but specialist worker fleet spawn bootstrap, authenticated readiness/IPC, OS-enforced per-child memory limits and fleet-wide process admission remain separate blockers. Do not conflate provider-operation isolation with specialist-worker sandboxing.
- Issue #568's atomic reservation ledger is present and tested in source, but it is not a dispatch coordinator. Issue #576 remains the admission blocker: the production API deliberately returns `503 reservation_bound_admission_unavailable` until trusted pre-claim reserve/bind coordination and cross-store crash recovery exist.

### Legacy PR decisions

- PR #1073 is an 18-file, 2,093-addition desktop memory/lifecycle stack and is marked non-mergeable. Issue #1072 records that account-scoped encrypted namespaces and important tests have already been selectively recovered to main; outstanding OS-keyring, backup/restore, key-erasure and cross-platform release evidence remains. No wholesale merge.
- PR #1088 is marked mergeable but changes 12 files with 3,929 additions and modifies CI, device revocation, reservations and inference cancellation. Mergeability alone is not evidence of compatibility; require exact-head CI, file-level transaction review and cancellation/revocation fault tests before any selective port.
- PR #1594's classified cloud-consent stack substantially overlaps the request-bound consent proposal in PR #1610. Current production inference remains fail-closed. Reconcile the store, provider routing and migrations against current authorization APIs before importing any component; no branch merge.
- PR #1570 is a narrow provider-health accounting change (one implementation file and its tests). It remains a candidate for a later exact-file review and focused CI run; no change was made without a testable checkout.

### Verification boundary

This pass used parallel GitHub source, issue, PR and branch reads. No repository checkout is attached to the current conversation, and no local test runner is available; no tests are claimed as executed. No source file was changed in this pass. Preserve the fail-closed inference API, owner/session boundaries, one-shot approvals and disabled autonomous self-upgrade promotion. No PR or branch state was changed.


### Memory recovery PR recheck — 28 December 2026

- PR #1484 (draft, 7 files, +264/-24) is a narrow candidate for its provenance/conflict-validation improvements in `core/memory_context.py` and associated tests. Its conversation integration still materializes memory before entering the lifecycle guard, and it does not introduce a consent/erasure generation token or bounded context-use lease. It therefore does not fix the current stale-snapshot race. Do not merge the PR as a unit; compare the provenance validator and conflict metadata logic against current main, then selectively recover only missing behavior with current-main regression tests.
- PR #1599 (draft, 62 files, +8,109/-226, non-mergeable) contains substantial owner-erasure, PostgreSQL coordination, storage composition, worker, API and runtime changes. Its breadth and cross-store implications make wholesale merge unsafe. Treat the PostgreSQL owner-operation coordinator and any genuinely missing bounded memory lifecycle primitive as isolated review candidates; require current-main schema/migration parity, owner isolation, revocation/erasure fault injection, crash recovery and exact-head CI before porting.
- The branch `brain/memory-context-provenance-integrity` is 64 commits ahead and 2,203 behind `main` and diverged across runtime composition, launcher, terminal, CLI, provider management and tests. It is not a safe merge unit. Its old changes to `main.py` also conflict with the current lightweight-dispatcher architecture.

The current-main memory lifecycle defect remains unchanged: snapshot acquisition and consent-generation validation are not atomic, while the existing long context guard holds a SQLite write transaction during model/tool execution. Preserve the fail-closed behavior until a short snapshot + expiring context-use lease design is implemented and deterministically tested. No source patch or tests were run in this recheck.



### PR #1599 context-use lease review — 28 December 2026

A focused re-read of PR #1599 found a potentially reusable design beyond its previously recorded erasure work:

- Its `OwnerMemoryService` adds an atomic `context_snapshot()` that reads consent, ranked entries and contradiction metadata under one short owner-operation lease.
- It adds a separate renewable `context_use_scope()` lease, with renewal failure surfaced through a lease-lost signal. The PR's conversation-service patch enters that scope before snapshot construction and retains it through model execution; the cancellation predicate combines caller cancellation with lease loss.
- Its PostgreSQL coordinator separates ordinary operation leases from a reversible context-admission gate, with generation-bound context leases, drain-before-consent-transition and recovery paths. This is conceptually closer to the required snapshot-plus-context-use lifecycle than the current mainline SQLite read guard.

This remains a candidate design, not an approved production implementation. PR #1599 is draft/non-mergeable, spans 62 files (+8,109/-226), targets the obsolete `integration/approval-bound-sandbox-execution-foundation` base, and compares as 1,692 commits ahead / 2,204 behind `main` (the compare response is capped at 300 files). No pull-request-triggered workflow runs were returned for its exact head `6c0f7b22d2768b03f08b3a98eefbfc5ec16a13df`. Its own lifecycle documentation also records that production runtime wiring is incomplete, filesystem effects are not generally atomic with PostgreSQL, and erasure still has a same-UID namespace mutation threat-model boundary. Do not merge or cherry-pick the PR wholesale.

Before selectively porting any of this design, independently verify: (1) every model/tool dispatch checks the current context lease generation; (2) lease renewal failure cancels provider/tool work and rejects late persistence; (3) the drain gate cannot reopen after failed consent persistence or owner erasure; (4) process crash and database failover recover stale leases safely; (5) filesystem/keyring cleanup is idempotent and platform-safe; (6) owner authorization and audit are enforced at resource-owning boundaries; and (7) current-main tests plus disposable PostgreSQL fault-injection tests pass on the exact proposed commit. No source changes or tests were run in this review.

The separate prompt-budget regression is present in current main: `core/conversation_service.py` checks the combined base prompt plus memory context against the 10,000-character execution-loop limit before appending the user message. Keep that pre-persistence guard when evaluating any conversation-service port.



### Specialist catalog and security PR reconciliation — 28 December 2026

- PR #1492 (100 bounded specialist profiles) is not a safe merge unit: it targets the historical `brain/local-brain-application-runtime` base. Its core capability is already present on current `main` and has evolved beyond the PR: `automation/specialist_catalog.py` contains 100 unique bounded profiles, family routing, intent rules and a `SpecialistIntentPlanner`; `automation/local_worker_runtime.py` composes those profiles with the four shared execution families; `tests/test_specialist_catalog.py` covers profile uniqueness, intent routing, fallback behavior, handler delegation and registration without starting workers. The profile count is not a count of independent running agents or a grant of autonomous permissions. No cherry-pick is needed from #1492 based on this comparison.
- PR #1514's 29-line POSIX parent-directory chmod proposal is superseded by the safer current-main policy in `core/sqlite_file_security.py`: create missing private directories, verify owner/type, reject existing permissive or foreign-owned parents without changing their permissions, and protect database/sidecar paths. The PR's exact-head quality workflow failed; no changes should be imported.
- Issue #570's fractional CPU quota and nested cgroup mount handling are already represented in `core/device_agent_client.py` and its effective-resource tests. Keep the issue open for current-main CI and supported-host release evidence; do not treat reporting as resource-enforcement proof.
- The canonical entry point remains a lightweight dispatcher. `python main.py agents catalog list` is routed through `yuki_cli` and remains a read-only catalog inspection; there is no need to move specialist implementation into `main.py`.

No source changes were made in this audit. The next production blockers remain trusted local session handoff into the Brain/worker runtime, memory snapshot/use-lease lifecycle, durable task idempotency and recovery, and reservation-bound inference admission. Preserve default-deny execution until those host-authentication and durable-fencing contracts are tested on current main.



### Runtime composition, operational awareness and desktop-account memory reconciliation — 28 December 2026

Fresh source comparison against current `main` confirms that several formerly stranded PR capabilities are already integrated in a more developed form; these branches are not merge units:

- PR #1491's three-file local Brain application composition is present at `core/local_brain_application_runtime.py`, and the current implementation additionally composes specialist intent routing, hosted specialist runtime, resource lifecycle and owner erasure fencing. The PR head is 105 commits ahead / 2,206 behind current main and its exact-head Yuki quality-gates workflow failed. Do not merge the historical branch.
- PR #1528's bounded planner initialization is already represented in the current terminal runtime. Its historical branch is 336 ahead / 2,206 behind and has failed specialist-worker/read-tool and supervised-recovery workflow jobs. No cherry-pick is indicated.
- PR #1513's declarative bounded agent execution specifications and evidence-based operational awareness are present on current main, with current tests including `tests/test_agent_execution_spec.py` and `tests/test_proactive_awareness.py`. Current main has stricter text sanitization and JSON structural limits than the original patch. The PR head is only two commits ahead but 2,200 behind; its green focused jobs do not establish compatibility of the divergent branch. Retain the current mainline versions.
- PR #1073's authenticated-account desktop memory, account-specific keyring namespace, shared keyring locking, and stale-session-safe desktop logout behavior are present on current main in `companion/secure_memory.py`, `ui/desktop/auth.py`, and `ui/desktop/memory.py`. Main's desktop memory factory also passes the owner erasure fence. The PR head is 129 commits ahead / 2,313 behind and is non-mergeable; its historical green focused jobs and cancelled quality gate do not authorize a merge.

The latest verified main commit remains `6368ccca26a150091108e7615bc6df1b3c8366e3`. Its push-triggered quality, desktop, authentication, specialist and workflow runs were still queued at the latest status read; no successful completion is claimed. Earlier runs on the immediately preceding documentation commit were cancelled when the newer push superseded them.

This reconciliation is source-parity evidence, not a full release sign-off. Continue to prioritize the remaining memory context-use lease, trusted local host-session handoff, cross-process persistence/recovery, and reservation-bound inference admission gates. Keep the lightweight `main.py` dispatcher and avoid moving domain implementations into it.



### Authenticated local worker handoff and latest CI reconciliation — 28 December 2026

A fresh current-main source trace confirms the remaining local execution authorization gap:

- `core/auth.py` provides `BuiltInAuthService.resolve_session()`, `is_session_hash_active()`, and a transactionally linearized `authorize_task_execution()` that checks the authenticated session digest and owner ID against revocation/disablement.
- `core/yuki_application_runtime.py::build_yuki_application_runtime()` constructs the Brain runtime before loading the persistent local owner UUID. It does not accept a trusted host-authenticated local principal/session or forward one to Brain.
- `core/local_brain_application_runtime.py::build_local_brain_application_runtime()` accepts an optional cloud `Principal`, but that is scoped to cloud provider authorization; it does not accept a local authenticated-session service/identity and does not forward such credentials to the worker factory.
- `automation/local_worker_runtime.py::build_local_worker_runtime()` documents `owner_actor_id` and `approval_session_id` as trusted host inputs, but defaults to `LOCAL_OPERATOR_ACTOR` and generates an in-process approval session if omitted. Its local session check compares a hash against a fixed runtime value; it does not revalidate the durable BuiltInAuthService session on every task execution.
- Current runtime tests assert the local owner UUID and cloud Principal forwarding, but do not prove a host-authenticated local session is propagated, revoked, expired, or rejected before task execution.

Therefore do not treat the existing local owner UUID, cloud Principal, or generated worker approval-session token as a desktop/API login. Keep chat tool execution deny-all and worker cycles explicitly invoked. The required integration is a host-owned authenticated session/principal with live expiry/revocation, bound to the authenticated account and a durable one-time task approval digest; pass it through YukiApplicationRuntime → LocalBrainApplicationRuntime → LocalWorkerRuntime. Revalidate before each side effect and reject stale, replayed, cross-owner, mismatched-digest and post-logout execution. Separate approvals remain required for tests, source writes, self-upgrade and deployment. Add deterministic logout/revoke/disable/expiry/concurrency and crash-recovery tests before enabling execution.

Legacy branch `feat/authenticated-owner-agent-loop` was checked as a possible recovery source: it is 259 commits ahead / 2,953 behind current main and diverged, with changes concentrated in conversation runtime/API and related tools. It is not a safe merge or cherry-pick unit for the missing Brain-to-worker host authentication handoff.

Memory PR #1599 remains a draft 62-file candidate on an obsolete integration base; account-erasure PR #1598 and broad conversation-erasure PR #1606 also remain draft/non-mergeable integration candidates with explicitly documented external-storage, scheduler, recovery and privacy-review gaps. Do not wholesale merge these branches. Port only isolated, testable invariants after exact-main validation.

For commit `e9d568da41f2978eec5cf3a62ac690bda830206b`, the latest exact-SHA refresh found 17 push-triggered workflows queued or pending, including Yuki quality gates, built-in authentication security tests, native desktop packages, durable workflow store tests, and specialist/recovery gates. No pass is claimed while these runs remain queued. The preceding commit's replacement runs were cancelled by the subsequent push; cancellation is not a test failure or a pass.

No source implementation is committed by this reconciliation. The connected GitHub workflow interface can report CI but does not provide a local test runner or an authenticated host-session integration harness here. Do not commit a non-trivial authorization change until deterministic tests and exact-head CI can validate it.



### Repository-wide continuation audit — 28 December 2026 (08:00 UTC main snapshot)

This continuation refreshed the default-branch head, the first 100 most recently updated open PR search results, the first 100 open issue search results, and all 17 push-triggered workflow runs associated with the current main commit.

- Current default branch: `main`, commit `b110c6a85c37533dcbf172917aead02c5bc0ddb0` (`docs: record authenticated worker handoff blocker`). The lightweight `main.py` dispatcher remains the canonical entry point for chat, terminal, desktop, web/API and CLI surfaces. Keep domain logic in modular packages.
- The 17 workflow runs attached to that exact commit were all reported as `queued` at this refresh. Job-level inspection confirmed that the authentication security suite (2 jobs), Yuki quality gates (13 jobs), and supervised worker recovery (2 jobs) had not started. Do not infer a pass or production readiness from queued status.
- PR #1602 (skill metadata and quality-gate fixture integration) remains open on an obsolete integration base. The bounded metadata validator is already present on current main; the previously inspected exact-head quality gate failed four unit-test shards. Review any remaining fixture-only fixes individually against current-main behavior; do not merge the stale branch wholesale.
- PR #1429 (timezone-aware recurring schedules) remains open on an obsolete base. Current main already has recurrence rules, owner-scoped schedule storage/outbox, authenticated schedule API and an explicit dispatcher. The missing capability is a supervised scheduler host adapter with trusted owner enumeration, per-owner live authorization/erasure checks, per-occurrence approval, bounded catch-up, durable lease fencing, idempotent restart recovery and supervised shutdown. The current launcher intentionally does not start this scheduler.
- PRs #1593 and #1595 remain draft intelligence-assessment and preference-learning integration candidates on obsolete bases. Current main already contains the intelligence roadmap/status foundation and owner-scoped preference-learning primitives. Reconcile only missing, independently testable behavior; do not replace current implementations wholesale.
- PRs #268–#271 form an old stacked local-auth chain. Current main has the built-in authentication/session primitives, but the separate host-authenticated local worker handoff remains missing. The existence of session-retention or storage-hardening patches in the old chain does not establish that authenticated identity, expiry and revocation are propagated through the application/Brain/worker composition.
- PR #1570 (provider-health probe outcome accounting) remains a narrow candidate, but its head is 278 commits ahead and 2,206 behind main, with divergent history. Earlier exact-head quality evidence included failures. Rebase/reconcile the small behavior and tests against current main before considering any isolated port.
- PR #1498 (shared Yuki application runtime) is an old draft candidate. The current main already has `YukiApplicationRuntime`; its branch is not a safe integration unit. Any remaining gaps must be established by comparing current runtime contracts and tests, not by importing its branch.
- The first 100 recently updated open PR search results and first 100 open issues were reviewed as a prioritization sample, not a complete inventory. The branch inventory is also paginated; this audit does not claim every remote branch has been inspected.
- Existing high-priority blockers remain: trusted local host-session handoff into worker execution; memory snapshot/context-use lease and erasure races; isolated specialist execution and durable task recovery; pre-claim inference reservation and crash reconciliation; cross-platform persistence, desktop and release evidence.

No source-code behavior is changed by this record. No PR was created, merged, closed or retargeted; no branch was rewritten or deleted. No tests were executed in this audit. Preserve default-deny worker execution and fail-closed inference admission until their exact-main security and fault-injection gates pass. AGI/ASI remain Yuki capability objectives measured through reproducible reasoning, learning, memory, performance, decision, problem-solving, creativity, robustness and human-benefit evaluations; this repository does not claim to have achieved AGI or ASI.



### Focused provider-health PR and expanded branch audit — 28 December 2026

A direct two-file diff review of draft PR #1570 found that its core behavior is already present and more carefully integrated on current `main`:

- Current `automation/specialist_worker.py` records a failed live probe as a failed provider outcome, measures bounded probe latency, and records against the provider identity captured/resolved for that probe.
- Current main additionally resets provider context around the request, resolves and validates active/probed provider identity, handles health telemetry persistence failure explicitly, and keeps the provider availability gate closed before invoking the model handler.
- PR #1570's two-file patch is older and narrower. Its test changes the invalid-NUL-input case to expect an outcome count of one, even though current main validates and rejects that input before the probe/handler path. That assertion is not a safe port to current main. The PR branch is draft and diverged (278 commits ahead / 2,209 behind); do not merge or cherry-pick it.

The recurring-automation PR #1429 was also checked at the file-list level. Its branch adds a scheduler service, scheduler worker, health reporting, systemd examples and workflow, but deletes `tests/test_execution_receipt_store.py`. It remains 71 commits ahead / 2,275 behind current main and diverged. Its scheduler code is a design reference only until the trusted host owner registry, live per-owner authorization/erasure checks, per-occurrence approvals, bounded catch-up, durable lease fencing, idempotent recovery and shutdown behavior are independently reconciled. Restore/preserve the deleted receipt-store coverage; do not merge the branch as-is.

The branch inventory was expanded through five 100-entry API pages (500 branch entries sampled). These pages contain many potentially relevant strands for memory, isolated skill execution, evolution, model routing, desktop, MCP and provider work. This is not an exhaustive branch inventory; continue pagination and compare promising candidates to current main by exact changed files and tests rather than branch names or ahead counts alone.

The current main commit at the start of this review was `07de8f5d891aa1236b28567fa566cecc8c26db19`. Its 17 push-triggered workflows remain queued or pending at this check; the Yuki quality-gate run's 13 jobs are all queued. No test pass is claimed. The inference reservation issue #576 remains fail-closed at API admission pending a distinct owner-authorized pre-claim reserve/bind coordinator and crash-boundary reconciliation. The durable task issue #345 remains blocked on isolated skill execution and actor-attributed audit/security review.

No source behavior changed in this review. No PR was created, merged, closed or retargeted, and no branch was rewritten or deleted. No local test execution was available in this connector-only session.



### Supervised evolution and isolated-skill execution branch audit — 28 December 2026

A further branch review expanded the paginated branch sample through pages 6 and 7 (700 branch entries sampled cumulatively). Two focused candidate families were compared to the current `main`; neither is a safe wholesale merge.

**Supervised evolution worktree candidate**
- `feat/safe-self-evolution-worktrees` compares as 17 commits ahead / 3,081 behind and diverged, with only three changed files: `scripts/yuki_evolution_worktree.py`, its unit tests, and `docs/YUKI_SELF_EVOLUTION.md`.
- Its exact branch-head push workflows (four returned runs: dependency manifest audit, durable workflow store tests, workflow engine safety tests, and Yuki quality gates) completed successfully.
- The utility creates an annotated checkpoint and isolated Git worktree only from a clean checkout. It does not execute generated code, run agent-provided commands, push, merge, or deploy; committed work is preserved on cleanup. This is a useful supervised-workspace primitive, not self-improvement execution or an approval system.
- Do not cherry-pick without rechecking path/symlink and recovery-state handling against current platform policies, integrating an authenticated exact-proposal approval boundary, and rerunning the tests on current `main`. No source change was made.

**Isolated skill execution candidate chain**
- The `feat/skill-worker-fencing` head is `a3e1ce040d8ed754ddd23da62b8a316bf5d56c82`, 29 commits ahead / 3,031 behind and diverged. Its draft PR chain (#514/#515, with #516 and #518 as later dependencies) contributes strict data-only manifests, authenticated actor/approver binding, one-shot invocation approval, durable launch intents, worker lease/fencing tokens, and supervisor-scoped recovery. The exact branch-head pull-request workflow query returned 15 successful runs.
- These are promising isolated invariants, but the branch itself states that it does not launch a skill or provide an OS sandbox. The current mainline `DurableSkillWorker` still invokes the registered skill runtime in-process, and the trusted local host-session handoff remains a separate blocker. Do not wire this approval store into the worker without the authenticated host principal, live approval/fence revalidation, process supervisor, and crash/late-result tests.
- The later draft PR #519 (`feat/skill-container-request-contract`, exact head `322174644b01a4b5f8938a4a8f9ddc43be17b0e6`) compares as 83 commits ahead / 3,031 behind and adds staging, schema validation, runtime protocol, Docker request construction, and a pinned runtime image contract. Its exact-head quality gate failed on Windows while macOS and Ubuntu passed. The Windows job ran 931 tests and reported one error: `test_argv_enforces_digest_image_and_isolation_flags` rejects the runner's staging path with `staging path contains unsupported mount characters`.
- PR #519 explicitly does not yet verify the current durable approval lease, consume approval, invoke Docker, validate that the pinned image contains the expected runner, or provide process isolation. Its own instructions say not to wire it into `DurableSkillWorker` yet. Keep the entire stacked chain draft and do not merge or cherry-pick it wholesale. Fix the Windows path contract and validate it on current main before considering a narrow port.

**Current-main gate**
- The latest `main` remains `689df070490d8bf4158d0f20c2a4a70b49469b3d`. Its 17 push-triggered workflow runs were still queued or pending at this refresh; no pass is claimed for this commit.
- The lightweight `main.py` dispatcher remains unchanged as the single supported entry point. Keep runtime composition in modular packages.
- No source behavior changed in this audit. No PR was created, merged, closed, or retargeted; no branch was rewritten or deleted. No local tests were executed. Preserve default-deny skill execution and require exact-current-main CI plus platform-specific isolation and recovery tests before enabling it.



### Provider routing, workload identity and extended legacy branch audit — 28 December 2026

The branch inventory was extended through pages 8 and 9 (900 branch entries sampled cumulatively; pagination continues beyond this point). A focused parallel comparison covered task-aware model routing, workload identity, memory/learning, resource-aware inference, worker approval, and task reconciliation.

**Task-aware model routing**
- `feature/task-aware-model-routing` is a small two-file candidate (114-line provider router plus 83-line tests), only two commits ahead of its historical base but 3,031 commits behind current `main`, and diverged.
- Its privacy-first profile concept is useful, but it assumes `provider_manager.routing_registry()` and `create_routed_adapter()`. Current `ProviderRuntimeManager` does not expose either method; it exposes `catalog()`, `current_provider()`, `current_selection()`, and `create_selected_adapter()`. Its profile preferences also assume provider names and readiness semantics that must be derived from the live sanitized catalog, not hard-coded as guaranteed capability.
- Current main already has `providers/capabilities.py` and `providers/routing_policy.py` for bounded capability-aware and privacy-aware selection. Do not import the branch as-is. A safe follow-up would adapt task profiles to those existing primitives and to the actual runtime manager, preserving per-request cloud consent and never silently falling back.

**Workload identity contracts**
- `feat/workload-identity-contracts` is a focused 12-file change set (typed claims, EdDSA-only key metadata, signer/resolver/revocation/replay protocols, task and lease-generation binding, and tests), 18 commits ahead / 2,293 behind and diverged.
- Current main has `core/authorization.py` with trusted `Principal`, immutable authorization requests and fail-closed policy evaluation, but no equivalent workload credential claims/signer/key resolver/replay-state contract was found in the inspected paths.
- This is a plausible selective architecture candidate for remote worker identity, but its types do not authenticate tokens by themselves. Any port must include a concrete trusted verifier, issuer/key registry, atomic one-time replay store, revocation and rotation behavior, audience/task/lease-generation checks, and host composition. Do not add a claims dataclass alone and mistake it for authenticated identity.

**Memory, learning and semantic retrieval branches**
- `feat/yuki-memory-intelligence`, `feat/yuki-memory-retrieval`, `feature/agent-learning-orchestrator`, `feature/specialist-outcome-learning-integration`, and `feature/persistent-semantic-vector-index` are large, overlapping historical integration lines (roughly 87–191 commits ahead and over 3,000 behind current main). They modify conversation, owner memory, specialist workers, embeddings, inference, API runtime and evaluation together. Do not merge or cherry-pick these stacks wholesale.
- The current main already has owner-scoped preference learning and a consent-gated memory path; the outstanding concern remains memory snapshot generation/revocation and long-lived context-use fencing, not absence of a broad memory package. Reconcile isolated storage/retrieval or outcome-evaluation primitives only after lifecycle, attribution, deletion and owner isolation are proven against current main.

**Inference and task-reconciliation branches**
- `feat/wi-6u14-r-idempotency-task-reconciliation` is a very large divergent integration line (782 ahead / 2,293 behind) touching coordinator, task runtime, PostgreSQL stores, inference, API, and workers. It is not a safe patch unit.
- `feature/resource-aware-inference-v1` and the worker-approval branch similarly bundle device pairing, model scheduling, memory, and worker/runtime changes. Current issue #576 remains correctly fail-closed: reservation-bound API admission stays 503 until a separate authenticated pre-claim reserve/bind and crash-recovery protocol is implemented and fault-tested.
- Keep the existing exact reservation identity, generation and encrypted journal constraints. Do not port an older cancellation/release patch without checking current cancellation reconciliation and every durable/external commit boundary.

**Windows container path follow-up**
- Added a focused review comment to existing draft PR #519 (comment ID 8146466648) documenting its exact Windows quality-gate failure and requesting Windows-specific bind-mount path normalization and adversarial path tests. This did not create a PR or change any branch. The PR remains draft and must not be wired into the live skill worker until approval consumption, live fencing, image/runner verification, process supervision, and exact-current-main cross-platform tests exist.

**Current-main state**
- Current `main` at this audit is `73dc08fc7924e030b99efccd7eb8163457b5b450`. Its 17 push-triggered workflows are still queued or pending; no pass is claimed.
- `main.py` remains the small lazy dispatcher. Do not move runtime implementation into the entry point.
- No source files were changed in this audit. No PR was created, merged, closed or retargeted; no branch was rewritten or deleted. No local tests were executed.



### Approval-store and provider-routing branch reconciliation — 28 December 2026

The paginated branch inventory has now been sampled through pages 10 and 11 (1,100 branch entries sampled cumulatively; page 11 is full and pagination continues). Focused comparisons were run in parallel against current `main`.

**Provider privacy/routing candidates**
- `fix/provider-routing-privacy-boundaries` is five commits ahead / 3,099 behind and diverged. Its exact branch-head workflows (Yuki quality gates, durable workflow store, workflow engine safety, dependency manifest audit) all passed.
- Its proposed provider capability change is already present in current `providers/capabilities.py`: strict bounded iterable consumption, normalized provider identities, privacy classification, unknown-capability rejection, deterministic selection, and explicit cloud opt-in. The candidate's tests assume `ProviderManager.routing_registry()`, while current main's `ProviderRuntimeManager` uses the existing catalog and selection APIs. No code needs to be imported.
- `fix/runtime-provider-capability-routing` is 29 commits ahead / 3,095 behind and diverged. Its exact branch-head workflows also passed, but the changes overlap current `providers/capabilities.py`, `providers/catalog.py`, worker routing and tests. Reconcile any genuinely missing catalog semantics at file/function level only; do not merge the branch.
- The small task-aware routing branch reviewed earlier is similarly incompatible with the current runtime manager. Continue using the existing capability and privacy policy layer as canonical.

**Skill approval-store candidates**
- `fix/skill-approval-store-hardening` (8 commits ahead / 3,033 behind) and `fix/verify-skill-approval-sessions` (12 commits ahead / 3,033 behind) add a strict data-only skill manifest, digest-bound invocation binding, SQLite one-shot approval/launch-intent store, worker lease/fencing transitions, and tests. The first branch's four returned exact-head workflows passed; the later branch has a cancelled quality-gate run and an earlier failed quality-gate run, although its three focused supporting workflows passed.
- Current main does not contain these new `core/skill_execution_manifest.py` or `core/skill_invocation_approval.py` files. They are therefore a real candidate capability, not a duplicate already recovered.
- The candidate implementation is not yet a production execution boundary: it does not launch or supervise a sandbox process, verify runtime image contents, enforce OS isolation, or connect to the trusted desktop/web host handoff. Its SQLite approval store also calls `resolve_session()` before its own approval transaction in issue/authorize/consume paths; a session-revocation race must be addressed with a host-authenticated, revocation-linearized authorization contract rather than assuming the earlier session lookup remains live.
- The branch's recovery method only accepts supervisor-confirmed dead-worker evidence; retain that property. An expired lease alone must never authorize replay of an external side effect. Preserve uncertain outcomes as terminal until an authoritative supervisor/provider reconciliation proves safety.
- Decision: retain these branches as a selective design candidate. Before porting, add deterministic tests for logout/revocation between session validation and approval issue/consume, actor mismatch, revision change, replay, approval expiry, concurrent consumers, launch crash boundaries, and late worker results. Then integrate the authenticated host principal and a real process/container supervisor. Do not connect it to the current in-process `DurableSkillWorker`.

**Other focused branch families**
- The 1,100-entry sample includes additional portable Windows reparse-point and wheel-completeness branches, provider consent regression branches, workload-key registry branches, PostgreSQL workflow lifecycle branches, and workspace-search central authorization branches. Their names are not evidence of safety or completeness; continue reviewing exact heads and file-level diffs before any selective integration.
- Large sandbox-execution, production-security lifecycle, worker database-role separation, and reservation-recovery branches remain deeply divergent multi-subsystem stacks. Do not merge them wholesale.

**CI and current-main status**
- Canonical `main` remains `44177d98d3c5d6bb990bdca32124472cfc7debe0`.
- Its 17 push-triggered workflows are still queued or pending at this recheck (14 queued, 3 pending); no pass is claimed.
- No application source code was changed in this pass. No PR was created, merged, closed or retargeted; no branch was rewritten or deleted. No local tests were executed.
- Keep the entry point lightweight, cloud routing opt-in, skill execution default-deny, inference admission fail-closed, and all self-evolution actions subject to explicit human approval.



### Current-main skill approval and production-gate re-audit — 28 December 2026 (14:01 UTC)

This pass refreshed the canonical ref, open PR/issue inventory, runtime composition, approval implementation, and branch pages 12–14. The current `main` ref before this audit was `93296cd6292b67834a9e6f3a2e19a55731c33dbd`.

**Correction to earlier branch notes:** the selective skill manifest and invocation-approval modules are now present on `main`:
- `core/skill_execution_manifest.py` (176 lines), metadata-only validation; its module docstring explicitly says it does not import skills, access the filesystem, authorize invocations, create environments or launch processes.
- `core/skill_invocation_approval.py` (569 lines), digest-bound invocation metadata and a SQLite one-shot approval/launch-intent store.
- `tests/test_skill_invocation_approval.py` (425 lines).

They are not a production sandbox. The approval store has a concrete revocation race to close: `issue()`, `authorize_launch()`, and `consume()` call `BuiltInAuthService.resolve_session()` before opening the separate approval-store transaction. A concurrent logout/session revocation can commit between the session lookup and approval mutation. Current `core/auth.py` already has `authorize_task_execution()`, which uses `BEGIN IMMEDIATE` to serialize an authorization decision against `revoke_session()` and `disable_user()`; however, its current API ends the auth transaction before the approval-store write, so merely calling it first would preserve the cross-database race. A safe fix needs a revocation-linearized host authorization operation whose critical section covers the approval-store mutation, with explicit crash semantics and deterministic concurrency tests. Do not treat the owner UUID or process-local approval-session string as a substitute for a live authenticated session.

**Runtime composition remains deliberately incomplete:** `build_yuki_application_runtime()` builds the Brain runtime before loading the local owner ID; `build_local_brain_application_runtime()` does not accept a trusted host auth principal/session; `build_local_worker_runtime()` retains `LOCAL_OPERATOR_ACTOR` and generated approval-session defaults. The current `DurableSkillWorker` invokes the registered skill runtime in-process. Therefore the manifest/approval modules must remain disconnected from live skill execution until authenticated host handoff, process isolation, worker supervision, revocation fencing and late-result handling are complete.

**Current open production gates reconfirmed**
- #327: independent security review, durable audit delivery decision, trusted rootless Docker runner/image digest and self-upgrade rollback evidence remain outstanding.
- #345: durable task/idempotency acceptance items are checked, but skill code still executes in-process; no general autonomous task execution.
- #576: reservation-bound inference API remains fail-closed with 503 until the queued-job reserve/bind coordinator and crash-safe reconciliation acceptance are complete.
- #269: auth DB/WAL/SHM/backup permission and cross-platform acceptance remains open.
- #559: the original missing inference modules are now present on `main`; issue remains open for full current-main quality and inference test evidence, not because those modules are still absent.

**Legacy PR disposition**
- #1611/#1610 are draft stacked cloud-consent changes targeting historical integration bases, not `main`; do not merge the chain without rebasing/reconciling the exact runtime and consent boundaries.
- #1606 is a 272-file, 42k-addition draft integration; no wholesale import.
- #1599 remains a 62-file draft on an obsolete base; use its memory-lease concepts selectively, not as a merge unit.
- #1602's exact-head quality gate previously failed four jobs; its bounded skill metadata validator is already present in current main.
- #1595's preference-learning integration overlaps existing mainline owner-scoped preference storage; inspect only missing isolated behavior.
- #1593's intelligence catalog overlaps the existing model-independent intelligence status and roadmap; do not merge its broad branch.
- #1585's 299-file sandbox foundation is a large stacked integration, not a safe direct merge.
- #1583's activation-gated specialist worker change overlaps existing mainline specialist activation and worker composition.

The branch sample now reaches pages 1–14 (1,400 entries sampled; pagination continues). Pages 13–14 include the historical approval lifecycle, Docker isolation, provider routing, self-evolution, performance telemetry, model evaluation and memory branches. Branch names alone do not prove current compatibility or security.

**Current entry point and CI**
- `main.py` remains the small lazy dispatcher for chat, terminal, desktop, web and CLI. Do not move the application implementation into the entry point.
- Exact-head push workflow recheck for this audit's starting commit: 17 runs returned. 0 succeeded, 0 completed non-successfully, and 17 remain queued/pending. No full-green CI claim.
- No application source code changed in this audit; no local tests were executed. No PR was created, merged, closed or retargeted; no branch was rewritten or deleted.


### Skill approval revocation race and current-main follow-up — 28 December 2026 (14:02 UTC)

A fresh review of `core/auth.py`, `core/skill_invocation_approval.py`, its tests, and the historical skill branches confirms a concrete race that is not covered by the existing revocation tests.

**Current behavior**
- `OneShotInvocationApprovalStore.issue()` calls `BuiltInAuthService.resolve_session()` before opening its own SQLite transaction, then inserts the approval in a separate database.
- `authorize_launch()` and `consume()` likewise resolve the actor session before beginning the approval-store `BEGIN IMMEDIATE` transaction. `issue()` has the same ordering for the approver session and `workflow:approve` permission.
- `BuiltInAuthService.revoke_session()` and `disable_user()` mutate the auth database independently. A revocation can therefore commit after `resolve_session()` succeeds but before the corresponding approval-store mutation commits.
- The current tests verify already-revoked sessions and concurrent one-shot consumption, but do not deterministically pause between session resolution and approval-store transaction while another thread revokes the session. They do not prove revocation linearization for issue, authorize-launch, or consume.

**Required corrective design**
- Introduce a narrowly scoped host-auth operation that opens an auth-database `BEGIN IMMEDIATE`, validates session expiry/revocation, enabled user, actor binding, and required permission, then invokes a bounded callback while the auth write lock remains held. The callback may perform only the corresponding short approval-store transaction; it must not call back into the auth service or perform provider, filesystem, process, or network work.
- This makes the approval mutation's ordering explicit relative to `revoke_session()` and `disable_user()`: whichever obtains the auth write lock first defines whether the approval operation precedes or follows revocation. Document the crash boundary and ensure the callback's committed mutation is considered authorized at the time it occurred.
- Keep the critical section short and never hold it across a skill launch or model/provider execution. The worker/supervisor must revalidate the current approval revision, launch intent, owner, invocation digest, and live fencing lease immediately before process creation; session revocation must also cancel or fence not-yet-launched intents through a durable, idempotent revocation path.
- Do not attempt to simulate a cross-database atomic transaction by attaching two SQLite WAL databases and assuming crash-atomic commit. If stronger all-or-nothing persistence is required, co-locate auth and approval records in one transactional database or design a durable outbox/reconciliation protocol with explicit fail-closed states.

**Required deterministic regressions**
- Pause approval issue after session validation, revoke the approver session, then release the callback; assert the result follows the serialized auth-lock order and cannot create a post-revocation approval.
- Repeat for actor `authorize_launch()` and `consume()`; assert no launch intent or approval consumption is authorized after revocation wins the auth lock.
- Reverse the race (approval callback acquires the auth lock first); assert the operation is durably ordered before revocation and the subsequent revocation path fences any launch that has not started.
- Cover `disable_user()`, expired sessions, actor/approver mismatch, permission changes, callback exception, process interruption around the approval-store commit, concurrent consumers, and idempotent revocation-outbox replay.
- Assert no auth write transaction is held during process launch, skill execution, model inference, filesystem staging, or network calls.

**Legacy branch reconciliation**
- Compared eight skill-related branch heads against current `main`: `feat/skill-worker-fencing`, `feat/skill-container-request-contract`, `fix/skill-approval-store-hardening`, `fix/verify-skill-approval-sessions`, `feat/authenticated-skill-approval-policy`, `feat/atomic-skill-launch-intent`, `security/require-persistent-skill-approval`, and `security/enforce-approved-skill-runtime-at-agent-boundary`.
- The first six are narrow variants of the same manifest/approval lineage (8–83 commits ahead, 3,035 behind, all diverged). Their code is already present on current `main`; do not merge or cherry-pick the historical copies.
- The two broad security/runtime branches are 289 and 298 commits ahead respectively and 2,214 behind; each changes dozens of runtime, API, memory, provider, skill and worker files. They are not safe patch units.
- The existing #519 Windows staging-path failure remains a separate container request-contract issue. The request contract still does not launch Docker, consume/revalidate a durable approval, verify the pinned image's runner, or supervise a process. Keep it disconnected from `DurableSkillWorker`.

**Current release evidence**
- Current `main` at the start of this review: `a6697dfc5e0553094fd956e40693d47f3cfa8c14`.
- Its 17 push-triggered workflows were all queued or pending when checked; combined commit status returned no status entries. No green CI claim is made.
- Issues #327 and #345 remain open. #327 still requires independent approval-security review and trusted rootless-container evidence; #345 still blocks general autonomous execution until isolated skill execution, durable actor-attributed audit linkage, independent review, and integrated release evidence are complete.
- No source behavior changed in this review. No PR was created, merged, closed or retargeted; no branch was rewritten or deleted. No local tests were executed.


### Worker isolation, entry-point and guarded-evolution branch re-audit — 28 December 2026

This pass rechecked the canonical launcher, worker process lifecycle, trusted action dispatch, agent runtime security, guarded evolution and learning branches against current `main`. Comparisons are against the live `main` ref at the time of review; ahead/behind counts are historical branch divergence, not merge readiness.

**Canonical entry point**
- `main.py` on current main is 64 lines and remains a lazy dispatcher for chat, terminal, desktop, web and CLI. The 3-commit `architecture/canonical-main-entrypoint` branch is 3 ahead / 2,215 behind and only changes `main.py`, `pyproject.toml` and CLI packaging tests. Do not replace the current dispatcher with an old branch copy without checking current runtime routes and packaging contracts.
- `architecture/main-entrypoint-contract-tests` is 104 ahead / 2,215 behind and changes dozens of runtime files, including a 551-line `main.py` expansion. It is not a safe merge unit and conflicts with the intended thin-entry-point architecture.
- `architecture/shared-yuki-application-runtime` is 1,058 ahead / 2,215 behind and is a very broad runtime/workflow integration. Do not merge wholesale.

**Worker process lifecycle candidates**
- PR #1444 (host-injected worker process manager) and #1445 (specialist deployment composition) remain open drafts. Existing review comments already record missing activation/manifest prerequisites and the fact that fake adapters do not prove process isolation. Current main has since accumulated process-manager, launch-descriptor and IPC-authentication primitives; the remaining integration is a portable spawn-safe module-level bootstrap with bounded data-only launch descriptors, parent-owned authorization/IPC, explicit resource limits, process termination/reaping and host lifecycle ownership.
- PR #1545 adds a POSIX `fork` adapter and readiness lifecycle. Its own contract requires a single-threaded main-thread bootstrap and passes a live worker closure/runtime into the child. This is not suitable for multithreaded desktop/API hosts, does not provide Windows portability, and is not a substitute for a spawn-safe bootstrap. Keep it as a POSIX-specific reference only; do not merge the stacked branch wholesale.
- PR #1574's descriptor-relative workspace reads remain a separate security vertical slice. Any adoption must preserve platform fallback semantics, pinned-root identity, symlink/race protections and audit attribution; do not infer cross-platform guarantees from POSIX-only descriptor support.

**Trusted action and agent runtime branches**
- `feat/workload-identity-contracts` remains a focused 18-commit branch but is 2,297 commits behind and diverged. It adds workload claim/signer/resolver/replay contracts; these are not authenticated identity without a trusted issuer/verifier, key rotation/revocation, atomic replay state, audience and task/lease-generation binding, and host composition.
- `feat/agent-runtime-security` (28 ahead / 2,215 behind) and `feat/agent-execution-observability` (25 ahead / 2,215 behind) overlap the same agent task-store/result/orchestration vertical slice. Reconcile their exact interfaces and current-main behavior before considering individual files; do not import the two branches independently and create duplicate task stores.
- `feat/agent-trusted-action-dispatch` is 431 ahead / 2,961 behind and changes conversation, inference, browser, workflow, task runtime, authorization and component-registry files together. It is too broad and too far diverged for wholesale merge.
- `feat/agent-capability-orchestrator` is a small 3-commit proposal, but its `core/agent_orchestrator.py` contract must be checked against the current task runtime, result validation and durable workflow APIs before selective recovery.

**Guarded evolution and learning**
- `evolution/guarded-capability-lifecycle-v1` is 11 ahead / 2,284 behind. It adds an evolution manager and experience store. Treat it as an architectural candidate, not authorization to execute self-modification. Current Yuki's self-evolution boundary remains human-approved, exact-proposal/scope-bound and separately gated for tests, code writes and deployment.
- `feat/safe-self-evolution-worktrees` remains 17 ahead / 3,086 behind and contributes a clean-checkout isolated worktree/checkpoint primitive. It does not itself execute code or provide approval authorization. Reconcile path/symlink handling, crash recovery and proposal digest binding before reuse.
- `feat/agent-lease-renewal-coordination` adds a durable task journal/lease tests but is 7 ahead / 3,082 behind. Verify its journal transaction and fencing semantics against current task runtime before porting; a stale lease must never authorize late side effects.

**Disposition**
- No reviewed branch is a safe wholesale merge into current main. Several contain useful narrowly scoped concepts, but the security-sensitive worker and identity contracts need one dependency-ordered vertical slice and current-main integration tests.
- The canonical `main.py` remains the single lightweight startup entry point; do not move service implementations into it.
- This pass made no application source-code change and ran no local tests. No PR was created, merged, closed or retargeted; no branch was rewritten or deleted.


### Agent evaluation, memory evidence and isolated worker branch audit — 28 December 2026

**Current-main verification**
- `automation/agent_evaluation.py` (300 lines) and `tests/test_agent_evaluation.py` (235 lines) already exist on main. The implementation records reviewer-attributed, immutable-subject-digest reviews, applies ACL callbacks, enforces independent reviewer/quorum and score thresholds, supports idempotency, and has tests for revoked reviewers, concurrency, persistence and bounded review counts. The three-commit `feat/independent-agent-evaluation` branch is 3 ahead / 3,087 behind and only adds these same two files plus documentation. Do not port duplicate code; audit the current implementation's production composition and authenticated reviewer identity instead.
- `automation/agent_task_journal.py` and `automation/task_runtime.py` already provide a task journal adapter, lease renewal and recovery surfaces. The seven-commit `feat/agent-lease-renewal-coordination` branch is 7 ahead / 3,083 behind and changes the same runtime/journal vertical slice. Review its tests and invariants individually; do not merge a stale duplicate journal.
- The seven-commit `feat/provenance-aware-memory-evidence-ledger` branch adds `knowledge/evidence_ledger.py` and tests, but that module is absent from current main. It is a candidate for selective recovery only after checking evidence provenance, owner isolation, immutable source references, retention/deletion and memory-consent generation. No source was ported in this pass.
- The 32-commit `feat/isolated-agent-worker` branch adds a task store, result contract, sandbox manifest and orchestration tests. It is 2,216 commits behind and diverged. It does not constitute a safe current-main worker supervisor without a verified OS isolation boundary, authenticated host identity, resource limits, process lifecycle/reaping and cancellation/recovery integration.
- `feat/supervised-sandbox-worker-process` is 1,023 commits ahead and 2,962 behind, with broad API/runtime/provider/OAuth/worker changes; it is not a safe merge unit. The 361-commit specialist deployment branch is similarly broad and diverged.

**Intelligence and memory disposition**
- Current `docs/INTELLIGENCE_AND_AGI_ROADMAP.md` remains a capability roadmap and measurement plan, not an AGI/ASI achievement claim.
- Current-main agent evaluation is a usable foundation for measured reasoning/review quality, but reviewer identity and independent execution must be host-authenticated; a quorum score alone is not proof of correctness.
- The historical memory-evidence ledger is potentially useful for provenance and contradiction handling, but must be integrated with the current owner-memory consent and erasure-generation lifecycle. Do not create a second memory store or bypass current erasure fences.

**Repository and CI snapshot**
- Continued branch inventory through branch-search cursors 200–600: 500 additional branch names inspected, including worker isolation, provider transport, memory, OAuth, model registry, benchmark, evolution and sandbox families. Comparisons were made for 14 focused branches.
- Open repository search returned 100 open PRs and 34 open issues. The results are search-window snapshots, not an exhaustive list of every historical or closed PR.
- Latest verified main commit at review start: `d590ccdc82dd557e92a9120e149fc6e2394dc4a3`. Its 17 push-triggered workflows were all queued when checked; no passing CI result is claimed.
- Open blockers still include #327 (approval and isolated upgrade workers), #345 (durable task idempotency/lease recovery), #559 (inference quality gates), #576 (pre-claim reservation binding), #1072 (account-isolated desktop memory), and #339 (local persistence concurrency/failure semantics).

**Disposition**
- No source code was changed and no local tests were run. The current evidence does not justify importing any of these divergent branches wholesale.
- No PR was created, merged, closed or retargeted; no branch was rewritten or deleted. Current `main.py` remains the 64-line lightweight dispatcher.


### Provenance evidence-ledger security review — 28 December 2026

A focused source-and-test review of `feat/provenance-aware-memory-evidence-ledger` confirms that the seven-commit branch is a useful data-model sketch, but is **not safe to port into the live memory path yet**.

**What is useful**
- Claims start as proposals; evidence stores source/chunk identifiers, support/refute stance and optional offsets rather than copying source documents.
- Verification requires at least two distinct supporting sources, rejects recorded refutations, and asks a resolver whether referenced chunks are current.
- Owner ID is part of claim/evidence/review queries; tests cover owner separation, deletion cascade, stale evidence, refuting evidence, review history, bounds and POSIX database permissions.
- The ledger explicitly says it does not replace the memory store or knowledge graph.

**Blocking gaps found in the candidate**
- `reviewer_id` is accepted as a caller-provided string by `review_claim()` and `reopen_claim()`; there is no authenticated principal or authorization callback in the ledger. An arbitrary caller could label a review as the owner.
- The `source_is_current` callback runs while a SQLite `BEGIN IMMEDIATE` write transaction is held. A slow or external source resolver can hold the database write lock; move source resolution outside the transaction and revalidate immutable source versions/digests during a short final commit transaction.
- The candidate database has its own WAL and tables, but no shared `OwnerErasureFence`, consent-generation check, owner lifecycle lock, erasure cleanup, or backup/restore tombstone integration. Owner-scoped SQL predicates alone do not make it part of the current memory erasure guarantee.
- The candidate uses a standalone SQLite database and its own path/permission checks. It does not use the current mainline secure SQLite path preparation, parent-directory protections, or the memory service's owner lifecycle lock.
- The evidence schema stores source/chunk identifiers and offsets, but does not bind them to immutable content digests or an indexed-source revision. A resolver returning only a boolean is insufficient to establish that the reviewed evidence is the exact source version previously examined.
- The tests do not cover authenticated reviewer spoofing, erasure racing with review/write, consent revocation, concurrent source-version replacement, database-lock contention, WAL/SHM/backup permissions, or restore after tombstoning.

**Safe integration contract**
1. Keep the ledger as a separate provenance layer; do not make it a second memory store.
2. Require a host-authenticated owner principal and an explicit review capability for verify/reject/reopen; derive reviewer identity from that principal, never a free-form API argument.
3. Bind every evidence reference to a stable source revision/content digest and validate exact revision freshness.
4. Acquire the same owner lifecycle/erasure generation used by the current memory service; tombstoning must prevent new claims, evidence, reviews and restored records.
5. Never call a source/index resolver while holding SQLite's write transaction. Resolve bounded immutable evidence first, then re-check version tokens and commit atomically.
6. Add deterministic cross-owner, spoofed-review, erasure/review race, stale revision, WAL/backup permissions and crash/recovery tests before any current-main integration.

**Disposition:** no candidate files were copied, no source code was changed and no tests were run. Preserve the branch as a reference until the above contract and current-main test evidence exist. Issue #327 remains open: the current-main rootless Docker workflow referenced by its checklist is absent, and no trusted runner or immutable worker image evidence has been established. Autonomous skill execution and self-upgrade remain disabled.


### Current-main approval and worker composition gap — 28 December 2026

This pass traced the current mainline source from `main.py` through `build_yuki_application_runtime()`, `build_local_worker_runtime()`, `DurableSkillWorker`, `ApprovedSkillRuntime`, `OneShotInvocationApprovalStore`, and `BuiltInAuthService`.

**Verified mainline capabilities**
- `core/auth.py` persists opaque session-token digests, expiry, revocation and disabled-user state. Session revocation and account disable write durable rows to `auth_session_revocation_outbox`; the host may install a handler with `set_session_revocation_handler()` and retry pending deliveries with `dispatch_pending_session_revocations()`.
- `core/skill_invocation_approval.py` persists digest-bound one-shot approvals, approval revisions, durable launch intents, worker leases and monotonic fencing tokens. It refuses automatic reassignment after a claimed worker lease expires because expiry alone does not prove external side effects stopped.
- `core/durable_skill_worker.py` supports one fixed task type, single-attempt policy, lease heartbeat, conservative result persistence and ambiguous-outcome handling.
- `core/approved_skill_runtime.py` requires current persistent manifest approval for imported skills and exact-argument one-shot approval for higher-risk invocations. It does not import arbitrary entrypoints.

**Critical composition gaps**
1. `build_yuki_application_runtime()` composes Brain, conversation and owner memory but does not construct or inject a `BuiltInAuthService`, `OneShotInvocationApprovalStore`, authenticated host principal, or revocation handler.
2. `build_local_worker_runtime()` is a separate opt-in builder. It accepts trusted host-supplied actor/session values, but defaults to `LOCAL_OPERATOR_ACTOR` and generates a process-local random approval-session secret when the host omits one. Its task authorization is a local per-runtime digest fence, not a revocable authenticated account session.
3. The production durable skill path currently calls `DurableSkillWorker._invoke_with_lease_heartbeat()`, which invokes `ApprovedSkillRuntime.invoke()` directly in the same process. That runtime uses the separate in-memory `OneShotSkillApprovals` mechanism; it is not connected to `OneShotInvocationApprovalStore` launch intents or an isolated OS process.
4. `BuiltInAuthService.set_session_revocation_handler()` initializes to no handler. No handler registration or durable outbox dispatch is composed by the current application runtime. Therefore the presence of an outbox does not yet revoke/fence durable skill launch intents.
5. `OneShotInvocationApprovalStore.issue()`, `authorize_launch()` and `consume()` validate auth sessions with `resolve_session()` before opening their separate approval-store transaction. A session can be revoked between those operations. Existing tests cover already-revoked sessions and concurrent consumption, but not a deterministic validation/revocation barrier race.
6. The authentication and invocation-approval stores are separate SQLite WAL databases. Do not "fix" the race by claiming two independent commits are crash-atomic or by holding an auth write transaction across process launch/provider execution. Choose a single transactional authority or a durable, idempotent outbox/reconciliation protocol with explicit fail-closed launch states.

**Required dependency-ordered integration**
- Define a host-owned authenticated local principal/session lifecycle; do not treat the persistent workspace owner UUID or generated local approval token as authentication.
- Make approval issue/launch authorization linearizable against session revocation and account disable. Define crash behavior for the cross-store commit boundary before enabling it.
- Register and supervise durable revocation delivery; revocation must fence not-yet-launched intents and prevent stale workers from creating side effects.
- Build a portable spawn-safe worker supervisor with bounded data-only launch descriptors, parent-owned authenticated IPC, OS resource/network/filesystem restrictions, cancellation and process reaping.
- Revalidate exact invocation digest, owner, approval revision, session/revocation generation and live lease immediately before process creation and at every side-effect boundary.
- Only then compose the persistent approval store and isolated worker into the canonical runtime. Keep manual activation and default-deny tool policy until end-to-end acceptance passes.

**Required deterministic tests**
- Pause between session lookup and approval commit; race `revoke_session()` and `disable_user()` against issue, launch authorization and consumption in both serialization orders.
- Crash after each cross-database write/commit boundary and replay the revocation outbox; prove no revoked session can start a new process.
- Exercise stale approval revision, changed invocation digest, cross-owner binding, replay, worker death, late result, lease loss, process reaping and host shutdown.
- Assert auth write transactions are never held during staging, process creation, skill execution, model inference or network calls.
- Run current-main Linux, Windows and macOS tests plus rootless isolation evidence and independent security review.

**Disposition**
- No source behavior changed: the approval and worker pieces cannot safely be connected by simply adding imports or passing the workspace owner ID.
- No tests were run in this pass. Keep autonomous skill execution and self-upgrade disabled until the full host-authenticated, isolated, revocable path is proven.
- No PR was created, merged, closed or retargeted; no branch was rewritten or deleted. `main.py` remains the thin single entry point.


### Focused skill-approval branch comparison — 28 December 2026

Compared the current main approval implementation against eight historical branches, including `feat/skill-invocation-approval-binding`, `fix/verify-skill-approval-sessions`, `fix/skill-approval-store-hardening`, `feat/atomic-skill-launch-intent`, `feat/skill-worker-fencing`, `feat/verified-skill-staging`, `feat/isolated-agent-worker`, and `feat/agent-capability-orchestrator`.

**Findings**
- The three narrow approval branches are divergent historical ancestors (7, 12 and 8 commits ahead respectively, each more than 3,000 commits behind current main). Their approval implementation has only the manifest-bound one-shot approval/consume primitive. They predate the current main durable launch-intent, worker-lease and fencing-token state machine; none supplies a current-main compatible fix for the auth-session revocation race.
- The current main `OneShotInvocationApprovalStore.issue()`, `authorize_launch()` and `consume()` call `BuiltInAuthService.resolve_session()` before beginning the separate approval-store `BEGIN IMMEDIATE` transaction. The current tests verify a session that is already revoked and concurrent one-shot consumption, but do not force revocation between session validation and approval/launch state commit.
- `BuiltInAuthService.authorize_task_execution()` does serialize a task decision with `revoke_session()` in the auth database's own `BEGIN IMMEDIATE` transaction. That guarantee does not automatically extend to the separate skill-approval SQLite database.
- `feat/verified-skill-staging` adds the same seven-file manifest/approval/staging subsystem that is already present on main; it is not a safe port.
- `feat/skill-worker-fencing` is a 29-commit divergent candidate and adds durable launch/worker-fencing history, but does not supply the missing cross-database authenticated-session linearization or a production OS process supervisor.
- `feat/isolated-agent-worker` adds task orchestration/result/sandbox-manifest contracts, but does not demonstrate a current-main integrated process supervisor, authenticated host session, enforced OS isolation or lifecycle reaping.
- `feat/agent-capability-orchestrator` is a small three-commit candidate, but its interface must be reconciled with the current task runtime and result-validation contracts before selective use.

**Safe implementation constraint**
Do not solve this by merely moving `resolve_session()` into the approval database transaction, holding an auth write transaction over process launch, or making the worker claim a launch intent before the auth decision is durably finalized. The stores are separate SQLite databases; a process crash can occur between their commits. A viable design needs an explicit staged/authorized launch state, an idempotent recovery protocol, and a rule that no worker can claim or execute a staged intent until authenticated authorization is durably finalized. Revoke/disable must fence every not-yet-started intent, while already-started external work must be treated as potentially ambiguous rather than replayed.

**Required tests before enabling the path**
- Deterministic barriers for revoke/disable racing issue, authorize-launch and consume.
- Crash/restart injection between every auth-store and approval-store commit.
- Prove staged intents cannot be claimed; prove revoked sessions cannot activate or replay them.
- Verify account disable, revocation-outbox retry, duplicate delivery and worker crash.
- Preserve single-use binding, owner/actor, manifest digest, approval revision, lease fencing and no-automatic-retry invariants.

**Disposition:** no candidate branch is safe to merge or cherry-pick as a unit. No source files changed and no tests were run in this pass. Keep the execution path opt-in and fail-closed; no PR was created or merged, and no branch was rewritten or deleted.


### Intelligence learning and desktop readiness branch audit — 28 December 2026

Reviewed current intelligence, benchmark, learning and desktop modules alongside targeted historical branches and open product/learning issues.

**Learning and intelligence on main**
- `intelligence/benchmark_catalog.py` already defines nine unscored capability dimensions: reasoning, learning, memory, performance, decision quality, problem solving, creativity, human benefit, and robustness/oversight. It deliberately reports no AGI/ASI claim and prevents benchmark scores from automatically promoting models or expanding autonomy.
- `automation/agent_evaluation.py` persists bounded independent reviews, requires distinct registered reviewer identities, immutable SHA-256 subject IDs, host authorization callbacks, idempotency and quorum. Its module contract explicitly says reviewer identity and artifact digest must be bound by the host; it does not prove correctness or reviewer independence by itself.
- `learning/experience_store.py` is now schema v2, with opened-file identity/permission checks, legacy schema migration, bounded records, source-event idempotency and conflict detection, separate local-learning/model-training consent, aggregate feedback and conservative strategy summaries.
- `learning/service.py` composes owner-scoped consent, experience, preference and proposal services behind the owner erasure fence. `automation/task_runtime.py` already captures a consent epoch before committing an outcome and sends an idempotent source-event ID to the learning service after task completion.
- `learning/insight_engine.py` creates deterministic recommendations from validated content-free aggregates; `learning/improvement_proposals.py` persists bounded, evidence-digest-bound advisory proposals. These proposals cannot modify code, permissions, skills or deployments.
- Current main tests for the benchmark catalog and agent evaluation cover defensive copies, non-promotion policy, quorum, reviewer spoofing, authorization failure, reviewer revocation, idempotency and bounded concurrent submissions.

**Historical learning/benchmark branch disposition**
- `learning/experience-insight-engine-v1` and `learning/task-outcome-integration-v1` are 15 and 9 commits ahead respectively, but both are divergent and more than 2,200 commits behind. Their schema-v1 experience ledger lacks current main's schema-v2 opened-file validation, source-event idempotency and migration rules. Their task-runtime patch predates the current consent-epoch and outcome-event reconciliation path. Do not port wholesale.
- `learning/opt-in-experience-ledger-v1` is a six-commit divergent ancestor with the same older ledger; current main is materially hardened.
- `learning/improvement-proposal-store-v1` (179 ahead / 2,289 behind) and `learning/independent-review-proposals-v1` (315 ahead / 2,289 behind) are broad multi-module integrations touching API, coordinator, task runtime, UI and proposal review. Main already has a narrower owner-scoped advisory proposal store and separate independent review engine. Reconcile any isolated new invariant against those contracts; do not import the large branches.
- `feature/agent-learning-orchestrator` (94 ahead / 3,040 behind) mixes memory, embeddings, devices, inference workers, task routing and evaluation. It is not a safe merge unit; its ideas require separate current-main security and lifecycle review.
- `feat/versioned-benchmark-registry` (369 ahead / 3,101 behind) is a broad historical integration with model/agent/cloud/deployment changes, not a focused benchmark patch. `feature/native-intelligence-assessment-v1` (1,310 ahead / 2,220 behind) changes more than a hundred runtime, API, worker, provider, memory and workflow files. Neither is safe to merge wholesale.
- `feat/unified-frontier-intelligence` (96 ahead / 3,091 behind) has useful evidence-verification and provider-adapter concepts, but its broad divergent provider/agent/continuity changes require isolated contract-level review before any port.

**Desktop product readiness**
- Current main already has `ui/desktop/onboarding.py`, a persisted sequential first-run state machine, and `ui/desktop/launch.py` integrates a Welcome/readiness/provider/privacy/permissions/first-conversation flow. The onboarding state stores progress metadata, not credentials or permission grants.
- Current desktop runtime includes deferred provider construction, OS-keyring-backed account sessions, encrypted memory, stale-session callback fences, explicit voice lifecycle and retryable shutdown. This is a substantial desktop foundation, not proof of a signed production installer.
- `ui/desktop/PACKAGING.md` documents Windows/Linux developer bundles and current CI package smoke tests, but lists clean-machine install/upgrade/uninstall/rollback, code signing, Linux distribution format, complete SBOM coverage, credential-store compatibility, backup/restore, accessibility and GUI failure-path tests as release blockers.
- Historical onboarding branches are stale/divergent: `feat/desktop-onboarding-readiness-2026-10-26` (23 ahead / 3,131 behind), `feat/desktop-onboarding-state-machine` (46 ahead / 2,327 behind), and `feat/unified-first-run-runtime` (545 ahead / 3,126 behind). Main already contains the focused onboarding state machine; the unified branch is far too broad and expands `main.py` by hundreds of lines, contrary to the canonical thin-dispatcher contract.
- `feat/native-desktop-package-ci` is 12 commits ahead / 2,957 behind. Its package-workflow ideas need comparison with the current native package workflow and platform artifacts before any selective CI port.

**Open product gates**
- Issue #347 remains open. Main has the onboarding flow and developer packaging documentation, but production acceptance still requires clean-machine lifecycle tests, signed artifacts, Linux distribution strategy, keyring compatibility, migration/backup/restore and GUI accessibility/failure tests.
- Issue #1112 remains open for proactive monitoring/alerts. The issue's own acceptance contract still requires production composition of owner-scoped alert/preference stores, real idempotent transport, scheduler ownership/shutdown and cross-process tests. Do not enable notifications or a background scheduler by default.
- Issue #339 remains open for cross-process persistence and failure semantics. Current main's individual stores have stronger locks and atomic writes, but each writer and backup/restore boundary still needs repository-wide crash, disk-full, concurrent-process and recovery acceptance.

**Disposition**
No historical branch is a safe wholesale merge. Current main already contains much of the learning and onboarding functionality previously left behind; remaining work is integration and production acceptance, not duplicating the old package. No source files changed and no tests were run in this pass. No PR was created, merged, closed or retargeted; no branch was rewritten or deleted.


### Worker execution and approval production gate revalidation — 28 December 2026

Revalidated the current-main implementation and searched historical worker/approval branches after the previous integration audit.

**Current-main facts**
- `automation/worker_process_manager.py` is a host-injected process lifecycle manager. Its adapter contract delegates process creation, environment construction, OS isolation, resource limits, signals and secret delivery to the deployment host. It explicitly says test fakes do not prove isolation.
- `automation/worker_supervisor.py` runs bounded finite cycles and explicit lease recovery; it does not create background threads or autonomously retry uncertain tasks.
- `core/durable_skill_worker.py` still calls `self.runtime.invoke(skill_name, argument)` in the worker process. It enforces fixed `skill.invoke`, one attempt, lease heartbeat and metadata-only result persistence, but it is not an OS-isolated skill executor.
- `core/skill_invocation_approval.py` persists exact invocation bindings, one-shot approval state, durable launch intents, worker leases and fencing tokens. However, `issue()`, `authorize_launch()` and `consume()` resolve the actor/approver session in the auth database before opening the approval database transaction. The auth DB and approval DB do not share an atomic commit.
- `tests/test_skill_invocation_approval.py` covers already-revoked sessions, wrong actor, stale approval, binding mismatch, concurrent consumption, lease fencing and recovery. It does not deterministically pause between session resolution and approval transaction commit to test revocation/disable races.
- The current mainline worker process manager is a lifecycle seam, not an implementation of a trusted spawn-safe bootstrap, OS sandbox or durable approval-to-process handoff.

**Historical branch disposition**
- `feat/durable-worker-central-authorization` (151 ahead / 2,303 behind) is a broad divergent change across task runtime, authorization, workload credentials, browser/MCP, skill worker and API composition. It is not a safe merge or cherry-pick unit.
- `feat/worker-approval-credential-broker` (109 ahead / 3,041 behind) and `fix/approval-broker-worker-identity` (125 ahead / 3,041 behind) bundle approval brokers with inference, device, memory, API and worker changes. They are broad historical integration stacks, not narrow current-main fixes.
- `fix/revalidate-actor-before-approval-consume` (17 ahead / 3,042 behind) is an older approval/manifest implementation predating the current persistent launch-intent and fencing store; its files appear as a historical divergent subsystem, not a patch compatible with current-main schema and runtime.
- `feat/host-worker-process-manager` and `feat/specialist-worker-readiness-handshake` are broad, divergent worker/runtime integrations. Their process-manager and readiness concepts are represented in current main; no wholesale import is justified.
- Other worker branches include claim-bound approval, POSIX adapters, worker fleets and central authorization. Any candidate must be reviewed against the current runtime/lease contracts and Windows/macOS/Linux spawn semantics before selective recovery.

**Issue #327 release gate**
- Confirmed `.github/workflows/phase144-rootless-docker.yml` and `.github/workflows/phase137-rootless-podman.yml` are absent from current main.
- The required trusted self-hosted `yuki-rootless-docker` runner, immutable approved worker image digest and evidence for non-root execution, read-only filesystem, no network, resource limits, secret non-forwarding and cleanup are not established by the inspected mainline files.
- Keep autonomous skill execution, general autonomous task execution and self-upgrade disabled. Ordinary CI and an injected test adapter are not substitutes for runtime isolation evidence.

**Required next implementation sequence**
1. Define a host-owned authenticated worker principal/session with expiry, revocation and owner binding; do not treat workspace owner UUID or caller-provided worker ID as authentication.
2. Design crash-recoverable approval finalization across the auth and approval stores. A worker must not claim a staged launch intent until the authenticated authorization decision is durably finalized. Revocation must fence not-yet-started intents; already-started external work is uncertain and must not be replayed.
3. Add deterministic barrier tests for session revocation/account disable racing with approval issue, launch authorization and consume, plus process-crash injection between cross-store commits and outbox replay.
4. Implement a portable spawn-safe supervisor with bounded data-only launch descriptors, parent-owned authenticated IPC, immutable image digest, OS-enforced filesystem/network/resource restrictions, cancellation, process reaping and late-result rejection.
5. Revalidate owner, task, invocation digest, manifest/artifact digest, approval revision, session generation and lease fence at launch and every side-effect boundary.
6. Run exact-head Linux, Windows and macOS tests plus trusted rootless container fault-injection and independent security review before enabling the worker path.

**Disposition**
No historical branch is a safe wholesale merge. No source implementation changed and no tests were run in this pass. No PR was created, merged, closed or retargeted; no branch was rewritten or deleted.


## Worker authorization and memory lifecycle branch re-audit — 28 December 2026

A focused parallel comparison against canonical `main` revisited six existing branches:

- `fix/local-worker-security-bootstrap`: 535 commits ahead / 2,304 behind, diverged; broad changes spanning API composition, authorization, worker/task runtime, browser tools, audit infrastructure and PostgreSQL security. It is not a safe cherry-pick unit.
- `feat/durable-worker-central-authorization`: 151 ahead / 2,304 behind, diverged; introduces workload identity/credential issuer-verifier and authorization gateway dependencies alongside broad task/runtime changes. The concepts are relevant, but identity claims alone do not establish a trusted host session, revocation, atomic replay protection, or process isolation. Review the complete trust chain before selective recovery.
- `fix/fence-expired-authorization-workers`: 781 ahead / 2,968 behind, diverged; broad changes across conversation, tools, provider and runtime boundaries. Not safe to merge wholesale.
- `test/memory-lifecycle-invariants`: 190 ahead / 3,042 behind, diverged; large overlapping memory, embedding, inference, device, API and reasoning integration.
- `fix/memory-retrieval-lifecycle-revalidation`: 193 ahead / 3,042 behind, diverged; substantially overlaps the preceding memory integration and is not an isolated patch.
- `feat/evolution-planner-approval-gate`: three commits ahead / 3,093 behind, diverged; a narrow planner plus tests and documentation. Its approval gate is a useful design reference, but caller-supplied actor identity is not trusted authentication and cannot authorize execution.

Current-main source recheck:
- `main.py` remains a 64-line lazy dispatcher. Keep it as the single user-facing entry point; domain/runtime composition belongs in modular packages.
- `automation/local_worker_runtime.py` still defaults `owner_actor_id` to `LOCAL_OPERATOR_ACTOR` and generates a process-local approval-session token when none is supplied. Its own contract says hosts must provide trusted authenticated inputs. This is not yet a revocable authenticated host session.
- `core/conversation_service.py` still has a conversation-generation lease heartbeat, but that is distinct from the owner-memory consent/erasure generation lease required to protect a retrieved memory snapshot through every model/tool dispatch and persistence boundary.
- The existing AGI/ASI roadmap already defines measurable capability dimensions and explicitly separates consented everyday learning from silent model-weight retraining. Preserve those gates.

Decision: do not merge or cherry-pick any of these branches as a unit. Prioritize a host-issued, revocable local principal and durable worker handoff; then close memory snapshot-generation fencing. Keep side-effecting execution fail-closed until exact-current-main race, replay, cancellation and recovery tests pass. No autonomous code promotion, merge or deployment.

This was a repository comparison and source-contract review only; no application source was changed and no tests were executed in this pass. No PR was created, merged, closed or retargeted; no branch was rewritten or deleted.


## Mainline reconciliation update — 2026-12-31 (sandbox and SQLite security)

**Verified canonical main HEAD at review:** `870d40a07845874f603c90593c2ce46a713f74e9`.

### Durable skill execution / PR #1585 / issue #345

- Current main's `core/durable_skill_worker.py` still calls `ApprovedSkillRuntime.invoke()` in-process after claiming a durable `skill.invoke` task. The worker enforces one attempt and lease heartbeats, but a heartbeat failure cannot terminate an already-running in-process skill call.
- Main separately contains an opt-in `GateFirstDockerSandboxExecutor` with exact task/spec/worker binding, operator-owned Linux host preflight, gate-only Docker lifecycle and bounded post-exec monitor.
- The durable worker does not yet dispatch through that gate-first executor. These are separate code paths; the existence of the gate-first implementation is not evidence that durable skill invocations are sandboxed.
- PR #1585 is an open draft with 1,019 commits and 299 changed files, based on `integration/digest-bound-sandbox-evidence`, not main. It reports mergeable=true against that historical base, but includes legacy sandbox API/automation paths absent from canonical main and describes its own execution path as disabled by default / not production-ready.
- **Decision:** no wholesale merge. Keep arbitrary imported/untrusted skill execution disabled. Integrate only after a durable launch-intent protocol binds owner, task, worker claim, lease generation, execution-spec/image/argv digests, workspace and one-shot approval; persist exact container identity; reconcile cancellation, revocation, lease loss and restart; and verify artifact provenance, bounded output, fault/race tests, exact-head CI and independent security review.
- PR #1585 and issue #345 were updated with this review. No PR was created, merged, closed or retargeted.

### SQLite storage security / issue #269

- Canonical `core/sqlite_file_security.py` now opens a validated POSIX parent directory and creates/opens the database relative to that directory descriptor, rejecting unsafe parent ownership/modes, symlinks, non-regular files and hard links; POSIX DB files are tightened to 0600.
- This improves the earlier parent-path race boundary, but the descriptor is closed after the preparation helper returns and before the caller's SQLite connection opens by pathname. It therefore does not pin the final SQLite open to the same directory/file identity.
- Windows ACL enforcement remains explicitly delegated to profile/installer policy; this repository code does not establish or verify a protected DACL on the database and parent directory. Existing POSIX tests do not prove Windows ACL behavior.
- **Decision:** issue #269 remains open. Do not claim cross-platform private-storage guarantees until a Windows ACL implementation and installer integration are independently tested, and the POSIX SQLite open-time identity race is closed or explicitly mitigated.

### Branch sampling

Targeted branch searches for `security` and `sandbox` returned numerous historical candidates, including `security/sqlite-pinned-parent-dir-20261123`, `security/windows-sqlite-acl-design`, `feat/sandbox-execution-runtime-composition`, `feat/supervised-sandbox-worker-process`, `integration/approval-bound-sandbox-execution-foundation`, and `integration/digest-bound-sandbox-evidence`. These searches are targeted inventories, not a full audit of every branch or commit. None was merged in this update.

### CI snapshot

The full quality-gate run `52913053676` was still queued when last inspected (25 jobs queued). A separate workflow-engine safety run completed successfully. This is not a full-suite pass, nor a production sign-off. No local test run is claimed.

**Next gate:** complete durable-worker-to-gate-first orchestration with persistent launch/recovery semantics; finish Windows SQLite DACL enforcement and POSIX open-time identity protection; then re-run exact-head cross-platform quality gates. Keep `main.py` a lightweight dispatcher and keep security/business logic modular.


## Mainline reconciliation update — 2026-12-31 (inference, erasure, dependency PR)

**Verified main HEAD:** `f5d802d2ecf0e7363954a73f252275024aa376c7`.

- Issue #576 rechecked: reservation-bound worker claims, exact reservation/fencing checks, lease coupling, encrypted operation journal, cancellation release intents and revocation fencing are present. Owner-authorized pre-claim reserve/bind orchestration and crash-boundary recovery are not complete. Production admission remains fail-closed with `503 reservation_bound_admission_unavailable`; no changes weaken claim-token fencing or replay uncertain provider mutations.
- PR #1088 remains a stacked draft based on `feat/inference-job-reservation-binding-20261121`, not main. No wholesale merge.
- PR #1598 remains a stacked draft based on `integration/approval-bound-sandbox-execution-foundation`. Main's new authenticated learning erasure route is not account erasure. Complete account erasure still requires coordinated fencing/deletion across conversations, memory, learning, devices, OAuth, exports, logs, backups and replicas, with independently verified receipts. PR #1598 was updated with this reconciliation; no merge.
- PR #1614 is the only reviewed item in this batch based directly on main, but its base SHA is stale (`215dd7ec58e186c50d2489eb32d4e6083240ae7d`) and its optional image/vision requirements make a major OpenAI SDK range change to `>=3.76.0,<4.0`. Its previous exact-head CI had failures. A Dependabot rebase was requested; do not merge until refreshed exact-head dependency and adapter compatibility checks pass.
- Exact-head workflow snapshot for `f5d802d`: workflow-engine safety tests passed; Windows authentication tests passed; Ubuntu authentication tests, 25-job quality gate, desktop packaging and most other jobs were still queued. No full-suite pass is claimed.
- Targeted historical branch searches were made for security, sandbox and inference. These inventories surface candidates but do not establish that every branch was reviewed. No branch was merged or deleted.

No new PR was created and no PR was merged. Keep `main.py` as the lightweight lazy dispatcher. Continue to prioritize durable sandbox integration, the reservation admission saga and full account-erasure recovery before enabling the corresponding production capabilities.


## Mainline reconciliation update — 2026-12-31 (device enrollment)

**Verified main HEAD before this note:** `76cf06c3190188f3f21cfba835c47da74fd18670`.

### Issue #566 — owner-authenticated device pairing API

The originally missing enrollment HTTP flow is now present in canonical main:

- `POST /v1/devices/pairing-challenges` requires the authenticated browser session and derives the owner from that session; request body must be empty.
- `POST /v1/devices/pair` consumes the single-use challenge and returns the device bearer credential once.
- Pairing challenges and source attempts use persistent bounded rate limits in `DevicePairingService`; direct ASGI peer address is used rather than trusting forwarded headers.
- Responses include `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.
- Owner device listing and revocation are scoped to the authenticated owner; worker endpoints use a separate device bearer credential.
- Existing `tests/test_inference_api.py` covers unauthenticated challenge rejection, one-time pairing, per-owner challenge limits, per-source invalid-pairing limits, owner isolation, worker/browser credential separation, and reservation fail-closed admission.

**Remaining release work:** device-agent token custody is still environment-variable based (`YUKI_DEVICE_TOKEN`) rather than an injected OS credential-store provider. Do not add plaintext token files or silently fall back to environment/config storage. Implement and test a credential-provider protocol plus supported Windows Credential Manager, macOS Keychain and Linux Secret Service adapters before describing native vault custody as supported. Public deployment additionally requires trusted TLS/reverse-proxy controls and operational monitoring; the launcher remains loopback-only by default.

Decision: issue #566's core API implementation is present, but keep the issue open until credential custody, exact-head cross-platform CI, and deployment-side acceptance are verified. This is a source/test reconciliation, not a claim that a production enrollment deployment has been certified.

### Exact-head CI snapshot

For main `76cf06c`, the quality-gate matrix was still queued (25 jobs); the desktop packaging workflow had one Windows job in progress and Ubuntu queued. No full-suite pass is claimed. The next docs-only reconciliation commit will trigger a new exact-head workflow snapshot.


## Mainline reconciliation update — 2026-12-31 (device credential custody)

Main HEAD after the device-vault implementation: `e6b380d5ad4342345ae9a717d0a6e5872fae1c37`.

The earlier issue #566 note identified environment-variable token custody as a remaining gap. That gap has now been addressed in main:

- `core/device_credential_store.py` explicitly constructs the current OS's Windows Credential Manager, macOS Keychain or Linux Secret Service backend; it does not use keyring automatic backend selection.
- Tokens are keyed by a SHA-256 digest of the local owner namespace plus paired device ID. The local owner ID is a namespace, **not authentication proof**; the OS account and native credential manager are the local trust boundary.
- `yuki device-credentials store/remove` imports through a hidden prompt, requires confirmation for replacement/deletion, verifies persistence/deletion, and does not print tokens.
- `yuki device-agent --device-id DEVICE_ID` retrieves the token from the native vault. The old `YUKI_DEVICE_TOKEN` environment-token path is removed.
- The `device-agent` optional dependency group provides keyring without adding it to the minimal core installation.

Release gates still outstanding: exact-head CI, real native backend acceptance on Windows/macOS/Linux, Linux Secret Service session availability, recovery and revocation operations, and public TLS/reverse-proxy deployment evidence. Unit fakes do not establish native OS integration. No production certification is implied.


## Mainline reconciliation update — 2026-12-31 (desktop lifecycle and reservation branch audit)

**Verified main HEAD before this note:** `2b9b018e64740aa009bcc59ba595b36b0643066e`.

### Desktop lifecycle / historical PRs

- PRs #1478 and #1479 were rechecked against current launcher, provider-manager and desktop lifecycle code. The web/desktop canonical dispatch and provider ownership behavior are already represented in main; neither historical branch is a safe wholesale merge.
- A missing failure-ordering guarantee was selectively implemented on main: when desktop session revocation fails, dependent resources remain open so revocation can be retried. Regression coverage is in `tests/test_desktop_lifecycle.py`. Implementation commit: `2b9b018e64740aa009bcc59ba595b36b0643066e`.
- PRs #1478, #1479, #1491, #1492 and #1495 were closed as superseded after source review; no merge was performed. The 100-specialist catalog, local Brain runtime and canonical CLI are already present in current main.

### Reservation branch comparison / issue #576

Compared the following historical branches against current `main`:

- `feat/wi-6u14-p-dispatch-reservation-recovery`: 766 ahead / 2,491 behind; 205 changed files.
- `feat/wi-6u14-q-coordinator-dispatch-recovery`: 771 ahead / 2,491 behind; 205 changed files.
- `feat/wi-6u14-r-idempotency-task-reconciliation`: 782 ahead / 2,491 behind; 205 changed files.
- `feat/authorized-resource-reservations-v2`: 21 ahead / 3,229 behind; 14 changed files.
- `feat/inference-reservation-lease-fencing-20261121`: 46 ahead / 2,516 behind; 12 changed files.

All five comparisons are divergent. These are historical snapshots, not merge candidates. Do not merge or cherry-pick their files as a unit. Recover only narrowly scoped changes after checking current interfaces, transactional boundaries and tests. Issue #576 remains fail-closed: `POST /v1/inference/jobs` must continue returning `503 reservation_bound_admission_unavailable` until the owner-authorized pre-claim reservation saga and cross-database crash/replay/cancellation/revocation recovery are implemented and verified.

### Exact-head CI snapshot

For `2b9b018e64740aa009bcc59ba595b36b0643066e`, the latest observed push workflow inventory contained 17 runs: two completed successfully and 15 remained queued. The 25-job `Yuki quality gates` matrix was still queued. This is not a full-suite pass and does not certify the desktop lifecycle change or production readiness.

No new PR was created. No historical reservation branch was merged. Keep `main.py` a lightweight dispatcher; preserve the current worker-claim and owner/revocation security fences.



## Mainline reconciliation update — 2026-12-31 (pre-claim reservation candidate audit)

**Verified main HEAD before this note:** `572c5de68a662903e4118e9babe4b2994c9e054c`.

### PR #1606 / issue #576

Reviewed the reservation-related files in draft PR #1606 at exact head `96eacbaa6c8d3a213689472cc05d0b3edcfd6700`. The PR is based on `fix/knowledge-runtime-protocol-contracts-dec19` at `b2a7f2b338e183df958b94c6220bd112483c2d79`, not main, and spans 1,064 commits / 272 files. Its reservation implementation is a design reference only, not a safe merge candidate.

Specific incompatibilities found in the candidate:
- The new reservation-intent table stores intent fields/idempotency in plaintext rather than using main's encrypted operation journal and authenticated associated-data contract.
- The reconciler calls the historical reservation API with an owner ID and no persisted reservation secret. Current main requires a resolved authenticated owner session and a recoverable reservation secret. An owner ID is a namespace, not an authentication credential.
- The candidate HTTP route trusts client-supplied memory/CPU/GPU quantities. Admission must derive requirements from a trusted server-side model/resource policy.
- The candidate can return a queued job after one incomplete reconciliation attempt, and the API returns HTTP 201 without proving that the exact active reservation generation was bound. This contradicts main's worker-claim invariant.
- Its exception/relookup path does not demonstrate authoritative resolution of every ambiguous provider outcome or fault-injection coverage across the current pairing/jobs DB → reservation-ledger lock order.

Decision: do not merge or cherry-pick #1606 wholesale. Preserve the production 503 guard on `POST /v1/inference/jobs`. A safe port still requires encrypted immutable pre-claim intent/outcome, trusted resource requirements, stable provider idempotency and secret custody, authoritative ambiguous-outcome resolution, exact reservation-generation binding, and durable cancellation/revocation compensation. Keep the worker claim-token fence unchanged.

The audit was recorded on issue #576 (comment `8247108207`) and PR #1606 (comment `8247108810`). No PR was created, merged or closed, and no test execution is claimed.


## Mainline reconciliation update — 2026-12-31 (durable sandbox execution and Phase 137)

**Verified main HEAD before this note:** `1658b7eadb9d576659a7d9c4ce7b006b4263f774`.

### Issue #345 / PR #1585 — isolated execution boundary

Current mainline source review confirms:
- `core/durable_task_engine.py` provides durable task persistence, idempotency, dependencies, leases and event records; it does not execute arbitrary task payloads.
- `core/durable_skill_worker.py` only accepts the fixed `skill.invoke` type and enforces single-attempt execution, but its `_invoke_with_lease_heartbeat()` still calls `ApprovedSkillRuntime.invoke()` in-process.
- `core/gate_first_sandbox_executor.py` is a separate opt-in execution path requiring Linux host preflight, trusted execution evidence, an execution-gate session, Docker lifecycle management and bounded post-execution monitoring. It is not integrated into the durable skill worker.

Therefore arbitrary imported/untrusted skill execution remains blocked. The current safe state is a coordination worker with restricted in-process approved skill dispatch plus a distinct opt-in gate-first sandbox executor; it is not an integrated isolated execution service.

PR #1585 (`integration/approval-bound-sandbox-execution-foundation`) was reviewed for its exact-task fingerprint, authenticated one-shot approval, owner-scoped submission, dedicated `sandbox.execution.v1` worker, audit lifecycle and process supervisor. Against current main its branch is 1,636 commits ahead / 2,411 behind; GitHub's compare response is capped at 300 changed files. Its own description still lists missing host-side runtime attestation, independent isolation validation, per-user quotas, real rootless UID/GID acceptance and multi-host coordination. Do not merge or cherry-pick wholesale. Recover narrow modules only after rebasing the contracts conceptually onto current main and adding focused integration/fault tests.

Issue #345, issue #331 and PR #1585 received follow-up review comments (IDs `8247172512`, `8247173153`, and `8247173659`). No PR was created, merged or closed.

### Issue #331 — Phase 137 rootless Podman

The current recursive main tree does not contain `.github/workflows/phase137-rootless-podman.yml`, `automation/isolated_upgrade_worker.py`, or `automation/self_upgrade_coordinator.py`. The issue's required dedicated runner, protected environment, digest-pinned image provenance, actual workflow dispatch and independent isolation review remain unverified. Keep autonomous self-upgrade and promotion disabled. A PR-triggered CI run is not a substitute for the dedicated host acceptance workflow.

### Exact-head CI

The 17 push workflows for `1658b7eadb9d576659a7d9c4ce7b006b4263f774` were queued at the last check. The Yuki quality-gate matrix contained 25 queued jobs. No full-suite pass is claimed.


## Mainline reconciliation update — 2026-12-31 (account-erasure runtime integration)

**Verified main HEAD before this note:** `5227baf4519ec488da8496bc058dd13af0fca5b3`.

### PR #1598 — account erasure lifecycle

Current main contains:
- `core/account_erasure_ledger.py`: durable owner-bound request/stage ledger, stage ordering, leases, recovery-token digest lookup, owner tombstones and evidence-verifier contract.
- `core/account_erasure_receipts.py`: durable HMAC-signed, single-use stage receipts; signing keys are supplied by trusted host composition.
- `core/owner_erasure_fence.py`: shared owner-work fencing used by selected runtime writers.

These are foundations, not an account-erasure product flow. The ledger module explicitly performs metadata orchestration only; it does not delete data, revoke remote credentials, purge backups or claim completion. The current `api/runtime.py` and `api/launcher.py` do not compose an authenticated account-erasure API, coordinator, worker or supervisor. The current authenticated `DELETE /v1/learning` endpoint is learning-data deletion only and must not be represented as account-wide erasure.

PR #1598 (`privacy/account-erasure-contract-clean`) proposes the missing intake/status API, coordinator, worker/supervisor and cross-store adapters. It is based on `integration/approval-bound-sandbox-execution-foundation`, not main; exact-head comparison reports 1,871 commits ahead / 2,412 behind, with the compare API capped at 300 changed files. It touches 64 files across auth, conversation, OAuth, knowledge, desktop backup, device pairing, learning and runtime composition. It is not safe to merge or cherry-pick wholesale.

A follow-up review was recorded on PR #1598 (comment `8247236619`). Port only narrow components after current-main contract reconciliation and tests. Required gates before enabling an endpoint: authenticated owner intake and recovery; immediate owner work fencing and session revocation; every writer bound to the same fence; independently verified stage receipts; idempotent per-store deletion; encryption-key destruction only after dependent artifacts are purged; exports/logs/backups/replicas; crash/retry and partial-failure recovery; permanent restore tombstone; and exact-head CI plus independent security review. Never report account erasure complete until every required stage has independently verifiable completion evidence.

No PR was created, merged or closed. No tests are claimed as run.


## Mainline reconciliation — recurring automation PR #1429 (31 December 2026)

- Rechecked PR #1429 head `2b42a590ed02171f127721073a53ae85d831c286` against main `94285ac33edf5c8584818a68089c9f656fbd3325`: 71 commits ahead / 2,480 behind; GitHub currently reports the PR non-mergeable.
- Current main already contains the timezone-aware `automation/recurrence.py`, `automation/recurring_dispatcher.py`, and authenticated `api/recurring_automation.py` path, using `RecurringAutomationStore`. The historical branch proposes a separate `recurring_job_store.py` / scheduler stack and broad UI, runtime, deployment, and test changes.
- The PR diff deletes `tests/test_execution_receipt_store.py`, which protects owner scope and append-only receipt integrity. That deletion must not be ported.
- Mainline recurrence remains authoritative. Any residual scheduler capability must be reconciled file-by-file against the current store, approval, owner-authentication, idempotency, and shutdown contracts. No wholesale merge or cherry-pick; PR remains open.
- A reconciliation comment was posted to PR #1429 (comment ID 8247642286). No local tests were run in this pass.


## Recheck of account-erasure, sandbox and inference integration drafts — 31 December 2026

- PR #1606 exact head `96eacbaa6c8d3a213689472cc05d0b3edcfd6700` compares against current main `047d02801b06fec6e88b83409579e33ce64dc80e` as 2,756 commits ahead / 2,415 behind. Its mergeable flag is not an acceptance signal. The branch spans account erasure, auth, conversations, inference reservations, device revocation, learning, storage and worker orchestration. Do not merge/cherry-pick wholesale.
- PR #1585 sandbox branch compares as 1,636 commits ahead / 2,415 behind. Main still has a separate gate-first sandbox executor and an in-process durable skill worker. Required acceptance includes exact-task approval, task lease fencing, worker supervision, host attestation, independent isolation validation, rootless UID/GID acceptance, quotas, audit attribution and unknown-outcome handling. Do not mark issue #345 complete.
- PR #1606's inference reservation candidate remains blocked by encrypted intent custody, authenticated owner-session reservation, server-derived resource requirements, authoritative ambiguous-outcome recovery, and exact active reservation binding before a successful HTTP response. Preserve main's fail-closed 503 admission until saga recovery and fault/concurrency tests pass.
- Recheck comments were posted to PR #1606 (8247713559) and PR #1585 (8247714257). No PR was created or merged. The latest Yuki quality-gate workflow on main was still queued at the time of review; no full-suite pass is claimed.


## Mainline reconciliation — account-erasure PR #1598 recheck (31 December 2026)

**Verified main HEAD before this note:** `53c67a75d0b2a9befc255e9dbd23682795198415`.

- Recompared PR #1598 branch `privacy/account-erasure-contract-clean` to current main: 1,871 commits ahead / 2,416 behind, diverged, with merge base `893ef7f262437db55e0bee43044c9e673be51286`. GitHub reports the PR non-mergeable and it remains a draft. The compare response is capped at 300 changed files; the PR's changed-file inventory lists 64 files. Do not merge or cherry-pick the stack wholesale.
- Confirmed on current main that the only account-erasure-specific modules among the inspected paths are `core/account_erasure_ledger.py`, `core/account_erasure_receipts.py`, and `core/owner_erasure_fence.py`. The PR's `api/account_erasure.py`, `core/account_erasure_coordinator.py`, `core/account_erasure_worker.py`, `core/account_erasure_supervisor.py`, `core/erasure_artifact_registry.py`, `.github/workflows/account-erasure-ledger.yml`, and `docs/ACCOUNT_ERASURE_LIFECYCLE.md` are absent from main. `api/runtime.py` and `api/launcher.py` do not compose the proposed API or lifecycle.
- The PR's own contract says external exports/logs/backups/replicas, OAuth provider transports, trusted process-fence recovery, restore-time tombstone replay and independent receipt verification remain incomplete. Its supervisor is a finite-cycle scheduler unit, not a deployment-integrated daemon. The PR explicitly says account-wide erasure is not production-ready.
- Decision: keep consequential account-erasure intake disabled. Do not copy the 1,065-line coordinator or its broad cross-store changes without a current-main dependency map, authenticated lifecycle composition, per-store crash/fault tests, restore and backup proof, and exact-head cross-platform CI. The current learning deletion endpoint remains learning-only, not account-wide erasure.
- Current main's 17 push workflows triggered by this commit were all queued at the check; the previously observed quality-gate run still exposed 25 queued jobs. No new CI pass or production readiness is claimed. No PR was created, merged or closed; no branch was deleted.


## 31 December 2026 — current-main PR recheck

The following historical proposals were rechecked against current main after the sandbox worker review:

- PR #1598: open/draft, non-mergeable; head `6afab8689ee3921137011f244afb6074b86f3209` on `privacy/account-erasure-contract-clean`, targeting historical base `integration/approval-bound-sandbox-execution-foundation` at `b34965f8f4acdcff1b9d292038da12ef7762be4c`.
- PR #1606: open/draft; head `96eacbaa6c8d3a213689472cc05d0b3edcfd6700` on `integration/conversation-erasure-knowledge-dec19`, targeting historical base `fix/knowledge-runtime-protocol-contracts-dec19` at `b2a7f2b338e183df958b94c6220bd112483c2d79`. GitHub reports mergeable, but that base is not main.
- PR #1614: open/ready; head `1b74824766def34c2278e0f2ead2881d60bf6692` on `dependabot/pip/openai-gte-3.76.0-and-lt-4.0`, targeting `main` at stale base `6cd0c46ec0eba60b8f450fb9299929bdaea2e817`. GitHub's current mergeability field is unknown (`null`); compatibility CI must decide.

- **#1598 account erasure:** keep open and do not merge. Current main has the durable request ledger, signed single-use stage receipts and owner tombstone fence, but those are primitives, not a fully composed authenticated erasure lifecycle. The PR is non-mergeable and still spans a broad integration stack. External provider revocation, all data-store participation, backup/replica restore tombstone replay and independently verified completion receipts remain acceptance requirements.
- **#1606 erasure-fence conversation integration:** do not merge wholesale despite mergeable metadata. Its 200-plus-file change set crosses API/runtime, auth, device reservations, learning, OAuth, backup/restore, workers, knowledge, and erasure. Main already contains the shared owner erasure fence and a memory/conversation vertical slice; the PR's broad changes require a per-store authorization, transaction and restore-path audit. The candidate's inference reservation saga still conflicts with main's encrypted operation journal and pre-claim admission contract; keep inference admission fail-closed.
- **#1614 OpenAI SDK dependency update:** do not merge while its base is stale and CI/compatibility evidence is absent. Validate supported Python versions, provider adapters, streaming/tool-call behavior, and lock/constraints before changing the dependency floor.

Issue #576 remains blocked on a trusted pre-claim reservation saga with encrypted intent/outcome persistence, stable provider idempotency, exact reservation-generation binding, and cross-store crash/race recovery. Do not weaken the existing worker claim fence or remove the production 503 admission guard.

No PRs were created, merged, or closed. This is a current-main reconciliation note, not a claim that the underlying product blockers are resolved.


## Mainline reconciliation update — 2027-01-01

- PR #1592 was selectively superseded, not merged. Main already has exact constructor-time built-in instance snapshots, risk-aware one-shot invocation approval, registry replacement fencing, and required durable execution_started audit acknowledgement. The missing skill-governance guide was ported in f58ae5a; focused trusted-built-in invocation tests were added in 234dd26. PR #1592 is closed as superseded.
- PR #1593 was closed as superseded, not merged. Its intelligence status/catalog, nine-dimension benchmark contract, CLI commands, and AGI/ASI roadmap are present on main; earlier selective CLI and workflow-store tests were ported in 1935b29 and 6acbbfd. Main continues to report unassessed capabilities without claiming AGI/ASI.
- Issue #368 received a conservative runtime-marker inventory update: .python-version, .nvmrc, .tool-versions, Dockerfile variants, Compose files, runtime.txt, and related files are now recognized as unresolved compatibility inputs. The inspector reports unknown without fetching or executing these files; tests verify the fail-closed result. Commits: a542950 and 2755152.
- PR #1595 remains open/draft for any genuinely missing learning regression/docs delta; its core consented preference-learning implementation is already represented more completely on main. No wholesale merge.
- PR #1614 remains unmerged: its full-suite Python 3.10/3.11/3.12 matrix and Windows shards show failures/cancellations despite several focused checks passing. Rebase and repair the exact branch, then rerun the complete matrix before reconsidering.
- Exact-head Actions for 2755152cb6d29d8d7ce8018449e7bf0815a82fbe reported 53 checks, all queued at inspection. No local test execution or passing CI is claimed.
- No new PRs were created. No divergent feature branch was merged. main.py remains the small lazy dispatcher; feature logic stays in modular services.


## Voice wake-word selective reconciliation — 2027-01-01

- PR #1385's reusable desktop wake-word bridge was ported to main as `voice/desktop_wakeword.py` with focused lifecycle tests and documentation (`d03cd8a`, `fb2ffee`, `6f4d036`). It is explicitly opt-in, does not open the microphone on construction/enable, dispatches wake events through the supplied UI dispatcher, revokes queued events on disable/close, and never transcribes or invokes tools. The desktop UI, OS microphone permission UX, global mute indicator, shutdown/logout wiring and real hardware acceptance remain incomplete. PR #1385 closed as superseded, not merged.
- PR #1386's failed-model-load/no-microphone regression and PR #1387's symlink/oversized model and prediction-key regressions were selectively ported to `tests/test_openwakeword_detector.py` in `021c407`. Both stale PRs closed as superseded, not merged.
- The wake-word branch stack was not merged wholesale; only reviewed files and tests were ported. Exact-head CI and physical microphone testing remain required.


## Consent-gated learning PR reconciliation — 2027-01-01

- PR #1595 was selectively reconciled and closed as superseded (not merged). Main already contains the owner-scoped consented preference store/service/API, advisory-only strategy recommendations, replay-safe event handling, consent-revocation erasure, reconciliation supervisor, maintenance leases, and their integration/store/supervisor tests.
- The PR's added API test file included a feedback payload contract that does not match the current API (`rating`, `corrected`, `consent_epoch`, and `source_event_id` are required); it was not copied. The distinct malformed preference-event newline regression was ported into `tests/test_learning_api.py` (`057f724`, fixture correction `3676715`). The branch was 186 commits ahead of its integration base and 2,496 behind main, so wholesale merge was unsafe.
- Current main's CI was queued at reconciliation time; no test-pass claim is made for the new regression.


## Dependency PR CI gate — 2027-01-01

- PR #1614 (`openai` optional image/vision dependency range) remains open and unmerged. Its exact head `1b74824766def34c2278e0f2ead2881d60bf6692` reported 87 checks: 54 successful, 25 failed, 7 cancelled and 1 skipped. Full-suite failures include owner-learning erasure, planner intent decomposition, and concurrent local-owner identity initialization across Windows/Ubuntu Python matrices. A review comment records the failing test names. This is not a clean dependency-only upgrade; refresh against current main and pass the full supported matrix before merge.
- Current main's latest 53 checks were still queued during this review. No pass is inferred from queued checks.


## Isolated-execution PR stack review — 2027-01-01

- PR #1584: the diagnostic Linux host policy comparator and its tests are already byte-identical on main; no duplicate port was made. The remaining signed-evidence/manifest/nonce-store additions were not adopted wholesale because their host issuer/key registry and durable nonce service are deployment trust roots, not supplied by the Python envelope itself. Main already has a distinct one-shot execution-gate authorization protocol bound to a gate process and container. Reconcile trust roots and protocol roles before combining them. PR remains open/draft on a non-main integration base.
- PR #1585: the proposed `automation/execution_task.py` / `automation/sandbox_execution_runtime.py` path invokes the legacy `hackback.sandbox.DockerSandbox.run` interface. Main's canonical path is the gate-first Docker executor with trusted gate identity observation, one-shot authorization release, exact-container monitoring, and daemon-confirmed teardown. Do not connect the legacy direct DockerSandbox path to autonomous production execution. PR remains open/draft pending a focused rebase and security review.
- Issue #345 remains a release blocker: `DurableSkillWorker` invokes skills in-process and cannot hard-stop them on lease loss. It must be integrated with the canonical gate-first executor through trusted persisted task/owner/spec/approval resolution, cancellation on lease/approval/revocation/shutdown, exact-container absence verification, and lease-generation-fenced result plus audit publication. Autonomous skill execution remains restricted.


## Specialist activation and descriptor-safe read-tool PR reconciliation — 2027-01-01

- PR #1583 was closed as superseded, not merged. Main already composes the hosted activation registry and provider/agent health stores into `core/local_brain_application_runtime.py`, `automation/local_worker_runtime.py`, and `automation/hosted_specialist_runtime.py`. Main also contains the corresponding shared-store and activation regression tests. No duplicate code was ported.
- PR #1574 was closed as superseded, not merged. Main already has descriptor-relative no-follow workspace traversal, pinned root descriptors, strict bounded JSON, hardlink/symlink rejection, bounded enumeration/search, and fail-closed unsupported-platform behavior in `automation/authorized_read_tools.py`, with the PR's key regression tests plus additional tests in `tests/test_authorized_read_tools.py`. Manifest authorization docs/tests and the relevant CI workflows are already represented by current mainline paths. The only workflow delta specific to the PR was adding its feature branch to push triggers, which is unnecessary after the implementation is on main.
- Both branches were heavily stacked on non-main integration bases; neither was merged. Their existing mainline implementations were inspected directly before closure. This records PR reconciliation, not a claim that current CI is green; exact-main workflows were queued at the last check.


## Bounded specialist allowlist PR reconciliation — 2027-01-01

- PR #1579 was selectively reviewed, not merged. The explicit `AgentRegistry.allowed_agents` / `AgentRegistry.from_config` contract was ported to main; `agent_allowlist` is now part of `load_config` and both configuration templates, empty by default. Registration rejects agents outside the configured set and rejects duplicate/invalid allowlist entries. Tests cover allowlist configuration and later registration.
- The PR's Windows SQLite fixture cleanup improvement was ported to `tests/test_provider_health.py`: raw SQLite connections are explicitly closed and fixture writes committed. Main already has stronger context-managed connection closure in `automation/provider_health.py` and `automation/specialist_tool_audit.py`, plus bounded detached JSON results and mandatory exact-task approval in the orchestrator.
- The PR's proposed `agent-result-validation.yml` was not copied because its `compileall` command includes YAML files, which Python cannot compile. Existing mainline workflows cover adjacent specialist runtime components; a targeted workflow can be added after a valid Python-only compile/test contract is agreed. Remaining PR-specific test/doc/workflow deltas are not yet fully reconciled; keep PR #1579 open/draft and do not merge wholesale.


## Production release gate PR reconciliation — 2027-01-01

- PR #1591's `core/production_release_gate.py` and `tests/test_production_release_gate.py` are byte-identical to main. The CLI release-gate command is also already exposed in the current `yuki_cli.py` / `main.py` launcher path, and main's release-gate documentation adds the AGI/ASI capability-target distinction. No duplicate release-gate code was ported.
- The PR's separate workload credential verifier test references issuer, state, identity, and Ed25519 verifier modules present on its stacked integration base but absent from main. Its test-helper correction to preserve an explicitly empty token is valid, but copying only that test would be incomplete. Review the entire workload credential trust-root, issuer, replay/revocation state, task/lease binding, and worker integration as a coherent security feature before adoption. PR #1591 remains open/draft; its 1,374-commit stack is not safe for wholesale merge.


## Dependency PR and worker-fleet audit error contract — 2027-01-01

- PR #1614 changes only `requirements-image.txt` and `requirements-vision.txt`, but its head is 1 commit ahead and 127 commits behind current main. The 12 failed / 4 cancelled full-suite checks were run on this stale base. Current main has newer owner-memory lifecycle, local-owner identity serialization, and learning API code. Keep the PR open and request a rebase plus a fresh complete matrix; do not merge from stale CI evidence.
- CI exposed a worker-fleet audit error-contract defect: the shared bounded-result validator raised a generic size-limit `ValueError` before the audit store emitted its stable domain error. Main now maps only that specific validator failure to `worker_fleet_audit_payload_too_large` and has an exact regression assertion in `tests/test_worker_fleet_audit.py` (commits `2df8a27718197fc322fc9c529ce65de6c4f9b790` and `ccd66d3ce9a55f12f6d34c0eb58a2247c54f51c0`).


## Owner-memory erasure PR selective recovery — 2027-01-01

- PR #1599 is a 323-commit stack on `integration/approval-bound-sandbox-execution-foundation`; it changes dozens of API, authorization, storage, worker, and migration paths. It is not safe to merge wholesale into current main.
- One isolated, dependency-free capability was selectively recovered: `evaluation/memory_retrieval_metrics.py` plus tests and `docs/MEMORY_RETRIEVAL_EVALUATION.md`. It provides bounded deterministic precision@k, recall@k, reciprocal-rank, and nDCG@k metrics using synthetic/owner-approved labels only. It is evaluation-only, does not connect to production memory retrieval, and does not export owner memory.
- The PR's optional semantic reranker was not ported: it is not integrated with the owner-memory service, and an injected provider's `local_only`/`network_access` flags are declarations rather than an enforceable sandbox. Runtime adoption requires separately verified local-only execution, egress denial, cancellation/resource bounds, owner isolation, and deletion semantics.
- The PR's large PostgreSQL owner-operation coordinator and account-erasure lifecycle remain under security review; do not cherry-pick individual pieces without reconciling transaction, replay, retention, and backup/restore semantics.


## Quality-gate / skill metadata PR reconciliation — 2027-01-01

- PR #1602 is based on `integration/knowledge-workspace-resolution-clean`, not current `main`. Its `core/skill_packs.py` branch version is behind main: current main already has bounded platform/runtime-requirement metadata, preserves Agent Skills invocation declarations as untrusted metadata, rejects unsafe nested metadata, uses descriptor-based no-follow reads, atomically publishes without overwriting existing packs, and removes entries without following symlinks. Do not copy the branch file over main. Test-only changes need a clean rebase and exact-head CI before selective adoption. PR comment records this.
- Re-audited issue #345's execution boundary. The gate-first Docker executor and post-exec monitor support cancellation callbacks and exact-container monitoring, but `DurableSkillWorker` still calls `runtime.invoke()` in-process. The two contracts are not composed: the gate-first path requires a trusted immutable `AgentExecutionSpec` and owner/lease/spec-bound task object; the durable skill task path does not yet resolve and pass those objects or fence lifecycle evidence to the claim generation. No speculative adapter was added. Keep autonomous skill execution restricted until the trusted composition and lease-loss cancellation are implemented and tested.


## Rust PCAP bounded parser stress coverage — 2027-01-01

- Issue #1100: added deterministic property-style smoke coverage in `native/pcap_guard/src/lib.rs` (2,048 bounded pseudo-random byte inputs plus single-byte mutations across a valid bounded header). Accepted records are checked against packet-count and packet-size invariants. No new fuzzing dependency was added.
- This supplements existing Rust unit tests and Python/Rust contract parity; it is not equivalent to cargo-fuzz/libFuzzer coverage, cross-platform production profiling, or evidence to enable the accelerator by default. Python remains authoritative and Rust optional pending exact-head CI and broader measurements.


## Rust PCAP cross-platform validation — 2027-01-01

- Extended the existing Rust PCAP guard CI job to run formatting, unit tests, and Clippy with warnings denied on Ubuntu, Windows, and macOS. The maturin extension build, Python/Rust differential tests, and informational benchmark remain on Ubuntu to avoid duplicating wheel/toolchain setup across runners.
- This adds compile/test coverage across the supported desktop OS families; it does not establish release acceptance, performance benefit, or enable the optional Rust parser by default. Python remains the authoritative fallback until the full acceptance evidence is recorded.


## Conversational persona integration — 2027-01-01

- Updated `companion/persona.py` with a consistent natural conversational voice: warm, perceptive, context-aware, concise for ordinary chat, and structured only when useful. It explicitly avoids help-desk scripts, repetitive AI disclaimers, invented memory, false human/sentience claims, dependency-building, and claims of unconfirmed actions.
- The existing canonical `ConversationService` already composes `DEFAULT_PERSONA.system_guidance()` into its system context; no parallel conversation engine was introduced. CLI chat now presents a natural Yuki greeting and simple `You:` / `Yuki:` turn labels.
- Added focused persona regression tests and `docs/YUKI_CONVERSATIONAL_PERSONA.md`. Persona remains presentation-only and cannot grant tools or permissions. Exact-head CI is required; no local test execution is claimed.
- PR #423's older ephemeral session implementation is not merged wholesale: main already has a more capable durable, owner-scoped conversation service with generation leases and consent-aware memory. The stale PR needs selective reconciliation against that implementation.

## Persona CLI PR closure — 2027-01-01

- Closed PR #423 as superseded after verifying its diff adds an ephemeral in-memory conversation loop and rewires `yuki chat` to that loop. Current main instead routes chat through the canonical durable, owner-scoped conversation runtime, which includes generation leases, consent-aware memory, and the shared provider lifecycle.
- The persona itself is integrated through `DEFAULT_PERSONA` in the canonical conversation service. The PR's weaker duplicate session path was not merged; the closure rationale is recorded in the PR discussion (comment 8274936972).

## Desktop automation capability scope — 2027-01-01

- Added `docs/DESKTOP_AUTOMATION_CAPABILITY_CONTRACT.md` to define the requested application-launch, file-management, browser-control and visible-UI interaction capabilities with owner-scoped permissions, digest-bound approvals, audit-before-side-effect, cancellation and platform acceptance gates.
- Current main only has read-only workspace directory listing (`skills/file_skill.py`) and an HTTPS allow-list browser page reader (`automation/browser.py`). Neither supports general file operations or browser interaction. No unrestricted coordinate-click or arbitrary shell capability was enabled.
- UI automation must use semantic accessibility controls where possible, remain visible and interruptible, and require exact action approval for consequential side effects. This is a security contract and delivery plan, not a claim that desktop control is implemented.
- Reviewed `agents/100-specialist-catalog` (112 commits ahead / 2,542 behind) and `agents/brain-specialist-intent-routing` (118 ahead / 2,542 behind): both are heavily divergent stacks containing older bootstrap/runtime changes already superseded by current main. No wholesale cherry-pick.
- PR #1580 (approved desktop task worker) is still draft and not mergeable. It adds a bounded explicit worker cycle over the shared task runtime, but its current branch needs reconciliation against main and exact-head CI; no merge or copy was made.

## JARVIS cockpit UI reconciliation — 2027-01-01

- Selectively ported the authenticated web cockpit from draft PR #1383 into `ui/web/index.html`, `ui/web/chat.js`, and `ui/web/chat.css` on main (commit `33e24ae0e36b553c4dd06891ffe2305ed28f69f3`).
- Dashboard values come from existing authenticated provider, OAuth connection, and conversation APIs. Manual refresh is provided; sign-out clears displayed session values. No new backend authority or background actions were introduced.
- The dashboard explicitly disclaims background microphone/camera capture and does not imply host, worker, or sensor health. PR #1383 was closed as superseded after the useful UI delta was ported.
- Exact-head CI was not yet available at the time of this entry. No local browser tests were run and no validation pass is claimed.

## Browser reader hardening — 2027-01-01

- Hardened `automation/browser.py` on main (commit `18e3374d464228a41fc7e49e0d2e46b88ed76bc9`): validate constructor policy and bounded timeouts, enforce HTTPS/443 and exact allow-listed hosts, reject unresolved/private DNS answers, repeat validation for every intercepted request (including redirects and subresources), disable page JavaScript and downloads, block service workers, and close Playwright context/browser before stopping the driver.
- Added `tests/test_browser.py` (commit `211615df244293cf21839e315f4b0f185b8d8dcd`, extended through `3277a7a229b504a325f087ed8a9fb60acd7dd8c9`) for allow-list/URL/DNS policy and resource cleanup.
- This remains a read-only browser reader, not arbitrary browser interaction. DNS validation cannot pin Chromium's actual socket destination; production deployments still require network-layer egress enforcement against rebinding and private destinations.
- GitHub Actions results have not yet been observed for the exact latest head; no test pass is claimed.

## Built-in file skill hardening — 2027-01-01

- Replaced path-resolution-based listing in `skills/file_skill.py` with a pinned workspace directory descriptor and descriptor-relative `O_NOFOLLOW` traversal. Symlink entries, traversal, sensitive directories/names and non-regular filesystem objects are excluded.
- Listing remains metadata-only, capped at 100 entries, and fails closed when the platform lacks the required descriptor-relative primitives. It does not read file contents or perform writes.
- Added `tests/test_file_skill.py` for nested paths, traversal, sensitive paths, symlinks, unsupported platforms and result bounds.
- This does not provide create/move/copy/delete or general file management. Exact-head CI and platform test results must be checked before claiming validation.

## Pinned workspace-root regression coverage — 2027-01-01

- Added a regression test proving the built-in file skill continues to enumerate the originally opened workspace directory if its configured pathname is subsequently renamed and replaced with a symlink to another directory.
- This exercises the pinned-root descriptor property rather than merely checking that an initial symlink is rejected.
- The test is skipped where the required descriptor-relative primitives are unavailable. Exact-head CI is required to establish platform results.

## Skill registry resource lifecycle — 2027-01-01

- SkillRegistry.close() now releases registered skill resources in reverse registration order, attempts all close hooks, and is idempotent.
- Registry context-manager support makes explicit ownership scopes possible; registration after close is rejected.
- This is an ownership primitive, not proof that every CLI/API/desktop host currently owns or closes a registry. Runtime composition must be audited before claiming end-to-end shutdown integration.
- Added focused lifecycle unit tests. Exact-head CI is required for platform execution evidence.

### Registry shutdown retry semantics

A follow-up tightened the lifecycle contract: registry lookups now fail closed as soon as shutdown starts, successful resource closes are not repeated, and failed close hooks can be retried. Registration remains blocked after shutdown begins, including after a partial failure. Regression tests cover the retry path and invocation fencing.

## Legacy core-agent skill resource ownership — 2027-01-01

- The actual legacy YukiCoreAgent is the owner of its SkillRegistry; it now exposes explicit close() and context-manager teardown.
- Shutdown clears process-local one-shot approvals and delegates retryable resource cleanup to the registry. Closed registries hide names, descriptions and trusted builtin object references; invocations fail closed.
- Added tests for descriptor-owning skill teardown, approval clearing, idempotency, context-manager use and invocation denial after close.
- The newer application runtime composes a separate worker/conversation architecture and does not instantiate this legacy agent registry. This change closes the concrete legacy ownership gap without falsely claiming every runtime shares the registry.
