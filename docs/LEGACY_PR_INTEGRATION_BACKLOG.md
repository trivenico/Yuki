# Legacy PR integration backlog

**Audit snapshot:** 2026-12-16  
**Purpose:** Preserve the existing Yuki capability backlog, identify dependency order, and prevent duplicate implementations while the local MVP is integrated through `main.py`.

This is a review of the currently visible open-PR backlog and selected older PR chains. GitHub search returns at most 100 results per query; this document records the major capability clusters reviewed, not a claim that every historical PR has been exhaustively code-reviewed.

## Latest recovery update — 2026-12-16

- The 16 December recovery pass checked the active specialist-worker chain (#1534–#1537), consent-aware learning (#1595), Brain/runtime and intelligence roadmap (#1577), release evidence gate (#1591), trusted skill dispatch (#1592), ASI research assessment (#1593), classified routing (#1594), Knowledge Core workspace resolution (#1588/#1590), and owner/account erasure work (#1597–#1600). These remain draft PRs; open or mergeable metadata is not proof of passing CI or safe integration.
- PR #1537 now includes a bounded owner-scoped device task queue, authenticated owner/device task routes, outbound heartbeat client, device pairing/revocation hardening, and persistent capability-grant storage. The queue remains deny-by-default in the default launcher. A transaction-aware grant check was added so task claim/completion can query grants on the queue's active SQLite transaction; this avoids a second SQLite writer blocking inside the queue transaction. A regression test covers grant, claim, revoke and rejected completion. The grant store is still not composed into the launcher and no grant-management API is exposed: first complete reviewed versioned task manifests, restricted Windows handlers, owner approval UX, and end-to-end security tests.
- PR #1537's workflow now explicitly watches and runs device capability-grant source/tests on PR and push events. Its latest exact-head workflows were queued at the time of this audit. The branch has a stacked-base divergence; reconcile the one provider-health base commit and verify exact-head CI before merge. Do not force-push or merge the top of the chain independently.
- PR #1595 adds consent-gated owner preference/outcome ledgers, per-owner cross-process lifecycle locking, and summary-read serialization. The latest reliability test no longer uses a fixed sleep: it holds the writer inside the lifecycle lock and synchronizes revocation through events. Latest head at this audit is `e1999ea1893941a5289c444f49bd36c930749cf9`; exact-head workflows are pending/queued, not green. Learning is structured signal capture and preference adaptation, not automatic foundation-model weight training.
- PR #1577 includes the model-independent intelligence roadmap, mathematical foundations, compute/learning architecture, and a bounded dependency-free CPU cosine-similarity reference backend. Do not connect that backend to Knowledge Core until persisted embeddings, strict owner/workspace candidate filtering, source provenance, and held-out retrieval benchmarks exist. It is not semantic retrieval by itself.
- PR #1590 is the preferred current-base Knowledge Core workspace-resolution candidate. PR #1588 is substantially behind and diverged (27 commits ahead / 242 behind its base at this snapshot); compare and selectively port any unique security fixes rather than merging it wholesale.
- Older device PRs #531, #538, #604 and #1091 remain open drafts on different historical bases. Reconcile pairing/heartbeat, remote inference, resource reservations and no-replay lease behavior file-by-file against #1537; do not merge their old branches as a bundle.
- Exact-head CI for PR #1595 and PR #1537 was pending/queued at this audit. No local test execution was available through the GitHub-only workflow. Production readiness remains blocked by the release gate; do not infer a completion percentage or claim ASI/AGI capability.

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

## Follow-up: inference payload encryption at rest (historical PR #1349, 2026-12-14)

A patch-level review confirmed that the active branch still persisted inference
prompts and results as plaintext. Recovered the authenticated encryption design
without copying its toy test cipher:

- InferenceJobService now accepts an injected authenticated cipher and stores
  prompt/result AES-GCM ciphertext plus key IDs, with associated data bound to
  schema version, job ID, owner ID and field name.
- Existing plaintext rows migrate transactionally; plaintext columns are
  cleared only after successful encryption. Missing keys or authentication
  failures fail closed.
- AESGCMCredentialCipher now supports a bounded 300 KB payload profile for
  inference, reusing the existing OS credential-store key provider and retaining
  historical key IDs for decryption.
- core/inference_runtime.py composes the OS-keyring-backed cipher. The API
  launcher now uses this factory and hosted API composition rejects unencrypted
  inference stores.
- Added an explicit operator bootstrap script and recovery/backup guidance in
  docs/INFERENCE_PAYLOAD_ENCRYPTION.md.

The implementation is committed but not yet CI-validated. Key bootstrap is
deliberately explicit; the API will not auto-create replacement keys. This
protects SQLite payloads at rest, not process memory, transport, logs or backups.
Windows ACL/path-pinning and Linux Secret Service deployment acceptance remain
separate release gates. The historical PR's test-only XOR/HMAC cipher was not
ported; tests use the existing AES-GCM implementation.


## Follow-up: sensitive endpoint rate limiting (historical PR #1349, 2026-12-14)

Recovered the missing OAuth/device/inference/MCP mutation rate-limit layer with
stronger identity handling than the historical patch:

- Added shared SQLite sliding-window budgets for OAuth authorization/connection,
  device pairing/challenges/revocation, inference submission/cancellation, and
  MCP management mutations. Login remains on its separate username+peer-IP
  limiter to avoid double-counting.
- Identity comes only from the ASGI peer address; forwarding headers are ignored.
  IPv4/IPv6 addresses are normalized and bucketed with the existing private,
  stable HMAC secret from the auth database. Raw client addresses are not stored.
- A global event cardinality ceiling triggers bounded expiry cleanup and fails
  closed if the store remains full. SQLite BEGIN IMMEDIATE serializes shared-file
  counters across API processes on one host.
- The shared API runtime applies the middleware to all hosted surfaces. Storage
  failures return 503 and exhausted budgets return 429 with Retry-After.
- Added tests for window expiry, stable keyed digests, raw identity non-persistence,
  cardinality fail-closed behavior, middleware route policy, and storage errors.

This remains single-host SQLite coordination, not a distributed multi-host
limiter. Public deployments still need edge-level throttling and a trusted proxy
configuration. Exact-head cross-platform CI is pending.


## Follow-up: Knowledge Core authorization-version fencing (historical PR #1376, 2026-12-14)

The active branch already carried the monotonic account authorization version
column and role/disabled trigger, but the protected tool dispatch path did not
consume that version. Recovered the missing guard:

- Context-required tool arguments must be JSON objects and cannot supply
  actor/user/session/token/workspace/source/tenant/request/delegation identity
  overrides. Trusted identity remains out-of-band in ToolExecutionContext.
- Added SessionBoundToolHandler for protected readers. It resolves the live
  session and actor before reading, captures the current authorization_version,
  materializes the result, then resolves the session again before returning
  content. A revoked/mismatched session or any intervening role/disabled version
  change suppresses the result.
- Added regressions for nested identity overrides, non-object arguments,
  principal mismatch, and authorization-version changes during a read.

This recovers the tool-boundary portion of PR #1376. The broader historical
Knowledge Core source authorization, parser provenance, and retrieval runtime
must still be compared file-by-file; the presence of auth versioning alone is
not proof that every knowledge path enforces it.


### Additional sensitive mutation surfaces

Extended the keyed middleware beyond the original historical PR #1349 routes to
cover sandbox submissions/approvals, income-opportunity writes, evaluation-run
creation, event-inbox submissions, and agent/manifest/deployment/activation
mutations. The middleware applies only to mutating HTTP verbs; read-only
endpoints retain their existing per-owner authorization and bounded pagination.
Route-policy tests pin representative concrete API paths. This is still a
single-host IP-bucket throttle; production ingress should additionally apply
authenticated principal quotas and edge-level abuse controls.


## Follow-up: specialist worker leases and durable audit writes (2026-12-14)

A cross-platform CI run exposed two integration defects and they have been addressed on the active branch:

- SpecialistWorkerDeployment already supplied lease duration and heartbeat settings, but SpecialistTaskWorker did not accept them. The worker now validates bounded lease/heartbeat intervals, claims with the configured lease, renews the lease while a handler is running, and fails closed if renewal is lost. Parallel worker instances inherit the same lease policy.
- The specialist audit append path now explicitly commits its transaction before releasing the SQLite connection. The API regressions exercise persisted event filtering, correlation traces, capacity accounting, and reliability metrics; the metrics assertion now accounts for both invocation-start events in the fixture (tool-execution records are intentionally excluded).

The corresponding Windows/macOS/Linux CI rerun is pending. Do not treat these changes as validated until the exact latest commit completes the focused worker and audit workflows.


## Focused historical audit: Knowledge Core and Windows private storage — 2026-12-14

### PR #1376 — capability files present; application enablement intentionally pending

Compared the #1376 changed-file inventory against the active #1585 integration branch. The Knowledge Core schema/repository, generation staging, retrieval, POSIX source reader/verifier, workspace authorization, request-scoped tool context, guarded protocol adapter, tests, and composition documents are present on the active branch.

The remaining gap is **host composition**, not missing source files:
- api/conversations.py propagates the authenticated ToolExecutionContext through normal and streaming turns.
- automation/knowledge_search_tool_adapter.py enforces the out-of-band session and trusted workspace resolver.
- docs/PHASE206_KNOWLEDGE_SEARCH_RUNTIME_COMPOSITION.md explicitly states that default chat keeps Knowledge Search disabled.
- api/launcher.py does not yet build the authoritative Knowledge Core connection factory, trusted mount/workspace resolver, membership/grant audit callbacks, pinned parser verifier, or per-user tool-schema exposure.

Do not register knowledge.search in the default hosted or local runtime until those trust anchors are implemented against the actual owner/workspace model. A placeholder workspace resolver or permissive membership callback would convert an isolated, fail-closed capability into a cross-tenant data exposure risk. The local knowledge status/init/verify CLI commands remain lifecycle operations, not evidence that model-facing retrieval is enabled.

### PRs #1352/#1354 — Windows sensitive SQLite remains a release blocker

Re-read the consolidated Windows ACL design from #1352/#1354. It is explicitly a design-only document. The current shared path guard does not yet validate protected Windows DACLs across the parent chain or pin the validated database file identity for the full SQLite connection lifetime. WAL/SHM sidecar ACLs and the OAuth lock-file lifecycle are also unproven.

The required implementation is not a simple chmod equivalent: it needs reviewed Win32 SID/DACL handling, reparse-point-safe parent traversal, a race-resistant database handle strategy compatible with the exact SQLite VFS sharing flags, and non-elevated Windows adversarial tests. Do not claim sensitive local storage is production-ready on Windows until those invariants are implemented and independently reviewed. Do not weaken the existing POSIX path guard while doing this work.

### Current validation checkpoint

At active head f3e7e3ef26429dd862f864a91dd26e4e3e227b85:
- Inference payload encryption/security workflow passed on Ubuntu, Windows and macOS.
- Authentication, login-abuse, endpoint rate-limit and protected-tool regression workflow passed on Ubuntu; Windows was still completing its post-job phase at the last inspection.
- Dependency audit, workflow engine safety, durable workflow store, execution evidence staging, and the Ubuntu desktop offscreen smoke passed.
- The full quality-gate unit suite and several cross-platform installed-CLI jobs were still running/queued.

These are partial CI results, not a full release sign-off. PR #1585 remains draft and must not be merged independently of its prerequisite stack.


## Launcher convergence and historical PR safety review — 2026-12-14

### Canonical launcher audit

The active integration branch already has a deliberately thin `main.py`: explicit commands dispatch to `yuki_cli.run_cli`; no-argument startup lazily imports `integrated_terminal.main`. `yuki_cli.py` routes `web` to `api.launcher.main` and `desktop` to `ui.desktop.launch`. This separation is correct; do not move provider, API, desktop, voice or worker business logic into `main.py`.

Found a real drift defect: README still instructed users to run `python scripts/run_web.py`, whose independent composition instantiated the legacy plaintext `InferenceJobService` and omitted newer canonical hosted runtime wiring. Converted `scripts/run_web.py` to a backwards-compatible delegator to `api.launcher` and updated README to use `python main.py web`. Added `tests/test_run_web_compat.py` to assert both app creation and server startup delegate to the canonical launcher. The active `main.py` dispatch tests already cover lazy import and explicit command routing.

### PR #1577 and older launcher PRs

PR #1577's useful intent is a canonical launcher smoke workflow and current quickstart documentation. Its patch also removes a large set of existing CLI commands and dependency imports, including Brain, Knowledge Core, capability and skill lifecycle commands. The active integration branch retains those commands; do not merge that PR wholesale. PRs #1565 and #1567 are closed without merge and are historical launcher iterations, not a reason to replace the current dispatcher. Selectively retain useful test/documentation concepts only.

### Regression found while validating the audit API

The specialist audit API CI failure on all three OSes was a test-harness defect, not a platform-specific runtime defect: two assertions passed a query string inside the ASGI `path` field, which is invalid ASGI scope shape. Updated the test helper to split URL-style query strings into `path` and `query_string` before invoking the ASGI app. The focused specialist audit workflow was queued again after the correction; wait for its exact-head result before calling it fixed by CI.


### Follow-up CI findings from launcher convergence

The new canonical-launcher regression workflow exposed two pre-existing test defects that the broader matrix had not surfaced on the then-current attempt:
- `tests/test_yuki_cli.py` referenced an undefined `provider` in the provider-failure cleanup test. The fixture now retains the `FailingProvider` instance so the close assertion tests the actual resource.
- The Knowledge Core unsupported-schema test used SQLite connection context managers as if they closed handles. On Windows, the connection remained open and prevented temporary-directory cleanup. Both write and read handles now use `contextlib.closing`, and the write explicitly commits.

The specialist audit query-string test correction passed its Ubuntu focused job; its Windows job was still running and its macOS job was cancelled by a newer commit. The canonical-launcher workflow on the pre-follow-up commit passed Ubuntu but failed Windows on the SQLite handle leak above. The follow-up fixes are now on the active branch and a new exact-head cross-platform workflow set is running. Do not reuse the older run as release evidence.


## Owner-scoped memory integration recovery — 2026-12-14

Historical PR #1524 was not present in the active #1585 branch: the local runtime had consent-gated model context and the hosted API exposed consent status only, but there was no authenticated memory CRUD service. Recovered its intended behavior selectively and composed it into the current API runtime:
- Added `core/owner_memory_service.py`, deriving the owner exclusively from the authenticated principal and using SHA-256 owner namespaces rather than raw user IDs in paths.
- Reused the existing atomic JSON memory store and cross-process lock; tightened POSIX owner-only directory/file modes and reject final-component symlink/hard-link memory files and symlinked owner namespaces.
- Added authenticated GET/POST/DELETE `/v1/memory` routes. Writes require explicit opt-in consent; reads return empty while disabled; deletion remains available after consent withdrawal. Request bodies cannot choose an owner.
- Hosted API CRUD and conversation model context now share the same service and consent store; missing workspace when memory is enabled fails startup closed.
- Added owner isolation, consent, CRUD, path-defense, model-context and runtime composition tests, plus a three-OS CI workflow and API docs.

This does not close the Windows private-storage release blocker. Windows DACL enforcement and race-resistant path identity pinning remain incomplete, and POSIX path checks are defense in depth rather than protection against a hostile same-UID process. Memory is not model training and remains disabled until the owner explicitly opts in.

PR #1523's persistent skill authorization code is already present in the active runtime composition (`ApprovedSkillRuntime`, persistent approval store, and invocation audit). However, `build_yuki_application_runtime` defaults `include_skills=False`; the CLI/desktop surface must opt in explicitly and retain fail-closed approver behavior. Keep skill discovery metadata-only and do not enable unreviewed external plugins.


Owner-memory follow-up: the API service now uses `EncryptedMemoryStore` with an owner-hash-specific keyring account. The legacy plaintext `memory.json` file is migrated under its existing cross-process lock, and is deleted only after authenticated read-back matches the source. A three-OS workflow exercises this migration and ciphertext confidentiality. This still depends on a supported OS keyring at first opted-in memory access; WSL/CI hosts without Secret Service must fail closed rather than write plaintext. Per-owner key rotation, encrypted backup/recovery, and Windows ACL/path pinning remain release blockers.


## Consent-aware learning recovery — historical PRs #1380, #1388 and #1389 — 2026-12-14

Selectively recovered the safe learning foundation rather than importing an incomplete self-training loop:
- Added a bounded, cross-process-safe structured ExperienceStore. It records no prompts, transcripts, task definitions, results, files or artifacts; owner identifiers are hashed into separate ledger namespaces.
- Added separate explicit local-learning and model-training consent. Model-training eligibility requires both flags. Consent defaults off and is exposed through authenticated GET/PUT endpoints.
- Connected TaskRuntime success/failure transitions to an optional OwnerLearningService. Only the bounded workflow outcome signal is written after the durable transition commits; learning storage failures cannot change the authoritative task result.
- Added aggregate-only summaries and deterministic minimum-sample/failure-rate insights. Insights are advisory and cannot execute code, change permissions, modify models or create skills.
- Added owner-scoped summary/deletion endpoints, rate limits, tests and a cross-platform CI workflow. Added learning* to setuptools package discovery so installed distributions include the new package.

This is not continuous model training. There is no training dataset builder, LoRA/QLoRA worker, active model promotion or user-facing fine-tuning workflow. The structured ledger is not encrypted independently; private directory permissions and protected backups are required, and Windows DACL/path-pinning work remains incomplete. The hosted specialist TaskRuntime currently denies task mutations by default, so the learning hook is connected but does not imply hosted task execution is enabled.

PR #1381's autonomous evolution state machine was reviewed but not ported: the draft is a pure in-memory state machine without durable candidate registry, immutable artifact store, authorization-bound approval records, or deployment/rollback adapters. Do not expose an autonomous evolution feature until those missing control-plane pieces and independent review exist.

At the time of this historical checkpoint, PR #1364's resource-aware provider profiles and llama.cpp/offline provider additions were absent. The resource-profile and deterministic offline-provider foundations have since been selectively recovered; the llama.cpp adapter has since been selectively recovered as a separately managed, literal-loopback-only provider with bounded responses and guarded tool-call normalization. It does not download model weights or launch a server. Bonsai-specific model-format compatibility and resource-budget features remain unintegrated. PR #1044's voice-profile cloning/artifact lifecycle is also absent; its cryptographic artifact store and consent registry are security-sensitive and must be ported only as a coherent feature with voice data retention, OS-key custody, consent revocation, audio validation and process isolation. Existing wake-word/speech components are not evidence that voice cloning is integrated.


Local memory convergence follow-up: `core/yuki_application_runtime.py` now composes the same encrypted `OwnerMemoryService` for the canonical local Brain/conversation runtime. `integrated_terminal.py` no longer opens the legacy global plaintext `yuki_memory.json`; its vector-memory commands use a lazy owner-bound encrypted store facade. On first memory access, the service migrates the legacy single-owner CLI file into the owner-hash namespace, verifies authenticated read-back, then removes plaintext. Keyring access is lazy, so Yuki can start with memory disabled on hosts without Secret Service; the first explicit memory action fails closed rather than falling back to plaintext. Tests cover local runtime composition and legacy migration.


## Resource-aware startup and deterministic offline recovery — historical PR #1364 — 2026-12-15

Selectively recovered the resource-profile and deterministic offline-provider foundation from PR #1364. The PR remains open and was not merged wholesale.

- Added `core/resource_profile.py` with conservative Micro/Lite/Standard/Workstation/Unknown profiles, physical RAM detection, and finite Linux cgroup v1/v2 limits.
- Added `providers/offline.py`, an explicitly selected deterministic provider that makes no network requests, loads no model and never proposes tools. It is intentionally limited and is not represented as generative AI.
- Wired `provider: offline` through config validation, provider factory, first-run setup, provider readiness and CLI help.
- Added a central provider-factory guard that blocks host-local Ollama, Unsloth and hybrid model construction when memory detection is unknown or the Micro profile disallows model loading. Explicit remote Ollama endpoints are not incorrectly constrained by the local host's RAM profile.
- Exposed the resource profile in `yuki doctor` readiness output and added unit coverage for profiles, cgroup limits, offline provider behavior and provider-factory gates.

The profile is a conservative admission hint, not an OS-enforced memory limit. It does not yet bound all process memory, detect every nested cgroup layout, or measure current available memory. It does not replace runtime-level resource limits or measured model-fit benchmarks. The separate llama.cpp adapter from PR #1364 was not imported because Yuki now has a separately validated loopback-only OpenAI-compatible local adapter; Bonsai-specific model-format compatibility and resource-budget features remain unintegrated.

## Knowledge Core host-composition gap — historical PRs #1355–#1376 — 2026-12-15

A focused integration review found that the secure Knowledge Core building blocks are present, but they are not yet composed into the canonical authenticated conversation runtime. In particular, `api/runtime.py` does not construct or register `KnowledgeSearchTool`, `build_knowledge_search_protocol`, or `KnowledgeCoreReadDependencies`; the API does create a trusted `ToolExecutionContext` for authenticated conversation requests, but that alone is not sufficient to authorize a workspace source.

Existing foundations include the SQLite generation/authorization repositories, fresh-session `FreshWorkspaceAuthorizer`, `PosixSecureSourceReader`, `PosixKnowledgeSourceVerifier`, `knowledge/runtime_dependencies.py`, and the context-required `knowledge.search` adapter. The adapter rejects direct invocation without trusted request context, resolves the live session before and after search, and takes workspace scope from a host callback rather than model arguments.

Do not register or advertise `knowledge.search` yet. The production host must first provide and test all of these trust anchors as one coherent composition:
- authoritative authenticated-user-to-workspace membership and workspace-root resolution (never a model- or request-selected path);
- a private, migrated Knowledge Core database with fresh-connection membership, audit and policy-revision callbacks;
- trusted mount-topology verification and a pinned workspace-root lifecycle;
- a trusted parser/chunk-verification implementation and ingestion commit path that reauthorizes the staged source identity and digest;
- explicit lifecycle ownership, startup rollback and shutdown ordering for the repository, reader factory and database connections;
- cross-platform behavior or an explicit POSIX-only feature boundary, plus API/CLI authorization, revocation, audit and hostile-filesystem regression tests.

The current API request context is an important prerequisite, not proof that workspace membership or filesystem roots are trusted. Keep Knowledge Core model-facing search disabled until the above host integration and independent security review pass. CLI `knowledge status` and `knowledge verify` remain local read-only diagnostics; they do not enable ingestion or search.

PR #1585 remains an open draft integration branch based on `integration/digest-bound-sandbox-evidence`. Its approval-bound sandbox execution stack is deliberately disabled by default and explicitly documents missing host attestation, real rootless/user-namespace validation, independent isolation review, per-user quotas and multi-host coordination. Passing component tests does not remove those deployment blockers.


## Descriptor-safe specialist workspace reads — historical PR #1363 / integration PR #1574 — 2026-12-15

Selectively recovered the filesystem safety layer from PR #1574 into the active #1585 integration branch:
- Pin the trusted workspace root with a directory descriptor and use descriptor-relative, no-follow traversal for listing, reading and recursive search.
- Reject symlinks, hard-linked files and non-regular files; enforce actual bytes read and bounded directory enumeration rather than trusting directory-entry metadata.
- Fail closed when the platform lacks the required descriptor-relative primitives; there is no path-based fallback.
- Require exact bounded JSON argument values through the shared agent-result validator.
- Add regressions for symlink swaps, hardlinks, bounded enumeration, strict JSON inputs, audit failure and unsupported-platform behavior.

This does **not** enable automatic workspace access. The manifest-authorized read gateway remains an application-level authorization layer, and hosted provider handlers still do not receive this gateway by default. Read results remain untrusted provider input. A race against an already-authorized read cannot be retroactively revoked, and the descriptor layer is not an OS sandbox. The current change ports the runtime hardening and regression coverage; it does not merge PR #1574's separate dependency branch or its workflow files wholesale.

## Retryable partial-startup cleanup — 2026-12-15

A lifecycle review found that three application factories silently discarded resource handles when rollback cleanup itself failed. That contradicted the retryable ResourceLifecycle contract and could leave provider, worker, or SQLite resources alive with no owner able to retry shutdown.

- Added rollback_resources, which performs reverse-construction cleanup and attaches the retryable lifecycle to the original startup exception when any close operation fails. The original construction exception remains the primary error, with a diagnostic note pointing to exception.yuki_cleanup_lifecycle.close().
- Applied it to local Brain composition (worker supervisor before provider), shared Yuki application composition (conversation before Brain/provider), and conversation runtime composition (store before owned dependencies).
- Added a regression test proving failed startup cleanup remains reachable and can be retried successfully.

This preserves cleanup ownership; it does not claim every third-party close implementation is interruption-safe. Exact-head CI is required before treating the change as validated.


## Skill execution and discovery reconciliation — historical PRs #288–#298 — 2026-12-15

Reviewed the open historical skill PRs against the current #1585 integration head. These PRs are not a single mergeable stack: several are drafts based on `main`, and the central guarded invocation work is already represented in the current integration branch through the later approved-skill/runtime work. Do not merge or cherry-pick these old branches wholesale.

### Capabilities already present on the current integration head

- `core/guarded_skill_runtime.py` provides bounded, argument-digest-bound one-shot invocation approvals, registry-only dispatch, exact registered-object checking, bounded JSON-safe results, and metadata-only audit callbacks.
- `core/approved_skill_runtime.py` composes that boundary with persistent manifest-digest approval for non-built-in skills. Revocation, changed registry identity, missing persistent review, and missing fresh invocation approval fail closed.
- `core/agent.py` routes direct `run_skill` and task-selected skill execution through the same approval-gated path. The permission prompt includes the argument SHA-256 rather than raw argument contents.
- `core/yuki_application_runtime.py` constructs the registry, private approval store, audit log and approved-skill facade only when the interactive skill surface explicitly opts in. Missing approvers deny execution.
- `integrated_terminal.py` exposes `/skill` and bounded `/task`; the model-facing conversation runtime remains separately deny-all for implicit tool execution.
- Installed skill packs are data-only guidance and are not promoted into the trusted built-in instance set. Python plugin discovery remains disabled in production composition because importing candidate code executes with Yuki's process privileges.

### Historical PR disposition

- #295 (central guarded invocation), #296 (agent adapter), and #297 (CLI tool adapter) describe useful interfaces, but their name-only/process-local approval model is superseded by the current argument-bound, persistent-review-aware runtime. Reconcile concepts and tests; do not port their weaker approval implementation.
- #298 is a useful execution-path audit, not proof of full coverage. Current API conversation tools are deny-all by default; the interactive `/skill` and `/task` paths use `YukiCoreAgent`. Specialist workers and the hosted control plane have separate task/manifest authorization boundaries and must not be treated as direct skill invocation.
- #288 and #289 proposed AST-only candidate scanning and registry lifecycle status. This pass now adds `/skills scan` and `/skills status` to the integrated terminal using `skills.skill_catalog.discover_skill_candidates`; the inventory is read-only, does not import candidate modules, and records a metadata-only `discovery` audit event. The scanner bounds directory entries and source bytes, rejects symlinked/non-regular sources, and uses descriptor-based reads with identity checks. The older `skills/discovery.py` import-based helper remains a separate opt-in legacy API and is not used by these commands or normal production registry composition.

### Remaining engineering gates

1. Run the new scanner and terminal-command regression suites on the exact PR head, including Windows/macOS behavior for descriptor reads and symlink handling; the source inventory is not an OS sandbox.
2. Complete a source-wide execution-call-site inventory across CLI, API, planner, specialist worker, MCP and plugin adapters. Keep each surface's distinct owner/session authorization and audit contract; do not route durable worker tasks through an interactive process-local approval token.
3. Verify approval-store and audit-log lifecycle ownership, migration/recovery behavior, and cross-platform private SQLite semantics under exact-head CI.
4. Preserve the explicit limitation: registered Python skill code still runs with Yuki's process permissions. Persistent approval and a guarded function call are not OS isolation. External Python skills must remain disabled until a separately validated isolation boundary exists.

The old #288–#298 branches remain unmerged drafts or historical work items. The present branch contains the stronger runtime foundations but does not claim every historical scan/status feature or every possible execution surface has been completed. Keep `main.py` as the import-safe dispatcher; skill composition belongs in the application runtime and skill-owning modules.


## Startup rollback follow-through audit — 2026-12-15

A follow-up source audit found that the earlier retryable rollback integration was incomplete: `core/conversation_application_runtime.py` and `core/yuki_application_runtime.py` still contained best-effort cleanup loops that swallowed close failures, despite importing the shared helper. This pass replaces both with `rollback_resources`:

- Conversation composition retains the store and owned dependencies in a retryable lifecycle when partial-startup cleanup fails. Close order remains store first, then owned dependencies in reverse construction order.
- Yuki application composition retains the conversation runtime and Brain/provider runtime, closing conversation storage before the provider.
- Regression tests inject one-time cleanup failures, verify the original startup exception remains the raised exception, and retry the attached lifecycle to finish cleanup.

The API runtime rollback path was also converted in the preceding pass. These are source changes pending exact-head CI; they do not establish that all factories or all resources have complete lifecycle ownership. Continue auditing factories and constructor failure points rather than relying on imports or documentation claims as proof.


## API launcher ownership boundary audit — 2026-12-15

A further lifecycle audit found that `api/launcher.py` still swallowed cleanup failures and that naive adoption of the shared rollback helper could double-close the provider after `api/runtime.py` had already accepted ownership. The launcher now uses retryable rollback for resources it still owns; the API runtime marks exceptions after its owned-resource rollback boundary so the launcher does not close those resources a second time. The launcher no longer treats `BuiltInAuthService` as a closeable resource (it has no close contract). Regression coverage checks retryable cleanup before API ownership transfer and verifies the transfer/rollback marker on API composition failure.

This marker is an internal ownership handoff signal, not a general-purpose resource protocol. Keep it scoped to this launcher/API boundary and revisit if startup composition is refactored into a typed ownership-transfer abstraction. Exact-head CI is required before considering the change validated.

## Additional integration gaps found during PR #1585 quality-gate review

- Selectively restored the gate-first dependency contracts from draft PRs [#1427](https://github.com/trivenico/Yuki/pull/1427) and [#1428](https://github.com/trivenico/Yuki/pull/1428): execution-spec validation, Docker gate command construction/lifecycle, gate identity/protocol/session/transport, and bounded sandbox result contracts. Their focused regression tests were restored alongside the source. This is an opt-in foundation only; it is not wired as a default execution backend and does not establish an independently validated host isolation boundary.
- Updated the gate-first executor and post-execution monitor to the newer host-preflight and bounded-monitor contracts from #1428. The [isolated execution threat model](ISOLATED_EXECUTION_THREAT_MODEL.md) remains authoritative: it explicitly says implementation and independent security validation are outstanding. Do not advertise untrusted-code execution as production-ready.
- Repaired a stale feature integration test that imported the removed `main.build_agent` helper. It now exercises the canonical `build_yuki_application_runtime(..., include_skills=True)` composition; `main.py` remains a thin dispatcher.
- Corrected the sandbox workspace-mismatch regression test to supply the required one-shot approval consumer. The previous test raised a Python argument error before reaching the workspace authorization check.
- The signed evaluation receipt ledger remains incomplete: `evaluation/execution_receipt_store.py` had a module-level import of a missing `evaluation.execution_receipts` verifier, while an older test targeted a different, absent `CandidateExecutionReceiptStore` API. The store now imports the verifier only at the verification boundary and fails closed with a typed error when it is unavailable. Its challenge ledger is testable, but **signed receipt acceptance is not implemented or enabled**. Do not use its issued challenges as proof of execution or runner identity; restore a reviewed verifier and end-to-end signing tests before integration.

## Selective recovery from successor-review and evidence PRs

- Recovered `automation/execution_evidence_stager.py` and its regression tests from PR #1428. It persists bounded immutable output in the existing workflow SQLite database, binds rows to owner/task, and exposes bytes only after the authoritative task-state callback reports success. Recovery listing uses a durable rotating cursor so bounded scans do not starve newer succeeded tasks. It is now lazily composed by `TaskRuntime` through `stage_execution_evidence`, `list_recoverable_execution_evidence`, and `get_execution_evidence`; task state is resolved from the owner-scoped durable workflow journal, and the same trusted authorization callback enforces dedicated stage/recover/list permissions. It is not yet wired into every specialist worker's output handoff or scheduler recovery loop; remaining work includes explicit audit-event semantics, lifecycle ownership, and end-to-end crash/restart worker integration tests.
- Recovered the canonical successor-review manifest normalizer/digest and deterministic evidence verifier from PRs #1425/#1428, with focused contract tests. The verifier checks proposal/decision owner and mission binding, current live mission scope, exact acceptance criteria, evidence metadata, byte lengths, and SHA-256. It requires an owner-scoped `resolve_for_review` evidence-store implementation and trusted live-scope resolver. Those production adapters and the decision lifecycle are not yet composed in this branch, so this is a reusable verification boundary, not an enabled review workflow.
- Neither recovered component grants task execution, approves successor work, or makes staged output trusted instructions. Staged output remains untrusted data; review approval must continue to bind exact immutable bytes and current owner/mission state.


## Recovery and hosted-runtime audit — 2026-12-15

- Re-reviewed PR #1376, the unified Knowledge Core/request-scoped tool execution branch (64 commits, 33 files). It remains open and draft on `integration/request-context-knowledge-core-v1`, based on `integration/gate-runtime-dependencies`. Its declared merge gate requires the prerequisite runtime baseline and full required CI; do not merge it directly into the current sandbox integration branch without reconciling the dependency graph.
- PR #1376 already contains the key protected execution path: authenticated conversation requests construct `ToolExecutionContext`; the context is passed out-of-band through `YukiConversationAPI` and `AgentExecutionLoop`; model-proposed calls must be among the schemas exposed for that request; and `GuardedToolRuntime` checks current session identity, workspace grants and audit before invoking context-required handlers. Treat this as existing implementation to preserve, not a reason to build a second tool framework.
- The active sandbox integration branch contains the corresponding Knowledge Search adapter and host-composition factories, but `api/launcher.py` currently constructs the provider runtime without a Knowledge Core protocol and `api/runtime.py` does not own Knowledge Core storage/dependencies. Hosted chat therefore remains default-deny for tools. This is intentional and must remain so until host trust anchors are ready.
- PR #1588 adds a conservative workspace resolver: exactly one active membership is required; no membership, multiple active memberships, malformed principal identity, unavailable database or wrong schema all deny resolution. It remains open/draft and GitHub reports it non-mergeable against its moving integration base; reconcile the base before review or merge.
- Do not compose a single SQLite `KnowledgeGenerationRepository` connection into concurrent hosted requests without a deliberate connection/thread/transaction lifecycle. The existing read-dependency factory accepts a connection and explicitly leaves ownership and concurrency to the host. A production launcher integration must supply a private migrated database, bounded per-operation connections or a serialized repository boundary, trusted workspace-root mapping, verified parser identity, mount-topology attestation, current-grant checks, durable audit, and per-request schema filtering.
- The built-in auth service exposes a positive monotonic `authorization_version`; the Knowledge Search adapter also preserves compatibility with auth backends that do not expose this optional field. Added regression cases reject malformed supplied versions (zero, negative, boolean, string and float) before repository access.
- Provider runtime default-deny regression coverage was strengthened on commit `b91b6afcdb717dec25d8b38eb55f234c2c9877fe`. Knowledge Search authorization-version regression coverage was added on commit `e18f2c1cac0db6d9d7b2fa670e1633a3736de584`. At the time of this audit, the provider commit's workflow runs showed the durable workflow, workflow safety, execution evidence and dependency audit workflows successful; the full Yuki quality gate and inference encryption workflow were still queued. The newer Knowledge Search test commit has not yet been CI-verified.
- Release decision remains **NOT READY**. No hosted Knowledge Search enablement, production deployment, full historical-PR audit or full-suite pass is claimed by these changes.


## Provider-health runtime wiring — 2026-12-15

- The hosted specialist builder already supported provider-specific health observation through `provider_manager`, `ProviderHealthStore`, and per-handler outcome wrappers, but the canonical web launcher supplied only the selected provider adapter. As a result, hosted specialist calls could execute without the provider-specific health accounting already available to the runtime.
- The canonical `api/launcher.py` now passes the shared `ProviderRuntimeManager` into `build_hosted_specialist_runtime`. This allows specialist handlers to use the live selected-provider adapter and the existing provider-health observation path. It does not enable task execution, approve specialist manifests, or activate workers.
- `tests/test_api_launcher.py` now constructs a manager-backed hosted specialist runtime and asserts the launcher passes the exact shared manager into the composition boundary.
- The change is on `integration/approval-bound-sandbox-execution-foundation`; it is not on `main`. CI for the test commit is pending at the time of this note. Do not describe provider-health integration as fully verified until the canonical launcher workflow and full quality gates complete.


## Workspace privacy and legacy skill review — 2026-12-15

- Hardened both hosted API composition (api/launcher.py) and local shared application composition (core/yuki_application_runtime.py) to create missing workspace directory components through ensure_private_directory before opening owner data stores or starting the Brain/provider runtime. Both builders now use the helper's canonical resolved Path for every downstream store and provider service; regression tests cover path aliases containing a redundant parent traversal.
- Added regression coverage in tests/test_api_launcher.py and tests/test_yuki_application_runtime.py asserting newly created workspace and parent directories are owner-only on POSIX. The latest test edit imports os explicitly; exact-head CI for the final test commit must still be checked.
- Reviewed historical PR #286: its AST-based candidate scan was useful for metadata-only discovery, but the associated legacy loader imported trusted Python modules in-process. Current core/plugin_loader.py intentionally fails closed because import-time execution is not isolation. Do not restore that loader as a way to auto-register external code.
- Reviewed historical PR #298: its name-bound, process-local one-shot approval mechanism is superseded by current argument-bound invocation approvals plus persistent exact-manifest-digest review in core/approved_skill_runtime.py and core/approved_skill_wiring.py. Preserve both approval layers and exact registered-object identity checks; do not restore name-only approvals.
- Reviewed historical PR #808: its host-installed Ed25519 portable-bootstrap proposal explicitly remained a verifier foundation, not a complete signed portable release. The referenced yuki_trust/portable_bootstrap.py is not present on the active integration branch at this audit, so the capability is not considered integrated. Recover only after checking release-key provisioning, independent host installation, anti-rollback, key rotation/revocation, platform artifacts, and clean-machine release tests.
- The API launcher and shared local runtime both retain main.py as a lazy dispatcher. Do not move subsystem imports, configuration, or service composition into main.py.
- Current integration PR #1585 remains open/draft and targets integration/digest-bound-sandbox-evidence, not main. It has hundreds of commits relative to its integration lineage and reports a non-mergeable state at this snapshot. Reconcile dependency PRs and merge bases; do not merge the stack wholesale.
- Release status remains NOT READY. The workspace permission hardening is a targeted defense-in-depth improvement, not a complete filesystem isolation guarantee. Verify final exact-head CI, fresh install, permissions on supported OSes, backup/restore, migration, security, and end-to-end workflows before release.

## Additional historical capability audit — 2026-12-15

- Re-reviewed PR #1519 (persistent skill review at the agent execution boundary). Its key boundary is present on the active integration branch: `YukiCoreAgent.run_skill` routes non-built-in registrations through `ApprovedSkillRuntime.manages/approve_invocation/invoke`, while exact first-party object identity is used for the built-in exemption. The corresponding agent and runtime regression tests are present. Keep this boundary; do not accept skill names alone as proof of trust.
- Re-reviewed PR #1510/#545/#1521 (external skill quarantine). The integration branch includes the catalog/runtime/CLI work from the dependency chain, but the catalog's enable state is governance metadata only. It does not import external Python entrypoints, install dependencies, or isolate execution. Preserve that distinction and require a separately designed isolated executor before claiming third-party skill execution.
- Re-reviewed PR #1201 (exact policy-revision composition). This security change is not present in the active integration tree: the expected `core/production_security.py` and `core/authorization_audit.py` files from the historical security stack are absent. Do not transplant only the final patch because its base includes earlier authorization gateway, inference supervisor and production security dependencies. Reconstruct the complete typed policy context and strict owner-loop composition chain first, then require exact policy revision equality at both tool and provider adapters.
- Re-reviewed PR #1202/#1203 (durable authorization audit and independent anchors). These are not integrated into the active branch. A callable audit hook is not sufficient production evidence: the production composition must require a durable, tamper-evident local sink and independently anchored/exported checkpoints. The SQLite hash chain alone is not protection against a privileged attacker who can rewrite the database and recompute hashes.
- Re-reviewed PR #1381 (guarded autonomous evolution). The proposal is a lifecycle state machine for evidence, human approval, staging, activation and rollback; it explicitly does not execute generated code, alter model weights, install skills or deploy. Its implementation file is not present on this branch. Recover it only as a governance/control-plane feature, and do not label Yuki self-modifying or autonomous-deploying.
- Re-reviewed the consent-aware experience ledger lineage (#1380–#1389). `learning/experience_store.py` exists and records structured task outcomes rather than transcripts, but its existence alone does not prove a fully composed consent, retention, export/deletion, evaluation and model-training pipeline. Keep task-signal collection opt-in and separate from authorization.
- The 100-specialist workforce and hosted control plane must remain separately gated: manifest governance, approved activation, bounded handler results, grant-scoped tools, durable audit, worker supervision and deployment policy are distinct prerequisites. A registry count of 100 is not evidence that 100 autonomous workers are safely deployable.
- These findings are a dependency audit, not a merge recommendation. The active integration branch remains heavily diverged from `main`; reconcile the historical stacks in dependency order and verify exact-head CI before promotion.

### Paired-device inference and production authorization chain — follow-up audit

- PR #1200 is not integrated into the active branch. The current `automation/local_inference_worker.py` authenticates the paired device through the job service and fences completion with a lease token, but it does not request a fresh central `inference:complete` authorization after provider generation. An `inference:execute` approval must not be treated as authority to publish a later result. This is a security gap to close before enabling paired-device inference in a centrally governed deployment.
- PR #1201 is a prerequisite: the production API composition must bind provider and guarded-tool adapters to the exact trusted policy revision. The relevant historical PRs form a dependency chain; do not copy the #1200 completion check without first rebuilding the trusted authorization gateway and policy context on this branch.
- PRs #1202–1206 add durable audit storage, independently administered checkpoints, production bootstrap verification, bounded checkpoint maintenance, and freshness enforcement/scheduled publishing. PR #1207 adds an API readiness signal that re-verifies audit integrity. None of these production-security modules or endpoint hooks is currently composed in the active integration branch.
- PR #1204's in-memory anchor shown in its tests is only a test fixture. Production must use a separately administered, durable, monotonic compare-and-set anchor; the Yuki process cannot create its own independent trust boundary.
- PR #1207's `/health/ready` endpoint is only an authorization-audit integrity check, not a full health certification. Provider, identity, policy, storage and worker readiness still need separate checks.
- Integration plan: reconstruct the chain in order (#1201 policy binding → #1202 durable audit → #1203 independent anchor → #1204 strict bootstrap → #1205 bounded maintenance → #1206 freshness/publisher operations → #1207 readiness), then apply #1200 result-publication reauthorization against that trusted policy boundary. Add end-to-end tests for revocation during generation, denied completion, audit failure, expired leases, and no result persistence after denial.

### Hosted specialist workspace boundary — 2026-12-15

- The hosted specialist runtime previously used ordinary `Path.mkdir` even though the canonical API launcher secured its workspace first. Direct callers could therefore bypass the workspace privacy policy. `build_hosted_specialist_runtime` now calls `ensure_private_directory` itself, and `tests/test_hosted_specialist_runtime.py` covers nested missing workspace components and POSIX `0700` permissions while checking the 104-agent catalog remains available. This is defense in depth, not a substitute for OS-level service-account isolation or multi-host storage controls.

### Task lease terminal-transition fence — 2026-12-15

- Review of the unified task runtime found an asymmetric lease check: successful completion rejected an expired worker lease, but `TaskRuntime.fail()` checked only the worker ID and task state. A worker whose lease had expired could therefore still commit a failure transition if no competing worker had reclaimed the task yet.
- `TaskRuntime.fail()` now applies the same expiry fence as completion and raises `WorkflowConflict` before the durable state/event transition. `tests/test_task_runtime.py` verifies that an expired lease leaves state, version, and error code unchanged.
- This is a targeted task-runtime correctness/security fix. It does not change retry semantics, authorize execution, or permit automatic replay.


### Historical worker authorization prerequisite chain — 2026-12-15

- A deeper branch-lineage check shows the paired-device inference authorization work is not an isolated #1201–#1207 stack. PR #1199 (`feat/wi-5r-scheduled-worker-security`) is based on `feat/wi-5o-production-security-root`; #1200 is based on #1199's head (`feat/wi-5s-inference-supervisor-security`); #1201 is based on #1200's head (`feat/wi-5t-policy-revision-composition`). The typed authorization contracts, shared gateway, production security context, trusted principal resolution, and worker/supervisor enforcement from that earlier foundation are prerequisites, not optional files to cherry-pick around.
- PR #1199 itself closes a distinct specialist WorkerSupervisor gap: it binds the worker and TaskRuntime to the same gateway/policy revision and authorizes scheduled expired-lease recovery as the actual workload before the store mutation. Its documented limitation remains important: production task mutation still needs a configured workload-credential verifier, audience, and fresh credential provider; the PR does not secure every external scheduler.
- Recovery order is therefore: inspect and reconcile the WI-5O production-security root and its parent dependencies; integrate #1199 worker/supervisor enforcement; integrate #1200 inference completion reauthorization; integrate #1201 exact policy-revision composition; then #1202 durable audit, #1203 independent anchor, #1204 strict bootstrap. #1205 and #1206 branch in parallel after #1204; #1207 depends on #1206. Validate each stage before moving forward.
- Current integration branch lacks `core/production_security.py` and the historical central authorization composition, so none of these PR patches should be applied directly to the current task/inference paths until the full typed security foundation is reconstructed and tested. The existing local inference worker already uses a gateway, but it is not evidence that the historical production policy-revision and independently anchored audit architecture is present.


### WI-5G through WI-5Q authorization foundation — dependency audit, 2026-12-15

The historical authorization work is a multi-stage dependency graph, not a set of standalone modules. All PRs below remain unmerged in the historical chain; their patches must not be copied into the active branch as isolated files.

1. **Task-lease and journal prerequisites:** #1177–#1180 establish the control-plane lease enforcement and repair the production AgentTaskJournal call site. #1182 documents the workload identity trust model. #1181 adds an OAuth introspection verifier primitive but explicitly does not wire it into workers.
2. **Cryptographic workload identity:** #1183 defines typed claims/key-provider contracts; #1184 adds strict Ed25519 verification; #1185 adds a host-injected credential issuance boundary; #1186 binds credentials to task lease generations and one-use task mutations.
3. **Central authorization core:** #1187 adds the typed AuthorizationGateway, durable local audit, DelegationAuthority, and opt-in enforcement in TaskRuntime, coordinator, approvals, guarded tools and MCP. #1188 adds lease-generation binding to every delegation ancestor. #1189 adds same-SQLite-transaction revocation fencing for protected task mutations. #1190 adds browser request authorization; #1191 adds descriptor-relative workspace file authorization; #1192 adds central authorization immediately before sandbox process creation.
4. **Background execution and provider paths:** #1193 secures durable skill workers; #1194 secures specialist worker claim/invocation; #1195 secures paired-device inference claim/execution; #1196 secures direct provider calls and streaming. #1197 composes the shared gateway into CLI and web entry points. #1198 adds strict production API/CLI/worker/web composition; #1199 authorizes scheduled specialist-worker recovery.
5. **Inference result publication and independent audit:** #1200 reauthorizes inference result publication; #1201 pins exact policy revisions at composition; #1202 adds a durable authorization audit sink; #1203 adds an independent audit anchor; #1204 verifies strict production bootstrap; #1205 adds bounded audit maintenance; #1206 adds audit freshness publishing; #1207 adds an audit readiness signal. #1205 and #1206 are parallel after #1204; #1207 depends on #1206.

**Active-branch gap:** integration/approval-bound-sandbox-execution-foundation does not contain core/authorization.py, core/authorization_gateway.py, core/production_security.py, core/security_composition.py, core/delegation_authority.py, or the authorized provider adapters from this historical stack. It does contain legacy permission-based automation/authorized_read_tools.py and an allow-list/DNS-based automation/browser.py, which are not equivalent to central gateway enforcement. scripts/run_web.py delegates to the canonical API launcher, but that alone does not supply trusted host identity, a production policy engine, or a durable independently anchored authorization audit service.

**Recovery gate:** first reconcile the #1177–#1180 task lease API changes against the current task runtime and journal; then #1182–#1186 workload identity; then #1187–#1192 gateway/delegation and enforcement boundaries; then #1193–#1199 workers, provider and composition; finally #1200–#1207 publication/audit operations. Each stage needs its targeted tests and exact-head CI before the next dependent stage. Do not enable strict central authorization until the host supplies cryptographic workload identity issuance/verification, a non-no-op durable audit writer, trusted actor and worker resolvers, current policy revision, and a production composition root. The historical permission policy is explicitly MVP exact-action authorization, not a complete tenant/role/ABAC policy engine. SQLite delegation/audit stores are single-host and require separately controlled external anchoring for privileged-attacker resistance.

This audit records dependencies and current gaps only. It does not claim the historical PRs are merged, tested, or deployed.

### Task journal worker-lease enforcement — 2026-12-15

A follow-up review found that task completion and failure were lease-fenced, but progress and artifact events only checked task state and optimistic version. The agent journal performed a lease check before calling the progress API, leaving a time-of-check/time-of-use gap and allowing the task facade to be called without a worker identity.

The current integration branch now:
- Requires an explicit worker_id for TaskRuntime.record_progress and record_artifact.
- Passes the expected worker identity into the durable event append operation.
- Rechecks running state, exact lease owner, and an unexpired timezone-aware lease inside the same SQLite BEGIN IMMEDIATE transaction that increments the task version and appends the event.
- Binds AgentTaskJournal progress checkpoints to its configured worker ID.
- Adds regression coverage for expired leases and a different worker attempting progress/artifact writes.

This is a lease-consistency improvement, not cryptographic worker authentication. worker_id remains a caller-supplied identifier, so it must not be treated as a trusted workload identity. The historical #1181–#1186 identity-verification and lease-generation chain, followed by #1187+ gateway enforcement, remains a prerequisite before exposing task execution to untrusted or remote workers. Keep hosted execution fail-closed until the host supplies authenticated workload identity and authorization context.

### Lease-generation fencing foundation from historical #1183–#1186 — 2026-12-15

A focused portion of the historical workload-credential chain has now been reconciled with the current workflow-store API. The active branch now creates a fresh cryptographically random lease_generation whenever a task is claimed or a lease is renewed, persists it in a backward-compatible SQLite column migration, exposes it on WorkflowRun, and clears it on terminal transitions.

Task progress and artifact appends compare the captured generation inside the existing BEGIN IMMEDIATE transaction. Task completion/failure terminal transitions now also recheck exact worker owner, active expiry, and captured generation in that transaction before clearing the lease and appending the terminal audit event. This prevents an older execution from continuing to mutate a task after renewal, even if the same worker_id is reused.

Regression coverage checks generation rotation, stale-generation progress rejection, and stale-generation completion rejection. This is a lease fencing primitive only: it does not authenticate the worker, issue or verify signed credentials, enforce delegation scopes, or replace the historical #1181–#1187 identity and authorization composition chain. Do not enable remote/hosted workers on the strength of this change alone.

### Typed authorization contracts from historical #1177 — 2026-12-15

The isolated typed contract layer from historical PR #1177 has been restored as core/authorization.py with regression tests. It provides immutable Principal, AuthorizationRequest and AuthorizationDecision values, a runtime-checkable policy protocol, exact policy-revision matching, and fail-closed evaluation for policy exceptions or malformed results.

This is a data-contract foundation only. It does not authenticate a Principal, establish workload identity, enforce a policy at an execution boundary, provide durable audit, or authorize any tool by itself. It must be composed with the later historical #1178–#1207 enforcement chain before it can be treated as production authorization. Existing deny-by-default tool behavior remains unchanged.

### Workload credential recovery: #1183–#1186 foundations — 2026-12-15

The active integration branch now contains the compatible Ed25519 workload credential foundation recovered from the historical #1183–#1185 chain:

- bounded immutable workload claims and explicit signer, key-resolver, credential-state and verifier protocols;
- strict compact credential verification using Ed25519, fixed algorithm/type, canonical base64url, duplicate-JSON-member rejection, exact issuer/key resolution, audience/task/lease-generation binding, bounded validity windows, revocation and one-use replay checks;
- host-injected issuance using an authenticated workload-handle resolver, authoritative active task lease and non-exporting signer contract; token scopes are attenuated to registered workload permissions and expiry is capped by the lease;
- optional `workload-security` dependency extra for `cryptography`;
- private SQLite credential revocation/replay state with atomic one-use consumption, revocation check in the same consumption transaction, bounded expiry cleanup, and deterministic connection closure;
- TaskRuntime can be configured with a verifier and audience. In that mode progress, artifact, lease renewal, completion and failure require a credential bound to the worker subject, task, current lease generation and exact action scope. AgentTaskJournal can obtain a fresh one-use credential from a trusted host provider for each journal mutation.

The historical #1181 OAuth RFC 7662 introspection design was not combined with this chain: it introduces a different trust and transport contract under the same `core/workload_identity.py` module. The later #1183–#1185 Ed25519 design is selected because it directly binds credentials to task and lease generation and has a host-injected signing boundary. Do not implement both competing contracts in one module.

This is not yet end-to-end production worker authentication. The credential-state implementation is a single-host SQLite backend; it is not a multi-host shared replay/revocation service. Revocation can still race after successful verification and before a task mutation because credential state and workflow state are separate databases. Historical #1187–#1207 central gateway, delegation, same-transaction revocation fencing, policy-revision composition and independent durable audit work remain prerequisites. Production composition must require a verifier and trusted issuer/key custody; local compatibility mode still treats worker_id as an asserted lease label, not cryptographic identity. Keep remote/hosted worker execution disabled until the remaining chain and deployment gates are complete.

### Central authorization gateway recovery from historical #1178/#1187 — 2026-12-15

The active branch now includes `core/authorization_gateway.py`, which evaluates typed AuthorizationRequest values and requires a decision-audit callback before returning an allow. An audit callback that raises or explicitly reports failure converts the decision to denial. GuardedToolRuntime can use this gateway with a trusted Principal and binds tool action/resource plus task, delegation, approval and policy-revision context. TaskRuntime can also use the gateway through a host-supplied actor-to-Principal resolver and policy revision; the resolved principal ID must exactly match the authenticated actor ID.

The gateway's audit callback is an injected boundary, not proof that the deployment uses durable storage. Existing local authorize callbacks remain a compatibility path. Hosted/production composition must inject a durable audit writer, authenticated principal resolver and exact current policy revision; these have not yet been wired through every API, CLI, worker, MCP, approval and coordinator entrypoint. Historical #1187+ remains incomplete.

### Lease-bound workload delegation and atomic revocation fencing from #1187–#1189 — 2026-12-15

The active branch now includes the durable `DelegationAuthority` contract recovered from #1187–#1189, hardened with the current private SQLite path policy and deterministic connection closure. Grants are bounded to a tenant, specialist agent, task, exact lease generation, scope set and short expiry. Parent chains are depth-bounded and child grants cannot exceed parent scopes or expiry. Grant issue/verify/revoke events are recorded.

TaskRuntime accepts a DelegationAuthority only when it shares the exact SQLite database file with WorkflowRunStore. When a signed workload credential contains a delegation (or strict delegation is required), TaskRuntime preflights the full chain and passes an authoritative verification callback into the same BEGIN IMMEDIATE transaction used for progress, artifact, lease renewal, completion and failure. The callback repeats chain validation and writes its verification event in that transaction. Revocation and mutation therefore serialize on the same SQLite write lock. A split-database configuration is rejected.

Regression coverage includes lease-generation mismatch, child scope escalation, parent revocation, revocation between credential preflight and task transaction, required-delegation denial, and rollback of the in-transaction verification event when the task write fails.

The feature is still opt-in: local compatibility TaskRuntime instances without a verifier continue to use worker_id only as an asserted lease label. Production composition must set `require_workload_delegation=True`, supply a verified workload credential, trusted DelegationAuthority and a host-authenticated issuance path. SQLite coordination is single-host only. This does not replace the remaining central API/CLI/worker composition, key management, independent audit anchoring, or deployment isolation work.

### Paired-device inference completion reauthorization from historical #1200 — 2026-12-15

The active branch now reauthenticates the paired device and requests a fresh central `inference:complete` decision immediately before persisting either a result or a sanitized error. The audit resource is a SHA-256 digest of job ID, result digest (if present), and stable error code; raw prompt and generated output are not copied into the authorization resource. Existing device reauthentication and lease-token checks in the job store remain in force. Claim and provider execution also require central `inference:claim` and `inference:execute` decisions, with exact policy-revision matching.

The inference supervisor now stops without retry when either device authentication or central authorization is denied. Tests cover claim denial, execution denial, completion denial (which leaves the job running with no result), audit failure, stale policy revision and device revocation during generation.

The central policy check and job-store transaction remain separate systems; this narrows the publication window but does not make remote policy revision checks atomic with SQLite result persistence. Provider work already in flight cannot be undone. Production still needs the host-injected durable audit writer, paired-device identity resolver, exact policy revision and operational lease-recovery controls.

### Independent authorization audit checkpoints and readiness recovery from historical #1203–#1207 — 2026-12-15

The current integration branch now includes the independent audit checkpoint layer previously missing from the earlier audit snapshot:

- #1203: immutable audit checkpoints, a host-supplied independent anchor protocol, and verification of the anchored local history prefix.
- #1204: ProductionSecurityContext requires a valid independent anchor during construction and exposes repeatable audit-integrity verification.
- #1205: bounded AuthorizationAuditMaintenance.run_once() verifies the local chain and current anchor before publishing, publishes only a newer checkpoint, and verifies again. ProductionSecurityContext.audit_maintenance() binds the job to its exact audit writer and anchor.
- #1206: checkpoint timestamps, freshness validation, and a separately scheduled one-shot publisher. Default production freshness is 300 seconds.
- #1207: strict API runtimes expose GET /health/ready, returning 200 only when the local audit chain and independent checkpoint remain valid and fresh; failures return a generic 503 with no exception details.

The external anchor is still a deployment-owned integration. It must provide durable monotonic compare-and-set semantics and independent administration; in-memory test anchors are not production implementations. The stock launcher does not provision the anchor or scheduler. The readiness endpoint verifies audit integrity only, not overall application health.

This update supersedes the earlier historical audit note that #1203–#1207 were absent from the integration branch. It does not supersede other outstanding gaps in the #1177–#1207 authorization chain, especially host trust bootstrap, policy revision pinning at every boundary, independently operated anchor infrastructure, multi-host coordination, and complete entrypoint enforcement.

### Browser, provider and policy-revision PR reconciliation — historical #1190–#1201 — 2026-12-15

A further selective audit reconciled the browser/provider authorization chain with the active integration branch:

- #1190 browser request authorization was missing from the active automation/browser.py despite the HTTPS host allow-list. It is now restored: initial navigation, redirects, scripts, frames, subresources and final URL are reauthorized through the central gateway. The complete normalized URL is represented in policy/audit by a SHA-256 digest to avoid storing query secrets. Regression tests were restored in tests/test_browser_authorization.py.
- #1191 descriptor-relative authorized read tools and #1192 central authorization before coding-task sandbox creation have their implementation and test files present in the active branch; these are separate enforcement boundaries and must remain deny-by-default when trusted security context is absent.
- #1193 durable skill worker, #1194 specialist worker and factory, #1195 paired-device inference worker, and #1199 supervised specialist worker recovery have implementation and regression-test files present. Their existence does not mean every hosted entrypoint is production-enabled; deployment and identity prerequisites remain in force.
- #1196 authorized direct provider adapter is present; missing regression coverage has been restored in tests/test_authorized_provider_agent_adapter.py.
- #1197's old core/security_composition.py helper was not transplanted: it duplicates an older SQLite audit implementation, creates storage paths without the current private-path helper, and is superseded by the current ProductionSecurityContext, AuthorizationGateway, private SQLite audit log, independent anchor and freshness gate. The strict production web runtime remains the canonical composition root.
- #1198 production API/CLI/worker strict composition is only partially recovered. Strict web mode currently permits owner-scoped chat and provider selection and explicitly rejects unsupported surfaces; local CLI tools remain deny-all by default. Do not describe all CLI, worker, MCP, specialist or sandbox surfaces as centrally authorized in production.
- #1200 paired-device inference completion reauthorization is present in the active branch and documented in the inference security audit.
- #1201 exact policy-revision matching is enforced in strict API composition for both guarded-tool and direct-provider adapters; the missing policy-revision architecture note is restored as docs/WI_5T_POLICY_REVISION_COMPOSITION.md.

This is a selective recovery and test-coverage update, not a blanket declaration that every historical PR is production-integrated. Keep hosted worker and sandbox deployment disabled until all trust bootstrap, authorization, isolation, operational and acceptance gates pass.

### Independent audit anchoring, freshness and readiness from historical #1203–#1207 — 2026-12-15

The active branch now restores the independent `AuthorizationAuditAnchor` protocol and immutable checkpoint receipt, local-chain verification against an externally retained checkpoint, bounded checkpoint freshness checks (default 300 seconds with a 30-second future-skew allowance), and the one-shot `AuthorizationAuditCheckpointPublisher`. The publisher refuses to initialize a missing anchor, verifies existing history before publication, refreshes timestamps when the head is unchanged, advances newer heads, and verifies publication afterward. It creates no background threads or timers; deployment must schedule it externally.

`ProductionSecurityContext` now requires an independent anchor and validates the durable local audit chain and checkpoint freshness during construction. It exposes repeatable `verify_audit_integrity()`. Strict API runtimes expose `GET /health/ready`, returning 200 only when audit integrity is valid and 503 with a generic response when the checkpoint is unavailable, stale or mismatched. The response is no-store.

The protocol cannot prove an injected anchor is truly independent. Production must provide a separately administered durable service with monotonic publication, separate credentials/retention, external scheduling, alerting and operator-controlled initial checkpoint provisioning. In-memory anchors are test fixtures only. Readiness covers audit integrity, not the entire application.

### Claim-time lease-generation fencing for task mutations — 2026-12-15

A cross-platform CI failure exposed that task mutations derived the expected lease generation from the latest database row rather than from the worker's original claim. That made a replaced generation invisible to an old worker that still held the worker ID.

The task API now returns the opaque lease generation on its internal TaskRecord and requires callers to submit the generation captured at claim time for progress, artifact, completion, failure and lease renewal. WorkflowStore rechecks the exact generation in the same SQLite write transaction as each mutation. AgentTaskJournal pins the generation at construction and refreshes it only after a successful lease renewal. SpecialistWorker carries the rotating generation through heartbeat renewal and final completion/failure. Missing or stale generation fails closed. This is a fencing token, not cryptographic worker authentication; trusted workload credentials and host identity remain separate requirements.

Regression coverage now exercises stale generations across progress, artifacts, failure, renewal and completion. The API remains local/single-host SQLite; do not treat this as distributed lease coordination.

### Production specialist worker identity composition — 2026-12-15

The production specialist worker deployment boundary now rejects legacy TaskRuntime configurations that rely only on a caller-supplied worker ID. It requires a shared central AuthorizationGateway with a pinned policy revision, an EdDSA workload credential verifier and audience, a persistent DelegationAuthority with delegation enforcement enabled, and a host-injected per-operation credential provider. SpecialistTaskWorker obtains a fresh credential for lease renewal, task completion and task failure; its claim-time generation is rotated only after a successful renewal. Handler code and model output never issue credentials or select signing keys.

Local in-process worker APIs remain usable with the explicit local trust model, but they are not equivalent to the strict production deployment. Production still requires a separately operated issuer/key provider, trusted workload bootstrap, isolated OS process adapter, durable audit anchor, monitoring and deployment-specific acceptance tests.

### Workload credential and lease-bound delegation chain reconciliation — historical #1181–#1189 — 2026-12-15

This supersedes the earlier snapshot in this backlog that recorded the workload-identity files as absent. The active branch now contains the typed workload identity contracts, host-injected EdDSA issuer, strict credential verifier, private SQLite revocation/replay state, durable delegation authority, lease-generation binding and associated regression suites. TaskRuntime verifies task/audience/lease binding, worker subject, tenant and agent claims, action scopes, one-use state and delegation; transactional delegation checks serialize with protected task writes.

The production specialist worker path has now been tightened to require central authorization with an exact policy revision, the workload verifier and audience, durable delegation authority with delegation enforcement, and a host-injected credential provider. Specialist workers request fresh scoped credentials for lease renewal, completion and failure. The provider must obtain the active lease from a trusted host lease authority and issue a new credential for each operation; a static token or caller-provided worker ID is not sufficient.

Remaining limitations: issuer identity authentication, signing-key custody/rotation/revocation and public-key resolution are deployment-owned adapters and are not provisioned by the stock launcher; SQLite revocation/delegation state is single-host only; other worker entrypoints must be individually audited and wired to the same authenticated composition before production enablement. Do not infer that the entire #1177–#1207 chain is complete merely because the primitives and specialist deployment gate now exist.

### Companion experience and wake-word PR reconciliation — #1382–#1387 — 2026-12-15

- #1382's JARVIS-inspired product vision and acceptance criteria are restored as docs/JARVIS_PRODUCT_VISION_AND_ACCEPTANCE.md. It explicitly distinguishes target experience from shipped capability and defines truthful status, consent, approvals, evidence and staged delivery.
- #1383/#1384 cockpit UI changes are partially represented by the current ui/web/chat.* and authenticated task/event APIs, but the full live cockpit acceptance criteria and end-to-end owner controls have not been verified. Do not mark the cockpit milestone complete from file presence alone.
- #1385's DesktopWakeWordBridge and lifecycle tests have been restored as voice/desktop_wakeword.py and tests/test_desktop_wakeword_bridge.py; the desktop wake-word CI workflow now includes the bridge tests. The bridge itself only handles explicit opt-in, background startup/shutdown and UI-safe wake notification. It does not capture speech for transcription, start a conversation or authorize tools.
- #1386/#1387's model-load failure, no-microphone-on-failure, symlink/oversized-model and prediction-key validation tests have been restored into tests/test_openwakeword_detector.py. These are local detector safety tests, not proof of a complete always-on voice companion.
- #1380/#1388/#1389 learning ledger, task outcome and deterministic insight capabilities are integrated; the new /v1/learning/feedback endpoint records content-free owner-scoped ratings/outcomes under explicit local-learning consent. This remains human-feedback capture, not RLHF or model fine-tuning.
- #1381 guarded autonomous evolution lifecycle remains a separate governance gap. The existing daily evolution/reminder concepts are not equivalent to a fully evidenced proposal → human approval → isolated staging → evaluation → activation → rollback lifecycle.

### Guarded evolution lifecycle recovery — PR #1381 — 2026-12-15

Restored automation/evolution_manager.py, tests/test_evolution_manager.py and docs/AUTONOMOUS_EVOLUTION_ARCHITECTURE.md from the historical draft after reviewing the implementation. This is an immutable-value state machine requiring test and evaluation digests, a human approver, distinct staged and rollback references, and explicit activation/rollback operator identities. It cannot execute generated code, install skills, modify model weights, run training, merge code or deploy. It is a governance primitive only; durable candidate storage, isolated validation/training jobs, evaluation orchestration, model/skill/code artifact registries and dashboard integration remain separate work.


## Current integration audit — 2026-12-16

This update records the clean-base recovery work created on 16 December. These are draft review branches, not merged features. Their exact-head CI was queued at the time of this audit; no green result or release acceptance is implied.

### Clean-base recovery PRs

| [#1597](https://github.com/trivenico/Yuki/pull/1597) | Owner-scoped permanent conversation deletion recovered from historical #734 | Adds transactional owner-scoped deletion, active-generation and database-lease barriers, API/store tests and explicit limits. Conversation deletion is not account-wide erasure; exact-head CI is not yet visible. |

| PR | Capability recovered | Current boundary / dependency |
|---|---|---|
| [#1590](https://github.com/trivenico/Yuki/pull/1590) | Knowledge Core workspace resolution from authenticated membership | Resolves exactly one active workspace membership using a fresh SQLite connection. Workspace selection does not grant source access. Per-request source authorization, private DB lifecycle, trusted workspace roots/mount attestation and parser pinning remain required. Supersedes stale #1588 for this slice. |
| [#1591](https://github.com/trivenico/Yuki/pull/1591) | Twelve-area production release evidence gate and lazy CLI | All evidence remains `not_verified`; `production_ready=false`. The command is read-only and does not initialize providers or workers. |
| [#1592](https://github.com/trivenico/Yuki/pull/1592) | Trusted built-in skill approval dispatch correction | Low-risk trusted built-ins can follow their declared no-approval policy; high/critical or explicitly approval-required built-ins consume a fresh one-shot approval exactly once. External/non-built-in skills remain blocked pending persistent review and isolation. Supersedes stale #1588 for this slice. |
| [#1593](https://github.com/trivenico/Yuki/pull/1593) | Model-independent intelligence status, capability benchmark catalog and ASI research roadmap | Assessment/catalog only; no AGI/ASI claim, no model training, no automatic promotion or expanded authority. Supersedes stale #1589 for this slice. |
| [#1594](https://github.com/trivenico/Yuki/pull/1594) | Classified, consent-gated hybrid provider routing | Only explicitly consented, allowlisted public tasks with verified capability coverage may route to cloud. Compatibility generation remains local-only. Classification is caller-supplied, not automatic DLP; all other application call sites still need trusted classification/consent composition. Supersedes stale #1589 for this slice. |
| [#1595](https://github.com/trivenico/Yuki/pull/1595) | Consent-gated owner preference learning, API, CLI and runtime wiring | Stores bounded strategy preferences, not prompts or transcripts. Local-learning and model-training consent are separate. No training or weight update occurs. Owner learning deletion is not account-wide deletion. Supersedes stale #1589/#1389 for the recovered slices. |

### Exact-head CI snapshot

- #1594 head `106683e672b2627136bf036124c30eff49ab4735`: workflow jobs were queued or pending when checked.
- #1595 head `6c5a103cad4866db5cea0f70a972b28829f16484`: quality, cross-platform, launcher, security and consent-aware learning jobs were queued when checked.
- Earlier #1590–#1593 workflow evidence is incomplete or pending. Re-fetch current PR heads and exact-head workflow jobs before review or merge.
- Do not merge stacked PRs out of order. Keep #1590–#1595 as clean-base draft review surfaces until dependency order, exact-head CI and independent review are established.

### Historical PR recovery status and next engineering batches

The repository contains overlapping historical branches for the same capability families. Treat the PR backlog as a set of candidate changes, not as 1000+ independently shippable features. In particular:

1. **Specialist workforce:** reconcile the #1534–#1555 governance/control-plane chain with #1578, #1580–#1583 and #1551–#1554. Keep the 100 specialist profiles distinct from activated manifests and running processes. Preserve least-privilege grants, exact manifest digests, durable audit, explicit supervisor lifecycle, workload identity and lease fencing. No implicit worker startup.
2. **Knowledge Core:** build on #1590 only after workspace selection is composed into the authenticated runtime and every retrieval call performs fresh source-grant checks. Keep retrieval disabled until private storage lifecycle, trusted mount/root attestation and pinned parser verification are present.
3. **Account-wide deletion:** compose the existing conversation, OAuth credential, memory and learning erasure primitives behind one durable, idempotent deletion coordinator. Required stages include authentication/session revocation, all owner stores, key lifecycle, remote OAuth grant revocation, exports/snapshots, SQLite WAL/checkpoints, backup retention/deletion evidence, retries and operator-visible completion state. Do not expose a success response until every required stage has a durable outcome; do not call subsystem deletion primitives account deletion.
4. **Learning and evaluation:** connect consented task outcomes to reviewed offline datasets only through explicit export, minimization, provenance, retention, evaluation, candidate registry, rollback and human promotion. Preference feedback is not itself RLHF. Never perform online production weight updates.
5. **Provider routing:** migrate every provider/inference call site to trusted task classification and explicit consent; do not rely on the interactive `/ask-cloud` path as proof of repository-wide enforcement. No implicit cloud fallback.
6. **Sandbox and skills:** preserve digest-bound task approval and host evidence. Keep sandbox and external Python skill execution disabled until independent OS isolation, resource/network/filesystem policy, secret exclusion, cleanup, escape testing and deployment evidence are complete.
7. **Release acceptance:** exact-head cross-platform CI, security review, backup/restore and migration drills, fresh-install/upgrade/rollback acceptance, supply-chain artifacts and incident operations remain release blockers.

### ASI research and production boundary

ASI remains the long-term research ambition, not a shipped or certifiable feature. The measurable near-term program is improved reasoning, learning quality, owner-safe memory, processing efficiency, decision calibration, problem solving, creativity, robustness and demonstrated human benefit. Benchmarks are diagnostic evidence only; they cannot grant permissions or authorize deployment. Research must remain isolated from production authority. Prohibit unrestricted self-modification, autonomous deployment, permission escalation from benchmark scores, silent data collection and online production weight updates.

### Launcher contract

Keep `main.py` as the thin canonical dispatcher on the integration lineage. Add user-facing commands through `yuki_cli.py` and compose capabilities in application/runtime modules. Do not import every subsystem or place business logic in `main.py`. The repository default branch may lag the integration lineage; verify the target branch and its dependency ancestry before changing launcher code.


### Consolidation-first execution update — 2026-12-16

The operating rule for the next engineering cycle is to repair and integrate existing work rather than create additional parallel PRs or tracking issues. Existing draft PRs are the implementation backlog. New changes should land on the narrowest relevant existing branch, with its current head and tests rechecked first. Close or supersede duplicate stale branches only after their unique changes have been recovered and their dependencies are understood.

#### Privacy adapter follow-up

| PR | Current contribution | Required integration still outstanding |
|---|---|---|
| [#1599](https://github.com/trivenico/Yuki/pull/1599) | Fenced owner-scoped local memory erasure, including removal of the owner's consent record and per-owner OS keyring entry | Durable active-work fencing, race-safe store coordination, API orchestration, and account-wide lifecycle remain unimplemented. |
| [#1600](https://github.com/trivenico/Yuki/pull/1600) | Transactional owner-scoped local OAuth credential and connection-metadata deletion | Provider-specific remote grant revocation, token-refresh fencing, redacted outcome ledger, and coordinator integration remain unimplemented. |

These adapters are not a deletion workflow. Local credential removal must never be represented as remote OAuth revocation. Memory erasure requires a supervisor-enforced owner-work fence; the boolean argument alone is not an attestation.

#### CI failure repaired in an existing PR

PR #1591's Phase 83 unified task runtime workflow exposed a test-harness defect in tests/test_workload_credential_verifier.py: its helper used token-or-default fallback, replacing the explicitly supplied empty string with a valid token. The verifier already rejected empty input. The helper now uses an explicit None check in commit 1452aef3d3c25a1fdc3212b4322e449124bebfbe. This corrects the test and preserves the intended empty-token regression case. Recheck the new exact-head workflow before treating the failure as resolved.

#### CI evidence snapshot

- #1590: 12 sampled workflow runs completed successfully; 6 were still queued. This is partial evidence, not a complete PR pass.
- #1591: one Phase 83 matrix workflow failed because of the test-helper defect described above; the fix is now pushed, and new exact-head checks must complete.
- #1592: 18 workflow runs were queued at the latest check.
- #1593: 19 workflow runs were queued at the latest check.
- #1594: 20 queued and 2 pending at the latest check.
- #1595: re-fetch its exact current head and workflow runs; a previous lookup returned no runs and is not evidence of success.
- #1597: 19 queued and 1 pending at the latest check.
- #1598: 18 queued at the latest check.
- #1599: 18 queued and 1 pending at the latest check after its consent-erasure additions.
- #1600: 18 queued at the latest check.

No test suite is reported green based on queued or partial runs. No local test execution was performed in this environment.

#### Integration priority

1. Stabilize the clean-base PRs #1590–#1595 and #1597–#1600: resolve exact-head CI failures, complete queued workflows, review security boundaries, and consolidate duplicate historical work.
2. Reconcile the workforce/specialist dependency chain as one ordered lineage instead of creating additional forks.
3. Compose the Knowledge Core workspace resolver with authenticated request-scoped source authorization before enabling retrieval.
4. Build account-wide deletion only after every store adapter and the owner-work/session fencing contract are verified.
5. Wire preference learning, feedback and task outcomes into one consent-aware lifecycle; keep training offline and separately approved.
6. Complete production release evidence and exact-head acceptance before any production-ready claim.

Do not expand main.py. The canonical launcher remains a lazy dispatcher; feature integration belongs in yuki_cli.py, application composition and subsystem modules.


## Follow-up audit — 2026-12-17 07:34 +04:00

This refresh corrects the earlier snapshot using live PR metadata and exact-head workflow-run results. It is a targeted review of the current privacy/learning work and selected legacy dependencies, not a complete source audit of every historical PR.

### Current clean-base privacy and learning PRs

- **#1599** (`privacy/owner-memory-erasure-clean`) currently points to `57665053d7bff20ac1d263b29afc276ff0ba4505`, is open/draft and reports mergeable. The branch is exactly based on `365bdea6a0b682ae357bb361a80829db3429deb1` (62 commits ahead, zero behind). The source now includes bounded structured conflict detection, deterministic pair ordering, explicit owner-confirmed decision-record construction, lexical/optional local semantic retrieval, correction history, and owner-scoped encrypted memory erasure. These are primitives, not a complete memory product: conflict decisions are not durably persisted, and erasure still depends on a truthful caller-supplied owner-work fence. The exact-head workflow snapshot contains 19 runs: 17 queued and 2 pending; no completed result was present in this snapshot.
- **#1595** (`learning/preference-feedback-clean`) is open/draft and mergeable at `ccd4232f6f8e6089f7c9ada0d477499570d352d3`. Its sampled exact-head run list contains 27 runs: 10 success, 1 cancelled, and 16 queued. This is partial CI evidence only. Its consent-gated structured preference learning does not train model weights.
- **#1598** (`privacy/account-erasure-contract-clean`) is open/draft and mergeable at `3ebf56469216a05605f20692224d37a2f752b255`. Its exact-head snapshot contains 27 queued runs. The coordinator and seven local stages are still incomplete as an account-wide deletion product: remote/backup/export/log/replica/key and restore-time tombstone obligations remain explicitly outstanding.
- **#1597** adds owner-scoped permanent conversation deletion; **#1600** adds local owner-scoped OAuth credential and connection-registry erasure. Neither is a full account deletion workflow. Preserve their distinct boundaries and integrate through #1598 only after dependency and exact-head validation.
- **#1596** remains the documentation/reconciliation PR. This update is committed there to keep the recovery ledger current without creating another PR.

### Historical capability reconciliation

- **#1589** (native intelligence assessment) remains open/draft and currently reports non-mergeable. Do not merge or stack new work on it. Its intelligence roadmap/assessment slices were selectively recovered into **#1593**; consent-aware preference learning slices are in **#1595**. Reconcile any remaining unique code by file and behavior before closing or superseding the old branch.
- **#1593** is the current intelligence roadmap/evidence-catalog candidate. Treat benchmark scores as diagnostic evidence, not proof of AGI/ASI, and never as authority to grant tools, permissions, or autonomous deployment.
- **#1510** carries approved built-in skill composition and quarantined external skill metadata. External Python remains non-executable until independent OS isolation, resource/network/filesystem controls, revocation, and escape testing are evidenced.
- **#1498** remains a very large shared application-runtime integration parent; #1555/#1578 and #1585 descend through the specialist control-plane and approval-bound sandbox lineages. Do not cherry-pick entire old branches or merge descendants before their parents and dependency graph are reviewed.
- **#1376** remains a Knowledge Core historical candidate. Its secure source-verification and request-context work must be compared with the current #1590 workspace-resolution path and integrated only with fresh owner/workspace authorization on every retrieval.
- Closed historical **#1348** was not merged. Its authentication/OAuth/device-revocation protections have been selectively ported as recorded above; do not infer that every change from that PR is present.

### Engineering decision

Continue consolidation on existing branches. Before adding a new encrypted conflict-resolution ledger, design its schema and lifecycle together with owner namespace preflight, encryption-key ownership, atomic compare-and-swap, backup/restore, and account-erasure inventory. A sidecar file must not be introduced until every reader, writer, backup, restore, and deletion path recognizes it. No local test run is claimed here, and queued/pending/cancelled workflow runs are not passes.


## Follow-up audit — 2026-12-18 07:37 +04:00

This update records the latest review of the current privacy, skills, intelligence, and release-evidence branches. It is a targeted PR and source review, not a complete audit of every historical PR.

### Current branch and validation status

- **#1599 — owner memory erasure:** head `ebde0f59096b0f2882f9cd85b54572914bf07303`; open, draft, GitHub reports non-mergeable. Comparing `privacy/owner-memory-erasure-clean` with `integration/approval-bound-sandbox-execution-foundation` reports 316 commits ahead and 1 behind, with a diverged merge base. The latest implementation replaces the one-shot Boolean verifier with durable owner-operation admission closure, drain, and erased-tombstone ordering; it preflights symlinks, permissions, unmanaged/non-regular files and hard links before establishing the irreversible fence. Do not force-push, blindly rebase, or treat the local-memory adapter as account-wide deletion. A safe integration must reconcile the single target-side commit and inspect overlapping runtime/storage changes.
- **#1598 — account erasure:** head `7036278de166eb3c4e9936020c4cdfd2f919eade`; open and mergeable. The latest changes require a replacement-worker stop proof before a reclaimed stage can become retryable, and reject missing/malformed proof without releasing the lease. Exact-head workflows were queued/pending in the latest sampled run list; no complete green result is established. The durable stage ledger remains a lifecycle foundation, not proof that every remote/backup/export/log/replica destination is integrated.
- **#1600 — local OAuth erasure adapters:** closed, unmerged, explicitly superseded by #1598. Its transactional local vault/connection deletion methods and trigger-based rollback tests are not to be merged independently: #1598 is the intended integration path because it adds request-bound erasure state, owner-work fencing, provider-revocation receipts and ordering. The empty-token test-helper correction was already carried forward. No unique #1600 change is currently identified as requiring a separate PR.
- **#1592 — trusted built-in skill dispatch:** head `5513d8a39c0ab77750e02d34299b3e175b422207`; open and mergeable. Sampled exact-head workflows include completed successes for workflow-engine safety, event inbox, execution-evidence staging, authentication, specialist activation, dependency audit, skill-proposal safety, workflow storage, hosted specialist control plane, specialist catalog, and consent-aware learning. Other integration and quality-gate jobs remain queued, so this is partial CI evidence only. The promotion gate verifies digests and reviewer separation but deliberately does not register, import, activate, or execute proposed artifacts. External Python skill execution remains subject to independent OS isolation and runtime policy.
- **#1593 — intelligence and ASI research:** head `61d7331661984041d3ee9fe20ee5f5c80ab8f88f`; open and mergeable. The quality workflow now shards the unit suite into fresh processes across supported OS runners to reduce the previously observed exit-137 memory pressure. It also retains installed-CLI coverage across Python 3.10–3.12 and a desktop Qt smoke job. Latest sampled jobs were queued/pending; the sharding strategy is not a test pass until all shards and matrices complete. ASI remains a research ambition, not a shipped capability.
- **#1591 — production release evidence:** head `1452aef3d3c25a1fdc3212b4322e449124bebfbe`; open, draft, mergeable. The CLI release inventory is intentionally read-only and reports all 12 areas as `not_verified`, `production_ready=false`, and blocked. It is not a cryptographic attestation or deployment gate. Keep it as an honest release checklist; do not turn configuration presence or partial CI into accepted evidence.

### Integration decisions

1. Resolve #1599's branch divergence using an explicit, reviewed integration strategy. Never force-push or rewrite the branch history as a shortcut.
2. Continue account-wide deletion work through #1598; treat #1597 conversation deletion and #1600 OAuth adapters as subordinate storage stages with owner fencing, remote-revocation receipts, and retry-safe outcomes.
3. Finish exact-head CI and authorization review for #1592 before treating skill dispatch as accepted. Keep proposed/external code non-executable until a separately reviewed sandbox is available.
4. Require every #1593 shard and supported-platform job to complete successfully before using the workflow as release evidence.
5. Keep #1591 blocked until independent operational evidence is recorded for every release requirement.

No local test execution, merge, deployment, or production-readiness claim is made in this update.


### Follow-up — trusted skill promotion receipt hardening (2026-12-18)

- **#1592** now computes `verification_sha256` over canonical JSON binding the owner, proposal, author, independent reviewer, skill name/version, artifact digest, base-manifest digest, and evidence kind/digest pairs. The prior fingerprint omitted several review-context fields and therefore was not a complete proposal-context receipt.
- Added a regression assertion for the complete canonical payload. The gate remains non-activating: it does not register, import, execute, or activate the proposal.
- Latest head: `eecfb2ae577c08389fd7f7ac9ba995aac117bb26`. The branch currently compares as 82 commits ahead and 2 behind its target. GitHub reports mergeable at the latest metadata refresh, but the diverged history must be reconciled deliberately before merge. Exact-head workflow results have not appeared yet; no local tests were run.


### Follow-up — immutable artifact crash durability (2026-12-18)

- **#1592**: hardened `ImmutableSkillArtifactStore` so POSIX directory entries are fsynced after shard creation and after artifact staging. The artifact parent is synced on both newly-created and already-present paths, allowing a retry to repair an interrupted prior sync. Added a POSIX-only regression test for the two sync boundaries; Windows deliberately no-ops because directory fsync is not implemented there.
- Latest head: `612eab3d7d297c0eda30ecbac1d5dce1e7ce62fb`. No exact-head workflow runs were returned at the time of audit. GitHub reports the PR non-mergeable on the latest metadata read; inspect branch divergence and merge-base before any integration attempt. No local tests were run.
- Scope note: this improves local filesystem crash durability; it does not provide replicated storage, backup durability, or production deployment evidence.


#### CI refresh — latest artifact-store head

For `612eab3d7d297c0eda30ecbac1d5dce1e7ce62fb`, the push-triggered workflow list is now visible: authentication regressions, dependency audit, execution-evidence staging, inference encryption, skill-proposal safety, workflow-engine safety are queued; Yuki quality gates and durable workflow store tests are pending. None is yet a success. Branch compare remains diverged (85 commits ahead, 2 behind) even though the PR metadata currently reports mergeable; do not treat that metadata as a clean linear history or merge approval.


### Follow-up — learning owner-namespace symlink boundary (2026-12-18)

- **#1595**: reviewed the consented learning storage path. `ensure_private_directory()` resolves its argument before creating it, so checking only the final owner directory did not detect an intermediate `owners/` symlink redirected outside the private learning root.
- Hardened `OwnerLearningService._owner_namespace()` to reject the intermediate symlink before resolution, verify the resolved parent is exactly the configured learning root, set owner-only permissions, and verify the final owner directory remains directly beneath the checked parent.
- Added a regression test that redirects `owners/` to an external directory and confirms a learning write fails closed without creating data there.
- Commits: `6ae70fcc7b99b50c52d760b1c9d9cade1927e17b`, `d7eb19413c556bd196c5fd230c423b560da675f9`. PR #1595 currently reports mergeable. Exact-head CI jobs are queued, not passed. No local tests were run.
- Scope: this closes a path-resolution boundary in the local learning adapter; it is not a substitute for OS-level isolation or account-wide erasure.


### Follow-up — specialist worker lease renewal (2026-12-18)

- **Default branch `main`**: fixed a long-running specialist execution gap. The worker previously claimed a task with a 60-second lease but did not renew it while a provider/handler was running; a valid long request could outlive the lease and fail completion or be recovered as interrupted.
- `SpecialistTaskWorker` now accepts bounded lease settings (2–3600 seconds) and a renewal interval strictly below half the lease. A dedicated daemon heartbeat renews through `TaskRuntime.renew_lease`, preserving authorization and compare-and-swap version checks. Parallel worker instances inherit the same bounded configuration.
- Heartbeat shutdown now occurs before the final state read. This closes the cancellation race where a cancellation could land after the worker's state check but before its completion compare-and-swap. The worker re-reads the task after stopping renewal and returns a cancelled task without attempting late completion.
- Added a long-handler regression test using a one-second lease and periodic renewals, plus configuration-bound tests. Updated worker-supervisor test authorization to include the explicit `task:lease:renew` capability.
- Commits on `main`: `080571bfaf5f0729a474a488bfe0f28e2f449c05`, `1c41011f144f247100d1a7a22907a487c7bbce8e`, `c95c1a7aff48a2083440dd72c050a78c7012e229`, `fd390f5af82e8f00b5f7e3376af8b6874b2729ca`.
- No workflow runs were returned for the final head at the time of this update. An earlier push produced workflow entries that were all cancelled. No local tests were run; validation remains outstanding.
- Scope: this renews the task lease while the synchronous handler is active. It does not make a blocked provider call interruptible; cancellation is observed when the handler returns, and external worker-process termination remains a supervisor responsibility.


- Final cancellation-race follow-up: if cancellation wins the completion compare-and-swap after the worker's final state read, the exception path now reloads state and returns the cancelled record rather than surfacing an expected race as a worker failure. Commit: `ad5dd567615396c5f6ca880ec19eabc84d40a718`.


### Follow-up — worker lease regression and stale-worker fencing (2026-12-18)

- Corrected the specialist long-handler regression fixture to use the worker's supported minimum lease of 2 seconds and a 0.3-second renewal interval; the simulated handler runs 2.2 seconds. Commit on `main`: `19b07c51cd91634d7eb3d7e6bc18f211056c9916`.
- Added a runtime regression proving that once the supervisor recovers an expired lease, the previous worker cannot renew it. This validates that recovery's state/version transition fences the stale worker. Commit on `main`: `10b66db21cf4037420bc74b07ddbfcc06b38582b`.
- Main-head workflows for `10b66db` were queued/pending at review time; no successful result was available. No local tests were run.

### Follow-up — malformed account-erasure adapter receipt (PR #1598)

- `AccountErasureCoordinator.run_session_revocation_stage` previously assumed the authentication adapter always returned a dictionary. A malformed response such as `None` raised outside the adapter exception boundary, leaving the stage's worker lease running until expiry.
- The adapter response is now type-checked inside the guarded boundary. Malformed receipts follow the same bounded failure path as adapter exceptions: the stage is marked failed with `auth_adapter_error`, lease ownership is cleared, and the safe type error is re-raised for operator visibility.
- Added a regression asserting a `None` receipt cannot strand the stage lease and is retryable.
- PR #1598 head: `8f48bc0005196841e38bfc4bbe4006d083370f64`; PR remains open and currently reports mergeable. No PR workflow runs were returned for this head, and no local tests were run.

## Repository reconciliation — 2026-12-18

This update records a fresh metadata and changed-file inventory of the current open-PR chain. It is an integration map, not a claim that every PR has been code-reviewed, tested, merged, or deployed.

### Current security and intelligence work

| PR | Capability | Current state / next action |
|---|---|---|
| #1599 | Durable owner-memory erasure fence and security bootstrap | Open; exact head `3bd682f`; GitHub reports not mergeable. Owner-memory workflow and related checks were queued at the latest inspection. Resolve branch divergence before merge; retain the preflight/fence/drain/tombstone ordering. |
| #1598 | Account-erasure ledger, finite-cycle supervisor, worker-fence receipts | Open; exact head `bce43a7`; mergeable metadata true. Exact-head workflows were pending/queued. Production signed receipt issuer, trusted verifier/replay store, process termination adapter, provider/cloud deletion transports and restore-time tombstone replay remain unimplemented. |
| #1597 | Owner-scoped permanent conversation deletion | Open; mergeable metadata true. Re-review API/store lifecycle race and verify exact-head CI before integration. |
| #1595 | Consent-gated preference and outcome learning | Open; mergeable metadata true. Structured preference/retrieval adaptation only; not foundation-model weight training. |
| #1594 | Classified hybrid cloud routing and PostgreSQL consent grants | Open; mergeable metadata true. PostgreSQL integration requires a disposable configured test database; do not infer it passed when skipped or unconfigured. |
| #1593 | Model-independent intelligence assessment and ASI research catalog | Open; mergeable metadata true. CI was changed to bounded test shards after runner exit 137; inspect all shard/platform results before treating the suite as green. |
| #1592 | Trusted built-in skill approval dispatch and immutable artifact receipts | Open; mergeable metadata true. Keep approval digest-bound and verify exact-head CI. |
| #1591 | Conservative production release evidence gate | Open draft; reports readiness conservatively. It is a blocker inventory, not a production attestation. |
| #1590 | Knowledge Core unique active workspace resolution | Open; mergeable metadata true. Preferred current-base workspace-resolution candidate; requires integration into the active runtime with explicit host workspace selection and authorization. |
| #1589 | Intelligence status, learning lifecycle, provider/model artifact verification and roadmap | Open; mergeability false; broad overlapping 60+ file change set. Do not merge wholesale. Selectively port unique code after comparing against #1590, #1595, #1594 and the #1585 integration base. |

### Existing runtime capability chain to preserve

The recent open-PR inventory also confirms that the following work is present in the repository backlog and must be reconciled bottom-up rather than recreated:

- #1585 is the approval-bound sandbox execution foundation, stacked on #1584/#1583. It carries canonical launcher, API/runtime, authorization, workflow, evidence staging, specialist workers, local Brain, provider, learning, and production-security components. It is a broad integration branch, not a release by itself.
- #1584 adds digest-bound sandbox evidence, nonce/replay protection, Linux host diagnostics, and specialist manifest governance UI.
- #1583 activates approved specialists in local Brain worker execution.
- #1582 and #1569 provide the authenticated owner-scoped durable event inbox API and hosted runtime integration.
- #1581 and #1579 add bounded agent results, allowlisted orchestration, and provider-health integration; keep manifest grants authoritative.
- #1580 adds desktop execution over the shared task runtime; verify desktop/CLI/API lifecycle parity and owner scoping before enabling.
- #1578/#1573 add provider-specific live probes and outcome attribution to the local Brain runtime.
- #1577 adds canonical launcher/hosted/local Brain composition and a dependency-free CPU similarity reference backend. Similarity alone is not semantic retrieval; do not enable it without persisted embeddings, strict owner/workspace candidate filtering, provenance and held-out retrieval benchmarks.
- #1575/#1571 recover the desktop specialist catalog and registration of 100 specialist profiles. These profiles are bounded routing definitions, not 100 independent trained models or always-running agents.
- #1574/#1551 recover manifest-authorized specialist read tools; #1552/#1553 recover correlated durable audit and authenticated audit/reliability operations; #1554/#1558 recover audit and manifest governance consoles.
- #1555 is the hosted specialist control-plane integration ancestor. #1541–#1550 contain the specialist tool audit, worker fleet operations, manifest governance and activation chain. Resolve parent dependencies first; do not merge child branches independently.
- #1588 is an older Knowledge Core workspace candidate and is superseded as the preferred base by #1590. Compare unique security fixes only; do not merge the older branch wholesale.

### Integration and release rules

1. Build a dependency DAG from actual PR base/head ancestry and file overlap. Merge or port bottom-up; do not treat a PR's `mergeable` metadata as proof of green CI or correct runtime composition.
2. Before changing a PR branch, read its exact head SHA, changed files, parent/base and current workflow results. Avoid force pushes and blind rebases on diverged branches.
3. Reuse existing modules and tests. When two PRs edit the same runtime, authorization, worker or schema path, compare behavior and tests before selecting one implementation.
4. Run exact-head CI for every pushed change. Pending/queued jobs are not passes; skipped database integration is not a pass; local test execution must not be claimed unless it actually occurred.
5. Keep optional CUDA C++, Triton, Rust, JAX, C++, Mojo/MAX and TypeScript backends behind explicit capability detection and stable Python interfaces. Add a backend only when there is a measured workload, parity tests, packaging support and a fallback. Do not add empty language folders or claim acceleration without benchmark evidence.
6. Daily conversations can improve consented memory, retrieval ranking, user preference models, planning heuristics and task-success policies without retraining foundation-model weights. This does not turn a fixed model into AGI or ASI. Any model fine-tuning or autonomous research remains isolated, evaluated, reversible and human-authorized.
7. Production release remains blocked until fresh-install and upgrade tests, exact-head CI, cross-platform runtime checks, secret/identity controls, backup/restore and deletion drills, provider failure handling, operational monitoring, and deployment acceptance evidence are complete.


### PR #1598 supervisor retry-safety follow-up

The account-erasure supervisor received a focused lifecycle hardening update on 2026-12-18:

- Newly created `accepted` requests are dispatchable.
- Persisted `partially_blocked` requests are recognized so the worker can surface the blocking stage instead of rejecting the parent request.
- Failed requests are reported and skipped by default. Retry dispatch requires the explicit `retry_failed_requests=True` host setting; deployment composition must still enforce bounded backoff, operator review where appropriate, and a retry budget.
- Regression coverage was added for accepted dispatch, persisted blocked state, default no-retry behavior, explicit retry, and literal-boolean configuration validation.
- Latest PR #1598 head at this update: `1adcde32eec57cd658eefcc8c4337456675fb6e5`. The account-erasure workflow and shared quality/security workflows were queued at exact-head inspection. Queued is not passed; no local test run is claimed.
- PR #1598 remains open and GitHub reports mergeable=true. Its target branch is still the broad approval-bound sandbox integration branch; do not infer the integration branch is ready for release.


### PR #1599 filesystem erasure race — unresolved merge blocker

A source review of `OwnerMemoryService.delete_owner` confirms that it preflights namespace children by path before the durable owner fence, then later rechecks and unlinks those children by path after key destruction. The namespace and child entries can change between those operations if another local process with write access to the same owner namespace races the erasure. The post-fence `lstat` checks reduce risk but do not make the check-and-unlink sequence atomic or bind deletion to the exact directory inode inspected during preflight.

Do not describe this as fixed or treat the branch as production-ready. Before enabling erasure, implement and test descriptor-relative namespace handling on supported POSIX hosts (open the owner root and namespace with no-follow directory flags, retain descriptors across preflight/fence/deletion, validate device/inode identity, inspect and unlink children relative to the held namespace descriptor, and fail closed on unexpected entries). Define an explicit Windows implementation and test its reparse-point behavior; if the platform cannot provide equivalent guarantees, disable this destructive path there until a reviewed platform-specific adapter exists. Account for same-UID concurrent mutation in the threat model: directory permissions alone do not isolate mutually untrusted processes running as the same OS identity. Keep the durable owner-operation fence; filesystem descriptor safety complements rather than replaces it.



### Follow-up — Knowledge Core principal-kind isolation (2026-12-18)

- **PR #1590**: review found that the unique-workspace resolver accepted any canonical `Principal` using only `principal_id`. A workload or service principal with an identifier colliding with a human `user_id` could therefore resolve a human workspace. The resolver now accepts canonical principals only when `kind == "human"`; workload and service principals fail closed. Legacy authenticated session objects with `user_id` retain the compatibility path.
- Added regression assertions for both non-human principal kinds. Commits: `48d94d2dcc71839243b8f4d086d41fe4447ca557` and `5dab84232c09ad5201136d8b214e278001d29c50`.
- Exact-head push workflows for `5dab84232c09ad5201136d8b214e278001d29c50` are pending: Yuki quality gates, durable workflow store, execution-evidence staging, dependency audit, authentication regressions, workflow-engine safety and inference encryption. No success result was available at this inspection; no local tests were run.
- PR #1590 currently reports `mergeable=false` while the new head is being evaluated. Do not merge until GitHub reports a clean merge state, exact-head checks complete, and independent review is recorded.


### Follow-up — account-erasure receipt numeric type validation (2026-12-18)

- **PR #1598**: the session-revocation adapter accepted `remaining_unrevoked_sessions == 0` using Python equality. That also accepts `False` and `0.0`, neither of which is an integer count receipt. The coordinator now requires `type(value) is int` and the value to equal zero before completing the stage.
- Added regression coverage for boolean false and floating-point zero; both receipts must block the stage as unverified. Test fixture uses a distinct idempotency key for its second request.
- Commits: `748302a1e874d08d5f4ab3228a5e88e7f5388569`, `0f1925025df8705a537f1549d93c3a8e437e8081`, and fixture correction `062fdcf6c46adef39b3cef5ec2a2356bd7309920`.
- GitHub currently reports PR #1598 non-mergeable after the new commits; no exact-head workflow runs were returned for `062fdcf6c46adef39b3cef5ec2a2356bd7309920`. No local tests were run. Resolve branch mergeability and wait for exact-head CI before integration.


### CI reconciliation update — 2026-12-18 (latest inspection)

- PR #1593 workflow run `50216688292` ("Durable workflow store tests") failed in a pull-request merge ref at `4a719558a588b8859926a8ce8b09bea84cde3673`. The traceback shows `tests/test_workflow_store.py::test_expired_lease_cannot_be_renewed` wrapping `self.store._connect()` with `contextlib.closing`, then attempting `.execute()` on the returned `_GeneratorContextManager`. The workflow-store implementation defines `_connect` as a context manager that yields the SQLite connection.
- The current PR #1593 branch-head file fetched from `intelligence/evidence-catalog-clean` instead uses `with self.store._connect() as db:`, which is the correct context-manager contract. The failed merge-ref snapshot therefore does not match the current branch-head file content. Do not blindly reapply the same test fix or claim the failed run validates the current branch head; obtain a fresh workflow run against the current head/merge ref and inspect its fetched source before deciding whether a source change is needed.
- Other PR #1593 checks at the inspected head include successes (workflow-engine safety, dependency audit, authentication/login regressions, execution-evidence staging, and engineering workflow), but the durable workflow store failure remains unresolved at the check-set level until a fresh run passes. Several other checks remain queued or pending.
- Current metadata refresh: PR #1598 head `062fdcf6c46adef39b3cef5ec2a2356bd7309920` reports mergeable=true; PR #1590 head `5dab84232c09ad5201136d8b214e278001d29c50` reports mergeable=true. Their exact-head workflows remain pending/queued; neither is validated for merge. PR #1599 remains non-mergeable and blocked by the filesystem race described above.
- No local test execution is claimed. CI evidence is limited to the specific workflow runs and snapshots noted here.


### Follow-up — workflow-store test isolation (2026-12-18)

- Repeated failures across PR #1593's durable workflow store, unified task runtime, agent coordinator, built-in authentication and supervised-worker workflows all trace to the same expired-lease fixture calling `.execute()` on the context-manager returned by `WorkflowRunStore._connect()`. The merge-ref snapshot in those logs still contains the older `closing(self.store._connect())` expression.
- To make the fixture independent of that private connection context-manager contract, PR #1593 now opens a dedicated `sqlite3.connect(self.store.database_path)`, performs the expiry update inside the connection transaction context, and closes it in `finally`.
- Fix commit: `92cf5ee5a17913202460ae06d17cd6bb2f469bc1`. This is a new change and has not yet been validated by CI. Wait for exact-head checks before treating the regression as resolved.


### Follow-up — classified cloud-consent syntax regression and CI repair (2026-12-18)

- **PR #1594**: the quality-gates run `50216902230` failed during `python -m compileall -q .` on Windows, macOS and Ubuntu. The compiler identified an unmatched `)` at `core/cloud_consent_store.py:507`; the unit-test steps were skipped after compilation failed. The failure was not a PostgreSQL integration failure.
- Source inspection found a malformed duplicated tail after `CloudConsentGrantService.revoke`, including a stray `),`, a partial duplicated PostgreSQL DDL fragment, and duplicate store/policy/service definitions. Removed only that malformed tail, preserving the earlier complete `PostgresCloudConsentStore` implementation and the single policy/grant-service definitions.
- Fix commit: `8bf36ee92955587faee9e7921f502d4289e91856`. Post-edit inspection confirms the malformed fragment is absent and each of the two service classes appears once. This is source inspection, not a local compile/test claim.
- Fresh exact-head pull-request workflows were created for the fix, including run `50237537550` (Yuki quality gates) and a broad set of integration/security checks; at the latest refresh they were queued. No post-fix CI pass is yet confirmed. PR #1594 currently reports `mergeable=false` and remains draft; do not merge until conflict state, exact-head checks, PostgreSQL integration evidence and review are resolved.


### Follow-up — exact-head refresh and bounded account-erasure retries (2026-12-18 10:09 +04:00)

This section supersedes earlier head/status snapshots above where they differ. It records live metadata and workflow states, not a merge or release approval.

- **PR #1598** is now at `e7c6243d334cdb4b6faf85d36061231d21df7201` on `privacy/account-erasure-contract-clean`; GitHub reports open and mergeable. The worker now enforces `MAX_STAGE_ATTEMPTS = 3` for failed stages, rejects invalid attempt counts (including booleans), and returns a non-dispatched `retry_budget_exhausted` result at the ceiling. Regression tests cover the ceiling and malformed counts. Commits: `17456bb9aa443b5ea788a5dbd2b476d3ff3bacdc` and `e7c6243d334cdb4b6faf85d36061231d21df7201`. Exact-head push workflows 50237133166, 50237133147 and 50237133167 were pending; 50237133144, 50237133129, 50237133172, 50237133120 and 50237133137 were queued. No passing result is established. The production signer/verifier, trusted replay-resistant receipt store, process termination adapter, provider/cloud deletion transports, restore-time tombstone replay and signed completion evidence remain blockers.
- **PR #1593** remains at `92cf5ee5a17913202460ae06d17cd6bb2f469bc1`; GitHub reports open and non-mergeable. The isolated expired-lease test-fixture update is pushed, but all six exact-head push workflows observed in this refresh remain queued. The earlier failed merge-ref run must not be represented as a failure of the new head, and the new head must not be represented as green.
- **PR #1594** is now at `8bf36ee92955587faee9e7921f502d4289e91856`; GitHub reports open and mergeable. The malformed duplicate source tail was removed, but all seven exact-head push workflows observed in this refresh remain queued. The opt-in PostgreSQL tests require a disposable `YUKI_TEST_POSTGRES_URL`; no database-backed pass is established.
- **PR #1590** remains at `5dab84232c09ad5201136d8b214e278001d29c50`; GitHub reports open and mergeable. Its seven exact-head push workflows are pending, not green.
- **PR #1599** remains at `3bd682f9d91f5c2f36b9d72b7ac9a69c3652dd53`; GitHub reports open and non-mergeable. The path-based owner-memory deletion TOCTOU finding remains unresolved. Descriptor-relative operations alone do not settle malicious same-UID mutation; the threat model and platform-specific Windows reparse-point behavior must be explicit.
- This refresh was performed through GitHub metadata/source inspection. No local tests, database integration tests, merge, deployment, or production acceptance were performed. Keep the release gate closed.


## External architecture review — PraisonAI and Girru (2026-12-18)

### Scope and evidence

Reviewed public repository metadata, README/architecture/feature documentation, security policy and license files:
- PraisonAI: https://github.com/MervinPraison/PraisonAI (default branch main; MIT license).
- Girru: https://github.com/Dpro-at/Girru (GitHub metadata reports default branch develop; MIT license; feature and storage documentation read from develop).

This is an architecture/documentation review, not a complete source-code audit, benchmark reproduction, or dependency/license audit. Feature claims and benchmark figures are attributed to project documentation and have not been independently reproduced. Girru's feature catalog describes status against main although GitHub reports develop as its default branch; verify source at a pinned commit before adopting any feature claim.

### PraisonAI — patterns worth adapting

1. Explicit agent stack: prompt, context, harness, loop, graph and managed execution. Yuki should keep prompt construction, retrieval, tool policy, bounded iteration, orchestration and execution placement as separate contracts.
2. Bounded execution: iteration, time and spend ceilings; explicit stop reasons; repeated-tool-call and A-B oscillation detection. Enforce these in Yuki's existing TaskRuntime/Brain path, not an unrestricted autonomous loop.
3. Graph orchestration: typed route, parallel fan-out/join, repeat-with-limit, conditional and handoff nodes. Reconcile with existing specialist profiles and workflow runtime; do not add a second orchestration engine.
4. Managed execution distinction: model reasoning location differs from tool execution location. Extend Yuki's OCI + Windows architecture with typed placement such as cloud, named_device or approved_sandbox, bound to data classification. Never treat a local subprocess or command filter as isolation.
5. Evaluation-gated model handover: evaluate a candidate local model on held-out task cases, route only eligible task classes after thresholds pass, automatically revert on regression, and retain evidence. This improves routing without online weight training.
6. Protocol/package boundaries: keep lightweight core contracts separate from optional browser, MCP, sandbox, deployment, bot/channel and model-training adapters; lazy-load optional dependencies and enforce dependency direction in CI.
7. Operational evidence: structured run events, checkpoint/replay, failure classification and deterministic retry policy. Replay must be idempotent and must not repeat external side effects without fresh authorization/idempotency keys.
8. Security lesson: PraisonAI's own security policy distinguishes guardrails from isolation. Restricted builtins, import filters, subprocesses and string-based shell filters do not contain hostile code. Keep untrusted/model-written code in a genuinely isolated backend and fail closed if unavailable.

### Girru — patterns worth adapting

1. Single owner per datum: one authoritative owner per field; files are projections or reviewed inputs; IDs are references, never permissions; stale writes fail with version/CAS checks. This complements Yuki's owner-scoped event/task architecture.
2. Layered scoped memory: separate working, experiential and factual memory; organize by owner/project/task/person; support pinned facts, time validity, replacement history and provenance while preserving Yuki's local-only/cloud classification and consent boundaries.
3. Memory as evidence: retain exact source/memory IDs, versions, timestamps, trust class and retrieval rationale for each answer. Add an explainable retrieval trace to Knowledge Core rather than unsupported confidence scores.
4. Hybrid retrieval and temporal recall: combine lexical ranking with persisted embeddings, query-context resolution, multilingual tokenization, reranking and explicit current-vs-historical semantics. Keep Yuki's CPU cosine reference backend disabled until persisted embeddings, owner/workspace filtering, provenance and held-out recall benchmarks exist.
5. Human-governed learning: proposal inbox, conflict detection, versioned edits, review/restore, and routine-vs-sensitive approval tiers. Integrate with Yuki's consent-aware learning ledger; never turn conversation feedback into automatic model-weight training.
6. Cross-tool handoffs: structured done/remaining/next/blockers/files_touched/open_questions notes let Windows, OCI workers, CLI and specialists resume tasks without copying entire transcripts. Bind handoffs to owner/task scope, source version and untrusted-content labels.
7. Coding-tool memory: one canonical project brief plus MCP/editor adapters is useful only when each session is bound to an authenticated project and grants; a filesystem path or memory ID must never grant authority.
8. Memory health and self-tests: read-only scheduled retrieval, backup and consistency checks can detect drift without mutating data. Repair/deletion remains explicitly approved.
9. Declarative team/setup manifests: make specialist teams, tools and schedules installable/reviewable. Treat manifests as untrusted; verify digests/signatures, permissions, provenance and compatibility before activation.

### Yuki implementation map

| Priority | Implementation | Existing lineage | Acceptance evidence |
|---|---|---|---|
| P0 | Run budget, deadline, iteration ceiling, stop reason and doom-loop detector | #1585 runtime + #1593 intelligence | Deterministic repeated-call, A-B oscillation, budget/time, cancellation tests; no repeated side effects |
| P0 | Canonical owner/version/provenance memory contract and retrieval trace | #1590 + #1595 + #1376 lineage | Cross-owner/workspace denial, stale-write rejection, source citations and temporal replacement tests |
| P0 | Structured task handoff across cloud/device/specialist workers | #1580 + #1582/#1585 | Schema round-trip, owner/task binding and offline device queue tests |
| P0 | Explicit execution placement and isolation capability contract | #1585 + #1537 | Classification tests; no fallback from unavailable device/sandbox; host subprocess never marked isolated |
| P1 | Typed workflow graph nodes: route/parallel/join/repeat/condition/handoff | #1555–#1585 chain | Bounded fan-out, deterministic joins, idempotent retries and checkpoint recovery |
| P1 | Evaluation-gated local-model routing and rollback | #1577 + provider health lineage | Held-out task set, per-class thresholds, regression rollback and audit record |
| P1 | Versioned agent/team setup manifests and safe promotion | #1592 + specialist manifest governance | Digest/signature verification, explicit grants, review, revocation and rollback |
| P2 | Read-only memory doctor and scheduled retrieval self-test | #1595 + #1590 | No writes in health mode; reproducible recall/latency/leakage reports |
| P2 | Cross-tool memory/handoff adapters (MCP/CLI/editor) | #1585 + #1590 | Authenticated project binding, audit, CAS writes and scope enforcement |

### Licensing and reuse decision

Both repositories publish MIT licenses. MIT permits use, copying, modification, distribution and sublicensing subject to retaining copyright and permission notices in copies or substantial portions. This does not automatically license every dependency, model, asset, logo, dataset or bundled third-party component.

Before copying implementation code into Yuki: pin the upstream commit and file paths; confirm file-level license/header coverage; inspect dependencies and asset licenses independently; preserve copyright and MIT permission notices in copied files or a third-party notices file; record provenance in Yuki's license inventory and SBOM; and adapt/test the code against Yuki's security model.

No source code was copied from either repository in this review. Recommendation: port architectural patterns into Yuki's existing runtime and selectively transplant small, license-cleared components only after source-level review. Do not import a second memory store, orchestration framework, agent registry or desktop runtime.

### Immediate next batch

1. Implement a dependency-free execution-budget/loop-guard contract in the canonical TaskRuntime/Brain path, with deterministic tests and explicit stop reasons.
2. Define a versioned structured handoff schema and adapt existing worker boundaries.
3. Add retrieval provenance and temporal metadata to Knowledge Core design/tests before enabling embeddings.
4. Mark capabilities implemented only after exact-head CI and cross-surface tests pass.

This review does not change production readiness. Yuki remains not production-ready until exact-head CI, isolation, privacy/deletion, backup/restore, deployment and fresh-install acceptance gates are satisfied.


### Implementation follow-up — agent loop guard (2026-12-18)

- On PR #1585 branch `integration/approval-bound-sandbox-execution-foundation`, added a deterministic guard in `core/agent_execution_loop.py` for repeated canonical tool-call signatures and A-B-A-B tool-call oscillation. Signatures use tool name plus canonical arguments, not provider-generated call IDs.
- When a loop is detected, the loop stops before dispatching the offending proposal and returns status `loop_detected`; the audit callback receives `agent.stopped` with `reason=loop_detected` and a bounded `loop_kind`.
- Added tests in `tests/test_agent_execution_loop.py` for repeated calls, alternating calls, invalid repeat limits, and within-batch duplicate detection.
- Commits: `4d49296e1c16b8f73b4e268c155ecdce331eca86`, `a68a28a5704a71cb7b12b4c0d88a10d48ea96c54`, `2e5ac0ac756ac6b385ddc2fa77d9f29ffb5c50bb`.
- PR #1585 was updated with a review comment. GitHub reports the branch open and currently non-mergeable; exact-head workflow lookup returned no runs for the push event at this check, so CI status is unverified. No local tests were run.
- Limitation: this is syntactic loop detection, not semantic no-progress detection. Different arguments can still represent a no-progress loop; evaluator/goal-state checks remain future work. This guard does not authorize tools or replace the existing guarded dispatch boundary.


### Implementation follow-up — versioned task handoff (2026-12-18)

- On PR #1585 branch `integration/approval-bound-sandbox-execution-foundation`, added immutable `TaskHandoff` schema version 1 in `automation/task_runtime.py`.
- Handoff fields are bounded and validated: target worker, objective, one of the four explicit data scopes, bounded unique context references and constraints, and a timezone-aware future expiry. Payloads normalize expiry to UTC.
- Added `TaskRuntime.record_handoff`, which requires the dedicated `task:handoff` authorization, an owner-scoped running task, current lease generation, worker lease ownership, compare-and-swap task version, and the configured workload delegation fence when enabled. The handoff is appended as a durable `task.handoff` event; it does not execute or automatically route work to the target worker.
- Added regression tests for persistence/schema fields, invalid scopes/expiry/version, stale lease generation and denied handoff permission.
- Commits: `31ee14a6cd3b3bd57aeffccf9695964d8937e1bf` (runtime), `7064418b2e2550b57eff230ac32e08f43e7b775a` (tests), `9aa378bde83c5f9d4cb0471825a15568f4e3d42e` (validation correction).
- Exact-head workflow lookup at `9aa378bde83c5f9d4cb0471825a15568f4e3d42e` returned no pull-request runs. No local tests were run; behavior remains unverified by CI.
- Remaining integration work: a trusted dispatcher must resolve the target worker against approved manifests and device/capability policy, enforce scope and expiry at consumption time, and prevent duplicate handoff consumption. This event schema alone does not constitute worker-to-worker execution or device routing.


### Implementation follow-up — approved one-time handoff acceptance (2026-12-18)

- Extended PR #1585 task runtime with `TaskRuntime.accept_handoff`. Acceptance requires separate `task:handoff:accept` authorization, an owner-scoped running task, current worker lease generation, the exact persisted handoff event, an unexpired schema-v1 payload, and a currently active approved specialist binding from `AgentActivationRegistry`.
- Added `task.handoff.accepted` event and a durable `task_handoff_acceptances` uniqueness fence keyed by task and handoff sequence. The acceptance record is committed in the same SQLite transaction as the event/version update, so concurrent attempts cannot both win.
- Added tests for active approved target acceptance, replay rejection, and fail-closed behavior for missing/inactive targets.
- Commits: `1725f71944dc0df5ea1978ded3edc469bb34e82c` (runtime), `832f13b029641a46bfd60ae600941452d9a15111` (store), `33d98a1e0d59ff0d57a5953610d9e5dcc8a990e9` (tests).
- Exact-head push workflows at `33d98a1e0d59ff0d57a5953610d9e5dcc8a990e9` are pending/queued; no pass is confirmed and no local tests were run.
- Important boundary: acceptance resolves the active manifest before writing the task-journal fence, but the activation registry and workflow journal are separate SQLite stores. A concurrent manifest deactivation can race that resolution; this is not a cross-store atomic authorization transaction. The returned handler binding is a trusted host callback, not an automatic invocation. Scope/device enforcement, cross-store revocation fencing, and crash/recovery semantics remain required before enabling autonomous dispatch.


### Implementation follow-up — indexed handoff acceptance fence (2026-12-18)

- On PR #1585, replaced the linear scan of every prior `task.handoff.accepted` event with a dedicated SQLite `task_handoff_acceptances` table keyed by `(task_id, handoff_sequence)`.
- The uniqueness row is inserted inside the same `BEGIN IMMEDIATE` transaction as the task version update and accepted event append. Duplicate insertion is translated to `WorkflowConflict`; transaction rollback prevents a fence row without its corresponding accepted event.
- Store initialization backfills the table from previously persisted accepted events, so opening an existing journal upgrades the fence without discarding event history.
- Added a regression assertion that acceptance persists the indexed fence row.
- Commits: `02f2fee427ed2700cdbe91c57189e6fc34c83c8b` (store schema and atomic fence), `de6b255752e90c5637fd5dee2786e2da6ea32e27` (regression assertion).
- This makes duplicate acceptance detection indexed and transactionally serialized within the task journal. It does not solve cross-store activation-registry revocation races, device/cloud data-scope enforcement, or the crash window between acceptance and actual handler dispatch. The handler binding remains a callback and is not invoked by acceptance.
- Exact-head CI must be checked after the final commit; no local tests were run. Do not describe this as end-to-end worker dispatch or production-ready authorization.


### Implementation follow-up — fail-closed handoff placement gate (2026-12-18)

- PR #1585 now accepts an injected trusted `handoff_placement_verifier(owner_id, task_id, handoff_payload)` in `TaskRuntime`.
- `accept_handoff` refuses to proceed if no verifier is configured, if the verifier raises, or unless it returns the literal boolean `True`. This check occurs before activation lookup and before the durable one-time acceptance event, so a rejected placement does not consume the handoff.
- Added a regression test for denied placement, asserting no task-version increment and no acceptance-fence row.
- Commits: `5569933f83b8385f0e236cdedd49922ff448682f` (runtime gate), `ae75be4faeeb5c55e52d09e790cb153f7772a036` (test).
- Important limitation: this adds a fail-closed integration seam, not the device/cloud policy engine. Production composition must provide a verifier backed by authenticated device identity, approved-device state, and authoritative execution-location evidence. A caller-supplied boolean or untrusted payload must never be treated as placement proof. Until that adapter exists and is tested on Windows and OCI, handoff acceptance should remain unavailable in production compositions.


### Implementation follow-up — required placement authority regression coverage (2026-12-18)

- On PR #1585, added a regression test proving that handoff acceptance fails closed both when no placement verifier is configured and when the configured verifier raises an exception.
- Both paths assert that the task version remains unchanged and no durable one-time acceptance fence is written; this ensures a temporary placement-authority outage does not consume the handoff.
- Test commit: `6c4cc4b1814ec2e657420fe7d796a2861ce98d4d`.
- This validates the fail-closed integration contract only. It does not implement trusted device registration, device authentication, approval/revocation state, or authoritative execution-location evidence. Production acceptance remains disabled until a trusted placement authority and Windows/OCI integration tests exist.
- No local tests were run. Exact-head CI must be checked for the new commit; queued or pending workflows are not passing evidence.


### Implementation follow-up — source-bound handoff acceptance payload (2026-12-18)

- On PR #1585, hardened the durable task journal so a `task.handoff.accepted` event cannot claim an arbitrary target worker or a different source sequence.
- When the atomic acceptance fence is requested, the store now loads the exact persisted `task.handoff` source payload and requires the accepted event's `handoff_sequence` and `target_worker` to match it before inserting the uniqueness row or advancing the task version.
- Added a regression test that attempts a direct store-level acceptance with an attacker-controlled target and verifies the transaction leaves both task version and acceptance fence unchanged.
- Commits: `ad77ff9a5c4dc95e84a3bc616c67a978deb3ee5c` (store invariant), `8ac667cf3e3ede89c0eede94baf6af5683a01c81` (regression test).
- This closes a journal-level payload substitution gap; it does not resolve activation-registry revocation races, placement authority, or crash recovery between acceptance and dispatch. No local tests were run; exact-head CI is required.


### Implementation follow-up — mandatory durable handoff acceptance fence (2026-12-18)

- Hardened `WorkflowRunStore.append_task_event` so `task.handoff.accepted` cannot be appended unless the caller supplies the positive `unique_handoff_sequence` and therefore uses the transactionally enforced one-time acceptance table.
- This closes a direct-store API bypass where an accepted event could previously be appended without creating the durable uniqueness fence.
- Added regression coverage asserting the unfenced append is rejected and leaves task version and acceptance table unchanged.
- Commits: `9c5201e3adb2b589bfe60b5fb9ecee4c21f1b043` (mandatory fence), `ed0f1fc0899d155778fc7754e72b202b6a960c0e` (test).
- This is journal integrity only. It does not resolve device placement, specialist revocation races, or accepted-but-not-dispatched crash recovery. No local tests were run; exact-head CI remains required.


### Implementation follow-up — lease-bound handoff acceptance (2026-12-18)

- Hardened the store API so a `task.handoff.accepted` event must carry both the current worker lease owner and lease generation, in addition to the mandatory durable one-time handoff sequence fence.
- This prevents direct store callers from recording an acceptance without binding it to the worker lease that is authorized to accept the handoff.
- Added regression coverage for missing lease owner and missing lease generation; both rejected attempts leave the task version and acceptance-fence table unchanged.
- Commits: `82e2636583e4c0b2103f45f3795720712f2874fc` (lease binding), `4650d3752e2c8fca213425ee718b3bafd2d8ae16` (tests).
- This is a store-level invariant, not proof of trusted device identity or durable dispatch/recovery. Those remain separate release blockers. No local tests were run.


### Integration audit follow-up — PR lineage, specialist activation and release gates (2026-12-18)

- Rechecked the current open-PR inventory and the current #1585 integration head. The repository has at least 100 open PRs in the returned GitHub listing; this is a large recovery backlog, not evidence that every branch is ready to merge. The current specialist/runtime chain includes #1569, #1573–#1585 and earlier foundations #1490–#1558. Preserve dependency order and do not merge stacked child branches independently.
- Reviewed the current metadata for #1584 (digest-bound sandbox evidence and manifest governance UI), #1583 (approved specialist activation), #1582 (authenticated owner-scoped event inbox), #1581/#1579 (bounded specialist results and allowlists), #1580 (desktop shared task runtime), #1578/#1573 (provider-health integration), #1577 (canonical launcher/runtime), #1575 (100 specialist profiles), #1574 (descriptor-relative workspace reads), and #1569 (authenticated durable event inbox). These are open draft PRs; metadata mergeability is not a substitute for exact-head CI or dependency review. #1577 and #1569 currently report non-mergeable.
- Historical PR #1571 is closed without merge; the 100 specialist profile capability is also represented in later integration descendants. Verify the actual target branch content before re-opening or cherry-picking it; do not infer that a closed PR's capability is lost.
- Current #1585 head checked: `4650d3752e2c8fca213425ee718b3bafd2d8ae16`. Its 35 associated pull-request workflow runs were all queued or pending at this audit (23 queued, 12 pending); no passing exact-head result is established. Keep #1585 draft and sandbox execution disabled.
- Specialist handoff acceptance remains a journal-level acceptance record, not an execution reservation. `AgentActivationRegistry.resolve()` reads the active version from its own SQLite database and returns a trusted handler binding; `TaskRuntime.accept_handoff()` then writes the acceptance fence in the separate workflow database. Deactivation can race between those operations, and a caller holding the returned binding can invoke it after deactivation. The current acceptance fence is unique, source-bound, and worker-lease-bound, but it does not pin activation through dispatch.
- Required next design: introduce a durable activation execution lease/pin with an explicit bounded lifetime and renewal/release semantics; make deactivation/revocation block new pins and define how active pins drain; persist a dispatch reservation/outbox with an idempotency key and explicit uncertain-outcome recovery; and bind the reservation to authenticated placement/device identity and data scope. Do not hold a SQLite transaction open while executing a specialist handler. Do not treat an accepted event as proof that dispatch or execution occurred.
- Cross-store correctness needs an explicit recovery protocol: if activation pin succeeds but task acceptance fails, release or expire the pin; if acceptance commits but the process crashes before dispatch, a supervisor must safely resume using the same idempotency key or mark the outcome uncertain without replaying side effects. These transitions need crash-injection and concurrent-revocation tests on the real shared persistence boundary.
- The 100 specialist entries are routing/manifest profiles, not 100 independently trained models or 100 continuously running agents. The ASI roadmap remains research-only; everyday improvement should mean consented memory, retrieval, preference and workflow adaptation plus evaluation-gated model upgrades, not silent model-weight changes.
- PR #1596 contains both backlog documentation and `tests/test_workload_credential_verifier.py`; it is therefore not strictly documentation-only. Its description should reflect this narrow test addition. No application test execution is claimed here.
- Production gate remains closed: exact-head CI, clean dependency-chain integration, Windows/OCI acceptance, trusted device/placement authority, cross-store dispatch recovery, sandbox isolation evidence, privacy/erasure adapters, backup/restore drills, deployment hardening and independent security review remain outstanding.


### Specialist activation resolution hardening — 2026-12-18

- On the #1585 integration branch, `AgentActivationRegistry.resolve()` now re-reads the active version and digest after validating the approved manifest in the separate catalog store. If deactivation or version replacement completed during catalog validation, resolution returns no binding rather than a stale one.
- Added a deterministic regression test that deactivates the specialist during the catalog-validation window and asserts resolution fails closed.
- Commits: `b44bfc4a2e6a256abf568f5db7f4be35144a3989` (implementation) and `80b210f4e6bc93b47f4e5d77e793a39b3b9cbb95` (test).
- This closes only the stale-read window during resolution. It does **not** pin activation after `resolve()` returns, coordinate catalog revocation with execution, or provide durable dispatch/recovery. A binding retained by a caller can still outlive later deactivation. A cross-process execution-pin/lease protocol and dispatch idempotency/recovery remain required before specialist handoffs can be production-enabled.
- Exact-head push workflows at `80b210f4e6bc93b47f4e5d77e793a39b3b9cbb95`: 7 queued, no passing result confirmed. No local tests were run.


### PR #1599 durable workflow-store test fixture repair (2026-12-18)

- The exact-head durable workflow-store CI job for #1599 failed in two lease-expiry tests because the tests passed the `WorkflowRunStore._connect()` generator context manager to `contextlib.closing` and then called `.execute()` on the context manager.
- Replaced both fixture connections with independent `sqlite3.connect(self.store.database_path)` connections, transaction context management, and explicit `close()` in `finally`.
- Commit: `bb56f6baa60bfc53e545909c8dc2a4675cf066fd` on `privacy/owner-memory-erasure-clean`.
- New-head workflow status was not yet available at the time of this note. This repairs test setup only; it does not resolve the owner-memory erasure path-based `lstat()`/`unlink()` TOCTOU blocker documented above.


## 2026-12-18 — specialist activation result fencing

- On PR #1585, `SpecialistTaskWorker` now snapshots the active specialist manifest generation (`version`, `digest`, `activated_at`) before and after resolving its trusted handler. If the activation pin changes during catalog resolution, the handler is not dispatched.
- After a provider handler returns, the worker re-reads the active pin and discards the generated output if the specialist was deactivated or replaced during the in-flight call. A regression test deactivates the manifest from inside the handler and verifies that the task fails without persisting the result.
- This is a result-acceptance fence, not an interrupt mechanism: an already-running provider request cannot be stopped by this check. A narrow race remains between the final pin read and task completion because the activation registry and task journal are separate stores. A future cross-store dispatch/acceptance protocol must close that gap before treating revocation as atomic.
- Commits on PR #1585: `ea49fde492f323d92b2e256532880587f7dc9ac9` (worker) and `1d8449267c1a72a1f9bb7be5dab760a8201c87df` (regression test).
- Keep PR #1585 draft until exact-head CI and cross-surface acceptance checks complete. No local test execution was available in this workflow.


## 2026-12-18 — specialist activation point-in-time result fences

- PR #1585 adds `AgentActivationRegistry.is_active_pin()` to compare the exact active version, digest and activation timestamp without a second catalog lookup. The worker uses it after provider generation and immediately before task-result commit; deactivation or replacement observed at either boundary discards the output.
- Added a registry regression covering active pin, deactivation, and replacement. Commits: `fb59c52a9bce794da83cef657ff95420f34efca0` (registry), `3ad3f3e6946be194c80de8e8099e38fe3054deac` (worker), `fc279fb7c942bc97e3baaa27bd0050efbb46ba2c` (test).
- This is explicitly a point-in-time check. The activation registry and task journal remain separate SQLite stores; a revocation can still race after the final pin read and before journal completion. It is not a lease, cannot interrupt an in-flight provider call, and does not provide atomic revocation. A shared transactional dispatch fence or durable activation lease protocol remains required.
- Exact-head CI is required; no local tests were run and no CI pass is claimed. Keep PR #1585 draft.

- Added a second worker regression, `test_activation_revocation_at_result_commit_boundary_discards_output`, which revokes the activation between the post-handler check and the final pre-commit check and asserts the generated output is not committed. Commit: `634ba3fe1741f74cd4dc968367931f6a26401225`.


## Owner-memory erasure descriptor-relative mitigation (2026-12-18)

- PR #1599 commits `238aba66e84eda98a8ec8af8f26686858b3ab23c` and `fe5dc46cb7e89193448eea54f623ac91cd0b655f` replace POSIX pathname cleanup with pinned root/namespace directory descriptors, no-follow directory opens, descriptor-relative enumeration/stat/unlink, and device/inode verification before namespace removal.
- A path-swap regression renames the opened namespace after preflight and replaces the original path with a symlink-bearing directory; cleanup remains bound to the pinned namespace and preserves the outside target.
- Windows fails closed when a namespace exists until a separately reviewed reparse-point-safe deletion adapter is available.
- Residual blocker: descriptor-relative operations constrain cleanup to the pinned directory but do not make hostile same-UID entry replacement atomic. Define and enforce a stronger isolation/locking model or explicitly accept and document the same-UID threat model before claiming complete safety.
- Exact-head CI for `fe5dc46cb7e89193448eea54f623ac91cd0b655f` was pending/queued at review; no pass is claimed. PR #1599 remains draft and merge-blocked.


## Transactional handoff expiry enforcement (2026-12-18)

- PR #1585 commits `3e552d82779e4e04de882b7e4337660ad1a9045f` and `db908e50bf3cbd8dec54ca8fc6e144a5ceaf2c77` revalidate handoff schema version, timezone-aware expiry and expiry time inside the same SQLite transaction that records one-time acceptance.
- This closes the gap where the runtime's preflight expiry check could pass, but the handoff could expire before the durable acceptance write.
- Regression coverage mutates the persisted source expiry to a past timestamp, attempts store-level acceptance, and verifies neither task version nor the one-time acceptance fence changes.
- This does not solve accepted-handoff crash recovery or provide atomic activation-registry revocation. Those remain separate implementation requirements.
- No local tests or exact-head CI pass are claimed.


## Unique specialist activation generations (2026-12-18)

- PR #1585 commits `4c02175576f7d3b565423a6b717b31b2733e5a76`, `4899cbd920292da55cb7cb709af043cc5a3d5bea`, `6a4404b6f7b6db826636803f7573a34dbb50ec12`, `0f4f167bd6e44349908b2a8b08e3e5fe018b0100`, `a995a93b13b62d3e46b4578b4fa883db8c41cce3`, `a64fac59bf22ea9fd57bb9c0ef1fc5873144d65b`, `4e2d9cbcd0e6ea5bfdde68b604adf595b4a2c093`, and `44d7155dcca323433db35bfe5906ab1a8b94f115` add a random 128-bit activation generation ID to each activation/rollback, backfill legacy active rows, and include the ID in worker preflight and result-boundary checks.
- This closes the deterministic timestamp-collision case: deactivating and reactivating the same manifest with the same supplied timestamp no longer recreates the old activation pin.
- Regression coverage verifies the generation changes and the old pin stays inactive after same-version/same-timestamp reactivation.
- These remain point-in-time checks against a separate activation database; they are not durable execution leases or an atomic fence with the task journal. Provider calls remain non-interruptible and a post-check race still exists.
- Exact-head CI status must be checked; no local test pass is claimed.

- Follow-up migration regression in PR #1585 commit `65c6b69c3670ae5df6e8696c3562f53a3390c988` constructs the pre-generation SQLite schema, opens it through the new registry, and verifies legacy active rows receive a valid unique generation token.

## Handoff activation provenance follow-up — 2026-12-18

- PR #1585 now persists the exact specialist activation generation on each accepted handoff: manifest version, digest, activation timestamp, and unique activation ID. The workflow journal rejects accepted events that omit or malformedly encode this generation, while continuing to bind acceptance to the source handoff, expiry, current worker lease, CAS version, and one-time acceptance fence.
- This is durable provenance for a future dispatcher to revalidate; it is **not** an atomic cross-database revocation lease, a dispatch claim, or proof that the handler ran. A crash after acceptance can still strand the handoff. The dispatcher must revalidate the activation ID immediately before invocation and use explicit uncertain/reconciliation semantics rather than blindly replaying non-idempotent work.
- Regression coverage asserts that the accepted event contains the exact approved manifest version/digest and a unique activation generation. Exact-head CI has not yet reported results for this change; PR #1585 remains draft.

## 2026-12-18 — citation digest and consent readiness regression strengthening

- PR #1590 commit `194bd29d776ac22e7f0cf9c599934a6366f99e1c` strengthens the Knowledge Core retrieval test by independently reconstructing the canonical citation material and SHA-256 digest from the returned source, generation, chunk and byte-range provenance. This checks the digest contract, not only its 64-character shape and repeatability.
- PR #1594 commit `66f90dd37782941ac8ab7961083f92837c7659c5` adds a health-probe regression that injects a missing consent relation/column at the schema-validation query and asserts the minimal round-trip query is never attempted afterward.
- These are test-contract improvements; no local tests or PostgreSQL integration execution are claimed. Exact-head CI remains required.
- Specialist handoff acceptance remains distinct from sandbox dispatch. The accepted event persists activation provenance but does not claim dispatch or handler invocation. Durable specialist dispatch, crash reconciliation, and atomic activation revocation remain open blockers.

## 2026-12-18 — account-erasure ledger CI regression repair

- PR #1598's Account erasure ledger safety workflow exposed a test-contract error on Ubuntu/Python 3.10, 3.11 and 3.12: get_request() intentionally omits internal lease owner/token fields, but a test attempted to inspect them directly.
- The production fail_stage transaction clears lease owner, token and expiry when recording a failed stage. The test now verifies the supported behavior instead: after a malformed auth-adapter receipt fails the stage, a new worker successfully claims it through the public claim_stage API.
- Test-only repair committed to PR #1598 as 80d1da3f3d9cec0838112206586471905024d29f. Exact-head workflows have been queued; no rerun result is yet available.
- This does not change the erasure adapter, stage semantics, or production deletion guarantees.


## 2026-12-18 — OAuth local-erasure adapter recovery and learning lifecycle audit

- PR #1600 was found closed but unmerged and has been reopened against the current #1585 integration foundation. It adds owner-scoped transactional deletion methods for local encrypted OAuth credential rows and non-secret connection metadata, with cross-owner isolation, idempotency and rollback tests.
- The PR explicitly does not revoke remote OAuth grants, fence active refresh/use, erase provider-side data, or implement account-wide deletion. The coordinator must fence activity, attempt provider revocation while credentials remain available, persist redacted per-provider outcomes, then delete local rows and verify absence. Ambiguous remote revocation must remain incomplete rather than being treated as success.
- CI evidence currently available for PR #1600's previous head `2f18d7b90aa2c3f9795af0501a0988fd934c9a47`: 13 workflow jobs succeeded; 2 were cancelled; 3 failed at the workflow-run level. The capability manifest Linux and Windows jobs passed while macOS was cancelled. Inference payload security Linux and Windows jobs passed while macOS was cancelled. The quality-gates run had the Qt smoke and all installed-CLI packaging jobs succeed, but several full-suite matrix jobs were cancelled and one Ubuntu Python 3.11 job ended as failure after its unit-test step was cancelled. The aggregate quality gate is therefore not green. These runs predate reopening/retargeting and do not validate the current PR head/base combination.
- PR #1595 is a broad consent-aware learning integration spanning the learning ledger, preference store, strategy advisor, bounded reconciliation worker/supervisor, maintenance leases, authenticated API/CLI, desktop UI and regression workflows. Its contract is workflow/preference adaptation from structured task outcomes, with separate opt-in for any future training-data review; it does not train or update model weights. The PR remains draft and non-mergeable; its exact-head CI status needs a fresh check.
- Next required learning review: audit opt-in defaults and consent revocation across local/hosted paths, ensure raw prompts/responses/files are not silently ingested, verify deletion reaches every learning store, and prove that recommendation changes are evaluation-gated and owner-scoped before enabling the feature in normal composition.
- Do not mark OAuth account erasure or adaptive learning production-ready until their coordinators, remote revocation/deletion adapters, recovery semantics, exact-head CI, and Windows/OCI acceptance tests are complete.


## 2026-12-18 — learning reconciliation error redaction

- PR #1595 now emits the stable `owner_reconciliation_failed` error category without embedding the owner identifier in exception text. A regression uses a private owner identifier and asserts it is absent from the raised exception message.
- This protects ordinary logs and supervisor-facing errors from disclosing owner identifiers. The original exception remains chained for protected debugging; hosts must still avoid logging chained exception details into untrusted telemetry.
- Commit: `0dc1e36e5176660ac62fe9ef308b5f88c2f8c00d`. Exact-head workflows were queued/pending when checked; no pass is claimed. PR #1595 remains non-mergeable.


## 2026-12-18 — learning reconciliation exception-context isolation

- Follow-up on PR #1595 removes the original authorization/runtime exception from both `__cause__` and `__context__` when converting failures to stable worker error categories. This closes the traceback exposure left by message-only redaction; protected host telemetry remains the appropriate place for separately controlled correlation and diagnostics.
- Regression tests assert that neither exception link is retained and that a private owner marker is absent from the public error.
- Commits: `df21021eabc8dd791790128051e4987cccaadeab` (worker) and `ae601111457ce27d37ab44134a1ef405885ff32d` (tests). Exact-head workflows were queued/pending at inspection; no pass is claimed. PR #1595 remains non-mergeable.


## 2026-12-18 — specialist handoff acceptance CI correction

- PR #1585's Phase 85 specialist-worker matrix exposed a shared failure in WorkflowRunStore.append_task_event: the source handoff lookup selected only kind, while the acceptance transaction also reads payload_json to validate schema version, expiry and target-worker binding.
- The query now selects both kind and payload_json. Existing task-runtime regressions exercise successful one-time acceptance, transactional expiry revalidation and rejection of target substitution.
- Commit: d5e3cad71aa6471dedd16ce6597d8a3fdbd23a20. Fresh exact-head CI is required; no pass is claimed. PR #1585 remains draft and must not be treated as production-ready handoff dispatch.


## 2026-12-18 — OAuth erasure exception-context isolation

- PR #1598 now converts OAuth work-fence, local tombstone, key-inventory, revocation-journal and provider failures into stable error categories without retaining raw adapter/provider exceptions as exception causes or contexts. Ambiguous provider outcomes are still persisted before the safe error is raised; the provider call is not automatically repeated.
- Regression coverage asserts exception-context isolation for work-fence backend failures and ambiguous provider revocation. Commits: `adba199d8f07103b108e6e54b5b168ec29c18ee7` and `b53db256127b6762a5bd089dab3630259d441e5a`. Exact-head CI has not yet produced a run; no pass is claimed. PR #1598 remains non-mergeable.


## 2026-12-18 — OAuth erasure exception isolation follow-up

- Extended PR #1598 regression coverage to tombstone persistence, encryption-key inventory capture and revocation-journal lookup failures. Each failure is normalized to a stable error code without retaining the raw adapter exception as `__cause__` or `__context__`. Commit: `96c518294c794eaf960855b6175cd00f94f48cdf`.
- PR #1594's workflow run `50263750868` checked out stale integration merge `c7352379f8c85e9698e752590cd820dac345ab32`, which included #1585 head `8ff88fa...` rather than the corrected `d5e3cad...`. Three handoff regression errors in that snapshot are the known missing `payload_json` SELECT-column defect, already corrected on #1585. Commented on #1594; require regenerated exact-base CI before interpreting the run as current validation.


## 2026-12-18 — bounded CI sharding on the sandbox integration line

- PR #1585 now carries the six-shard unit-test workflow previously introduced in PR #1593. The full unittest suite runs in fresh processes across Ubuntu, Windows and macOS with at most three shard jobs in parallel, reducing peak memory pressure after prior monolithic runs were terminated with exit 137.
- Installed CLI packaging/first-run checks remain on Python 3.10, 3.11 and 3.12 across all three operating systems. Workload-credential regressions and the Qt offscreen smoke test remain separate jobs.
- Commit: 69998d41372897d19758fc5a1919eb0645678b34. Exact-head push workflows were pending when inspected; this is a CI configuration change, not a passing test result.

## 2026-12-18 — handoff dispatch boundary and integration branch state

- Source audit confirms that TaskRuntime.accept_handoff validates and records one-time acceptance, but SpecialistTaskWorker.run_once does not consume the accepted handoff payload to select and execute the target worker/objective/context. Acceptance therefore remains an authorization/provenance record, not proof of dispatch or execution.
- Do not enable specialist handoffs as a task-transfer mechanism until a durable dispatch reservation/outbox, dedicated consumer, activation-generation and lease fencing, authoritative device/cloud placement policy, and crash-safe uncertain-outcome recovery are implemented and tested. A crash after acceptance currently needs explicit recovery semantics; blind replay is not safe.
- PR #1585 remains draft. The child PRs #1590, #1594, #1595, #1598, #1599 and #1600 currently report non-mergeable metadata against the updated #1585 head; no branch rebases or merges were performed. Their shared runtime/API/auth changes require dependency-aware reconciliation and regenerated exact-head/merge-queue checks.
- Production release remains blocked; no production handoff dispatch, owner-erasure completion, or cloud execution enablement is claimed.


## 2026-12-18 — Knowledge Core citation contract follow-up

- PR #1590 adds `knowledge/citations.py`, a bounded presentation adapter for the existing versioned `yuki-knowledge-citation-v1` retrieval metadata. It validates source-relative paths, provenance fields and byte ranges; recomputes the canonical SHA-256 identity; deduplicates stable citation IDs; and emits compact `[K#]` footnotes without copying retrieved source text into citation metadata.
- Added `tests/test_knowledge_citations.py` for deterministic output, deduplication, limits, malformed metadata, path traversal and canonical identity validation.
- Commits: `c9075fc3c6c68674fbd6f696a687f5b93f3b208d`, `0875922438888433c160d5785cb874e57a52b41c`, `0fac181af91c2e0b93ce8bfda8fb1349c560af4c`, `609868473e6dd667c96b6f9dd3bac8d2092c4555`.
- This remains an additive adapter, not chat/UI integration, authorization, or source verification. The caller must pass same-request results from the protected repository. Exact-head CI is pending; PR #1590 remains non-mergeable/diverged from the current #1585 base and must be reconciled before merge.


## 2026-12-18 — Knowledge citation duplicate-input hardening

- Follow-up review found that duplicate citation IDs were skipped before validating all metadata on the duplicate input. The adapter now validates source path, provenance, byte ranges and canonical digest before deduplication, so a malformed duplicate cannot hide behind an earlier valid citation.
- Added regressions for a tampered citation digest and a duplicate ID carrying a traversal path.
- Commits on PR #1590: `dc3cc3a38519a0457695faa7ef06fbb6a70c360a`, `e142507b4795bdc98b2bda1d5b06dd5f121a2afe`. Exact-head CI is pending; no test result is claimed.


## 2026-12-18 — citation path canonicalization and Markdown safety

- Knowledge citation source paths now reject non-canonical POSIX spellings (duplicate separators, dot segments and trailing directory separators) and escape Markdown/HTML metacharacters before emitting footnotes. This prevents filenames from creating unintended links, formatting or raw HTML in rendered citation context.
- Added regression cases for path normalization and Markdown escaping; corrected test expectations for the escaped output.
- Commits on PR #1590: `03cd2cacb93bf610daf453daeae2f9b2c051d67f`, `42cecf4ecb4287beb9eb69248c092ec48f27ba69`, `f8553756227e6131a925c7d629f5ec400d5e3922`. CI is pending; no test result is claimed.


## 2026-12-18 — bounded Knowledge citation processing

- PR #1590 now validates parser/chunker provenance before duplicate suppression and caps citation-result iteration at 200 inputs. This prevents malformed duplicate records from bypassing provenance checks and prevents an unbounded iterable of duplicate records from consuming unbounded CPU.
- Added regression coverage for malformed duplicate provenance and exact scan-bound behavior.
- Commits: `3867f5b246b93101279a979d7a10f31986949d1b`, `6774ea9a9c1e0ca4d4c73a69ac157f2840a63f95`, `c49f573737c63b7fddbea1cbbf203d3c4e00637a`, `1bcd61343d0b5901e5aa056a7ee511a0ddc2e97a`. Exact-head CI pending.

## 2026-12-18 — bounded task handoff expiry input

- PR #1585 bounds handoff expiry strings to 64 characters and rejects control characters before ISO-8601 parsing. The persisted timestamp continues to be normalized to UTC; this narrows malformed/unbounded input at the schema boundary without enabling handoff dispatch.
- Added regression cases for oversized and control-character expiry input.
- Commits: `f5492d195b7ad8e563c43a68e5cd595bdd4b987c`, `15d778e8dd1fe900b6a47e695246a6252d28db61`. Exact-head CI pending.
- Handoff acceptance still records authorization only; the specialist worker does not consume the accepted payload. Do not treat this change as a dispatch implementation or enable production handoffs.


- Follow-up fixture review corrected the control-character regression to supply an actual newline character (rather than a literal backslash sequence). Latest PR #1585 test commit: `9f4c528a8598fdfc1550dd77f78f31a21f5e0daf`.


## 2026-12-18 — post-model deadline enforcement

- PR #1585 AgentExecutionLoop now rechecks cancellation and wall-clock budget immediately after every model adapter turn, before accepting a final answer or dispatching proposed tools. This closes the non-streaming overrun gap where a slow model could return after the configured deadline and still complete or trigger tools.
- Added deterministic fake-clock regressions for late final answers and late tool proposals; both must stop with `limit_reached`, and the late tool must not execute.
- Commits: `114413c07ece37cf43692064447c76733b7d8629`, `cf3c0c476636cde941025107b863cc0467c7aff4`. Exact-head CI pending.

## 2026-12-18 — learning aggregate numeric hardening

- PR #1595 insight analysis now rejects NaN/infinite failure thresholds and aggregate counts/totals outside the experience ledger's 10,000-record capacity. This prevents invalid floating-point configuration from silently suppressing recommendations and rejects fabricated/unbounded aggregate inputs.
- Added regressions for non-finite thresholds and out-of-capacity counts.
- Commits: `37fdf5ccb157071219b3b096a8bf57b64c5624e7`, `606dfb827e48d17cc0b6aeb1502beda672d56606`. Exact-head CI pending.

- Numeric-bound follow-up: the learning threshold validator now checks the [0,1] range before finite-number conversion, so an extremely large integer is rejected cleanly rather than overflowing during `math.isfinite`. Added a 10**1000 regression input. Commits: `7971f616b65b30871c6ada073a2b83f15d48c361`, `ee5376c4db9ea0605f25d85b9de2a234bc8c7c51`.


## 2026-12-18 — request-scoped Knowledge tool adapter and citation regressions

- PR #1590 adds knowledge/tool_adapter.py, a context-required, read-only handler that accepts only a bounded query and limit. It derives actor/session from ToolExecutionContext, resolves the workspace from the authenticated human session object, calls the host-provided published-generation repository with the trusted token and resolved workspace, validates same-call citation metadata, and revalidates the session authorization version before releasing bounded retrieval evidence.
- Model-supplied workspace, actor, session, source and scope selectors are rejected. Duplicate JSON keys, invalid limits, missing context, actor mismatch, malformed citation metadata and unavailable dependencies fail closed. Tool output explicitly labels retrieved content as untrusted evidence.
- Added regressions proving that a valid same-request result retains its deterministic [K#] citation context, a tampered digest is denied, and session revocation during retrieval prevents output release.
- Commits on #1590: 7a4555c6812a7fc61050be27f00f609e444537fe, 759ffe755a0a31a50184af7b277fdffdbc8dd09b, 8ba8ca39d1159804318dc4c96628963908abf5bb.
- The adapter is not yet composed into the launcher. The host must supply a request-safe repository factory and an explicit authorization-gateway capability. The existing strict production composition rejects optional tool injection, so this PR does not expose Knowledge Search in production. Also, tool citation context is not yet persisted as structured assistant-message metadata; model-visible footnotes alone are not a durable citation contract.
- Exact-head push workflows for 8ba8ca39... are queued; no passing result is confirmed. PR #1590 remains draft and non-mergeable against the updated integration base.

## 2026-12-18 — specialist handoff dispatch recovery model

- A second source trace confirms SpecialistTaskWorker.run_once claims a queued workflow, selects a handler from the original workflow_name, resolves its active manifest binding, executes that handler and completes/fails the original task. It does not inspect task.handoff.accepted or route its target/objective/data-scope/context to a recipient.
- TaskRuntime.accept_handoff is an authorization record on a task that remains running under the current lease; it does not create a recipient-visible queued unit. The durable workflow event model also enforces a single matching terminal event and rejects arbitrary post-terminal events. Appending a dispatch event after completion is therefore not a safe shortcut.
- A safe future design needs an atomic, owner-scoped dispatch reservation/outbox linked to the source handoff sequence, source task version and lease generation; an exact target activation pin; a recipient consumer that claims only authorized reservations; explicit data-scope/device placement verification; and a persisted delivery/execution state machine.
- Crash recovery must distinguish (a) reserved but not delivered, (b) delivered but not started, (c) execution started with known idempotency key, and (d) outcome uncertain after a possible external side effect. Do not promise exactly-once external effects. Retry only operations whose handler contract is idempotent or whose effect can be reconciled; otherwise move to an operator-review/uncertain state. A crash after acceptance must not permanently consume the only handoff token without a recoverable reservation.
- No dispatch code was added in this batch because the existing event/lease/terminal contracts do not yet provide these semantics. Handoffs remain disabled as a task-transfer mechanism.


## 2026-12-18 — structured Knowledge citations persisted with assistant messages

- PR #1590 now carries citation records from the guarded `knowledge_search` result through `StructuredToolResult`, the completed `AgentExecutionResult`, `ConversationService`, and `ConversationStore`.
- The conversation store adds an additive `citations_json` migration, bounded citation validation (maximum 20 records / 16 KiB), assistant-only metadata, idempotency comparison including citation metadata, and citations in normal history/message serialization. Existing databases receive an empty-array default.
- The conversation service persists citations only for completed answers, returns them in the stream completion result, and includes them on idempotent replay. Interrupted recovery does not invent or reconstruct citations.
- Citation references are deduplicated and renumbered across multiple Knowledge calls. The structured tool protocol only extracts citations from the explicitly registered `knowledge_search` tool and fails closed on malformed envelopes. Tool text remains marked untrusted for model reasoning.
- Regression coverage added for protocol extraction/malformed metadata, agent result propagation, conversation service round-trip, store validation/round-trip and additive migration of an existing database.
- Latest PR #1590 head: `9207c6348cf0744b2b0ddfa46d4b81970fcb2025`. No exact-head workflow run was returned at the time of this check; tests have not been run locally. PR remains draft/non-mergeable against base `365bdea6a0b682ae357bb361a80829db3429deb1`. No hosted-chat production enablement is claimed: launcher composition, central authorization integration and UI rendering remain separate work.


## 2026-12-18 — multi-call citation reference consistency and integration regressions

- The agent loop now normalizes citation references before returning tool evidence to the model, not merely before persistence. When multiple Knowledge calls return local [K1] references, the loop deduplicates by citation ID, assigns stable conversation-turn references [K1]...[K20], and rewrites each tool result's citation metadata and footnotes to the same global references. Duplicate evidence reuses the original reference.
- Added regression coverage for two sequential Knowledge calls, confirming that the second tool result shown to the model uses [K2] and the completed result carries both references.
- The structured protocol rejects non-object Knowledge outputs before attempting citation extraction. Existing tool output remains untrusted evidence.
- Additional commits on PR #1590 after the prior citation-persistence entry: `e51220cdd2c9d7f2fb1b161ca358a4b909760e8b`, `76c0fdfec04fcfc08e9f90e2d10ee2e3bcdb1323`, `f59e237eb5bd15bc750f9c537fc64af22615db90`, `30ca3ba3461ce8896446c1b81aa4588741b2aff5`, `a0e3f4f9f848ceecdfe322c14cd3afda27e214c0`, `003a5076720c33cf3d46825e4cbd4029a1838567`, `c67c5c05fab0e8476969c5c9b9ae79725bce3a66`.
- Latest exact-head CI at `c67c5c05...`: Yuki quality gates and durable workflow store tests are queued. No local test execution or passing CI is claimed. Launcher composition, central authorization integration, UI citation rendering and PR base integration remain open.


## 2026-12-18 — parallel API streaming and learning aggregate hardening

- PR #1590 adds an API-level SSE regression proving the persisted structured citation array is included in the `completed` event result. The stream implementation already forwards the complete `ConversationService.reply` result; this test locks the citation field into the client-facing contract. Commit `e70eb0813edae8c31f69ff5f3c6f554856143cdd`.
- PR #1595 closes a numeric validation gap in `learning/insight_engine.py`: global `by_outcome` values are now bounded to the same 10,000-event capacity as task-level counts and total. Added regressions for over-capacity and extremely large integer global counts. Commits `ba7c019557c54bf878c31849a3a91a57f4c7a7a0` and `410d96b9bb5496f5d0cbf1bc8d22af3691a3fe2d`.
- Handoff dispatch remains deliberately unimplemented: current accepted-handoff events do not create recipient work, and the terminal workflow state machine cannot safely accept informal post-terminal dispatch events. Reservation/outbox, pinned target activation, authenticated placement, recipient consumption and crash-recovery state must be designed atomically before enabling transfer.
- Exact-head CI at check: PR #1590 head `e70eb081...` had seven workflows queued; PR #1595 head `410d96b9...` had eight workflows queued/pending. No passing CI or local test execution is claimed. Both remain draft/non-mergeable; no branch rebase or merge performed.


## Parallel engineering audit — 2026-12-18 (latest exact heads)

- PR #1585 head `6e5b76759358c16b4a05bd4dcd045f7451a65352`: durable workflow store, workflow safety, execution evidence, dependency audit, and authentication regressions passed. Full quality gates and inference encryption were queued at the latest poll. Keep the stacked integration chain draft until all required checks complete and base ancestry is reconciled.
- PR #1590 head `e70eb0813edae8c31f69ff5f3c6f554856143cdd`: Knowledge citation metadata is now carried through the guarded tool/agent/conversation persistence path in the branch's changed-file set. Strict production composition still rejects optional `tools_for_user` injection and does not compose Knowledge Search behind the central authorization gateway. Do not bypass this guard; production Knowledge remains disabled until a host-owned workspace/repository resolver and same-gateway authorization adapter are designed and tested. Its exact-head workflow set was queued at the latest poll.
- PR #1595 head `410d96b9bb5496f5d0cbf1bc8d22af3691a3fe2d`: consent-aware learning and reconciliation work remains draft; exact-head workflows were queued. Learning adapts structured preferences and task strategies; it does not retrain foundation-model weights.
- PR #1596 head `ed970021163a28122e34f25cda85f5fdba92e5ca`: capability inventory and recovery order updated; exact-head CI remained queued/pending.
- PR #1598 head `3e345362f5c6b03a1a2ab74abaea39fb6eadac21`: unexpected OAuth tombstone-store exceptions now map to a generic failure without retaining adapter exception context; partial fences remain fail-closed. Fresh account-erasure and full quality workflows were queued after the fix. Do not claim provider revocation or account-wide deletion is complete.
- PR #1599 head `726a0ce1428a6cc18a61c99cbe5db7b747ea9979`: focused dependency, auth, workflow, durable-store, evidence, and inference-encryption checks passed; full quality gate remained queued. Windows reparse-safe deletion and same-UID mutation threat boundaries remain open.
- PR #1600 head `2f18d7b90aa2c3f9795af0501a0988fd934c9a47`: focused security/workflow/evidence/encryption checks passed. The Ubuntu Python 3.11 full-suite run ended after a GitHub Actions runner shutdown while Knowledge repository tests were in progress. The income API tests in that log all passed; this run does not establish an income API defect, but it is not a successful full-suite run either. A fresh full-suite run is required.
- No PR in this set is production-ready. Current exact-head CI state, ancestry, production composition, cross-platform acceptance, restore drills, and operational evidence remain release blockers.


## Historical capability recovery — dependency and status refresh (2026-12-18)

Metadata refresh of selected foundational PRs (not a code-level audit of every file):

| PR | Capability | Latest observed state | Integration constraint |
|---|---|---|---|
| #1376 | Knowledge Core retrieval, source verification, request-scoped tools | Open draft; head `0a847b13370c7e306f62b5068beb06e4bd27f7d4`; mergeable metadata true | Deep historical dependency chain; selectively port secure primitives into #1590, do not merge the old stack wholesale |
| #1498 | Shared Yuki application runtime and local Brain/chat composition | Open draft; head `c1372c4cbc11ea2f972c6e870d4ff5b11d8c7f06`; mergeable metadata true | Ancestor of many surfaces; compare launcher/runtime ancestry before attempting integration |
| #1537 | Device task queue and specialist worker deployment | Open draft; head `8c59f515607d0d8db3b915c4f958003eedc4188a`; mergeable metadata true | Device grant store is not yet launcher-composed; keep remote device execution deny-by-default |
| #1577 | Canonical launcher, hosted/local Brain, CPU similarity reference | Open draft; head `2404548b4483180258d09bd9ac0fe648a5974fde`; mergeable metadata false | Preserve canonical launcher; CPU cosine similarity is not semantic retrieval without persisted embeddings and evaluation |
| #1580 | Desktop tasks on shared specialist runtime | Open draft; head `13b83cdc57ba06b74c78c390b9d4a71dcaae6871`; mergeable metadata true | Verify same owner/task store and CLI/API/desktop lifecycle parity before enabling |
| #1592 | Trusted built-in skill approval dispatch | Open draft; head `612eab3d7d297c0eda30ecbac1d5dce1e7ce62fb`; mergeable metadata true | Immutable approval/artifact evidence does not authorize arbitrary external Python; retain quarantine |
| #1593 | Evidence-based AGI/ASI research assessment and catalog | Open draft; head `92cf5ee5a17913202460ae06d17cd6bb2f469bc1`; mergeable metadata false | Research catalog is not an implemented AGI/ASI capability; require measurable evals and safe experiments |
| #1594 | Classified consent for hybrid cloud routing | Open draft; head `66f90dd37782941ac8ab7961083f92837c7659c5`; mergeable metadata true | Standard production factory does not yet compose the cloud authorization dependencies; keep cloud routing disabled there |

- Mergeability is GitHub metadata only; it does not prove required checks, security review, or parent integration.
- Recovery order: establish canonical application/runtime ancestry (#1498/#1577), verify worker and device authorization foundations (#1537/#1580), then enable only approved built-in skills (#1592), Knowledge (#1590/#1376 selective port), and classified provider routing (#1594). Keep research assessment (#1593) as an evidence catalog, not an execution dependency.
- Cross-cutting release gate: exact-head full CI, clean installation, supported Windows/Linux lifecycle, owner isolation, authorization revocation, data backup/restore, and operational security evidence.


- Latest Knowledge persistence hardening on PR #1590 (2026-12-18): conversation storage now accepts only the exact v1 citation metadata schema, validates canonical relative source paths and bounded provenance fields, and recomputes the SHA-256 citation identity before persistence. Regression coverage rejects tampered digests, unexpected metadata keys and traversal paths. This protects the durable metadata boundary; it does not replace source authorization or strict production composition.


## 2026-12-18 — exact-head CI and production-boundary audit (parallel batch)

- Refreshed PR heads and push-triggered CI:
  - #1585 `6e5b76759358c16b4a05bd4dcd045f7451a65352`: durable workflow store, workflow safety, evidence staging, dependency audit and authentication regressions passed; full quality gate and inference payload encryption remain queued.
  - #1590 `1f0ca498cbf9988055cf85d2eac38c2ab3e525e9`: all seven exact-head workflows are queued. Citation persistence validation is hardened, but no passing CI is established.
  - #1595 `410d96b9bb5496f5d0cbf1bc8d22af3691a3fe2d`: workflow safety, authentication, durable store, dependency audit and evidence staging passed; learning regressions, inference encryption and quality gates remain queued.
  - #1598 `3e345362f5c6b03a1a2ab74abaea39fb6eadac21`: durable store, authentication, workflow safety, evidence staging and dependency audit passed; account-erasure ledger, inference encryption and full quality gate remain queued.
  - #1600 `2f18d7b90aa2c3f9795af0501a0988fd934c9a47`: workflow, dependency, authentication, evidence, durable-store and inference-encryption focused checks passed; full quality gate remains queued.
  - #1596 `3e6ea7cf352aa52c266e7426d52697550c70510f`: its exact-head workflow set remains queued/pending.
- Production Knowledge source audit on #1590:
  - `KnowledgeSearchToolHandler` is request-context-only and revalidates the live session authorization version after repository search; it derives workspace through a host resolver and rejects model-supplied identity/workspace selectors.
  - The current strict `build_conversation_runtime(require_central_authorization=True)` still rejects `tools_for_user` and the optional-feature injection points. The ordinary conversation API calls `tools_for_user(user)` and passes a trusted `ToolExecutionContext`, but this is not itself proof that the handler is bound to the same central `AuthorizationGateway` and policy revision.
  - Therefore do not wire Knowledge through a generic tools callback or relax strict composition. The next implementation needs a dedicated host-owned Knowledge composition contract that verifies principal equality, exact gateway and policy revision, trusted workspace/repository ownership, same-request citation provenance, authorization revocation, and restart/history behavior.
- Handoff source audit on #1585:
  - `TaskRuntime.accept_handoff` validates the handoff source, placement verifier, expiry, active specialist and workload credential, then atomically records a one-time accepted event and returns the resolved binding.
  - `SpecialistTaskWorker.run_once` still claims ordinary queued workflows and derives its handler from the original workflow name; it does not consume accepted handoffs or dispatch the accepted objective/context/data scope to a recipient.
  - Keep acceptance as an audited acknowledgement only. Do not represent it as task transfer. A transfer requires a durable outbox/reservation, exact activation pin, recipient claim/lease, placement proof and crash-recovery state machine tied atomically to the accepted source sequence.
- All PRs remain drafts. CI statuses above are a point-in-time poll; no local test execution is claimed, and no branch has been merged or declared production-ready.


- Follow-up on PR #1590: commit `03d8c81c0bd201729f06eced98b7d13f4c0a252b` adds an authenticated conversation-history API regression asserting the complete persisted Knowledge citation object is returned with its assistant message. The new exact-head poll currently exposes only the inference-encryption workflow as queued; broader PR validation has not yet been observed for this new head. Previous-head CI results must not be attributed to this commit.


## 2026-12-18 — conversation history cursor hardening and CI refresh

- PR #1590 commits `a83cbcd79445194c015d6df72bb5820576c03bfa` and `efc87b1a11999bf1bf664141570295d31d0eb7f6` harden authenticated conversation-history pagination. The API now accepts only canonical ASCII decimal `after_sequence` values in the signed 64-bit storage range; malformed, signed, decimal, full-width Unicode, oversized and overflow values return `400 invalid_pagination`. Regression tests added. This is API input hardening, not a substitute for owner-scoped storage authorization.
- Latest observed PR #1590 head: `efc87b1a11999bf1bf664141570295d31d0eb7f6`. Exact-head workflows: durable workflow store pending; quality, dependency, authentication, workflow safety, evidence staging and inference encryption queued. No pass is claimed for this new head.
- CI refresh for other current known heads:
  - #1585: five focused workflows passed; full quality gates and inference encryption queued.
  - #1595: five focused workflows passed; learning regressions, full quality gates and inference encryption queued.
  - #1598: five focused workflows passed; account-erasure ledger, full quality gates and inference encryption queued.
  - #1599: six focused workflows passed; full quality gates queued.
  - #1600: six focused workflows passed; full quality gates queued. Its prior Ubuntu full-suite attempt remains inconclusive due runner shutdown; don't treat focused passes as a full suite.
- These statuses are time-of-poll only. No local tests, full-suite completion, PR merge, or production readiness are claimed.


## 2026-12-18 — strict conversation-history query parsing

- PR #1590 commits `e2292df4d08d4bb23a273ffdf49a4e988695b647` and `9c9db79f5be6af53b2d207bd1964e2e0cb51d636` harden the authenticated history endpoint beyond cursor integer validation:
  - raw query bytes are capped at 2 KiB;
  - UTF-8 decoding is strict rather than silently dropping invalid bytes;
  - malformed query syntax and duplicate query parameters are rejected;
  - cursor remains canonical ASCII decimal and within SQLite signed-64-bit range.
  - Regression cases include duplicate `after_sequence`, invalid percent-encoded UTF-8 and oversized raw query.
- Latest #1590 exact head: `9c9db79f5be6af53b2d207bd1964e2e0cb51d636`; exact-head CI workflows are queued/pending. No test result is inferred from the previous head.
- Scope remains limited to authenticated conversation history. This does not change the strict production Knowledge tool-composition boundary or authorize any new tool.


## 2026-12-18 — conversation message request-boundary validation

- PR #1590 adds matching validation to streaming and non-streaming message endpoints:
  - request IDs must be non-empty after trimming, at most 160 characters and contain no NUL;
  - expected conversation version must be an exact non-negative integer (booleans are rejected).
  - API regressions cover empty/whitespace IDs, overlong IDs, embedded NUL, negative versions and boolean values.
- Commits: `13d215699609f0094234c1f2f256c0ea445c3079`, `fdc48a42c08a2b0ec8543a0dbf165f309b756835`, `8ad35b7c1cad055344cde26d0637276035f4a12f`, `c98d712a35272ce65a5196efcb2d63bea6eb19e1`.
- Latest #1590 head: `c98d712a35272ce65a5196efcb2d63bea6eb19e1`. CI workflow discovery had not yet surfaced runs for this head at the time of recording; do not infer success.


## 2026-12-18 — parallel Knowledge, storage-health and learning regressions

- PR #1590 (integration/knowledge-workspace-resolution-clean):
  - fd6b7ca69ba05b9edb632b9b5d3afb7316a66d37, d6a4a346c298b2b7065a499f2ee92074ff3f26e6, and eb44f0b00023ed48b6ed62553040efcf244b4122 bind Knowledge citation footnotes to only search results whose excerpts are actually released under the adapter's 2,200-character output budget. A regression covers a fifth result omitted from both excerpts and citations.
  - 3c27300f2e44d92dc2ef5e7d3959bc363a76abd6 adds a session authorization-version-change-during-retrieval regression; the output must be withheld.
  - bee1112a7d19bd5d42e4730ad3355a471821dac0 and 63ee9afec3ee30902e109c926773b12fd07e65ae ensure denial-audit backend failures do not replace the generic fail-closed Knowledge authorization error; regression added.
  - Latest observed head: 63ee9afec3ee30902e109c926773b12fd07e65ae. Seven workflow runs were discovered for this exact head; all were queued at the poll. PR remains draft/non-mergeable.
- PR #1599 (privacy/owner-memory-erasure-clean):
  - feb5d58e832ec3b62fbe4426d84fe811a478d661 makes the periodic storage-health supervisor stop and withdraw registered routes if its own monitor/controller unexpectedly fails, rather than allowing stale healthy route registrations to remain available.
  - 6c0f7b22d2768b03f08b3a98eefbfc5ec16a13df adds a regression proving the route becomes unavailable after that monitor failure.
  - Latest observed head: 6c0f7b22d2768b03f08b3a98eefbfc5ec16a13df. Seven workflow runs were queued/pending at the poll. PR remains draft/non-mergeable.
- PR #1595 (learning/preference-feedback-clean):
  - 47f6d3c0c9297af8479ad02631be92c20371fe96 adds regression coverage that replaying the same consented user-feedback event is idempotent, while reusing its event ID with a conflicting rating is rejected without adding a second record.
  - Latest observed head: 47f6d3c0c9297af8479ad02631be92c20371fe96. No workflow run for this exact commit was returned by the GitHub run query at the time of the poll; do not infer CI status from the previous head.
- No local tests were executed. These are targeted safety/regression improvements, not proof of complete Knowledge production composition, remote erasure, storage backend availability or production readiness.


## 2026-12-18 — account-erasure supervisor dependency failure containment

- PR #1598 commits `2c34745843df46aa6b3d3f1f3a06ef5b14a71362` and `0322adb83256f3e65535474422e5c154999289d2` harden the bounded account-erasure supervisor against exceptions from host-provided dependencies. Failures from the authenticated owner provider, request listing, owner-scoped coordinator factory, and one-stage worker dispatch are translated to stable generic error codes with suppressed exception chaining. The scheduler does not receive provider exception details; persisted stage state remains authoritative for attempts/outcomes.
- Regression coverage verifies generic failure codes, no cause chaining, suppressed backend context, and that later stages are not dispatched after a dependency failure.
- Latest PR #1598 head: `0322adb83256f3e65535474422e5c154999289d2`. Exact-head workflow results at the time of recording: Dependency manifest audit: queued; Yuki quality gates: pending; Authentication and login abuse regressions: queued; Execution evidence staging tests: queued; Durable workflow store tests: queued; Workflow engine safety tests: queued; Inference payload encryption security: queued; Account erasure ledger safety: queued.
- PR remains draft. Mergeability metadata is not CI or integration approval. No local tests or remote deletion completion are claimed.


## 2026-12-18 — account-erasure supervisor batch preflight

- PR #1598 (`privacy/account-erasure-contract-clean`) now validates every bounded request summary before dispatching any erasure stage. The preflight rejects malformed request rows, duplicate request IDs, invalid statuses, and NUL-bearing request IDs before the first coordinator is constructed or worker is invoked.
- This prevents a malformed later row from causing a partially executed batch before the scheduler discovers the invalid row. It does not replace ledger-level transactional leases, idempotency, stage fencing, or provider-side reconciliation.
- Regression tests cover malformed later rows, duplicate IDs, unknown later statuses, and NUL-bearing IDs. Commits: `bdc4a473cb73fd8177045d07e9c185e071720fe9`, `5e3c5e40ae5ab4a6c3390184df2fa11dfbe272f1`, `e39e3fcd0754b1ed16f513c0e6b343a18e88bc86`, `aa48e3e765671e279e374810a7362c7fef450aa6`, `f37eead7f35bf3308c5411640564e337aa311330`.
- Latest PR #1598 head: `f37eead7f35bf3308c5411640564e337aa311330`. No exact-head workflow run was returned at the time of the check. PR remains draft/non-mergeable; no local tests were executed.


## 2026-12-18 — learning ledger and erasure batch integrity

- PR #1595 (`learning/preference-feedback-clean`): `2df5792651c68aa6471b2448fcab611babe56af8` rejects persisted schema-v2 learning ledgers containing duplicate non-null `source_event_id` values. This prevents a corrupted or manually duplicated event record from silently inflating aggregates and strategy evidence. `092d4d036671162be5b6f211af46e825c69de575` adds a regression that duplicates a persisted event and verifies aggregate reads fail closed. Latest exact head is `092d4d036671162be5b6f211af46e825c69de575`; no workflow run was returned at the time of the check. PR remains draft/non-mergeable.
- PR #1598 (`privacy/account-erasure-contract-clean`): `bdc4a473cb73fd8177045d07e9c185e071720fe9`, `5e3c5e40ae5ab4a6c3390184df2fa11dfbe272f1`, `e39e3fcd0754b1ed16f513c0e6b343a18e88bc86`, `aa48e3e765671e279e374810a7362c7fef450aa6`, and `f37eead7f35bf3308c5411640564e337aa311330` implement complete-batch validation before stage dispatch, rejecting malformed rows, duplicate request IDs, unknown statuses and NUL-bearing IDs. Latest exact-head workflows were queued/pending. PR remains draft; no local tests executed.


## 2026-12-18 — malformed erasure status boundary

- PR #1598 (privacy/account-erasure-contract-clean) now validates the type of every request status before membership testing against the accepted status set. Non-string/unhashable status values are converted to the same bounded invalid-summary failure rather than leaking a Python TypeError.
- Commit 4790da11ba06d729bf83792534e44144a7fc1f43 implements the type guard; baa4353857531b5f006a5c8631218f61ff5527dc adds a regression where a later row contains a list status and verifies no coordinator/stage is dispatched.
- This is request-summary validation only. It does not prove account-wide deletion, remote provider revocation, process-fence recovery, or signed completion evidence.
- Historical PR metadata refresh: #1376 Knowledge Core, #1498 shared application runtime, #1537 device worker deployment, #1577 canonical launcher/compute reference, #1580 desktop shared worker, #1588 stale Knowledge workspace branch, #1592 trusted built-in skills, #1593 intelligence assessment, and #1594 classified cloud routing remain open drafts. Mergeability metadata does not establish CI or integration acceptance. Prefer current clean-base recovery PRs and do not merge stale stacked branches wholesale.
- Exact-head CI observed at this refresh: #1590 had five focused workflows successful while quality/encryption were queued; #1595 all eight workflows queued; #1598 one dependency audit success with the remaining seven pending/queued; #1599 five focused workflows successful with quality/encryption queued; #1600 six focused workflows successful but its full quality gate was cancelled. These results predate the latest #1598 commits and must not be attributed to them. No local tests or production readiness are claimed.


## 2026-12-18 — preference event replay protection

- PR #1595 adds optional source-event identity to pairwise preference records. Identical replays are idempotent; conflicting reuse is rejected; schema v1 records are migrated in memory and persisted as schema v2 on the next write.
- Implementation commits: 1e7260afbaf8801f67934a7d1dedfcba1808f998 (store/schema), f31a7e154415cebf67cf7c1001b3a9ca9003b374 (owner service propagation), 2179d401d181871fdc048ea1f6374eeea63aba87 and 21a70693c369bd2268af097f01dab48ca998cf14 (regressions), facd8066ffdb4dacaf37ac9e6c9097924cb0faf1 (lifecycle documentation).
- Protection is opt-in at the caller boundary: callers omitting source_event_id still append comparisons. Hosted task/feedback composition must pass a stable event identity before claiming end-to-end retry safety.
- PR #1598 additionally rejects non-string/unhashable request statuses before any erasure dispatch; latest commits 4790da11ba06d729bf83792534e44144a7fc1f43 and baa4353857531b5f006a5c8631218f61ff5527dc.
- Verification: these commits have been pushed but no local tests were run. Exact-head CI is required; previously observed queued runs are not evidence for these new heads.


## 2026-12-18 — learning preference replay identity reaches HTTP API

- PR #1595 now accepts optional `source_event_id` on authenticated POST `/v1/learning/preferences`, validates a bounded printable-ASCII identity, and forwards it through `OwnerLearningService` into the owner-scoped preference ledger.
- Repeated identical requests using the same event ID are idempotent; conflicting comparison reuse is rejected; requests without an event ID retain append behavior for compatibility.
- Commits: `33c2a29996f8fe83e67b276dd376d7df1c10ec49` (API) and `833390efcac9f87e90f5f0488f75f93abc123d8c` (API regressions). These build on store/service commits `1e7260a`, `f31a7e1`, `2179d40`, `21a7069`.
- This protects retry identity at the feedback endpoint but does not automatically derive trusted IDs from task-journal events. A future task-outcome adapter must bind IDs to authenticated owner/task/event provenance, rather than trusting arbitrary task IDs supplied by an agent.
- CI must be refreshed against the final PR #1595 head; prior runs were queued and are not evidence for these commits. No local test execution claimed.


## 2026-12-18 — task-event learning reconciliation retry guarantees

- PR #1595 adds regression coverage for the durable task-event to learning-ledger bridge: terminal event provenance is retained as a stable `source_event_id`, and private task result content is excluded from the learning record.
- Added a failure/retry regression: if the learning ledger write fails while replaying a page, the owner reconciliation cursor remains unchanged; retry can process the same page and record one idempotent signal before advancing the cursor.
- Commit `c135e9d8634f4b03d216fe96d990d79400138a88` (`tests/test_task_runtime_learning.py`). This validates the existing source-of-truth design; it does not claim exactly-once external effects or automatic model-weight training.
- Refresh CI against the new PR #1595 head before treating the regression as passed.


## 2026-12-18 — explicit task feedback recovery regression

- PR #1595 now adds `test_feedback_event_recovers_after_learning_write_failure` in commit `b2679af1b253a6f5119fd59d5b5387c502b3d0da`.
- The test isolates the durable `task.feedback` event after consuming the task completion event, simulates a preference-ledger outage during submission, and verifies the task event remains the source of truth. The bounded reconciler subsequently records the feedback and a second replay scans no additional event.
- This closes a test-coverage gap in the task-event → user-feedback recovery path. It does not claim a transactional commit across the task journal and separate learning ledger; durable event replay and idempotent source identity remain the recovery mechanism.
- CI must be refreshed for the new #1595 head before treating this test as passed.


## 2026-12-18 — parallel PR verification snapshot

- #1585 head `6e5b76759358c16b4a05bd4dcd045f7451a65352`: six focused workflows completed successfully; full Yuki quality gates remain queued. PR remains a draft integration chain and must not be merged independently of its stacked base/dependencies.
- #1590 head `63ee9afec3ee30902e109c926773b12fd07e65ae`: five focused workflows completed successfully; inference encryption and full quality gates remain queued. PR remains non-mergeable; Knowledge production composition is still a separate blocker.
- #1595 head `b2679af1b253a6f5119fd59d5b5387c502b3d0da`: new task feedback recovery test is committed; workflow/learning checks are pending and remaining workflows queued. No pass claimed for the new head.
- #1598 head `baa4353857531b5f006a5c8631218f61ff5527dc`: four focused workflows completed successfully; authentication, inference encryption, account-erasure ledger and full quality gates remain queued.
- These are exact-head workflow observations, not release certification. No PR is declared production-ready; no merge performed.

### Knowledge Core central-authorization adapter increment — 2026-12-18

PR #1590 added an opt-in KnowledgeSearchToolHandler production path that accepts the host-owned ProductionSecurityContext. It resolves the canonical actor principal through that context, requires a human principal matching the authenticated request actor, authorizes knowledge:search against a SHA-256 fingerprint of the trusted workspace using the context's exact central gateway and policy revision, and rechecks the principal after retrieval before releasing excerpts and citations. Regression coverage exercises an allowed decision, a policy denial before repository access, and rejection of a workload principal.

Commits on #1590: 0515fdf, b50789d, ccf23fa, 5e01b48, b1a24c1.

**Still not production-enabled:** strict API composition rejects generic optional tool injection. The host must bind this exact adapter inside the owner-scoped authorized agent loop, using the same ProductionSecurityContext/gateway and trusted workspace/repository resolvers. The ordinary API session authorization-version recheck remains separate from central policy authorization. Do not relax strict composition or mark Knowledge search enabled until a typed host-owned composition and end-to-end authenticated API tests prove identity, policy revision, workspace ownership, revocation, citations, restart/history, and audit behavior. Exact-head CI has not yet reported a run for the newest #1590 commit; no test pass is claimed.

### Specialist handoff durable outbox reservation — 2026-12-18

PR #1585 now creates a durable owner-scoped handoff outbox reservation in the same SQLite transaction that records `task.handoff.accepted` and the one-time acceptance fence. The reservation binds the exact source handoff sequence, deterministic dispatch key, target worker, data scope, bounded source payload (objective/context refs/constraints/expiry), and specialist activation generation. A read-only store query returns only `reserved` records for the supplied owner hash. The new test checks reservation contents, activation pin, stable key, reserved state, and invalid owner-hash rejection.

Commits on #1585: `cdd1fd2` (schema/atomic reservation/query), `08fcbc3` (regression coverage).

**This is not yet a dispatch worker or delivery guarantee.** No consumer claims reservations, no `reserved -> delivered -> started` transitions exist, and placement must still be reverified by a trusted consumer. Crash recovery, cancellation/expiry policy, activation-pin revalidation at delivery, idempotent recipient start, and uncertain external-effect handling remain required. The outbox must not be described as completed handoff execution; it is the durable reservation boundary only. No local tests were run and exact-head CI is pending.

### Specialist handoff dispatcher claim leases — 2026-12-18

PR #1585 adds atomic, owner-scoped leases for reserved handoff outbox rows. The store migrates claim metadata columns (`claim_token`, `claimed_by`, `claim_expires_at`, `claim_attempts`) and exposes `claim_reserved_handoff_dispatches` plus token-fenced `release_handoff_dispatch_claim`. Claims use `BEGIN IMMEDIATE`, bounded batch/lease values, opaque per-claim tokens, and reclaim rows whose lease expired. A stale or different claimant cannot release another dispatcher's claim. Claiming does not change the outbox from `reserved`, and no delivery/execution is authorized by this API.

Commits on #1585: `fc2eca7` (lease schema and atomic claim/release), `b58f8d2` (exclusive-claim, release, reclaim and owner isolation tests).

**Remaining:** verify actual lease-expiry recovery with deterministic clock tests; introduce a typed trusted dispatcher that verifies current device/cloud placement and exact active specialist pin; implement delivery/start state transitions with recipient idempotency and uncertain-outcome recovery. Do not expose these store methods directly to model tools or UI. Exact-head CI pending; no local tests run or pass claimed.

Lease recovery regression follow-up on #1585: the test now advances the persisted claim expiry to a deterministic past timestamp, confirms another dispatcher reclaims the same reservation with an incremented attempt count and new token, and confirms the previous claimant's token cannot release the new claim. Commit `eda72ef`. This is a deterministic store-level expiry regression, not an integration test of a running dispatcher or device placement verifier.

### Handoff claim lifecycle hardening — 2026-12-18 (continued)

PR #1585 adds token-fenced lease renewal (`renew_handoff_dispatch_claim`): only the current claimant/token may extend an unexpired reserved claim; an expired token cannot revive itself. Terminal or failed source-task transitions now atomically cancel still-`reserved` outbox rows and clear claim metadata in the same workflow-store transaction. Already delivered/started/uncertain rows are deliberately not rewritten; they require explicit reconciliation rather than silent cancellation. Regression tests cover renewal, wrong-claimant denial, expired-token rejection, and terminal cancellation of a claimed reservation.

Commits: `3b6776a` (terminal reservation cancellation), `7744ce3` (renewal), `b84a333` and `ab5934e` (renewal tests), `fbe4ba1` (terminal cancellation test), `7453d40` (NUL validation correction).

The outbox remains a reservation/claim mechanism only. No trusted delivery adapter, recipient acceptance, device/cloud placement verifier, or exactly-once side-effect guarantee has been added. Exact-head CI must be observed before treating this increment as validated.


### 2026-12-18 — exact-head CI refresh after handoff lifecycle hardening

- PR #1585 head `7453d40dd440ed4752f4c90625f84d485511c4ce`: workflow runs are present, but every visible job is queued or pending at this observation. No result is attributed to the new renewal/cancellation commits.
- PR #1590 head `b1a24c1da1ef8d6482cea738028e97eaabfe75fa`: no pull-request workflow runs were returned by the exact-commit query. This is unknown/not observed, not a pass.
- PR #1595 head `b2679af1b253a6f5119fd59d5b5387c502b3d0da`: no pull-request workflow runs were returned by the exact-commit query. This is unknown/not observed, not a pass.
- PR #1598 head `baa4353857531b5f006a5c8631218f61ff5527dc`: event inbox, agent lifecycle, durable workflow store, hosted specialist control plane, approved activation, execution evidence, workflow safety, manifest catalog, dependency audit, authentication regressions, and erasure ledger safety reported success; owner-memory, inference encryption, capability contract, specialist coordinator, worker recovery, read tools, API/runtime composition and quality gate remained queued. This is partial focused evidence only, not a full suite or production acceptance.
- Next safe #1585 increment is not to mark reservations delivered by a bare store call. Delivery must be a typed trusted boundary that revalidates the exact activation generation and authenticated execution placement before a token-fenced state transition; recipient start must be idempotent and distinguish delivered-not-started from uncertain external effects.
- Next #1590 increment is typed host composition of the KnowledgeSearchToolHandler inside the strict owner-scoped authorized loop, with the same security context/gateway and trusted workspace resolver. Do not loosen the strict production feature gate.
- Next #1595 increment is task-event identity derivation and reconciliation across restart/revocation boundaries; preserve cursor-on-success and idempotent event replay, and do not imply a cross-database atomic transaction or weight training.
- All statuses are observations at this exact commit set. No local tests, merge, release, production readiness, or AGI/ASI capability is claimed.


## Expanded legacy capability audit — 2026-12-18

This pass expanded the audit beyond the current 1585–1600 integration work. The following open PRs were inspected through metadata and patch/file lists. They remain drafts on older or stacked bases; GitHub's mergeable flag is not an integration or security approval.

| PR | Capability found in the patch | Recovery decision |
|---|---|---|
| #1308 | Linux worker service entrypoint, deployment-owned runtime bootstrap, systemd hardening, inert-by-default worker | Preserve as the worker deployment lineage; port only after verifying current ProductionWorkerRuntime and service shutdown contracts. |
| #1309 | Linux API service entrypoint, deployment-owned ASGI bootstrap, systemd hardening, verified PostgreSQL TLS in production security runtime | Preserve as the API deployment lineage; reconcile with current API runtime and production-security ownership before porting. |
| #1326 | Separate workflow/delegation PostgreSQL connection roles and verified TLS for both worker pools | Security-critical; compare with current database-role matrix and ensure least-privilege grants are independently exercised. |
| #1327 | Migration DSN from systemd LoadCredential, verified TLS, migration service hardening | Preserve for OCI operations; do not reintroduce environment-file secrets or merge the branch without migration executor review. |
| #1337 | PostgreSQL service-role isolation proofs across authorization audit, conversation store, delegation, alerting and security ingestion | High-value security evidence; reconcile against current schema and role names rather than copying old SQL assumptions. |
| #1342 | Migration lifecycle domain contract and recovery tests | Merge-conflicted and stacked on older migration-role work; recover tests/contracts selectively after #1327/#1337 dependencies. |
| #1389 | Deterministic learning insight engine | Candidate source for #1595; compare data contracts and consent semantics before any selective port. |
| #1521–#1523 | Owner-managed external skill quarantine lifecycle and persistent authorization in the composed runtime | Recover only after exact skill-instance identity, manifest digest, review/revocation, and OS sandbox boundaries are preserved. |
| #1558, #1562, #1569 | Specialist governance UI, activation-gated local workers, authenticated owner-scoped event inbox API | These are already represented in the #1585 stacked integration lineage; do not duplicate or merge side branches independently. |
| #1579 | Bounded specialist result validation and explicit agent allow-list | Verify its exact-base relationship to #1585 and preserve result validation before provider output is committed. |
| #1589 | Model-independent intelligence status and ASI research roadmap | Keep as evidence/evaluation documentation, not an execution dependency or claim of AGI/ASI capability. |

### Deployment recovery dependency order

1. Reconcile #1326, #1327 and #1337 service-role/TLS/credential contracts first; keep migration, API, worker, audit-reader and audit-writer credentials separate.
2. Reconcile #1308 and #1309 service entrypoints against the current API/worker runtime lifecycle and production security context. Require a real deployment-owned bootstrap, readiness checks, bounded shutdown and exact OCI host acceptance.
3. Recover #1342 migration lifecycle tests only after its credential and role dependencies have been resolved.
4. Recover #1389 learning insights into #1595 only where source-event identity, consent, owner isolation and replay guarantees match the current ledger.
5. Recover #1521–#1523 skill capabilities only through the current approved-manifest and exact-instance authorization chain; external Python remains quarantined until a real OS isolation boundary is available.

### Implementation-language policy for Yuki

Python remains the canonical application/control-plane language for API, orchestration, providers, memory, learning, security policy and most tests. Additional languages are capability-specific, optional build targets—not a rewrite requirement:

- Rust: preferred for a separately packaged Windows/native companion boundary, credential-store adapters, local IPC and carefully scoped filesystem/process primitives where a native binary materially improves isolation or reliability.
- TypeScript: web workspace, desktop/web UI and typed API client contracts.
- C++/CUDA: only for measured GPU kernels or local inference/runtime integration that has a supported hardware target and benchmark.
- Triton: optional GPU kernel path when profiling demonstrates a bottleneck and a reproducible GPU CI runner exists.
- JAX: research/evaluation and optional local optimization experiments; not required by the production control plane.
- Mojo/MAX: experimental optional backend only after toolchain maturity, deployment packaging and benchmark evidence; never a mandatory install dependency.
- C++ (CPU): use only where profiling justifies native acceleration and a stable Python boundary is defined.

No user-facing capability should require every language runtime to be installed. Each optional backend needs a feature flag, pinned toolchain/dependency, deterministic fallback, cross-platform packaging decision, benchmark and security review before activation.

### Learning without mandatory model training

Daily conversations and tasks can improve Yuki's usefulness without changing foundation-model weights by retaining consented preferences, structured task outcomes, approved memories, retrieval indexes, reusable plans and measured tool/provider reliability. These mechanisms adapt context and workflow selection; they do not create AGI/ASI or guarantee autonomous intelligence gains. Model-weight fine-tuning remains a separate optional research pipeline requiring explicit model-training consent, curated data governance, evaluation, rollback and release approval. No silent online weight updates.

### Audit limitations

This is an expanded metadata and patch inventory of the named open PRs, not a line-by-line review of every historical branch. No old PR was merged, no production deployment was performed, and no full test suite was executed by this review. Every recovered capability must be ported against the active integration base, tested on its exact resulting commit and kept disabled until its operational trust boundary is proven.


### Exact-head verification refresh — 2026-12-18 (16:09 UTC)

- #1585 head `7453d40dd440ed4752f4c90625f84d485511c4ce`: 34 visible workflow jobs were all queued or pending. No completed result observed for this head.
- #1598 head `baa4353857531b5f006a5c8631218f61ff5527dc`: focused successes observed for durable event inbox, agent lifecycle, durable workflow store, hosted specialist control plane, approved activation, execution evidence staging, workflow safety, specialist manifest catalog, dependency audit, authentication regressions, consent-aware learning and erasure ledger safety. Owner-memory security, inference encryption, capability contract, specialist coordinator/worker recovery, read tools, API/runtime composition and full quality gate remained queued. This is partial CI evidence only.
- #1590 head `b1a24c1da1ef8d6482cea738028e97eaabfe75fa` and #1595 head `b2679af1b253a6f5119fd59d5b5387c502b3d0da`: exact-commit pull-request workflow lookup returned no runs. Treat as not observed, not pass.
- The expanded audit documentation was committed to this branch as `241a48012872f6b92f5d8b8e4784020ddf463349`; the language/learning architecture policy was added as `46938e57605596d755d17519c6936444c86ec493`.
- No local tests, merge, deployment, full historical code review or production readiness claim is made. Exact-head checks must be rerun/observed after any subsequent code change.


### Structured feedback API idempotency — 2026-12-18

- PR #1595 now accepts an optional `source_event_id` on authenticated `POST /v1/learning/feedback`. The API rejects unknown fields, blank/non-printable/oversized IDs and secret-like identifiers; it continues deriving the coarse outcome from the numeric rating and rejects mismatches.
- The trusted service receives the event ID and the existing owner-scoped experience ledger enforces replay semantics: identical replay creates one signal; conflicting reuse is rejected without changing the stored signal. Requests omitting the optional ID preserve legacy append behavior.
- Added API regression coverage for identical replay, conflicting reuse and malformed/secret-bearing identifiers.
- Runtime commit: `a041fad663c02546ca0f5ec56fac7ebe46297802`; regression test commit: `8fc70b27f74b7f13e70752237947a5a2f0746946`.
- Exact-head workflow lookup for `8fc70b27f74b7f13e70752237947a5a2f0746946` returned no pull-request or push runs. This is unobserved CI, not a pass. The capability remains in an open draft PR and is not production acceptance.


### Learning feedback API error semantics — 2026-12-18

- Reused source_event_id with conflicting content now returns HTTP 409 feedback_event_conflict, distinct from malformed feedback (400), consent denial (409 learning_consent_required) and unexpected ledger/service failure (503 learning_unavailable).
- The API catches the specific ExperienceStoreError conflict without returning exception text; unexpected exceptions are redacted and mapped to service unavailable rather than incorrectly reported as client input errors.
- Added regression asserting the conflict status/body and a simulated ledger outage that verifies no private exception detail is returned.
- Commits: cecd21334dcb9a0ddee22d178c13edd419e770fb, 232c34aaaba5d1ba821a1d783fd3d7eec9f9124d, e20d095a6293475362eae224822d27678169e21b.
- Push workflow lookup for the latest commit returned pending/queued jobs; no pass claimed.

### Deployment and integration implementation constraints

- #1308/#1309 remain an older stacked Linux service lineage; #1326/#1327/#1337/#1342 are a separate older PostgreSQL role/credential/migration lineage. They have not been rebased or ported in this batch.
- Before selectively porting them, compare exact service lifecycle, runtime import graph, config ownership, DB connection factory, role grants, TLS identity verification and migration executor against current main and active integration branches. Old PR head/base metadata alone is insufficient evidence that code is compatible.
- The next safe implementation unit is a small typed production-composition boundary or an isolated deployment adapter with tests—not a wholesale merge of the stacked legacy branches.


### Handoff expiry enforcement at outbox claim — 2026-12-18

- Added a dedicated normalized `expires_at` column to `task_handoff_outbox`, with a migration that backfills valid timezone-aware expiry values from existing schema-v1 payloads. Malformed or missing legacy expiry remains NULL and fails closed.
- Atomic reservation claim now checks the source handoff expiry inside the same `BEGIN IMMEDIATE` transaction. Expired, malformed, naive, or missing expiry rows are moved to `cancelled` and have claim metadata cleared; they are never returned to a dispatcher.
- New reservations persist the validated source expiry. Reservation listings and claim results expose the normalized deadline for trusted orchestrator inspection.
- Added regression coverage for a reservation that expires after claim release, and updated the terminal-cancellation fixture to include a valid expiry.
- Commits: `a6c6e91db6def79dbfa47691d9ebb46036f7b008`, `c9ee1482c0cb6fcf9c3279cf50817cea6f424719`, `c43a9e0f6ca3dfa8bbafe4088570a27967f3b067`.
- This closes only the claim-after-expiry gap. It does not implement recipient delivery, placement verification, activation-pin revalidation, or external side-effect exactly-once semantics.
- Exact-head push workflows were queued/pending at last lookup; no pass claimed.


### Knowledge search policy-revision TOCTOU fence — 2026-12-18

- The production Knowledge adapter now snapshots the exact central policy revision used for its `knowledge:search` authorization decision and rejects/discards retrieved results if the host policy revision changes before response construction.
- The adapter already re-resolves the authenticated human principal after retrieval; it now requires both principal identity and policy revision to remain unchanged.
- Added regression that mutates the policy revision during repository search and verifies that no retrieved evidence is returned.
- Commits: `ca8d58584ae774612d06cc2646f285faca8a3ddd`, `951b4c5105fe5bda808f3b0108e59053b51fb125`.
- This hardens the request-scoped adapter but does not yet wire it into strict production runtime composition; that remains blocked on typed composition and end-to-end API authorization tests.


### 2026-12-18 — owner-authorized specialist handoff dispatcher boundary

PR #1585 now exposes a TaskRuntime boundary for claiming, renewing, and releasing reserved specialist handoff dispatches. Each operation requires the explicit `task:handoff:dispatch` capability; claims derive the owner digest from the authenticated actor, and renewal/release are fenced by both that owner digest and the exact claimant/token. Resource authorization for claim maintenance includes the dispatch identifier. Regression coverage exercises denied callers, cross-owner claim isolation, token/claimant mismatch, renewal, release, and reclaim.

This is intentionally only an authenticated reservation-claim API for a trusted dispatcher. It does **not** deliver to a recipient inbox, revalidate the target activation pin, prove local/cloud/device placement, start recipient work, or guarantee exactly-once external effects. No public API or model-facing tool exposes this boundary. A future dispatcher must verify trusted device identity and placement, commit a durable recipient inbox entry before acknowledging delivery, and preserve the crash/uncertain-outcome rules already documented above.

Implementation commits on PR #1585:
- `6411f04308e316c6b5be83e4308cac804f94739e` — runtime owner-authorized claim/renew/release methods.
- `f18c10e3518bf0cc49a86d8db7dd853cfbe99921` — initial regression coverage.
- `eade78307804ed16a1615dc6111cc15d729cafc3` — owner-digest fencing in store claim maintenance.
- `59a61944d67615a8987680dc602adccd067f5d85` — runtime passes authenticated owner digest.
- `5cb5a29e746ebbd3033ec888cc693a2f29e90f3f` — corrected activation fixture.
- `a23b38efed8fcd8c06946c3413ec0dd43c2ae217` — cross-owner regression.
- `46021a8fa4f85585183caa292e6d891e2741142c` — dispatch-resource authorization for renewal.


### 2026-12-18 — durable specialist recipient inbox delivery boundary

PR #1585 now adds a durable `task_handoff_inbox` table and a trusted `TaskRuntime.deliver_handoff_dispatch` boundary. Delivery requires the explicit `task:handoff:deliver` capability, a configured recipient-device/placement verifier returning literal `True`, and an exact currently active specialist activation pin. The workflow store then uses one SQLite transaction to validate the owner-scoped dispatch claim, deadline and non-terminal source task, insert a unique recipient inbox record keyed by the stable dispatch key, and change the outbox state from `reserved` to `delivered`. A retry for the same authenticated owner and device returns the existing receipt; a different device is rejected. Placement denial leaves the reservation undelivered. Expired delivery is cancelled durably before returning an error.

This is **durable inbox insertion plus dispatcher acknowledgement only**. It is not a recipient polling/claim API, device credential implementation, recipient execution, completion acknowledgement, or exactly-once external side-effect guarantee. The placement verifier and activation registry must be supplied by trusted composition; the active-pin check is point-in-time and is not atomic with the task database. Until real authenticated device identity, placement, recipient-consumer and Windows/OCI integration tests exist, production compositions must not enable delivery. No model-facing dispatch endpoint was added.

Implementation commits on PR #1585:
- `892b33b49cf802090a035f8a5472ba09491056fb` — inbox schema and atomic delivery transaction.
- `66944aed8f9d205c1474f085c4b93b12ef5c857c` — runtime verifier and activation-pin gate.
- `cec30e36063ef206581d118faedca7aec243af3c` — owner-scoped dispatch lookup for safe retry.
- `2391e6cc467af7096fe054156f443884085dbf19` — idempotent runtime delivery retry.
- `4f5d55bd9afa3f2e7d4faac556b371355a420ef1` — delivery/replay regression coverage.
- `5da4e2599000ae3254d7ab79bd97a381448ea0ad` — claim-expiry recovery delivery test ordering.
- `448b838a61df7dc895364479a851f15a477c34fc` — placement-denial regression.
- `6b07ca565931316166a26198eb01837577f3b267` — persist expired-dispatch cancellation before returning the error.


### 2026-12-18 — recipient inbox claim and durable start acknowledgement

PR #1585 now includes an authenticated recipient inbox claim path. `TaskRuntime.claim_handoff_inbox` requires `task:handoff:receive`, owner-scoped inbox lookup, recipient-device/placement verification, and the exact active specialist activation pin. The store leases one inbox item to the bound device worker with an opaque claim token, bounded lease, and attempt counter; an unexpired competing claim is not duplicated, and expired/malformed source handoff deadlines cancel the item rather than dispatching it. The inbox lease is distinct from the dispatcher outbox lease.

A recipient can acknowledge start only with `task:handoff:start`, the same owner/device/claimant/token fence, a rechecked device-placement verifier, and a second active activation-pin check. The store transaction checks the source handoff expiry and source task terminal state before moving `claimed` to `started`; duplicate or stale start acknowledgements fail. This establishes a durable responsibility boundary, not proof that the handler actually began or completed. Started items are deliberately not auto-reclaimed: a crash after start is an uncertain outcome requiring explicit reconciliation. Recipient execution, completion/failure acknowledgement, cancellation reconciliation, and cross-device authenticated identity adapters remain open. Production delivery remains disabled until trusted device identity and OCI/Windows integration tests exist.

Implementation commits on PR #1585:
- `d3edb5f0d60925bc9a3f612e31e8e45584202b5e` — inbox claim schema migration and device-bound lease claim.
- `f6b8315514218ff81f97d39c8f654bec87406b3e` — authorized runtime inbox claim with placement and activation checks.
- `3738d0822cb99a9e4d2f507af896803dc5fe2b34` — recipient inbox claim regression coverage.
- `078baefbc58ef2a6d0a4295b4a04c351fa4f6079` — durable start acknowledgement fenced by claim token.
- `e1a40f8035d7839cab71862056481b56203e2182` — runtime start authorization and placement check.
- `1f50b5571fe0d0295f6e963345d76ca772023cf7` — start replay regression coverage.
- `2d8b78aa869656ad2a17a6b377e2213aa56b911f` — source expiry and terminal-task check at start.
- `4b1e23a547d11351be5926456aeeb0eaebe5f63a` — recheck active specialist activation pin at start.
- `d68e25f126eb8d7923417b2e411b395a08d99311` — start-boundary regression updated for activation verification.


### 2026-12-18 — recipient inbox delivery/claim/start chain exact-head CI snapshot

The latest PR #1585 head is `d68e25f126eb8d7923417b2e411b395a08d99311`. Its exact-head push workflows were created but remained queued at the latest check: execution evidence staging, consent-aware learning regressions, authentication/login abuse, dependency manifest audit, durable workflow store, workflow engine safety, Yuki quality gates, and inference payload encryption. The prior run set for `6b07ca565931316166a26198eb01837577f3b267` was cancelled after the new push superseded it; this is not a pass or failure signal for the code. PR #1585 remains open/draft; GitHub's mergeable metadata was true at the latest check, which is not a substitute for CI, review, or parent-branch integration.

The latest recipient-side implementation commits are `d3edb5f0`, `f6b83155`, `3738d082`, `078baefb`, `e1a40f80`, `1f50b557`, `2d8b78aa`, `4b1e23a5`, and `d68e25f1`. No local test runner is available in this session; await exact-head CI and inspect any failure logs before further extension.


### 2026-12-18 — parallel recipient identity and Knowledge/learning API hardening

**Specialist recipient identity (#1585):** Recipient inbox claiming and start acknowledgement now require a separate host-supplied `handoff_recipient_verifier(owner_id, inbox_item, recipient_device_id, claimant_id)` in addition to device placement verification. The callback must bind the presented worker identity to the authenticated owner/device and exact target specialist; only literal `True` is accepted. Missing verifier fails closed. Both claim and start re-run the worker-identity verifier. This closes the gap where `claimant_id` was previously only a caller-supplied label, not authenticated worker identity. The verifier is still an integration seam, not a concrete signed device/workload credential implementation. Commits: `e214833425cdcf71b01947357ad06d2700f5c955`, `3f671c6141e693c9875056bd67ecdf1c9daa736c`.

**Knowledge Core (#1590):** Corrected `_authorize_workspace`'s return annotation to `tuple[Principal, str] | None`; it returns the authorized principal and exact policy revision snapshot, which are revalidated after repository access. Commit: `9f1a74fa781b8d7816f21447f4c2cbf9013570d5`.

**Learning API (#1595):** The GET learning recommendation route now accepts exactly one canonical task-type path segment, rejecting nested path suffixes instead of accidentally interpreting the last segment as the task type. Added regression coverage. Commits: `d798893cefc442df1fd8e64f49786aaa5d2a1d95`, `5df5938e7f1898f3522e524bccfee82470e76343`.

These are targeted boundary hardenings, not production integration completion. Exact-head CI must run on the new commits; no local tests were executed in this session.


### 2026-12-18 — exact-head CI refresh after parallel hardening batch

- PR #1585 head `3f671c6141e693c9875056bd67ecdf1c9daa736c`: eight exact-head push workflows exist; all were pending/queued at the latest poll. No pass claimed.
- PR #1590 head `9f1a74fa781b8d7816f21447f4c2cbf9013570d5`: workflow engine safety and dependency manifest audit succeeded; execution evidence, auth regressions, durable workflow store, inference encryption and quality gates remain queued. Earlier focused successes on this head remain valid; no complete quality-gate result.
- PR #1595 head `5df5938e7f1898f3522e524bccfee82470e76343`: durable workflow store succeeded; learning regressions, workflow safety, auth, dependency audit, execution evidence, inference encryption and quality gates remain queued. Prior successes on the older `e20d095` head do not validate this newer head.
- PR #1585, #1590 and #1595 remain open draft. GitHub mergeable metadata is not CI or integration approval. No local test execution was available in this session.


### 2026-12-18 — recipient inbox terminal-source cancellation

PR #1585 now cancels a delivered specialist inbox item before recipient claim when its owner-scoped source task is already terminal. If the source becomes terminal after claim but before start acknowledgement, the same transaction cancels the exact active claim and clears its token/claimant/expiry metadata. Regression coverage was added for both timing windows. Commits: `faa5dbe87e3aa80d8cf66d1c85e010b7af5fc3e4`, `dde06bc6d45cdaa07a66907405ddcf2e7194db07`, `333ff1de269e719d579f7cea017292c0cd033872`, `6bc8350cd0480e36b3e6892d7e8135db95759c33`, `9f4412710ca5374611aad94800b3becdc9a93548`. This prevents stale inbox work from being newly claimed or started; it does not implement specialist handler execution, signed worker identity, completion/failure receipts, or crash reconciliation. Exact-head CI on `9f4412710ca5374611aad94800b3becdc9a93548` is queued/pending at this snapshot; no test result is yet confirmed.


### 2026-12-18 — delivery-time terminal-source cancellation

PR #1585 now also cancels a still-reserved, actively claimed outbox dispatch when the owner-scoped source task is terminal at the delivery boundary. The transaction clears claim token, claimant and lease expiry, commits the cancellation, and only then reports delivery as ineligible; this avoids rolling the cleanup back with the error. Regression coverage asserts the reservation is cancelled and its claim metadata cleared. Commits: `399f1e006bddb032198a70c455b12653ed38507b`, `41578d41f6fb28ab4fed1b959d86b1a6192e9141`. Latest exact-head push workflow snapshot on `41578d41...` shows the execution-evidence workflow queued; no test result is confirmed yet. This remains lifecycle safety, not recipient handler execution or crash reconciliation.


Follow-up on the same #1585 boundary: dispatcher claim now checks the owner-scoped source workflow state inside the claim transaction. Missing or terminal source tasks cause the reservation to be cancelled with claim fields cleared, rather than being handed to a dispatcher. A regression test covers terminal-source rejection before dispatcher claim. Commits: `a706f9776f66d4b67312dee38f8613bf6cceeea0`, `c57a9cbf90f98c23f59c55951d5505bb206d5660`. This complements delivery-time and recipient-start checks; it still does not provide recipient execution, signed identity adapters, or terminal handoff receipts.


### 2026-12-18 — recipient worker identity boundary audit

PR #1585 received three additional recipient-boundary corrections:

- Delivery now passes the verified owner-scoped dispatch reservation to the worker identity verifier (rather than an undefined inbox-item variable). A denial regression proves no inbox delivery is created and the outbox remains reserved. Commits: `77f3159f4393979aaf40053ec96019ae50ca8741`, `ea9aedb9fbaab785bed9b5512e694b0cf35e588e`.
- Start acknowledgement now invokes the configured worker identity verifier before activation-pin validation and durable start. A regression proves a denied worker cannot acknowledge start with an otherwise valid device and claim token. Commits: `32ab6402007ca637053deac19993434740df5970`, `8da35374f281cd4d9fdfe06914582ff3d64b1953`.
- Recipient inbox claim now explicitly requires both device-placement and worker-identity verifiers. Missing worker identity configuration fails closed before claim; regression added. Commits: `66fa084110999dd20c8b9deb0ed711c5852859d`, `fec64432faf3aa3142c7a846d9772247ad7e71d7`.

The verifier callbacks remain integration seams. Production still requires concrete signed device/workload credentials bound to owner, device, claimant and exact target specialist. Recipient execution, completion/failure receipts, execution lease renewal, crash reconciliation and Windows/OCI integration tests remain open. No completion or exactly-once external side-effect guarantee is claimed.


### 2026-12-18 — legacy capability file inventory and launcher recovery decision

A fresh changed-file inventory confirms these are substantive, dependency-linked capabilities rather than duplicate PR titles:

- **#1308 Linux worker service:** `automation/worker_service.py`, `scripts/run_worker.py`, systemd unit example, operations guide and service tests. It loads an explicit deployment-owned factory, requires `ProductionWorkerRuntime` and `ProductionSecurityRuntime`, checks readiness, runs bounded cycles, and closes worker/security resources on shutdown.
- **#1309 Linux API service:** `api/production_service.py`, production security runtime composition, loopback-only bind default, explicit deployment bootstrap, systemd unit and factory/readiness tests. It depends on #1308's worker-service branch as its PR base in the current stack; preserve this dependency.
- **#1326 PostgreSQL worker-role separation:** production worker runtime and role-isolation tests; base branch supplies PostgreSQL endpoint identity.
- **#1327 migration credentials:** migration executor, systemd credential example, operational guide and migration tests; stacked on #1326.
- **#1337 PostgreSQL service-role isolation:** broad security matrix across authorization audit, conversation storage, delegation, alerting, workload key registry, security ingestion and corresponding role-isolation tests/workflows.
- **#1342 migration lifecycle:** provider-neutral migration lifecycle contract plus PostgreSQL adapters, task/worker lifecycle and migration tests. It is stacked on the PostgreSQL migration executor role-isolation branch and is not mergeable at this snapshot.
- **#1389 learning insight engine:** durable experience store, deterministic insight engine, tests and continuous-learning documentation; integrate only through #1595's consent, owner-scope and replay/idempotency boundaries.
- **#1521 owner-managed skills:** external skill catalog, skill packs, provider health, CLI and catalog tests.
- **#1523 persistent skill runtime:** approved skill runtime, plugin loader, skill registry/catalog, application runtime and integration tests; stacked on #1521.

**Closed, unmerged launcher PR #1522:** its exact head is `1b1b9c2f66863b2a45e68dbb8641417260766db2`; its `main.py` is a 610-character stdlib-first dispatcher to `yuki_cli.run_cli` or `integrated_terminal.main`. Current default-branch `main.py` is a 30 KB integrated runtime with extensive optional feature imports. The old launcher must not replace current `main.py` until the interactive terminal, CLI, startup, optional dependency and backward-compatibility contracts are reconciled. The architectural direction remains a stdlib-only lazy launcher with business logic in dedicated modules, but recovery must preserve every currently supported command and startup behavior. The old PR is closed and unmerged; it is not currently an open integration target.

No legacy PR in this inventory is considered production-integrated merely because its branch exists or GitHub reports mergeable metadata. Resolve shared-file overlap and dependency bases, run exact-head CI, and retain deployment/credential acceptance gates before merge.


### 2026-12-18 — repair legacy worker PR tests against current fail-closed authorization

Inspected the failed CI logs for the #1308/#1309 stacked Linux service branches. Two specialist-worker regression tests expected a denied central authorization or unavailable audit sink to mutate a queued task to `failed`. The current worker correctly authorizes before claiming work and raises a redacted `PermissionError`; it does not consume or mutate the queued task when authorization/audit is unavailable. Updated those tests to assert the denial, no handler invocation, and unchanged queued task state.

A second failure in `tests/test_production_worker_runtime.py` was fixture drift: the production factory now requires a verifier implementing `verify()`, but the missing-worker-identity test supplied a bare `object()`. Added a minimal verifier fixture so the test reaches the intended invalid-worker-identity assertion instead of failing earlier on missing verifier configuration.

Commits on #1308 branch:
- `993026f5387c692a59949f0a77e02f53b1b359a9` — central-denial and audit-outage tests now assert pre-claim fail-closed behavior.
- `e054662ec6a953af19e1442804a4b2afe8a8eefc` — production worker fixture supplies the required verifier interface.

The exact-head push checks for #1308 are queued; no pass is claimed yet. The #1309 dependent branch remains non-mergeable against its current base and must be refreshed only after the #1308 worker branch and dependency chain are validated.

The #1585 integration branch now has five completed successful focused checks (workflow safety, execution evidence, durable workflow store, dependency audit and authentication); learning, inference encryption and quality gates are still queued. This is not a full-suite pass.


### 2026-12-18 — cross-branch CI and mergeability snapshot

Latest queried branch-head status (not a merge approval):

| PR | Head / state | Current CI observation | Integration note |
|---|---|---|---|
| #1308 | `e054662e`, open draft, mergeable metadata true | Four exact-head checks queued after test repair | Recheck worker and quality suites before advancing stack |
| #1309 | `ddedef27`, open draft, mergeable metadata true | Previous merge-ref run had multiple dependent suite failures | Stacked on #1308; refresh only after parent validation |
| #1326 | open draft, mergeable metadata true | Not re-polled in this snapshot | PostgreSQL endpoint identity parent still matters |
| #1327 | open draft, mergeable metadata true | Not re-polled in this snapshot | Depends on #1326 |
| #1337 | open draft, mergeable metadata true | Not re-polled in this snapshot | Service-role matrix dependency |
| #1342 | open draft, mergeable metadata false | Not re-polled in this snapshot | Migration executor role-isolation parent unresolved |
| #1389 | open draft, mergeable metadata true | Not re-polled in this snapshot | Integrate through consent-aware #1595 only |
| #1521 / #1523 | open drafts, mergeable metadata true | Not re-polled in this snapshot | Skill lifecycle parent/child chain; verify sandbox and approval gates |
| #1590 | `9f1a74fa`, open draft, mergeable metadata false | Five focused checks succeeded; inference encryption and quality gate queued | Knowledge strict production composition still missing |
| #1595 | `5df5938e`, open draft, mergeable metadata false | Five focused checks succeeded; learning, inference encryption and quality gate queued | Learning adaptation remains advisory/consent-bound |
| #1598 | `baa43538`, open draft, mergeable metadata true | Seven focused checks succeeded; quality gate queued | Account erasure still lacks production signed receipts and remote deletion integration |
| #1600 | `2f18d7b9`, open draft, mergeable metadata true | Six focused checks succeeded; quality gate cancelled | Local OAuth credential erasure only; no remote grant revocation or account-wide deletion |
| #1585 | `fec64432`, open draft, mergeable metadata true | Five focused checks succeeded; learning, inference encryption and quality gate queued | Specialist handoff recipient completion/reconciliation is not implemented |

GitHub's mergeable field is advisory and does not establish semantic compatibility, branch ancestry correctness, successful full-suite CI, or production readiness. "Not re-polled" is intentionally not represented as a pass. Exact-head CI should be polled again after queued jobs finish, and cancelled/interrupted full suites require clean reruns before acceptance.


### 2026-12-18 — recipient inbox lease renewal and current validation boundary

PR #1585 advanced the recipient-side inbox lifecycle with a renewable pre-start claim lease. The store renewal is transactional and fenced by owner hash, inbox ID, recipient device, claimant, opaque claim token and an unexpired lease. Within the same transaction it checks the source task is still non-terminal and the persisted handoff expiry is valid; renewal is capped at that source expiry. The TaskRuntime wrapper rechecks the owner authorization grant, device-placement verifier, recipient worker-identity verifier and exact active specialist activation pin before it delegates to the store.

Commits on #1585:
- `0d31577eb35811cea34667984223d614ceeb00d2` — durable recipient inbox claim renewal.
- `1fd6968eae999669b841a221728ec949f6845fed` — owner/placement/worker/activation authorization wrapper.
- `80df3ad7f098c8007bd37936b02c307e0cdb395f` — renewal and stale-token regression coverage.
- `5cfdef3aea093458a88dae5495bce3e44fc8c29b` — NUL validation correction.
- `7668d109f84f3a58e935a4ad10825439b2f4f8ab` — cap renewed lease at source handoff expiry.
- `21e395f203e1649ebd0ff7599258a8341fc6c653` — regression asserts renewal cannot outlive handoff expiry.

This remains a **pre-start lease renewal only**. It does not mint an execution credential, authorize handler execution, acknowledge completion/failure, or reconcile an uncertain external side effect. The recipient start acknowledgement still clears the pre-start claim token and transitions the inbox row to `started`; the next protocol increment must create a separate durable execution identity with explicit expiry, replay fencing and authenticated completion/reconciliation semantics. Do not reuse the pre-start claim token for execution receipts and do not promise exactly-once external effects.

Exact-head CI for #1585 commit `21e395f203e1649ebd0ff7599258a8341fc6c653` has been triggered; no result is claimed yet. The durable workflow-store check from the preceding #1308 run succeeded, while its quality-gate matrix was still in progress at the last poll. Keep both PRs open and draft until exact-head validation completes.


### 2026-12-18 — CI runner interruption distinguished from a product-test failure

The #1595 quality-gate run `50297339280` reported the Ubuntu Python 3.11 unit-test job as failed, but inspection of job `155145004864` shows the runner received a shutdown signal and the process exited with code 143 while the suite was running. The visible test output through that point was passing; there is no failing assertion or traceback in the retrieved tail. Treat this as an interrupted/infrastructure-ambiguous run, not evidence of a learning regression and not a successful full-suite pass. Request a clean exact-head rerun before acceptance.


Additional #1585 recipient-claim expiry regression: commit `1330e9e9adbb2abae2bd6b923f07669176815872` adds coverage for an inbox claim whose claim lease remains live after the source handoff expiry. Renewal must return no lease and atomically cancel the row, clearing the claim token, claimant and lease expiry. Exact-head CI has been triggered; no pass is claimed.


### 2026-12-18 — recipient execution credential issuance (not handler execution)

PR #1585 adds the next recipient lifecycle boundary:
- `task_handoff_inbox` now migrates execution lifecycle fields: state, SHA-256 token hash, claimant, lease expiry and issuance timestamp.
- `WorkflowRunStore.issue_handoff_execution_lease` mints one cryptographically random, one-time credential only for an already-started, owner/device-scoped inbox row whose source task remains non-terminal and whose versioned handoff expiry remains valid. Only the token hash is persisted; the raw token is returned once. Lease expiry is capped at the handoff deadline.
- Invalid/expired source evidence or a terminal/missing source moves an unissued started row to `uncertain` and returns no credential. Existing active/uncertain issuance cannot be replayed or silently reissued.
- `TaskRuntime.issue_handoff_execution_lease` requires a separate `task:handoff:execute` grant and rechecks placement, recipient worker identity and exact active specialist activation pin before issuing.
- Regression coverage verifies one-time issuance, hashed-at-rest token storage, lease expiry cap, replay denial and expired-handoff fail-closed behavior.

Commits: `02980dde403ca0a5137e669d27610019b2c0488a`, `ee54fbeae5b864fb30e3c97d15fa45e1e39d757d`, `6b1952abd161a8cb58c20da9f2d28d3f5592b784`, `51212bc1d71bffbfb22222704cf12978678d63e4`, `61bca9f8e7b4d276bb131d4ee146e81bda7f7ba0`, `62be525eb046c4c96931a9690cc1120db91ad872`.

This is credential issuance only: no recipient handler is dispatched, no completion/failure receipt is accepted, no lease renewal is implemented, and no automatic recovery occurs after a crash or lease expiry. A lost one-time token leaves the execution requiring explicit operator reconciliation; do not reissue it or assume exactly-once side effects. The verifier callbacks remain integration seams rather than signed device/workload credential adapters. Exact-head CI is pending.


Execution-lease claimant binding hardening on #1585: commit `058c863669d591ffe740c86b5b3d72236cac4780` persists the exact `started_by` worker identity when the recipient claim transitions to `started`; execution credential issuance now requires that same claimant, not merely another worker that independently passes a broad specialist verifier. Commit `129f8f101c89a3461c4019cf9f3620b38c28c54b` adds a regression where a different otherwise-valid specialist worker is denied before the rightful starter receives the one-time token. Legacy started inbox rows without this provenance fail closed for execution issuance.


### 2026-12-18 — latest parallel CI snapshot after recipient execution-lease identity fence

- #1585 head `129f8f101c89a3461c4019cf9f3620b38c28c54b`: exact-head push workflow set created; quality-gate matrix had 29 queued jobs at the latest poll, no conclusions yet.
- #1308 head `e054662ec6a953af19e1442804a4b2afe8a8eefc`: three focused jobs succeeded, one Python 3.11 Windows job was running, remaining matrix jobs queued; no full-suite result yet.
- #1590 head `9f1a74fa781b8d7816f21447f4c2cbf9013570d5`: seven quality-gate jobs succeeded, six platform test jobs were running, no failures observed at this poll.
- #1595 head `5df5938e7f1898f3522e524bccfee82470e76343`: seven quality-gate jobs succeeded; Ubuntu Python 3.11 job exited during runner shutdown (exit 143, no failing assertion visible in retrieved log tail); five other platform jobs running. This remains interrupted/ambiguous, not a clean pass.
- #1598 head `baa4353857531b5f006a5c8631218f61ff5527dc`: seven jobs succeeded; Ubuntu Python 3.10 and 3.12 jobs both received runner shutdown signals during otherwise passing test output; four platform jobs cancelled and six queued. Treat the two failures as runner interruptions, not confirmed product-test defects, and do not call the suite green.

No merge/release decision should be made from partial matrix results. Obtain clean exact-head quality-gate completion, then separately verify the required deployment/database integration tests.


### 2026-12-19 — bounded recipient execution renewal and terminal receipts (#1585)

- Added a separate `task:handoff:execute:renew` authorization action. The runtime revalidates owner, device placement, worker identity, the original start claimant and exact active specialist activation pin before renewal.
- The store renews only a still-live active execution lease with the same one-time token hash and claimant, verifies the source task remains non-terminal and the source handoff deadline remains valid, and caps the new expiry at that deadline. Expired leases become `uncertain` and cannot be revived.
- Added completion/failure receipt handling behind distinct `task:handoff:complete` and `task:handoff:fail` grants. A receipt is accepted only once for the active token/claimant/device, with the original start identity, valid handoff and lease deadlines, non-terminal source task, current placement/worker verifier and exact active activation pin. Only a caller-supplied SHA-256 result digest is stored; raw output and exception text are not copied to the control-plane inbox. The token hash is cleared at terminal receipt, preventing replay.
- Regression coverage now exercises wrong-token rejection, bounded renewal, one-time successful completion receipt and replay denial, plus expiry and starter identity fences.

Commits on #1585: `56224d81573bead70a453915a9e0b6a36984dad5`, `514c32b5da10e8c3e486de4f327292d0615073d0`, `39d63bd2cd6281703694583abcf47a7c6ebb9af2`, `ff4fd8b3fe42478559de9a26cddd7999280835b9`, `204fb8a0a7f1fbd189cb5449da8ba3fc0657556e`, `03828bea8a13dc0443dbecf6d360292df4477dc7`, `cc2f2dec9031a972a86a33748ff22231613c8384`, `6aecf4e8c75cf6ac1be023a0af44467f8a75452c`, `64e98873f7c4fa02474ce55f69810096a024c305`, `2cde5a9b567e98124e5fef095f8568ffff56a70c`, `e14939dd63478d147d3a571b7f2b127aabd157a4`, `9ca6d008feb8fa9230783d24d5abc13905842809`, `490a9462b41928ca578321f4ca68d32d38aaefee`.

Remaining gaps: no recipient specialist handler execution is wired to this protocol; no signed device/workload credential adapter is provided by the current verifier callbacks; no end-to-end Windows/OCI acceptance tests, result artifact retrieval/verification, or crash reconciliation process exists. A lost token or uncertain side effect must not be retried automatically. These receipts are authenticated application-level state transitions, not cryptographic signed receipts or proof of external side effects.


### 2026-12-19 — recipient execution receipts, accelerator roadmap and CI refresh

- #1585 latest head `6f13bed0a9bc255d5b41ecbdc509834011fbb430`: execution-lease renewal and terminal receipt code pushed. Workflow engine safety has passed on the exact head; durable store, dependency audit, auth, execution evidence, inference encryption, consent-learning and full quality-gate runs are queued/pending. No full test suite conclusion yet.
- #1309 latest head `ddedef2760157c165d91784d8ac498eafc8646a8`: workflow safety, durable store and dependency audit passed. Quality gate remains incomplete; its Ubuntu Python 3.11 log shows runner shutdown during Linux sandbox evidence tests, and the Windows Python 3.11 job is still queued after rerun. No full suite pass.
- #1598 latest head `baa4353857531b5f006a5c8631218f61ff5527dc`: seven focused checks had succeeded earlier. Ubuntu Python 3.10 was interrupted by runner shutdown during otherwise passing Knowledge repository tests; eight other platform jobs were cancelled. Treat as infrastructure-interrupted, not an application assertion failure or full-suite pass.
- #1595 latest head `5df5938e7f1898f3522e524bccfee82470e76343`: focused checks passed, but the quality-gate matrix contains multiple cancelled jobs and a runner-shutdown interruption. Exact-head complete rerun remains required.
- New `docs/INTELLIGENCE_ADAPTATION_AND_ACCELERATOR_ROADMAP.md` defines the multi-language boundaries and a consented daily-use adaptation loop. Ordinary use improves retrieval, approved memories, preferences, reusable plans and tool strategy selection without foundation-model weight changes; this is not AGI/ASI. Any future fine-tuning is a separate opt-in evaluated release process.

Old PR dependency map remains open: #1308 -> #1309 for Linux runtime; #1326 -> #1327 and #1337 for PostgreSQL service roles and migration credentials; #1342 for migration lifecycle; #1521 -> #1523 for external skills; #1389 must integrate under #1595 consent/idempotency; #1590 Knowledge Core remains unmergeable until strict production composition; privacy/provider PRs #1592, #1594, #1597, #1598, #1599 and #1600 remain separate draft workstreams. Do not merge based on GitHub's mergeable flag alone; confirm branch ancestry, integration tests and full CI.


#1585 test precision update: commit `60f5f0552f4aa9ac3a30b2d3824ccff198906530` upgrades the execution-token persistence assertion from merely checking inequality to recomputing SHA-256 from the one-time raw token and asserting exact equality with the persisted digest. This makes the hashed-at-rest regression test verify the intended property directly.


### 2026-12-19 — exact-head CI and historical PR review

- #1585 head `60f5f0552f4aa9ac3a30b2d3824ccff198906530`: workflow-engine safety and dependency audit succeeded. Execution evidence, durable store, auth, encryption, learning and quality-gate workflows were pending/queued at the latest poll; no complete test-suite result.
- #1308: focused workflow, durable-store and dependency checks succeeded; full quality-gate matrix was re-queued after prior platform cancellations.
- #1309: three focused checks succeeded; quality-gate rerun is in progress. Prior Ubuntu Python 3.11 log shows runner shutdown while sandbox-evidence tests were still passing; Windows job rerun was queued. No full pass.
- #1590: five focused checks succeeded; inference-encryption run and quality gate concluded failure because platform jobs were cancelled/interrupted; no failing product assertion was identified in available logs. Full suite not validated.
- #1595: five focused checks succeeded; learning regression run was cancelled and the quality-gate matrix has many cancelled platform jobs after runner interruption. No full pass.
- #1598: seven focused checks succeeded; quality-gate matrix remains incomplete after Ubuntu Python 3.10 runner shutdown and widespread platform cancellations.
- Legacy database/service/skill/privacy PRs were re-audited: #1326/#1327/#1337/#1342 have passing focused workflows but incomplete/failed full quality gates with cancellations or runner interruption; #1521 focused checks pass but full quality gate was cancelled; #1523 and #1592 have failed quality-gate runs with incomplete platform coverage; #1594 focused checks pass but quality gate cancelled; #1597/#1599/#1591 full quality-gate runs have a single Ubuntu failure amid multiple cancelled jobs; #1600 focused checks pass but full quality gate was cancelled. Logs retrieved for representative Ubuntu jobs show runner shutdown/exit 143 during passing test output. These results are not accepted as either product failures or full-suite passes without completed reruns.

The old PR stack remains a recovery map, not proof of integrated production capability. Merge order must preserve dependency ancestry; all draft PRs remain unmerged until full CI, PostgreSQL integration, Windows/OCI acceptance and security review are complete.


#1585 additional regression: commit `e9706be5fc9a4493ec4dd06e25cb78f088082625` adds direct coverage for a terminal `failed` recipient execution receipt, asserting that only the result digest is persisted and the execution token hash is cleared. Latest #1585 head is `e9706be5fc9a4493ec4dd06e25cb78f088082625`; GitHub currently reports mergeability as false while recalculating branch integration. Exact-head workflow runs have not yet appeared in the push-run lookup, so this latest test change remains unvalidated by CI.


#1585 lease-renewal monotonicity correction: commits `51bd610574a8f0d4ede9cc85df19744b7f1eacf1` and `1b99f1699e4617deedfae259b8695d2770f646d0` ensure a renewal never shortens an already-live execution lease when a smaller renewal interval is requested; it can only extend up to the immutable source handoff expiry. A regression verifies a short follow-up renewal preserves the existing later deadline. Exact-head CI lookup is pending.


### 2026-12-19 — strict owner-bound Knowledge tool runtime factory (#1590)

- Added `build_production_knowledge_tool_runtime` in `knowledge/tool_adapter.py`. It resolves the owner through `ProductionSecurityContext.require_actor`, rejects non-human principals, binds the runtime to that exact principal and current policy revision, and registers `knowledge_search` only as a context-required tool through the central `AuthorizationGateway`.
- The adapter still derives workspace from the trusted resolver, uses the request session for live authorization, and rechecks both principal authorization version and central policy revision after repository access.
- Tests cover the per-owner guarded runtime, missing request context, real central-gateway path, workload-principal rejection and mandatory production-security context.
- This is a safe host-composition factory, not yet proof that the deployed production app calls it. The host must invoke it per owner from the trusted `ConversationService.agent_loop_for_owner` composition and provide a request-safe workspace repository. PR #1590 remains unmergeable until that integration is wired and end-to-end API tests pass.

Commits: `52b2a20689cf8bdf0712360f41a0ca2fe1d732c1`, `1f84662707b2e6b91fdc68d196fa7373816b284b`, `d424e62d5d2ed1ccceb5faa45632bd0e13b37541`, `866e239e327e9828b7d7cb9621a9d950f1aefcd9`, `63ec225d1467a3d0173fbe68be5a82a947bd1411`.

Exact-head CI has not yet appeared in the push-run lookup; no pass is claimed.


### 2026-12-19 — latest parallel CI poll

- #1585 head `1b99f1699e4617deedfae259b8695d2770f646d0`: four exact-head focused workflows succeeded (workflow-engine safety, durable workflow store, execution-evidence staging and dependency audit); authentication, inference encryption, consent-learning and the 29-job quality gate remain pending/queued.
- #1590 head `63ec225d1467a3d0173fbe68be5a82a947bd1411`: exact-head workflows were queued at the latest poll after the strict owner-bound Knowledge runtime factory and tests; no validation result yet.
- #1308: ten jobs succeeded, one Ubuntu Python 3.11 job running and two platform jobs cancelled; the full matrix is not green.
- #1309: ten jobs succeeded, Windows Python 3.11 running, Ubuntu Python 3.11 still failed due runner shutdown in Linux sandbox evidence tests; full matrix incomplete.
- #1595: eight jobs succeeded, Ubuntu Python 3.11 runner-shutdown failure, ten cancelled jobs; no complete matrix.
- #1598: nine jobs succeeded, Ubuntu Python 3.10 runner-shutdown failure, eight cancelled jobs and one Ubuntu Python 3.12 job running; no complete matrix.

The latest Knowledge runtime helper is still a host-composition seam. It does not count as deployed production integration until the host uses it per owner, wires the resulting loop into the API and passes end-to-end tests. No branch is being merged on partial CI.


### 2026-12-19 — handoff CI regression repair

- Exact-head CI on PR #1585 exposed the same recipient handoff regressions across specialist worker, task runtime, authorized retry, learning, and cross-platform integration jobs.
- Root causes were: claimed outbox rows read `expires_at` although the projection omitted that column; an expired-started-inbox test fixture omitted `started_by` and therefore correctly failed the identity fence before expiry handling; and a terminal-cancellation fixture referenced nonexistent `TaskRecord.owner_hash` rather than deriving the owner digest from the store.
- Repairs pushed to PR #1585: `48ef6647a53c7518c37fcda9b960679e6071eb20` (include expiry in claimed dispatch projection) and `ad2e523863ed6feee1f4449f653b83224f662698` (repair owner/recipient test fixtures).
- New exact-head push checks are queued/pending; do not mark this integration green until the relevant focused jobs and full quality gate complete successfully. The execution receipt path still does not execute a specialist handler or deliver its output artifact.


### 2026-12-19 — strict Knowledge search API composition

- PR #1590 now has an explicit `knowledge_search_enabled` switch in `api/runtime.py`. It is rejected unless strict central authorization is enabled; caller-supplied `tools_for_user` remains prohibited in strict mode.
- When enabled, the API advertises one fixed function schema with only `query` and bounded `limit`; no model-supplied owner, workspace, source, or scope selectors are exposed.
- The strict owner-loop wrapper verifies that the loop's guarded runtime actually registers `knowledge_search`, in addition to existing gateway, human-principal, policy-revision, and authorized-provider checks. `GuardedToolRuntime.tool_names` exposes names only, not handlers.
- Regression coverage verifies schema exposure with a guarded context-required handler, rejection when the owner loop omits that handler, and refusal to enable Knowledge search outside strict mode.
- This closes the API-schema/strict-composition blocker but still requires the deployment-owned `agent_loop_for_owner` factory to construct the per-owner runtime with `build_production_knowledge_tool_runtime`, the trusted workspace resolver, and request-safe repository provider. No live deployed wiring or end-to-end API request has yet been verified.


### 2026-12-19 — handoff dispatcher identity boundary correction

- A historical exact-head CI run exposed a conceptual test/contract error: the dispatcher claimant ID was being passed to the recipient-worker identity verifier during delivery. The dispatcher is not the specialist worker; recipient identity can only be authenticated when the device worker claims its inbox item and again at start/receipt.
- `TaskRuntime.deliver_handoff_dispatch` now requires the recipient-device placement verifier and active specialist activation pin, while the dispatcher is separately authorized for `task:handoff:deliver`. It no longer pretends to authenticate the future recipient worker before delivery. The existing recipient verifier remains mandatory at inbox claim, start, execution lease renewal and receipt.
- Regression coverage now proves delivery succeeds with device placement verification alone and that denied device placement leaves the outbox reservation undelivered. The terminal cancellation fixture now derives owner digests through the store rather than a nonexistent `TaskRecord.owner_hash` field.
- Commits on PR #1585: `ac40bfded13ddde6cf57c1059fb2b7f3757fb344` and `d85ad753e02acbd386297936ea79a024333efcbe`. Earlier CI logs refer to a pre-fix commit; exact-head verification is required before calling the lifecycle green.


### 2026-12-19 — recipient identity read projection regression

- Follow-up handoff CI showed `TaskRuntime.renew_handoff_execution_lease` could not compare the authenticated claimant with the acknowledged starter because `WorkflowRunStore.get_handoff_inbox_item` omitted `started_by` from its returned projection even though the database row persisted it.
- Added `started_by` to the owner/device-scoped inbox item projection and a regression assertion that the acknowledged specialist identity survives the store read. Commits on #1585: `a59e224912cac4e12c89af7e21ff398aaf4b5ed9`, `7793a72a52adbf30b0768f48ad12b6e39acbe845`.
- Earlier #1585 learning-matrix failures also contained an obsolete terminal fixture reference; the current branch already uses `store.owner_digest("alice")` in both claim and follow-up query. New exact-head CI is needed to verify the complete set of corrections.


- Follow-up security tightening for the #1590 API opt-in: strict composition now also requires `knowledge_search` to be explicitly classified as a context-required guarded tool, not merely present in the registered-name set. Added `GuardedToolRuntime.context_required_tool_names` and a regression that rejects a legacy non-context handler. Commits `d0d1af0281abde388c5d00f92acfbf0f778eb366`, `b5127fabbe5915a3354791c70399cc2cf21378b6`, and `87ba2c9bc740309163ff3487f3fd8b592a2d9839`. Exact-head CI has been created and is queued/pending.


### 2026-12-19 — current-head CI refresh and launcher wiring audit

- Current PR metadata refreshed from GitHub:
  - #1585 head 7793a72a52adbf30b0768f48ad12b6e39acbe845: workflow safety, durable workflow store, execution-evidence staging and dependency audit succeeded; authentication, inference encryption, consent-learning and the full quality gate were queued at the poll. No full-suite pass.
  - #1590 head 87ba2c9bc740309163ff3487f3fd8b592a2d9839: durable workflow store, execution evidence, authentication and dependency audit succeeded; workflow safety, inference encryption and quality gate were queued. This is a newer head than the earlier runtime-factory snapshot.
  - #1595 head 5df5938e7f1898f3522e524bccfee82470e76343: the inspected inference-encryption workflow had no failed jobs (Ubuntu and Windows succeeded; macOS was cancelled). The quality-gate run had multiple cancelled test jobs and did not establish a full pass. Treat the earlier aggregate failure label as incomplete/cancelled matrix evidence, not a demonstrated assertion failure.
  - #1598 head baa4353857531b5f006a5c8631218f61ff5527dc: account-erasure, auth, evidence, workflow, dependency, durable-store and inference-encryption focused workflows succeeded; the quality gate remained in progress, with one Ubuntu Python 3.10 test job cancelled and Ubuntu Python 3.12 still running at the poll. No full-suite conclusion.
  - #1599 head 6c0f7b22d2768b03f08b3a98eefbfc5ec16a13df: focused workflows succeeded. The quality-gate aggregate was marked failure because test jobs were cancelled/interrupted; no failing test assertion was shown in the inspected job records. No full-suite pass.
  - #1308 head e054662ec6a953af19e1442804a4b2afe8a8eefc: workflow safety, durable store and dependency audit succeeded; quality gate cancelled. #1309 head ddedef2760157c165d91784d8ac498eafc8646a8: focused checks succeeded; Ubuntu Python 3.11 test job was cancelled while Windows Python 3.11 remained in progress. No complete matrix.
- #1590 code review correction: api/runtime.py now has a strict-only knowledge_search_enabled gate and fixed model tool schema, and verifies that each owner loop registers knowledge_search as context-required. However, api/launcher.py's current strict agent_loop_for_owner still constructs GuardedToolRuntime({}), so the deployed launcher does not register Knowledge Search. The feature flag is not enabled by the launcher, and no end-to-end API retrieval test proves live production wiring.
- The Knowledge host must supply: schema-v4 private database connection lifecycle, authenticated unique-membership workspace resolver, trusted workspace-root resolver, secure POSIX source reader/mount-topology attestation, version-pinned parser verification, fresh authorization/audit callbacks, and a per-owner request-safe repository factory. Do not turn on knowledge_search_enabled or create a permissive default path until all are injected and integration-tested.
- Old skill recovery status clarified: #1521's external-skill CLI is metadata-only quarantine/review; it does not import or execute third-party code. #1523 is stacked on #1521 and requires persistent one-shot approval and production OS isolation. #1592 restores first-party built-in instance-bound approval dispatch but does not authorize third-party skill execution. Merge order and capability boundaries remain explicit.
- Historical sandbox stack #970 -> #973 -> #975 remains represented by the selective #1585 integration, not independently mergeable old branches. #1585 still lacks recipient specialist handler execution, result-artifact delivery and crash reconciliation.
- CI statuses above are snapshots, not a guarantee of eventual success. Re-poll exact heads before merge; never interpret a cancelled job as a passing test or a product regression without its failure logs.


#1590 follow-up: commit 182cab1ce0d43f9826f2957f8d88188dbbb62479 adds an explicit optional `knowledge_tool_runtime_for_owner` injection point to the canonical launcher. It is accepted only in strict production mode; each returned `GuardedToolRuntime` must match the authenticated owner's principal, exact shared AuthorizationGateway and current policy revision, and expose only `knowledge_search` as a context-required tool. The launcher enables the API schema only when this trusted host factory is explicitly supplied. Commit `4ae1b361e29cefcf8fc1cb04c25b4215351eda7d` adds launcher regression coverage. This is a host injection seam, not a concrete Knowledge DB/workspace/parser deployment adapter; default launch remains Knowledge-disabled. Exact-head CI is required before treating the change as validated.


### 2026-12-19 — lease-expiry and Knowledge launcher CI corrections

- #1585 exact-head CI exposed a timing assertion that contradicted the handoff contract: the recipient execution lease was already capped at the source handoff's earlier expiry, so requesting a longer renewal correctly preserved the same deadline. Commit `e59a2449111370f14b0b4db137dc920682ee968b` updates the regression to assert the exact immutable handoff deadline rather than requiring an extension beyond it. Exact-head rerun workflows are queued; no pass claimed yet.
- #1590 canonical launcher CI exposed a test-only missing import (`Path`) in the new strict Knowledge runtime injection regression on both Windows and macOS. Commit `251c62b9569b72cb11822dbff67ddfbf3395f182` adds the local import. The preceding run's other launcher tests passed; rerun exact head to verify this and any subsequent assertions. No pass claimed.


#1590 PR description synchronized with its current implementation in commit `251c62b9569b72cb11822dbff67ddfbf3395f182`: it now documents the strict launcher injection seam, default-disabled posture, deployment-owned prerequisites, and the missing-Path CI correction. No exact-head CI run has appeared for the latest #1590 commit at this poll; the earlier run failed only at the newly added test's missing `Path` import on Windows/macOS, with the other launcher tests passing. #1585 head `e59a2449111370f14b0b4db137dc920682ee968b` has all focused push workflows queued, including the corrected consent-learning test matrix; no new pass yet.


### 2026-12-19 — full-quality-gate regression triage and local provider privacy fence

- #1585 exact-head quality-gate run on prior head `e59a2449111370f14b0b4db137dc920682ee968b` completed an Ubuntu Python 3.11 shard and exposed 20 test failures/errors (9 assertion failures, 11 errors). Root causes identified from logs: Knowledge generation fixtures omitted the now-mandatory trusted parser verifier; a Knowledge v2 migration test invoked migration with an uncommitted connection; llama.cpp config fixtures wrote literal backslash-n instead of line breaks; local CLI offline provider did not satisfy the owned-resource close contract; OAuth tests used a bearer token shorter than the API's minimum; specialist intent test expected market research although customer-demand matching wins; and local worker selected-provider routing did not enforce explicit cloud opt-in. The lease-renewal test also expected extension past the immutable source handoff expiry.
- Corrective changes pushed on #1585: `e59a2449111370f14b0b4db137dc920682ee968b` corrects the lease-expiry assertion; `bf7651eb70439045c77b12baf13e449ef8739fd9` supplies an exact parser-output test verifier; `270a19046aef1a08a2c1c3ac9b560f672afe537e` commits the legacy migration fixture before invoking the idle-connection migration; `3a7af050cf3c7d1119c899dd1a4316218e02624a` fixes actual newlines in YAML test fixtures; `9c99c6bb838902ac19d8f562ad2971a26509f784` gives OfflineProvider an explicit no-resource close method; `7395d7bdaf51542943f97a61818516261ff2c57d` uses a valid-length OAuth bearer test token; `3daaecc039f0b282533a6e9eb84fe086109a9a82` aligns specialist routing expectation with customer-demand precedence.
- A real privacy gap was also fixed: the dynamic selected-provider adapter previously followed administrator provider switches without rechecking the selected provider's privacy class. `providers/runtime_manager.py` now requires explicit `allow_cloud=True` for cloud/third-party/remote endpoints and rechecks the route at adapter creation, probe, provider identity and every generation. A task-policy hybrid is allowed without cloud consent only when its immutable cloud-task set is empty. `automation/specialist_worker.py` propagates the explicit grant; local Brain composition now exposes `allow_cloud` as an explicit argument and defaults to false. Commits: `ab6f4f9e21eb4ba671b34109a8b83574133f591a`, `f69ee6bcd82d70d7c3c248e50f4ccae98a917ecd`, `14fb5abaeb60eaac1a046a1ba6beb93d561fabcd`, `e073446165b553ee7b8209571a37e88cea2d6955`, `2a9e304a63066d1bfaa95fbdbc62768d4ddc5f7e`, `74e82b2cfbd4a0151ddc1254c16c1cc68a599cf7`.
- Regression coverage updated/added across `tests/test_provider_runtime_manager.py`, `tests/test_specialist_worker.py`, `tests/test_local_worker_runtime.py`, and `tests/test_local_brain_application_runtime.py`, including cloud-provider denial by default and denial after an administrator switches the selected provider to a cloud provider. Test commits include `0b32124567fe340fc0ddd7e067ac1dedcc9d6f1e`, `0e3187db67948bf792bafc83a88a6785093888e7`, `48b0c3b3da26a311257bbddb3e7814c507f495b1`, `87ca7225168fe1b59e8dbe4fbb3ec4952a80204b`, `e9dab24e946112835f31755d75ed4652e8a66d2c`.
- Current #1585 head is `e9dab24e946112835f31755d75ed4652e8a66d2c`; the latest exact-head quality gate and inference-encryption workflows are queued. This is not a passing full-suite result. Additional exact-head test failures, if any, must be investigated rather than hidden by weakening security contracts.


#1590 follow-up CI correction: the canonical launcher matrix on commit `251c62b9569b72cb11822dbff67ddfbf3395f182` passed the CLI test group but failed the new strict Knowledge launcher test on Windows and macOS because the test omitted `StructuredToolProtocol`. Commit `4ce14558029d9a877fe754a9f0f06e91a139bdb2` adds that local import. The exact-head workflow lookup for 4ce had not yet returned a run at the latest poll. #1590 remains draft and mergeability false while its base #1585 moves; do not merge until branch ancestry is reconciled and the complete CI matrix passes.


### 2026-12-19 — hosted event API launcher fixture correction

- The #1585 exact-head Phase 88 durable event inbox workflow exposed one stale test double in `tests/test_api_launcher.py`: `ProviderManager.create_selected_adapter()` did not accept the new explicit `allow_cloud` keyword now passed by `build_handlers_from_provider_manager`. Production behavior was not the failing assertion; the launcher integration fixture was behind the provider privacy API. Commit `6fe36d43b12737e259cf40dbe188418fef88f62a` updates the fake signature while keeping its behavior local-only. A new exact-head workflow run was not yet visible at the latest poll; the fix remains unverified by CI.


### 2026-12-19 — Knowledge strict-runtime test correction and legacy CI re-audit

- #1590: exact-head CI on commit `4ce14558029d9a877fe754a9f0f06e91a139bdb2` exposed a test fixture that constructed `GuardedToolRuntime` with a central `AuthorizationGateway` but omitted the required trusted `Principal`. The production constructor correctly rejected it. Commit `52b94b7d80d3a1476ae1f9c3db5b8e17b2a3fa24` now supplies `Principal("owner", "human")` and the exact policy revision; new canonical-launcher, workflow, authentication, inference-encryption, evidence, dependency and quality workflows are queued. This fix strengthens the fixture and does not relax the authorization boundary.
- #1590 production composition review: `api/launcher.py` supports a deployment-owned `knowledge_tool_runtime_for_owner(owner_id)` factory only in strict mode. It validates the returned guarded runtime against the same central gateway, authenticated human principal, current policy revision and exactly one context-required `knowledge_search` tool. `api/runtime.py` supplies a fixed schema without owner/workspace/source selectors and validates each per-owner loop. The remaining production task is deployment bootstrap wiring to a real owner-scoped `KnowledgeSearchToolHandler` backed by the trusted workspace/repository resolver, then authenticated API end-to-end tests; a unit-tested helper is not itself deployed integration.
- #1585 exact-head CI on `6fe36d43b12737e259cf40dbe188418fef88f62a`: durable workflow store and dependency audit passed; workflow safety, launcher, authentication, evidence, inference security and 29-job quality gate are queued/pending at latest poll. Several PR-only regression workflows have already passed (worker process manager, local wake-word adapter, durable event inbox, bounded agent result validation, Linux sandbox diagnostics, desktop wake-word UI, approved specialist activation and others); do not infer the complete matrix is green.
- #1598 historical exact-head CI on `baa4353857531b5f006a5c8631218f61ff5527dc`: most focused workflows passed, but specialist read-tool had a Windows SQLite test-cleanup file-handle error; the quality gate had multiple stale/real test failures (durable skill completion response recovery, OAuth fixture token length, specialist intent expected capability, provider-selection fixture, external-skill symlink behavior on Windows) plus a separate Ubuntu runner shutdown. Some are already corrected on newer #1585 ancestry (SQLite fixture closure and OAuth token length); the remaining failures must be re-evaluated after rebasing onto the validated integration base. Do not rewrite expected behavior to make tests green without checking the underlying contract.
- Legacy Linux/PostgreSQL stack #1308–#1342 remains blocked: focused workflow/store/dependency jobs often pass, but PR merge-ref workflows for #1308, #1309, #1326, #1327, #1337 and #1342 still fail across dependent Phase 82–93 / PostgreSQL jobs. The PRs form a dependency chain and must be refreshed and validated in order; mergeable metadata alone is not evidence of a valid deployment stack. PostgreSQL integration and OCI service acceptance remain outstanding.

- #1585 CI regression triage: the #1598 historical unit-test logs also exposed a specialist intent expectation mismatch. Catalog ordering intentionally routes the exact phrase `product requirements` to `product_research`, while generic `requirements`/`acceptance criteria` routes to `requirements_analysis`. Commit `81af0260ce2ae930cdcb56c3427b006b0ed52bc7` updates the regression test to assert both cases without changing routing behavior. Exact-head CI for this commit has not yet appeared.

- #1585 security follow-up from the Windows external-skill catalog CI failure: the Windows implementation previously lacked POSIX `O_NOFOLLOW`, so a symlink/reparse-point record could be followed and accepted as an ordinary file. `core/external_skill_catalog.py` now checks `lstat` reparse metadata before and after opening and verifies the opened descriptor still matches the path identity; the same boundary is applied to imported skill source files. Added a cross-platform source-symlink regression. Commits `98864c88c644a5d4e96ac46aca1ec4eea0287e2a` and `034affb0535d42b8effa94f8ee2710bc0062de28`. Exact-head push and PR workflows are queued/pending; no pass claimed.


### 2026-12-19 — Knowledge branch ancestry reconciled

- #1590 had diverged from the moving #1585 base (103 commits ahead / 182 behind, 5 overlapping files). A controlled two-parent merge commit `6e88363bcdb47afbf21b874adf18be28b0cf1d1a` was created with current #1585 head `034affb0535d42b8effa94f8ee2710bc0062de28` and prior Knowledge head `52b94b7d80d3a1476ae1f9c3db5b8e17b2a3fa24` as parents. The 5 overlapping files were three-way merged, preserving the provider privacy, agent loop guard, workflow fixture, and Knowledge citation/launcher changes. The existing #1590 head branch was updated with an expected-head force-with-lease; no PR was closed or recreated. Compare now reports 105 ahead / 0 behind and GitHub `mergeable=true`.
- Added `docs/KNOWLEDGE_CORE_PRODUCTION_INTEGRATION.md` in commit `85c22d2f4fd8f2224c1400239012c8b258ff3bff`, covering the real deployment prerequisites: private schema-v4 DB, fresh connections, trusted workspace mapping, host-attested mount topology, parser verification, durable audit, request-safe repository lifecycle and authenticated API acceptance. Knowledge search remains disabled in production until the deployment supplies and tests those trust anchors. Exact-head CI has not surfaced yet.

- #1585 quality-gate follow-up: the `k-o` shard on head `034affb0535d42b8effa94f8ee2710bc0062de28` reported seven Knowledge retrieval test errors from an outdated `verify_source` test callback missing the required `action` keyword, plus one v2 migration fixture whose recreated trigger SQL did not match the canonical schema. Fixed in `f6879e2b3248e6d2cd99bafe5ab51e5ecfb2614c` and `72ed91af00ef987d45e955c8d22c0042233d2c96`. The new exact-head CI is queued/pending; do not claim a green full suite.

- Windows no-follow refinement after review: pre/post-`lstat` checks alone leave a narrow path-swap race. #1585 now opens Windows catalog/source files with `CreateFileW(FILE_FLAG_OPEN_REPARSE_POINT)`, inspects the opened handle's reparse attribute, and transfers only a non-reparse handle to the Python fd. POSIX retains `O_NOFOLLOW`; both paths keep descriptor/path identity checks. Commit `76704ecf757c0b2eecf0b05d6a0d25447038f010`. Exact-head CI queued; Windows handle behavior still requires successful Windows runner verification.

- #1590 ancestry was refreshed again after #1585's Knowledge verifier/migration fixture corrections and native Windows no-follow open. New two-parent merge commit `2605a21033bdddf31f94abb5d22197ac680902a2` has #1585 head `76704ecf757c0b2eecf0b05d6a0d25447038f010` and prior Knowledge head `85c22d2f4fd8f2224c1400239012c8b258ff3bff` as parents. Compare is 106 ahead / 0 behind; GitHub reports mergeable=true. Exact-head CI queued. Do not merge until the new CI and deployment acceptance gates are green.

- Added a dedicated `.github/workflows/external-skill-catalog-security.yml` gate on #1585 (`c94cf9b103e4e4e3521627b4d1cbee56370e254f`) to compile and run `tests/test_external_skill_catalog.py` on Linux, Windows and macOS for every relevant catalog/source-boundary change. Exact-head workflow run has not yet surfaced.

- #1590 synced the new dedicated cross-platform external-skill catalog security workflow from #1585 via two-parent merge `4b2d7c105db0fedfece7442b8a6a1cb2bf3e56c2`, parents #1585 `c94cf9b103e4e4e3521627b4d1cbee56370e254f` and prior Knowledge head `2605a21033bdddf31f94abb5d22197ac680902a2`. Compare reports 107 ahead / 0 behind; exact-head CI pending.

### #1598 ancestry reconciliation preparation

- #1598 is currently 297 commits ahead / 185 behind the moving #1585 integration base (merge base `12f613f2a456f60aaee39bf7be4d88c557e2aff7`). A file-level overlap audit found only 3 shared changed files: `tests/test_api_launcher.py`, `tests/test_knowledge_retrieval_repository.py`, and `tests/test_knowledge_sqlite_repository.py`. The other erasure/privacy changes are isolated. After #1585's current security/quality CI stabilizes, this branch can be brought forward with a two-parent merge and targeted three-way resolution of those test fixtures; do not force-overwrite either branch. Current historical #1598 CI predates the newest base fixes and is not a valid release gate.

- Dedicated external-skill catalog CI on #1585 exposed an import cycle during isolated module import: `skills/__init__.py` eagerly imported `skills.registry`, which re-imported partially initialized `core.skill_packs` while the catalog loaded `skills.base`. Fixed by lazily exporting `SkillRegistry` through module `__getattr__`, preserving `from skills import SkillRegistry`. Commit `712501c1a67759b3daddecefd492bba1a63a1bf9`; exact-head cross-platform rerun pending.

- The focused catalog security workflow now watches `skills/__init__.py` and `skills/registry.py` as well as the catalog/parser/test files, so package import-cycle changes trigger the dedicated cross-platform check. Commit `d6f52ed32b4b1e07b1d2792c9c30bb75edeff5c3`; Linux, Windows and macOS jobs are queued.

- #1590 Knowledge adapter quality-gate fixes: corrected `_Auth.calls` counter assertion and Markdown-escaped footnote expectation; fixed the actual excerpt/citation serialization budget issue by allocating excerpt lengths against the final bounded JSON payload, keeping citations aligned only with released results, and dropping trailing results when citation metadata cannot fit. Regression now asserts serialized output stays within `max_output_chars`. Commits `b2fc07fcdb4857665c54654cddd86ea848753ec1`, `ebb68ec2c0490487bf5ab1f0a3ba80463ab680e1`, `b26c0690d91ead319322982b6f7dd743bd93a037`, `3bf183f9ff78162a9426b0d8f9ede9b127211cd6`. New exact-head CI awaits sync to latest #1585 base.

- #1590 was synced to #1585's lazy skills registry import fix and focused workflow path-filter update via two-parent merge `96acf8a5ed9513b19999b177583d12059cac5b44` (parents: #1585 `d6f52ed32b4b1e07b1d2792c9c30bb75edeff5c3`, previous Knowledge head `3bf183f9ff78162a9426b0d8f9ede9b127211cd6`). Compare reports 112 ahead / 0 behind and mergeable=true. Exact-head PR workflows queued/pending.

- Focused external-skill catalog file-boundary security workflow passed all three platforms (Ubuntu, Windows, macOS; Python 3.11) in run `50435686926`, validating the lazy registry import and symlink/reparse-point tests. The broader 29-job quality gate remains queued/pending and is not yet green.


### 2026-12-19 — Account erasure branch ancestry reconciled

- #1598 was 297 commits ahead / 187 behind the moving #1585 base. A file overlap audit identified only three shared changed files. Created two-parent merge commit `64c79c215e61c1ec3d03036505ef6d63ace4703d` with current #1585 head `d6f52ed32b4b1e07b1d2792c9c30bb75edeff5c3` and prior #1598 head `baa4353857531b5f006a5c8631218f61ff5527dc` as parents. The three overlapping fixtures were resolved: API launcher test merges both provider/Knowledge setup and erasure wiring; Knowledge source verifier accepts the explicit ingest/search action while preserving parser-byte validation; legacy v2 migration restores the exact canonical trigger SQL before the activation-state test. All 59 changed paths remain in the merged tree. Compare now reports 298 ahead / 0 behind and GitHub `mergeable=true`.
- Exact-head CI is queued. #1598 remains draft. The account-erasure supervisor still does not establish provider-side revocation, signed process identity/receipts, cloud deletion transport, restore-time tombstone replay, or verified signed completion; do not claim account deletion complete.

- #1585 `a-e` quality-shard fixes: audit maintenance now compares checkpoint event ID/hash rather than the per-snapshot publication timestamp; Ed25519 receipt test uses a true 32-byte key; durable skill worker and CLI integration fixtures now execute the real persistent manifest discovery/review/wiring flow plus separate one-shot per-invocation approval. The runtime remains fail-closed for unreviewed skills. Commits `1c34857b93f13ba6783c0fb1709e20172079e6d9`, `63383f42333bfcb17a5b8cf4aa6ce5f76310afb0`, `6df6ad7594b647aa7f7ea2290e1679bf1bec7998`, `bee57bb38c3b9bbcc190ab9affeeb32d0d1e1b1b`, `70aabc55e314cc3072c96f83e6b2939e99af655f`. Exact-head CI queued/pending.

- #1590 synced to #1585 head `70aabc55e314cc3072c96f83e6b2939e99af655f` after audit checkpoint and persistent-skill approval test fixes. Two-parent merge `669c841f7e98948aab90164cb020e24ec8815d07` preserves previous Knowledge head `96acf8a5ed9513b19999b177583d12059cac5b44`; compare 113 ahead / 0 behind, mergeable=true. Exact-head 26-job PR matrix created and queued.

- #1598 synced again to #1585 head `70aabc55e314cc3072c96f83e6b2939e99af655f` after audit checkpoint and durable-skill approval/test corrections. Two-parent merge `43c4916940da43733e44136ef203ac25c436e71e` preserves prior erasure head `64c79c215e61c1ec3d03036505ef6d63ace4703d`; compare 299 ahead / 0 behind and GitHub mergeable=true. Exact-head CI pending.

- #1585 exact-head focused CI on `70aabc55e314cc3072c96f83e6b2939e99af655f` passed dependency manifest audit, durable workflow store, execution evidence staging, inference payload encryption, workflow-engine safety, and authentication/login abuse. The 29-job Yuki quality gate remains queued; do not describe the full suite as green.

- #1590 exact-head CI on `669c841f7e98948aab90164cb020e24ec8815d07` is progressing without failures observed at latest poll. Durable event inbox/store, dependency audit, execution evidence, capability contract, owner memory, agent health, unified task runtime, auth abuse and several specialist phase checks have passed. Knowledge read-tool, launcher, specialist activation, workflow safety, provider security and full quality gate remain queued/in progress.

- #1590 focused Knowledge integration checks: 2 of 3 Phase 91 read-tool jobs and 2 of 3 canonical launcher jobs passed on the synchronized head; remaining platform jobs queued, no failures reported. The full quality gate remains mostly queued.

- Windows Phase 91 activation regression: CI showed `WinError 32` because the legacy SQLite fixture used a connection context manager (transaction scope only; it does not close the connection) before `TemporaryDirectory` cleanup. Fixed with explicit commit/close in `finally`, commit `b34965f8f4acdcff1b9d292038da12ef7762be4c`. Propagated as two-parent merges to #1590 `dfd9eec75163be14c1b4109acedd0f0c16971f27` and #1598 `493843a029e1f1c5d5ed8abb1f6fdf74ab491bf7`; both GitHub mergeable=true, exact-head CI queued.
- #1595 learning branch remains 194 commits behind the active #1585 base and shares runtime/API/workflow files (`api/launcher.py`, `api/runtime.py`, `automation/task_runtime.py`, `automation/workflow_store.py`, `core/auth.py`, among others). Do not blind-rebase; reconcile the learning adapter and task-event changes against the current owner-scoped task/authorization APIs with targeted three-way conflict review.


- #1585 latest exact-head quality-shard snapshot (b34965f8f4acdcff1b9d292038da12ef7762be4c): the f-j / ubuntu-latest shard exited after GitHub Actions sent a runner-shutdown signal while it was executing income-opportunity tests; no assertion failure was recorded in that job before shutdown. Focused checks including durable workflow store, workflow safety, approved specialist activation, read tools, auth abuse, provider worker integration and worker lifecycle passed. The 29-job quality gate is still incomplete; treat runner shutdown as infrastructure interruption, not a passing test result.
- #1598 exact-head k-o / ubuntu-latest failure (50437720611): 18 MCP management fixture errors plus one OAuth vault fixture error all failed at the required owner_work_fence_store_not_bound guard. The production guard is intentional. Updated tests/test_mcp_management_api.py and tests/test_oauth_runtime.py to bind a real ConversationStore through bind_owner_work_fence_store() before owner-scoped writes; commits fd4932156d9d9abfd4919b07d2eaf6cfb12c6a24 and a4a130601c16e4e7baf8002756e975aefc14b8ea. Exact-head rerun required; no local test run claimed.
- #1590 Knowledge tool schema contract: fixed the model-facing schema to match the adapter's actual enforced bounds (query up to 2,000 characters; limit 1–5), with explicit regression assertions. Commits 1554b65a4216da31d3e19d5024e11e1e0cc5ada1 and 2c0190ce4a2ea7d3cf73ac238a51e68ce47e314b. This removes schema/handler mismatch but does not satisfy deployment prerequisites for a real Knowledge database, mount attestation, parser verifier, and owner-scoped repository factory.


### 2026-12-19 — full-suite recovery and PostgreSQL migration runner restoration

- #1585 exact-head full-suite triage found real failures beyond runner interruptions. The security-sensitive persistent skill review tests exposed stale registry objects remaining visible after manifest/candidate validation failed. Added identity-fenced unregister to SkillRegistry; ApprovedSkillRuntime now removes only the exact rejected non-builtin instance, and persistent approval is rechecked before retention. Bootstrap-trusted built-ins cannot be unregistered through this path. Commits 82d0a866a131283e727827627b75328874829b8b, f697d22e381e1b76f03070c4eec08954398cf294, 42bb81ae8d228b567d300b7f0629dc04a2c02071, 4a2c97facdd8d54349fed08e3a841a6545c1d1f8, 7739b08adcbe5acea98990436d390644ff0a9308.
- Restored the bounded proactive operational-awareness module, with timezone-aware lease checks, strict task/worker state validation, bounded observation counts, advisory-only attention items, and no task-result/worker-metadata serialization. Commit ea5139487e3c302ed644cdf9c5d59375ff056cfd.
- Skill-pack parser now supports shallow, bounded nested AgentSkills vendor metadata (e.g. metadata.hermes.tags), preserving strict YAML parsing and high-risk defaults. Commit a6987c400d9a893a3ede1c4e2e9d2bfc541db516.
- Updated stale tests to reflect current explicit cloud opt-in, local inference authorization requirements, desktop worker-cycle contract, fail-closed corrupt task files, actual unpaired-surrogate validation, and canonical launcher delegation. Also corrected the predictive-intelligence test expectation for the documented first-200-input cap. Commits c3fa9af, cee8ee2, fa52032, f12f7fe, 5ba137b, d343838, 3293076, bc0ca21, 9cf05c3, 5b95220, 3748d35, 8d26725, f0054dc.
- Restored #1327's PostgreSQL migration runner and 0001–0016 SQL manifest to #1585, with wheel package-data inclusion, a yuki-db-migrate entry point, systemd one-shot unit, operations guide, and a dedicated manifest/package CI workflow. Commits 70c98135d641ae413ce47b71887ccfd2906eeb5a, 81684552d8244ffa1440fb4e5578226e646f8ff3, migration SQL commits 2011039 through 70ffb8f, 27099084cc8ab02053a904e13f42fd5dc6e1712a, efcb5aa5c312e52788b09245aa48eba63f6a3164, 9a1b1735047b49acef50e4e106d9b5cb45f9779e, 2187cfd9c6791e169c8a64d87a1c92bec0ecd786. This is migration-tooling recovery only; PostgreSQL service-role integration and live database acceptance remain separate work.
- Latest #1585 head 7739b08adcbe5acea98990436d390644ff0a9308. Exact-head CI has restarted; migration manifest workflow is queued. The full quality gate is not yet green. Dependent PRs #1590 and #1598 now need a careful sync to the moving #1585 base; do not merge while GitHub reports mergeable=false.

- PostgreSQL migration verification was upgraded from package/manifest-only to a disposable PostgreSQL 16 integration job. Restored the legacy integration test for fresh database apply of all 16 migrations, repeatable plan/apply idempotency, and checksum-drift fail-closed behavior; workflow now provisions its own service and runs that suite. Commits fd24db5af741635bb2bddace0e91f568b4988d03 and b13745441e65b900913fa57e7c72e23e6b1477aa. Exact-head result pending.


### 2026-12-19 — PostgreSQL migration CI correction and least-privilege acceptance

- First disposable PostgreSQL CI attempt did start PostgreSQL 16, but the migration unit suite failed: the restored 16-step runner did not include the newer role-isolation contract already tested in the active codebase (executor LOGIN validation, NOLOGIN owner validation, SET ROLE, RESET ROLE cleanup, and owner-role migration parameter). The integration stage was correctly skipped after unit failure. This is a real port mismatch, not a PostgreSQL service outage.
- Corrected by porting the reviewed #1342 migration-lifecycle runner and role-aware tests, restoring migrations 0017–0024 (24 total), and updating systemd/operator docs. The disposable integration fixture now builds a restricted yuki_migration_executor LOGIN plus yuki_schema_owner NOLOGIN, uses only role membership for SET ROLE, applies all 24 migrations, checks schema ownership/idempotency and checksum drift, and uses admin credentials only for test setup/assertion. The manifest workflow now checks 24 packaged SQL files. Commits: runner 1e5f2a4b67f036adf5433a10e60f16c8525f9d5e, role tests 022a18b6b846090309bea1bcc5eeab5b1e761f8b, migration files 0017–0024 19fa043e4340ab8dc69580d124091ba649f18202 through 529c334e802cdb07c9f5cb68f5114eb4d08420c0, systemd aaff84da816e9006cf997650cc028e73306cec26, docs fe95a3676435e2abd721667a52c656e6c213e65f, workflow 43850800c17c35185771cbbae0a0d9bd950f3fa2, integration fixture 8401842be41d0d9d327f9a33780553ccec36fdb4, ff3a1f8667d36f47fc9f2e3920e9a26075b935e0, 136494cf43e3395da706e67c310e8a5527b691ec.
- Corrected exact-head CI is queued; the prior failing 16-step workflow is not counted as a pass. Live PostgreSQL acceptance remains pending.

- Fresh comparison after the #1585 PostgreSQL migration work: #1595 learning branch is 257 commits behind and 186 ahead of active #1585, with 41 overlapping changed paths (API auth/runtime, task runtime/store, hosted/local worker runtime, learning reconciliation, consent/preference modules and tests). Prior 194-behind estimate is superseded. Keep draft; no blind rebase/merge. Reconcile adapters and tests in small slices.

- Follow-up PostgreSQL hardening: fixed migration search_path now orders pg_catalog before public and pg_temp, so application schema objects cannot shadow built-in catalog functions. Live disposable-PostgreSQL integration asserts executor LOGIN loses SET ROLE privileges after migration and cannot create schema objects or mutate ledger (only explicit ledger SELECT remains). Commits 6711b67ac93dc3b313f8f89557b1544415c386a8, ff4eb498125821f8c2b311f0c44bd556f40638ba, f7094a147f51c53361eaf8b8f818fca10623b60d.
