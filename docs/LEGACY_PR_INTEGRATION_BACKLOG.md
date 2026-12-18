# Legacy PR integration backlog

**Audit snapshot:** 2026-12-13  
**Purpose:** Preserve the existing Yuki capability backlog, identify dependency order, and prevent duplicate implementations while the local MVP is integrated through `main.py`.

This is a review of the currently visible open-PR backlog and selected older PR chains. GitHub search returns at most 100 results per query; this document records the major capability clusters reviewed, not a claim that every historical PR has been exhaustively code-reviewed.

## Latest integration progress — 2026-12-13

- Current integration head at this documentation refresh: f69e4b0ba837cf906d586287e5121c43a4f67cf9 (PR #1498, 120 commits, 57 changed files; base cli/brain-command-surface).
- main.py remains the stdlib-only canonical lazy launcher. Explicit commands dispatch through yuki_cli.py; no-argument startup enters integrated_terminal.py. Keep application composition and business logic outside the launcher.
- The shared application runtime enforces the same 1–10 Brain step bound as the local Brain planner. The local worker runtime registers 100 specialist profiles across four bounded handler families; these are routing profiles, not 100 always-running processes.
- Skill operations now include static AST scan, metadata-only JSON manifest discovery, exact-manifest-digest approval/revocation, persisted approval listing, and an approval-drift audit. The new skills approvals audit classifies current, stale, missing, and revoked manifests. Manifest approval remains metadata-only: it does not import, trust, register, or execute external Python.
- The older #286–#298 guarded invocation chain remains a source of capabilities to reconcile. Its historical name-only approval behavior must not be restored; retain the current argument-bound one-shot approval boundary and exact registered-object checks.
- Request-scoped execution context from #1376 is now carried out-of-band from the authenticated conversation API through ConversationService, AgentExecutionLoop, StructuredToolProtocol, and GuardedToolRuntime. Context-aware handlers receive the authenticated actor, bearer session token (excluded from repr), and request ID; handlers still must revalidate the live session and resource grants. Existing non-context-aware tools retain their legacy call contract; protected handlers must deny in __call__ and implement invoke_with_context.
- The #1376 Knowledge Core storage/read foundation is now selectively ported: schema v4 and migrations, authorization tables/repository, transactional generation staging/activation/reclamation, bounded lexical retrieval, POSIX source verification, host dependency composition, and a protected knowledge.search adapter. The POSIX reader rejects non-canonical paths, symlinks, hard links, traversal, and oversized reads with before/after authorization. GuardedToolRuntime now supports explicit context-required versus legacy tool classification; protected handlers cannot run without an out-of-band ToolExecutionContext. These components are implemented but not yet enabled in the default Yuki application runtime: the host must still supply private DB lifecycle, live auth, workspace selection/root mapping, trusted mount topology, and a version-pinned parser verifier. Knowledge Core #1376 remains stacked on #1355; the #1355 base divergence still blocks wholesale merge.
- At the latest f69e4b0 code head, dependency manifest audit and full Yuki quality gates are queued; the new Knowledge Core and context-required tool tests have not yet produced exact-head results. Earlier successful workflow subsets do not substitute for validation of this exact head. A successful subset is not a release gate.
- PR #1498 remains open and draft. No merge or production-readiness claim is authorized by this snapshot.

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



## Specialist governance and worker recovery — continuation (2026-12-13)

The following older PR families have now been inspected at the file/patch level and selectively recovered into the current automation/api runtime. These are still open draft PRs; the stack is not merged and its CI is pending.

| Legacy PR(s) | Recovered capability | Current integration PR(s) |
|---|---|---|
| #1430 | Durable owner-scoped event inbox, bounded dispatch and authenticated owner-scoped API | [#1531](https://github.com/trivenico/Yuki/pull/1531), [#1563](https://github.com/trivenico/Yuki/pull/1569) |
| #1440–#1441 | Versioned manifest catalog, authenticated governance API, audit/revocation | [#1532](https://github.com/trivenico/Yuki/pull/1532), [#1533](https://github.com/trivenico/Yuki/pull/1533) |
| #1442 | Approved activation control plane and trusted host-handler binding | [#1534](https://github.com/trivenico/Yuki/pull/1534) |
| #1443 | Worker heartbeat store, explicit supervised lifecycle, desired-state reconciliation | [#1535](https://github.com/trivenico/Yuki/pull/1535) |
| #1444 and #1446 | Host-injected process manager and startup liveness verification | [#1536](https://github.com/trivenico/Yuki/pull/1536) |
| #1445 | Single explicit specialist worker deployment composition | [#1537](https://github.com/trivenico/Yuki/pull/1537) |
| #1459 | Narrow effective authority to exact manifest grants, not the full host ceiling | [#1550](https://github.com/trivenico/Yuki/pull/1550) |
| #1460 | Manifest-authorized read-only specialist tool gateway | [#1551](https://github.com/trivenico/Yuki/pull/1551) |
| #1461–#1462 | Correlated hash-chained audit ledger and authenticated read-only audit API | [#1552](https://github.com/trivenico/Yuki/pull/1552), [#1553](https://github.com/trivenico/Yuki/pull/1553) |
| #1463 | Web specialist audit console | [#1554](https://github.com/trivenico/Yuki/pull/1554) |
| #1457 | Web manifest review and activation governance console | [#1558](https://github.com/trivenico/Yuki/pull/1558) |
| #1465 | Strict bounded JSON result validation, applied to the existing workflow store | [#1557](https://github.com/trivenico/Yuki/pull/1557) |
| #1470–#1472 | Digest-bound sandbox manifest, nonce/HMAC evidence and diagnostic Linux host observer | [#1556](https://github.com/trivenico/Yuki/pull/1556) |

### Legacy PRs reviewed but not merged wholesale

- **#1458 and #1464 — operations overview, incidents and supervised controls:** deferred until the host supplies a real OS process adapter and the worker service has an authenticated readiness contract. A process dashboard without a real worker service would overstate readiness.
- **#1466 — registration/approval policy:** its explicit allow-list concept is already represented by the host-owned handler binding map and manifest-scoped activation registry. The legacy core.AgentRegistry is not introduced as a second registry.
- **#1467–#1468 — durable task journal, observability and retry controls:** the legacy core.AgentTaskStore duplicates the newer WorkflowRunStore/TaskRuntime lifecycle, leases, state transitions and explicit retry path. Do not introduce a second task journal. Any unique per-agent quotas or event projections should be extracted into the current runtime with owner-scoped authorization.
- **#1469 — legacy orchestration runtime security:** do not revive the parallel core.AgentOrchestrator. Cancellation, deadlines, per-agent concurrency limits and fail-closed audit hooks remain candidates for targeted integration into TaskRuntime/WorkerSupervisor, after current worker lifecycle CI is green.
- **#1471 — trusted evidence:** the HMAC envelope is a protocol primitive only. Its replay cache is process-local and must be replaced by durable shared nonce consumption before production attestation.
- **#1472 — Linux host observer:** remains diagnostic-only and always returns eligible_for_execution=False; it is not a sandbox attestation or execution gate.

### Current application wiring and remaining blockers

- main.py remains the lazy canonical dispatcher. The real web path is main.py -> yuki_cli.py -> api.launcher -> api.runtime; business logic stays out of main.py.
- The hosted web launcher now composes 100 curated specialist profiles plus four shared family roles, the manifest catalog, host-trusted activation bindings, health store, desired-state supervisor, audit store and authenticated owner-scoped event inbox. Provider-backed handlers resolve the shared provider adapter's current selection on each invocation.
- The specialist worker constructor and concurrent-worker clone path now both accept and preserve the exact activation registry. Every task handler resolution revalidates the approved manifest and trusted host binding.
- Hosted TaskRuntime deliberately denies task execution until owner-scoped task authorization and an isolated worker service are implemented. No process starts at web startup. The local Brain CLI now reconstructs the same manifest/activation database and host handler bindings, so web-approved activations are enforced by the separate local worker process.
- The process manager requires a host-provided isolated process adapter. No production adapter is shipped.
- The manifest-authorized read gateway and audit API exist, but the gateway is not yet wired into the built-in provider handlers. The event API is intake/inspection only; events remain pending until a trusted owner-scoped dispatcher is explicitly run. The audit ledger can therefore be empty in the current hosted app.
- Sandbox manifests/evidence do not execute code; nonce replay protection is currently process-local; Linux host observations are diagnostic only.
- All new PRs remain drafts. Exact-head GitHub Actions were queued/pending at the latest check; no successful full quality gate or production-readiness sign-off has been observed.


## Workspace source safety — continuation (2026-12-13)

- Legacy PR #1363's descriptor-relative no-follow workspace access is selectively recovered in [PR #1574](https://github.com/trivenico/Yuki/pull/1574). It replaces the current path-based read/list/search operations with pinned root descriptors, component-by-component no-follow opens, hardlink rejection, bounded directory enumeration and actual-byte search budgets.
- Legacy PR #1362's extra nested-directory and aggregate-budget cases are being reconciled against the recovered implementation; do not merge the legacy branch wholesale.
- Legacy PR #1369's identity-bearing Knowledge Core source reader remains a separate next integration. It must reuse the descriptor-safe reader and preserve owner/source identity rather than introducing another path-based workspace reader.
