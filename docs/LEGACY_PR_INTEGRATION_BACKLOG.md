# Legacy PR integration backlog

**Audit snapshot:** 2026-12-13  
**Purpose:** Preserve the existing Yuki capability backlog, identify dependency order, and prevent duplicate implementations while the local MVP is integrated through `main.py`.

This is a review of the currently visible open-PR backlog and selected older PR chains. GitHub search returns at most 100 results per query; this document records the major capability clusters reviewed, not a claim that every historical PR has been exhaustively code-reviewed.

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

## Intelligence and provider-routing recovery update — 2026-12-15

- PR #1589 adds a read-only, model-independent intelligence status command and a research roadmap for AGI-oriented evaluation and isolated ASI research. It does not claim AGI/ASI.
- The command is exposed through the existing `yuki_cli.py` parser; `main.py` remains the lightweight canonical dispatcher. Do not move service composition into `main.py`.
- Added `providers/routing_policy.py` and `HybridProvider.generate_classified`: cloud use requires public data, an allowlisted task, explicit per-task consent, provider availability and capability coverage. Internal, confidential, restricted and unspecified data remain local; private work fails closed if local inference is unavailable.
- The existing `HybridProvider.generate_for` allowlist path remains for compatibility. All call sites must be audited and migrated to the classified API before the legacy path can be considered safe for arbitrary user data. Do not pass private prompts to legacy cloud-allowlisted task names.
- Focused tests were added for privacy classes, consent, capability mismatch, invalid inputs and fail-closed behavior. They have not been executed in this session. Exact-head CI must pass before merge.
- The active dependency chain remains #1585 -> #1588 -> #1589, with #1587 providing production acceptance documentation on the #1585 integration base. PR #1589 is stacked on #1588; do not merge out of order.
- This is an incremental policy foundation, not a completed dynamic model router. Hardware-aware model fit, measured quality/latency/cost, live health and task-specific capability manifests remain follow-up work.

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


## Classified routing migration — interactive cloud command — 2026-12-15

The integrated terminal's `/ask-cloud` call site has been migrated from the legacy
allowlist-only `generate_for()` method to `generate_classified()` through a
small testable boundary. The one-shot confirmation now explicitly states that
the prompt must contain only public information and no personal, internal,
confidential, restricted or otherwise private data. Cancellation sends no
data; non-allowlisted tasks are rejected before confirmation. The classified
route supplies the exact task, public classification, explicit consent and
text capability requirement.

Regression tests cover the approved public route, cancellation, allowlist
rejection and non-Hybrid provider rejection. This is a targeted migration, not
proof that every model call site is classified: the remaining call graph and
provider adapters still require a source-wide audit, and caller-supplied
classification is not content inspection or DLP. Run the exact PR-head CI
before merge.


## Specialist inference privacy migration — 2026-12-15

A source audit found that `automation.specialist_worker.build_provider_specialist_handlers`
used the legacy `generate_for(role, prompt)` path when present. Since role names
can be configured in the hybrid cloud allowlist, specialist material could have
been routed to cloud without a consent-bearing task context. This is now changed:
providers exposing `generate_classified` receive `data_classification="unspecified"`
and `cloud_consent=False`, which fails closed to local inference; other provider
adapters use only their default `generate` method. The legacy `generate_for`
method is no longer used by this specialist handler.

A regression test configures every specialist role as cloud-allowlisted and
asserts that research material still reaches only the local provider. This closes
the specialist-handler path, not every provider path in the repository. A full
call-site audit, exact-head CI, and DLP/consent architecture review remain
required before any privacy-hardening claim.


The hosted specialist composition adds an important proxy boundary: its selected
provider proxy now forwards `generate_classified` when available and otherwise
uses only the provider's default `generate` method. It never exposes or invokes
legacy `generate_for`. This prevents the proxy from accidentally erasing the
classified-routing contract and falling back to a cloud-allowlisted `general`
task. A hosted-runtime regression test configures both `general` and all
specialist roles as cloud-allowlisted and verifies specialist content remains
local.


## Historical PR reconciliation — learning, evolution, companion and runtime — 2026-12-15

A targeted review of the older draft stacks found the following disposition.
These are not instructions to merge the original branches; the consolidated
runtime branch remains the integration target.

| Historical PR | Capability | Current disposition |
|---|---|---|
| #1380 | Consent-aware experience ledger | The existing owner-scoped ledger is present; current branch hardens persisted-record validation. |
| #1388 | Task outcome integration | The TaskRuntime hook is now composed by the local worker runtime through OwnerLearningService; outcomes are recorded after durable completion/failure and learning errors do not reverse task state. |
| #1389 | Deterministic learning insights | The aggregate-only insight engine remains available through the owner learning service; thresholds and recommendations remain advisory. |
| #1381 | Guarded capability evolution | Reviewed as a useful state-machine foundation. It still needs durable candidate storage, authenticated actor binding, trusted test/evaluation evidence, lifecycle API/CLI integration and end-to-end tests before production use. It must not apply code, train models, merge or deploy by itself. |
| #1382 | JARVIS companion operating model | Product requirements reference; use as design input, not as evidence that cockpit or sensor capabilities are shipped. |
| #1383–#1384 | Live cockpit and authorized task activity | Separate web UI/API stack. Reconcile against the current authenticated API and task summary contracts before porting; do not expose task payloads or worker internals. |
| #1385–#1387 | Desktop wake-word lifecycle and safety tests | Separate opt-in voice stack. Preserve explicit enable/start semantics and ensure microphone remains closed on model initialization failure. |
| #1491 | Shared local Brain runtime | Its runtime composition is already represented in the consolidated branch. |
| #1492 and #1499 | 100 specialist profiles and intent routing | Already reconciled into the consolidated specialist catalog and Brain planner. Profiles are not 100 permanent autonomous processes. |
| #1500 | Provider setup/readiness doctor | Provider readiness and setup diagnostics are already represented in the consolidated CLI/runtime. |
| #1528 | Bounded planner initialization | Planner construction is already part of the current Brain runtime. |
| #1556 and #1585 | Digest-bound evidence and approval-bound sandbox execution | Remain a separate security dependency lineage. Sandbox execution stays disabled until host isolation, rootless/user-namespace mapping, quotas, attestation, cross-platform behavior and independent security acceptance are complete. |
| #1587–#1588 | Production acceptance docs and Knowledge Core workspace resolution | Keep bottom-up dependency ordering. Workspace resolution alone does not enable hosted Knowledge Search. |

### Learning lifecycle integration in the consolidated branch

- OwnerLearningService is now instantiated by build_local_worker_runtime
  and injected into TaskRuntime.
- YukiApplicationRuntime.learning_service exposes the same service instance.
- The CLI learning status, enable, training-enable, training-disable, disable,
  and delete commands manage explicit local-operator consent.
- Pairwise preference records are owner-isolated and share the same consent policy.
- Revoking either local-learning or model-training consent erases that owner's
  experience and preference ledgers. Aggregates are hidden when local-learning
  consent is disabled.
- Experience and preference stores reject malformed persisted records before
  summary or append. These signals are not automatically exported or trained.

### Remaining gaps

- The authenticated API now exposes owner-bound learning consent (`GET/PUT
  /v1/learning/consent`), aggregate summaries, preference feedback, and explicit
  signal deletion. Identity comes from the authenticated principal, not payload.
- Account deletion, backup-retention expiry, and deletion propagation into
  backups are still not demonstrated; do not claim account-wide erasure.
- Preference capture is available as a service method but has no chat feedback UI.
- Task outcomes currently use a fixed workflow / task_runtime_v1 label;
  task-family attribution needs trusted task metadata.
- There is no reviewed export, reward model, SFT/preference-optimization
  pipeline, training scheduler, or model-promotion/rollback workflow.
- The guarded evolution state machine is not durable or integrated with
  candidate execution. No autonomous source modification or production
  self-deployment is enabled.


## Authenticated learning API follow-up — 2026-12-15

Source inspection of the current PR head confirms that hosted learning consent
is already owner-bound through the authenticated principal:

- `GET/PUT /v1/learning/consent` reads and updates the session owner's two
  separate consent flags; the write requires exact fields and `confirm: true`.
- Model-training consent requires local-learning consent.
- Revoking a previously enabled consent scope erases the owner's experience
  and preference ledgers after consent has been revoked.
- `DELETE /v1/learning` explicitly erases collected signals while leaving the
  consent setting unchanged.
- Preference feedback is available through authenticated GET/POST endpoints;
  no chat feedback UI is present in this branch.

The earlier backlog statement that hosted API consent was not yet bound to the
authenticated owner is superseded by the current implementation. Account
deletion integration, backup retention/deletion propagation, task-family
attribution, and an end-user feedback UI remain open. Exact-head CI and security
review are still required; this source audit does not establish production
readiness.


## Historical PR reconciliation update — 2026-12-16

A focused follow-up review inspected the current metadata and descriptions for
PRs #1588, #1585, #1584, #1555, #1527, #1389, #1376, #807, #742 and #452.
This is a sampled review of high-value dependency chains, not an exhaustive
review of every historical PR or patch.

### Confirmed capability groups and integration state

- **Knowledge Core (#1376, #1588):** schema v4, transactional generation
  publication, authorized lexical retrieval, secure POSIX source verification,
  and request-scoped tool context are present in the integration branch.
  Workspace resolution remains a draft dependency. Hosted search must remain
  disabled until authenticated workspace selection, private storage lifecycle,
  trusted mount attestation, pinned parser verification and runtime composition
  are complete. Exact-head quality CI currently exposes retrieval/search-adapter
  test errors that require diagnosis before activation.
- **Owner memory (#807):** consent-aware, owner-isolated authenticated memory
  is a valuable historical integration source. The current branch has
  owner-scoped memory and consent regression coverage, but account deletion,
  backup retention and cross-store deletion propagation still need release
  evidence.
- **Learning (#1389):** deterministic aggregate insight analysis exists in
  `learning/insight_engine.py` and is composed by `OwnerLearningService`.
  The canonical CLI now exposes `python main.py learning insights`; output is
  advisory only and does not train models, generate/activate skills or change
  permissions. Local-learning consent remains required.
- **Specialist control plane (#1555):** 100 profiles and hosted governance
  foundations are composed through the application runtime. Profiles are not
  100 running agents; activation, process supervision, leases, recovery,
  heartbeats and deployment parity remain separate acceptance items.
- **Skill invocation audit (#1527):** metadata-only invocation audit is
  integrated with the persistent approval audit lineage; keep arguments,
  prompts and outputs out of audit payloads.
- **Approval-bound execution (#742):** historical durable approvals, exact
  claim binding and lease-recovery design are useful sources. Production KMS,
  authenticated approval composition, external commit fencing, supervisor
  monitoring and multi-process recovery still require independent verification.
- **Sandbox execution (#1585):** selectively ports #970/#973/#975 with exact
  task binding, one-shot approval, idempotent submission and unknown-outcome
  semantics. Keep disabled until isolated-host acceptance and security review.
- **Collective knowledge evolution (#452):** human-reviewed proposal workflow
  is a separate dependency chain (#449–#452). Preserve reviewer separation,
  source-version checks and operator reconciliation after partial failure;
  do not enable automatic ingestion or approval.

### Current CI diagnosis

At commit `fcb9659d268563f644f21cb5e93c7075acd104d8`, most security and
integration workflows completed successfully. The quality-gate run has failed
jobs for Python 3.10/Ubuntu and Python 3.12/Ubuntu; the Python 3.11/Ubuntu job
was cancelled after the workflow began shutting down. Logs show errors in
Knowledge Retrieval Repository tests, Knowledge Search adapter test loading,
and Knowledge SQLite migration tests, but the captured logs end during runner
shutdown and do not contain the full unittest tracebacks. These are not yet
confirmed root causes. Other cross-platform jobs were cancelled after the
failure; their cancellation is not proof of a code regression.

### Immediate sequence

1. Capture complete tracebacks and isolate the failing Knowledge Core tests on
   the exact branch head; do not suppress or skip these tests.
2. Re-run Python 3.10/3.11/3.12 quality gates and all cancelled cross-platform
   jobs after fixes.
3. Complete authenticated Knowledge Core workspace/runtime composition.
4. Add account deletion and backup retention propagation for memory/learning.
5. Add authenticated preference feedback UI and task-family outcome metadata.
6. Reconcile the remaining old PR families, including upstream reuse/license
   audit (#55), proactive alerts (#1112), desktop packaging, and device/worker
   lease lifecycle changes.
7. Keep PR dependencies bottom-up and all sandbox/autonomous execution disabled
   until their explicit security gates pass.

No production-readiness or AGI/ASI claim follows from this audit. All old PR
chains must be reconciled by code, dependencies, license provenance and exact
head CI—not merely by copying their descriptions.


## Follow-up CI repair and historical capability review — 2026-12-16

### Canonical launcher regression

On the previous PR head `a98c88e6447f4efecdb0ec9456f5587c1955c8e6`, the
canonical launcher workflow failed on Linux, macOS and Windows in the shared
CLI command-routing test suite. The complete runner logs identify one stale
assertion in `test_learning_cli_exposes_consent_lifecycle`: its expected
subcommand set omitted the newly exposed `learning insights` command. The
new insights behavior tests passed in the same run.

Updated the expected CLI command inventory to include `insights` in commit
`f43aadd654d651fc3641879e8ce1239e6bcb69a2`. GitHub Actions has been triggered
again for that exact PR head; the canonical launcher, quality gates and
dependent workflow checks were queued/pending at the time of this update.
This is a targeted test-contract repair, not a claim that the new run passed.

### Additional historical capability review

- **Worker lifecycle and proactive alerts (#1099 / tracking issue #1112):**
  the historical draft describes durable worker session fencing, bounded
  supervision, authenticated operator health, owner-isolated alert history,
  deduplicated/cooldown-gated observations, explicit notification outbox
  dispatch, owner preferences, authenticated alert lifecycle operations,
  task-event monitoring and a read-only operational intelligence view.
  The boundaries are important: no worker starts implicitly, no notification
  transport or scheduler is enabled by default, and alert observation does not
  execute or retry tasks. Reconcile these capabilities against the current
  specialist supervisor, task runtime and authenticated conversation runtime
  before enabling any transport or background monitor. Tracking issue #1112
  is referenced by PR #1099; it is not itself a pull request.
- **Upstream reuse and licensing (#392, #394):** reviewed the merged PR
  descriptions and patches. #392 selectively reuses OpenJarvis latency
  distribution statistics with Apache-2.0 attribution and imports a bounded
  Agent Skills Markdown metadata subset while retaining Yuki's high-risk
  approval boundary. #394 bundles an adapted Hermes systematic-debugging
  skill with MIT license and attribution, removes unsupported Hermes tool
  calls, and verifies installation through Yuki's real parser/installer.
  Preserve the source revision, license notices and opt-in/high-risk approval
  model; do not import upstream runtime authority or execution semantics.

The review remains targeted rather than exhaustive. PR #1589 remains draft and
must not merge until its dependency chain is resolved, the latest exact-head
CI completes successfully, and the full security/release review is accepted.


## Owner memory erasure API — 2026-12-16

- Added authenticated `DELETE /v1/memory` with an exact
  `{"confirm": true}` request contract. The owner is always derived from the
  authenticated session; no request-supplied owner identifier is accepted.
- Added `OwnerMemoryService.clear(user)`, which delegates to the existing
  encrypted owner-scoped store and returns the number of erased entries.
- Added API regression coverage for unauthenticated requests, missing explicit
  confirmation, and owner identity binding.
- This operation erases entries from the active owner memory store. It does
  **not** delete the user's account, remove encryption keys from OS keyrings,
  erase conversation history, or propagate deletion to backups, snapshots,
  exports, or other stores. Do not describe it as account-wide erasure.
- Exact-head CI and review are required before relying on this endpoint in a
  production deployment.


## ASI research direction — 2026-12-16

The project's long-term research ambition is now explicitly **ASI**, not AGI.
The engineering roadmap is titled "Yuki Advanced Intelligence and ASI Research
Roadmap". It retains the Levels of AGI framework only as a comparative
measurement reference for capability, generality and autonomy—not as Yuki's
target state or a claim of progress toward superintelligence.

Near-term delivery remains grounded in testable assistant capabilities:
consented learning, trustworthy memory, measured inference performance,
evidence-based analysis and decisions, bounded problem solving, evaluated
creativity, and measurable human benefit. ASI research remains isolated from
production authority, requires independent review, and cannot grant additional
permissions or autonomy based on model-generated claims or benchmark scores.


## Owner-scoped conversation deletion — 2026-12-16

- Added an authenticated `DELETE /v1/conversations/{conversation_id}` route.
  It requires the exact `{"confirm": true}` body and derives ownership only
  from the authenticated session.
- Added a service/store deletion path using a single SQLite write transaction.
  Foreign-key cascades remove messages, generation records and leases belonging
  to that conversation.
- Deletion is rejected with a conflict while an unexpired generation lease is
  held, so active generation is not silently detached from its durable record.
- Added API regressions for authentication, explicit confirmation, owner
  isolation, successful deletion and active-generation conflict.
- This is conversation-level deletion only. It does not delete an account,
  other conversations, owner memory, learning records, OAuth credentials,
  encryption keys, exports, snapshots or backups. SQLite WAL files and external
  backup retention are not represented as erased by this endpoint.
- GitHub Actions was triggered for commit
  `bdced482bb15d0bd74503bf6c42748434b72b4b2`; all seven tracked workflows
  were pending or queued at the first status check. No test pass is claimed.


## Owner-wide storage erasure primitives — 2026-12-16

- `ConversationStore.delete_owner_conversations(owner_id=...)` deletes all
  conversations for one owner in a single SQLite transaction. It refuses the
  operation before deleting anything if any unexpired generation lease exists.
  Foreign-key cascades remove messages, generation runs and leases.
- `SQLiteOAuthCredentialVault.delete_owner_credentials(owner_id=...)` removes
  all OAuth credential rows for one owner in one SQLite transaction. It does
  not revoke remote provider grants; remote revocation must use each provider's
  supported disconnect flow before local credential deletion.
- Tests were added for owner isolation, all-or-nothing active-generation
  blocking, and owner-scoped OAuth deletion.
- These are storage primitives, not an account-deletion workflow. No endpoint
  composes them yet. Learning consent and ledgers, encrypted memory files and
  OS keyring entries, account credentials, exports, WAL/checkpoints, snapshots
  and backups remain separate lifecycle domains.
- Do not call an account deleted until an authenticated, durable, retryable
  lifecycle coordinator has completed or explicitly recorded every required
  deletion/retention stage. Remote provider revocation and backup expiry must
  be reported distinctly from local row deletion.


## Owner-wide learning erasure primitive — 2026-12-16

- Added `LearningConsentStore.delete(owner_id)` to remove only the selected owner's
  hashed consent entry under the existing cross-process file lock and atomic
  JSON replacement.
- Added `OwnerLearningService.delete_owner(owner)` to erase that owner's
  experience ledger, preference ledger and consent entry. The operation is
  idempotent for an already-erased owner and does not modify another owner's
  records or consent.
- Added a service regression covering both learning ledgers, consent removal,
  owner isolation and repeated deletion.
- This is still a subsystem primitive, not an account-deletion transaction.
  Authentication must be disabled/session-revoked first; memory, conversations,
  OAuth credentials, keyring keys, remote provider grants, exports, snapshots,
  WAL/checkpoints and backups require separately tracked lifecycle stages.
- Exact-head CI is required; no local test execution or production readiness is
  claimed.


## Intelligence measurement foundation — 2026-12-16

Added `intelligence/benchmark_catalog.py` and the read-only command
`python main.py intelligence benchmarks`. The catalog defines nine capability
dimensions with candidate metrics, evidence requirements, and explicit known
measurement gaps. All dimensions remain unassessed with null scores; no AGI/ASI
claim is made. CLI and catalog regression tests were added.

This does not run a benchmark or call a provider. The existing evaluator still
uses coarse keyword assertions and requires stronger semantic, generalization,
memory, safety, performance, and human-review datasets before capability
claims or model promotion can be considered.
