# Legacy PR integration backlog

### Follow-up — provider availability failure accounting (PR #1570)

- Integrated the focused fix into `automation/specialist_worker.py`: when the selected provider fails its availability check, the invocation is recorded as a failed provider outcome with bounded latency and the stable `provider_unavailable` code. The specialist handler is never called.
- Added a regression test asserting the failed outcome is visible in provider/agent reliability metrics and no prompt reaches the unavailable provider.
- This closes a telemetry blind spot: a provider could be unavailable at invocation time without contributing a failed outcome to reliability reporting. The health gate remains fail-closed.
- Tests are committed but have not been executed here.

### Follow-up — activation-gated specialist integration review

- Reviewed PR #1583 and its stack: it expects the authenticated event-inbox/desktop-runtime lineage, hosted specialist runtime, manifest catalog, activation registry, and agent health store from earlier PRs. Those modules are not present in this shared-runtime branch.
- Do not copy its five-file patch alone: it would import modules and APIs that do not exist on this branch and would create a partially wired activation gate. Integrate the prerequisite manifest/governance and runtime composition as a coherent dependency chain first.
- The default worker remains deny-by-default with no manifest activation registry until the host governance dependencies are available.

## GitHub backlog snapshot — 2026-12-13

A fresh query of the most recent 100 PRs returned 85 open and 15 closed entries, with no merged PRs in that returned window. The capability families include specialist manifests/activation, worker fleets and lifecycle APIs, tool audit and operations consoles, durable owner-scoped event inboxes, desktop integration, skill trust/quarantine, memory ownership, sandbox evidence, and provider health. This is a bounded recent-PR snapshot, not a full history audit.

The most important dependency chains to preserve:
- Specialist control plane: manifest catalog (#1532) → authenticated governance (#1533) → activation/worker enforcement (#1534) → hosted startup (#1555), with audit and manifest-grant layers (#1539–#1554).
- Worker fleet: lifecycle (#1545) → durable reports/audit (#1546) → authenticated operations API (#1547) → operator controls/overview (#1548–#1549) → explicit process-manager/deployment composition (#1536–#1537).
- Desktop path: canonical launcher (#1577) → provider/desktop specialists (#1578) → desktop task runtime (#1580) → bounded result/allowlist layer (#1581) → activation gate (#1583) and event inbox lineage (#1582).
- Sandbox path: digest-bound manifests/evidence (#1556) → bounded strict JSON (#1557) → approval-bound sandbox foundation (#1585). This path remains disabled pending host attestation and isolation validation.
- Skill trust: exact built-in identity (#1520) → review/approval enforcement (#1519) → owner-managed quarantine (#1521) → persistent composed authorization (#1523). External skill execution remains disabled.
- Knowledge Core (#1376) remains a separate host-dependency composition task; schema/retrieval code does not by itself authorize access to user/workspace data.


- Integrated the later specialist audit operations API and reliability reporting from the hosted control-plane lineage: authenticated event/correlation lookup, integrity/capacity status, bounded latency/failure metrics and conservative daily trends. Added terminal duration measurements and a distinct invocation-denied event; audit timestamps normalize to UTC.
- Wired the specialist audit store and authenticated read-only API into hosted web startup. Added an administrator-only manifest governance overview endpoint required by the operations console.
- Recovered the specialist governance/activation/fleet operations UI from PRs #1548–#1549 and connected its routes to the authenticated manifest, activation, specialist-audit and worker-fleet APIs. The UI has no worker start/restart action; worker startup remains a host-bootstrap responsibility.
- Added static UI wiring checks and dedicated audit API/store tests. Current-head CI is being inspected; do not treat the UI panel as evidence that a worker fleet is running. Hosted launcher currently provisions the control plane but intentionally does not inject a worker fleet.

## External skill quarantine and persistent approval — selective integration (2026-12-14)

- Integrated the metadata-only external skill catalog and lifecycle CLI from PRs #1521–#1523: stage, list, show, review, enable, disable and revoke. Staged source is bounded, read through a no-follow descriptor, digest-pinned to an immutable commit and kept quarantined.
- Integrated persistent digest-bound skill approval and exact trusted-instance identity checks into `ApprovedSkillRuntime` and `YukiCoreAgent`. External/late-registered skills require persistent approval plus a fresh one-shot argument-bound invocation approval.
- Made the general skill catalog discovery-only; its compatibility invocation method fails closed. Disabled in-process Python plugin imports even when a caller provides an allowlist. First-party skills are recognized only by the exact bootstrap-time object snapshot.
- Secured the persistent approval SQLite file and external catalog JSON parsing; duplicate keys, non-finite numbers and oversized/unsafe source records are rejected. Catalog listing is bounded.
- External catalog `enabled` is metadata only. It does not import, register or execute third-party code. No external Python execution or sandbox is enabled.
- Added dedicated tests for quarantine, persistent approval, revocation, identity replacement, plugin fail-closed behavior, CLI lifecycle and runtime composition. Dedicated CI is running on the current head; do not enable external execution based on metadata approval.

## Supervised worker fleet and operator API — selective integration (2026-12-14)

- Integrated PR #1545's specialist heartbeat store, lifecycle supervisor, readiness-aware process manager, explicit deployment/fleet composition, POSIX multiprocessing adapter and single-threaded host bootstrap. Adapted deployment construction to this branch's lease-renewal configuration rather than copying the stacked branch's older heartbeat argument.
- Integrated PR #1546's bounded hash-chained fleet lifecycle audit and structured start/stop/health reports. The audit is tamper-evident, not immutable, and remains single-host SQLite.
- Integrated PR #1547's authenticated worker-fleet operations API and least-privilege roles: operators can inspect, admins can inspect and request cooperative stop. There is intentionally no HTTP start/restart route; startup remains an explicit host bootstrap.
- Wired the worker-fleet API as an optional dependency pair in the shared API runtime; it refuses to compose without both a validated fleet and its audit store. The hosted web launcher does not currently construct or start a fleet.
- Added a dedicated worker lifecycle CI workflow. The process manager, POSIX adapter, heartbeat store, worker supervisor, deployment/fleet rollback and process-readiness tests passed on GitHub Actions run 49199082058. The worker API and hosted runtime workflows are running/re-triggering after their latest changes.
- Worker startup is not enabled by default. POSIX fork requires a single-threaded main-thread bootstrap and is not a security sandbox; a production host still needs isolation, resource/secret policy, quotas, durable cross-host coordination and crash-recovery decisions. Worker health reports process liveness only, not provider or task readiness.

## Approved activation, manifest-scoped tools and hosted composition (2026-12-14)
- CI additionally exposed a provider-health persistence defect: its context-managed SQLite connection closed without commit, so explicit probes/outcomes were rolled back. Fixed the connection manager to commit on success and roll back on exceptions; added reopen-persistence coverage. This restores the fresh-probe prerequisite instead of relaxing it.


- Selectively integrated PR #1534 activation lifecycle: explicit active-version pins, exact digest checks, host-trusted handler bindings, activate/rollback/deactivate audit records, and authenticated activation API routes. Activation does not import manifest code.
- Incorporated PR #1539's authority-narrowing change: the host binding is only an upper bound; every activation resolution returns a fresh binding narrowed to the exact approved manifest capabilities and permissions. Added regression coverage for grant narrowing.
- Integrated PR #1540/#1541 manifest-authorized read gateway and correlated durable audit ledger. Tool authorization re-resolves activation before each read, intersects worker-service permissions with current manifest grants, bounds calls/evidence, treats workspace content as untrusted, and records hash-chained metadata events. Audit capacity or persistence failure blocks subsequent privileged operations.
- Integrated a hosted specialist control-plane composer and wired it into explicit `yuki web` startup. It registers the curated specialist profiles and four shared roles, creates catalog/activation/audit stores, and uses the provider runtime's atomic provider-selection resolver plus fresh provider-health gating.
- The hosted composition intentionally starts no worker and its TaskRuntime denies task operations. There is no process adapter, no owner-scoped task execution API, and no automatic activation. The read-tool gateway is present but is not attached to hosted handlers until trusted workspace-principal and lifecycle composition is completed.
- `main.py` remains the canonical lightweight CLI/terminal dispatcher; optional web composition belongs in `api/launcher.py`. Worker processes must remain outside main.py and be started only by an explicit supervised host deployment.
- Added focused activation, worker-gating, read-tool, durable-audit, hosted-runtime, API-launcher and runtime-composition tests/workflows. CI is running for the current head; results must be inspected before treating these changes as validated.
- PR #1555 is only selectively recovered: the hosted composer and launcher integration are adapted to dependencies present on this branch. Agent deployment supervisor and agent-health control-plane modules from its stacked base are not copied because their worker-process dependency chain is not present. A production worker deployment remains blocked on that chain and a real process isolation adapter.

## Authenticated specialist manifest governance — selective integration (2026-12-14)

- Integrated PR #1533's authenticated manifest API into the current API adapter and shared runtime composition: owner submission, approved-only catalog listing, admin pending queue, digest-bound review and revocation, and bounded audit reads.
- Extended built-in role permissions: administrators receive `agents:read` and `agents:manage`; operators receive `agents:read`; ordinary users receive neither but may submit their own manifest.
- Owner identity is derived from the authenticated session. Pending/revoked records are owner/admin scoped; approved catalog reads redact owner identity for other authorized readers.
- Added atomic SQLite governance audit events for submission, approval/rejection and revocation. Fixed the catalog's connection lifecycle with an explicit transaction manager; catalog writes now commit, and audit failures roll back the associated state transition. Added persistence/reopen, audit ordering and rollback tests.
- Hardened API request parsing against duplicate Authorization headers, duplicate JSON object keys, non-finite JSON constants and excessive JSON recursion.
- Added focused tests for API permissions, ownership, review, revocation, audit access, runtime composition, role permissions and ambiguous request rejection. Tests are committed but have not been executed in this environment.
- The API is opt-in: callers must inject both `SpecialistAgentCoordinator` and `AgentManifestStore` into `build_conversation_runtime`. It does not auto-compose into `main.py` or grant execution authority.
- PR #1534 activation enforcement and PRs #1539–#1541 manifest-scoped tool authority/audit remain separate dependency work. Do not enable specialist execution based solely on catalog approval.

## Specialist manifest catalog — selective integration (2026-12-13)

- Integrated the metadata-only versioned manifest catalog from PR #1532: `automation/agent_catalog.py`, catalog tests, catalog contract documentation and a focused GitHub Actions workflow.
- Hardened the recovered catalog beyond its source PR: persisted manifest JSON is parsed with duplicate-key/non-finite rejection, bounded exact-built-in JSON validation, canonical reserialization and SHA-256 digest verification on every read. Corrupt/tampered manifest records fail closed.
- Review compare-and-set now checks the update cursor's rowcount rather than connection-wide total_changes. Caller-supplied timestamps must be timezone-aware, preventing machine-local interpretation of naive values.
- Catalog approval remains metadata-only. It does not activate specialists, register handlers, grant tool permissions or authorize code execution.
- PR #1533's authenticated API is not yet integrated. Its patch is stacked atop the catalog and also changes auth roles, API runtime composition and audit semantics. Reconcile those surfaces with the current auth/API middleware before adding endpoints; do not copy a cumulative stacked patch blindly.
- PRs #1534 and #1539–#1541 remain dependent on the authenticated governance and activation chain. Worker activation and manifest-scoped read tools remain unavailable until those dependencies are composed and independently tested.
- Catalog tests are committed but not executed in this environment; exact-head CI evidence is pending.

## Legacy PR reconciliation — workspace and durable-result security (2026-12-13)

- Selectively recovered descriptor-relative no-follow workspace reads from PR #1574 into `automation/authorized_read_tools.py`: pinned root descriptors, component-relative opens, symlink/hardlink rejection, descriptor metadata checks, strict argument JSON, and bounded listing/search traversal.
- Recovered PR #1557's strict bounded JSON validator as `core/agent_results.py` and integrated it into `WorkflowRunStore` serialization and persisted definition/result/event parsing. Duplicate keys, NaN/Infinity, overflow, excessive nesting/collections, custom values and malformed stored JSON fail closed.
- Added filesystem race/hardlink and persisted workflow tampering regression coverage, plus `docs/WORKSPACE_READ_TOOL_SECURITY.md`.
- Did not port PR #1574's manifest-authorized adapter test because its adapter and activation/audit dependencies are absent from this branch. The raw read-tool primitive remains unregistered until manifest gateway, live principal verification, durable audit and deterministic close are composed.
- PR #1577 was reviewed but not ported wholesale: its patch removes substantial existing CLI parser/command and test coverage from `yuki_cli.py` while simplifying doctor/provider setup. Reconcile those changes with the current canonical CLI; do not replace it wholesale.
- PR #1585 sandbox execution remains disabled: digest-bound approvals/evidence do not replace host-side isolation attestation, resource quotas, runtime isolation acceptance tests and multi-host coordination.
- PRs #1583/#1581/#1580/#1578 form a stacked desktop/activation/provider/worker chain. They require base and ownership reconciliation before integration.
- Tests are committed but not executed in this environment. Code presence is not production enablement.


### Follow-up — specialist lease renewal and result fencing

- Specialist workers now renew their SQLite task lease while a handler is executing. Renewal uses compare-and-swap against the latest task version; completion uses the latest renewed version.
- Lease renewal failure fences the provider/handler result: the worker does not complete or fail the task under uncertain ownership. Explicit supervisor recovery later journals expired work as interrupted; there is no automatic replay.
- Lease duration and renewal interval are configurable through `SpecialistTaskWorker` and `build_local_worker_runtime`; parallel workers inherit the same policy with distinct lease owners.
- Added regression coverage for a handler running beyond its initial lease, renewal failure fencing, and local runtime lease configuration. Tests are committed but have not been executed here.
- Added `docs/WORKER_LEASE_LIFECYCLE.md` describing the contract, configuration, and single-host SQLite limitations.

### Follow-up — provider health now gates specialist calls

- Connected `ProviderHealthStore` to the local Brain worker composition. Each specialist call now requires a fresh positive probe for the selected provider; missing, stale, negative, or open-circuit health denies execution.
- Added an atomic `ProviderRuntimeManager.current_selection()` snapshot so provider ID and provider instance are pinned under the same manager lock, avoiding a provider-switch race between health verification and invocation.
- Specialist provider attempts now record bounded success/failure latency outcomes. Telemetry write failure after a completed model response does not replay or invalidate that response.
- Health-aware selected-provider routing is explicit. Per-agent provider-preference routing is rejected when health gating is enabled because the current manager does not yet expose an atomic routed-provider identity contract.
- Added regression coverage for fail-closed health gating, outcome metrics, atomic provider snapshots, and invalid local worker composition. Tests are committed but have not been executed here.
- Provider selection invalidates the newly selected provider's prior probe; a successful `yuki provider-test` is required after provider setup or every switch before health-gated specialist tasks run. No automatic retries, failover, or task replay were added.

### Follow-up — streaming capability execution coverage

- Clarified the host wiring contract: pass the `KnowledgeSearchCapability` object through `tool_capability_for_user`; do not independently wire a schema callback and protocol.
- Added a streaming API regression test that exercises a request-specific guarded handler through the authenticated SSE endpoint, alongside the existing non-streaming integration test.
- Exact-head CI has not returned workflow runs or commit statuses for the latest commit. The tests are committed but remain unexecuted/unverified here.
- The Knowledge Core trust dependencies and production enablement gates are unchanged.

## Latest integration progress — 2026-12-13 (request-scoped capability binding)

- Added an authenticated request capability binding: the API resolves a single object containing both the user's advertised schemas and the exact `StructuredToolProtocol` that owns their guarded handlers.
- The binding is passed through `ConversationService` and `AgentExecutionLoop`; the execution loop validates advertised names against that request protocol before the model call and dispatches through the same protocol.
- Both streaming and non-streaming API chat paths use the shared binding resolver. The legacy schema callback remains supported for handlers already present in the default loop; the two configuration modes cannot be combined.
- Added regression tests for alternate request protocol dispatch, unregistered advertised handler rejection, and authenticated API capability binding. These tests have been committed but have not yet been executed in this environment.
- Added `docs/REQUEST_SCOPED_CAPABILITY_COMPOSITION.md` describing the host contract and Knowledge Search integration prerequisites.
- This closes the previous manual-wiring gap between Knowledge Search schema exposure and executable protocol registration. It does not provide the host-owned live session/workspace/audit/database dependencies; Knowledge Search remains disabled by default until those dependencies are composed and acceptance-tested.

**Audit snapshot:** 2026-12-13 (refreshed after provider-health selective port)  
**Purpose:** Preserve the existing Yuki capability backlog, identify dependency order, and prevent duplicate implementations while the local MVP is integrated through `main.py`.

This is a review of the currently visible open-PR backlog and selected older PR chains. GitHub search returns at most 100 results per query; this document records the major capability clusters reviewed, not a claim that every historical PR has been exhaustively code-reviewed.

## Latest integration progress — 2026-12-13

- Current integration head at this documentation refresh: 1dba2bb76db44b18b6046a6f1f944b0b1dc63826 (PR #1498; base cli/brain-command-surface).
- main.py remains the stdlib-only canonical lazy launcher. Explicit commands dispatch through yuki_cli.py; no-argument startup enters integrated_terminal.py. Keep application composition and business logic outside the launcher.
- The shared application runtime enforces the same 1–10 Brain step bound as the local Brain planner. The local worker runtime registers 100 specialist profiles across four bounded handler families; these are routing profiles, not 100 always-running processes.
- Skill operations now include static AST scan, metadata-only JSON manifest discovery, exact-manifest-digest approval/revocation, persisted approval listing, and an approval-drift audit. The new skills approvals audit classifies current, stale, missing, and revoked manifests. Manifest approval remains metadata-only: it does not import, trust, register, or execute external Python.
- The older #286–#298 guarded invocation chain remains a source of capabilities to reconcile. Its historical name-only approval behavior must not be restored; retain the current argument-bound one-shot approval boundary and exact registered-object checks.
- Request-scoped execution context from #1376 is carried out-of-band from the authenticated conversation API through ConversationService, AgentExecutionLoop, StructuredToolProtocol, and GuardedToolRuntime. Context-aware handlers receive the authenticated actor, bearer session token (excluded from repr), and request ID; handlers still must revalidate the live session and resource grants. Existing non-context-aware tools retain their legacy call contract; protected handlers must deny in __call__ and implement invoke_with_context. A reusable `ContextBoundToolHandler` now freezes parsed arguments and requires an exact-True authorization result on every invocation; protected dispatch cannot fall back to the legacy one-argument call.
- The #1376 Knowledge Core storage/read foundation is now selectively ported: schema v4 and migrations, authorization tables/repository, transactional generation staging/activation/reclamation, bounded lexical retrieval, POSIX source verification, host dependency composition, and a protected knowledge.search adapter. The POSIX reader rejects non-canonical paths, symlinks, hard links, traversal, and oversized reads with before/after authorization. GuardedToolRuntime now supports explicit context-required versus legacy tool classification; protected handlers cannot run without an out-of-band ToolExecutionContext. These components are implemented but not yet enabled in the default Yuki application runtime: the host must still supply private DB lifecycle, live auth, workspace selection/root mapping, trusted mount topology, and a version-pinned parser verifier. Knowledge Core #1376 remains stacked on #1355; the #1355 base divergence still blocks wholesale merge.
- At head `1ab798d`, the agent loop now validates the full request's advertised function schemas and rejects any unadvertised proposed tool call before dispatching any call in that batch, including streamed responses. Exact-head GitHub Actions workflows (quality gates, dependency audit, execution evidence, durable workflow store, and workflow safety) were still queued at the latest poll; no exact-head pass result is available yet. Earlier successful workflow subsets do not substitute for validation of this exact head. A successful subset is not a release gate.
- Provider health from #1437 has now been selectively ported: bounded SQLite probe/outcome telemetry, fail-closed freshness checks, closed/open/half-open circuit reporting, and the rule that task success cannot replace an explicit recovery probe. The original #1437 branch diverges substantially (218 ahead/308 behind the integration branch at review time), so no wholesale merge was attempted. The port also closes SQLite connections deterministically and treats malformed probe timestamps as unavailable. This is a telemetry/dependency-gate primitive only; provider routing and probe scheduling are not wired. The shared provider runtime now owns the health store and exposes the selected provider's persisted health; the explicit `provider-test` CLI records successful/failed live probes, and `provider-status` reports the last live-probe snapshot separately from provider-defined availability. Health-store failures are reported as diagnostic errors and do not crash the CLI or invalidate a successful live inference probe. Automatic probe scheduling, health-aware provider selection, and per-attempt outcome instrumentation across chat/Brain remain unimplemented.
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
3. Provider resilience: selectively ported #1437 health telemetry and fail-closed circuit state. Next, design a separately tested provider-manager adapter and explicit probe scheduler; do not let task routing treat a half-open circuit as healthy.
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


## December 13 runtime wiring audit

A source-level pass over the #1498 shared-runtime branch confirmed the following integration boundary:

- `build_yuki_application_runtime()` constructs `GuardedToolRuntime({}, _DenyAllApplicationTools())`. The local CLI/integrated-terminal chat loop therefore has no executable tool handlers by design; this is a safe deny-by-default state, not a functioning general-purpose tool catalog.
- `YukiConversationAPI` creates a trusted `ToolExecutionContext` from the authenticated user, session token, and request ID, and passes user-specific tool schemas into the conversation service. Those schemas are proposals only: they do not register corresponding handlers in the shared local runtime.
- `GuardedToolRuntime` correctly requires `invoke_with_context` for tools explicitly classified as context-required. Any protected integration must use that path and must not silently fall back to a legacy one-argument handler.
- The current context carries actor/session/request identity, but the inspected API construction alone does not establish a Knowledge Core workspace grant, resource identity, conversation-to-workspace binding, or a live session revalidation contract at the handler boundary.

**Next implementation gate:** do not wire Knowledge Search or other read tools into the shared local chat loop yet. First define a host-owned capability factory that revalidates the authenticated session, actor/owner, conversation ownership, workspace grant, and requested resource on every invocation; then bind the resulting handler to the exact trusted context and add negative tests for missing, expired, mismatched, and revoked grants. Keep the empty registry in place until that complete contract exists. API tool schemas must be derived from the same registered capability set so the model cannot be shown tools that the runtime cannot safely execute.

This is a source inspection finding, not a claim that API tools are broken in every embedding: an embedding may provide a separate correctly composed `ConversationService`. The shared local application builder inspected here does not currently provide that wiring.


### Context-bound tool adapter foundation

- Added `core/context_bound_tool.py` with `ContextBoundToolHandler`, a reusable adapter for host-supplied live authorization and execution callbacks.
- The adapter requires trusted `ToolExecutionContext`, parses bounded JSON object arguments, rejects duplicate keys and non-standard constants, freezes nested argument data, and calls the authorization callback on every invocation.
- Authorization must return exactly `True`; callback exceptions and all other outcomes deny execution. The legacy one-argument call path cannot execute the operation.
- Added focused unit coverage and a GuardedToolRuntime integration test.

**Not yet wired to Knowledge Core or the default local runtime:** the adapter deliberately does not invent a session validator, workspace grant repository, or resource resolver. A host must supply those real services and revalidate session, actor/owner, conversation, workspace, and resource grants inside the authorization callback. The shared local runtime remains deny-all until that host contract and its end-to-end negative tests are implemented.


### Request-scoped advertised-tool enforcement

A security review found that the agent loop parsed model-proposed calls and delegated them to the guarded registry, but did not compare those calls against the function schemas advertised in the current request. This meant the model could propose a registered tool that the caller's per-request schema callback had not exposed.

The agent loop now derives a unique allowlist from the current request's function-tool schemas and rejects the entire proposed batch before dispatch if any call name is not in that allowlist. Malformed or duplicate advertised schemas fail before the model is invoked. This is enforced in the common post-response path, covering both streaming and non-streaming model adapters.

Regression coverage includes an unadvertised registered tool and a mixed batch containing one advertised and one unadvertised tool; neither may execute. This complements—not replaces—the guarded runtime's name policy and the Knowledge Search handler's live session/workspace/resource checks.


### Provider switch consistency
The local worker runtime previously received the initial provider object, which could become stale after an administrator selected another provider. The integration now passes the shared provider manager into worker composition. A lazy selected-provider adapter resolves the active provider once at the start of each specialist task and holds that object for the full request. This preserves one-provider-per-task semantics across provider switches; automatic health-aware routing is still not implemented.


## Desktop worker integration update (2026-12-14)

Selectively ported the execution path from PR #1580 into
`architecture/shared-yuki-application-runtime`; the historical PR itself
remains open/draft and was not merged wholesale.

Integrated:
- `automation/desktop_worker_runtime.py` composes a serial supervisor over
  the same authenticated desktop `TaskRuntime` and reuses the hosted
  manifest/activation registry.
- The internal desktop worker principal is limited to completion, failure,
  lease renewal and recovery; it cannot create, list, approve or cancel tasks.
- The desktop controller binds the worker owner resolver to its exact
  authenticated session. It stops further claims when that session is no
  longer live and revalidates the session after the cycle.
- Owner digests are enforced in worker claims, expired-lease recovery,
  lease renewal, and terminal completion/failure SQL updates. Owner digests
  are immutable; historical unowned rows remain quarantined.
- The supervisor rejects overlapping cycles. The desktop UI exposes an
  explicit off-thread **Run approved work** action, capped at three serial
  tasks; no worker starts automatically.
- Startup integrity checks now include the desktop provider-health and hosted
  specialist control-plane SQLite stores.

Validation still required:
- Focused CI workflow authored for owner isolation, worker lifecycle,
  desktop composition and controller tests. No exact-head workflow run or
  combined status was returned at the latest check; do not mark this item CI
  verified yet.
- Manual desktop acceptance must verify sign-in, task creation, exact-version
  approval, successful execution after explicit activation, account switching,
  session expiry during a provider call, logout draining, and restart recovery.
- Synchronous provider calls are not forcibly interrupted. An in-flight call
  is allowed to unwind; the controller bridge drains it before logout finishes.
- PR #1580 remains a source/reference PR, not a merge candidate until its
  diverged base lineage is reconciled and the current consolidated branch is
  reviewed.


## Consolidated shared-runtime branch update — 2026-12-14

This section supersedes older status statements above where they conflict with the current `architecture/shared-yuki-application-runtime` branch. The backlog records historical PR dependencies; it is not a claim that every stacked PR is independently mergeable.

- The current branch includes the metadata-only specialist manifest catalog (#1532), authenticated manifest governance API (#1533), activation registry and manifest-scoped read authorization/audit foundations (#1534, #1539–#1541), plus local Brain composition that passes its hosted activation registry and health store into the supervised local worker runtime. This is a local integration path; it does not establish that the hosted worker fleet is started or that all hosted identity/workspace dependencies are composed.
- PR #1583's activation-gated specialist review is therefore partially recovered through the local Brain composition. The earlier statement that the default worker has no activation registry is stale for this branch; the local worker receives the hosted registry. Hosted worker activation remains opt-in and must be verified independently.
- The local desktop controller binds worker claims to the exact live authenticated session, rechecks the session after a synchronous worker cycle, and revokes session-approved queued tasks on logout. The shared desktop bridge closes its authorization gate before waiting for active specialist operations and performs retryable two-surface cleanup. Focused tests cover expiry, logout, concurrent logout, in-flight operations and worker fencing. These are code/test contracts, not a substitute for target-machine desktop acceptance.
- Provider setup now has an informational `doctor` mode and an explicit `doctor --strict` configuration gate. Strict mode does not claim live inference; `provider-test` remains the explicit live probe. The Ollama readiness probe rejects redirects rather than following them.
- Latest observed GitHub check-runs for head `65cc179b50a17c6dae1ec5dc42a223770a485afb`: 27 completed successfully and 3 Python 3.11 full-suite jobs remained in progress (Ubuntu, macOS, Windows) at the time of this update. No local test execution is claimed. Re-poll the exact head before changing release status.
- PR #1498 remains open and draft even though GitHub reports it mergeable. Do not merge until the draft state is intentionally cleared and all required checks/reviews/base-branch requirements are satisfied.
- Release readiness remains NOT READY. Do not enable sandbox execution, external Python skill execution, hosted worker processes, or Knowledge Core merely because their metadata, API, or policy layers exist.
## Worker shutdown follow-up — 2026-12-14

- The shared specialist supervisor now passes its stop signal into bounded sequential and parallel cycles. Workers stop claiming additional tasks after observing shutdown; already-claimed synchronous handlers are drained under their active lease and ownership checks.
- Added a parallel shutdown regression test: two in-flight tasks complete after the stop request while a third queued task remains unclaimed.
- The inference worker supervisor already drains its synchronous `run_once` call before checking the stop event again. Its constructor now preserves explicitly supplied stop-event and wait objects even if they are falsey.
- Added inference lifecycle regressions for in-flight drain/no subsequent claim and falsey stop-event identity.
- These changes do not forcibly interrupt provider calls. A process manager must enforce its termination deadline; forced termination can leave a lease to expire and be recovered as `interrupted`.
- CI on commit `622e5af17fe15542045ffea2d79536cdc0b5a2f4` showed the Ubuntu full-suite runner receiving an external shutdown signal during the test step (not an observed assertion failure); other targeted checks passed. New lifecycle tests are being validated on the current head.
- The 100-profile specialist catalog (#1492), deterministic intent routing (#1499), durable Brain CLI planning (#1495), and lightweight launcher (#1477) are reported by their PR descriptions as ported into the #1498 shared-runtime branch. Their original branches remain draft/divergent and should not be merged independently.
- Current release readiness remains NOT READY; graceful shutdown tests do not establish hard-kill safety, distributed coordination, or production deployment acceptance.


## Desktop execution and authenticated event inbox — selective integration (2026-12-14)

- PR #1580's desktop worker path is selectively integrated in the shared-runtime branch. Added an end-to-end regression that composes the hosted activation registry, provider-health gate, owner-scoped desktop task runtime, exact task-version approval, and supervised desktop worker. The focused **Task owner isolation and desktop worker** workflow passed on commit `5295da565cb60ccfd8e1813eb64478dbee2b32d8` (run 49215599895).
- PR #1582's event inbox is selectively integrated: `automation/event_inbox.py`, authenticated `/v1/events` routes, hosted-store composition, bounded idempotent payload storage, owner-scoped dispatch leases, and fixed server-owned approval-gated workflow definitions.
- Event ingestion does not dispatch or execute tasks. The dispatcher is a separate service contract; no background dispatcher starts during web startup. External webhook signature verification, provider-specific source authentication, distributed storage, and multi-host coordination are not implemented. SQLite remains local single-host storage.
- Added API/store/runtime/launcher tests and a dedicated workflow. The initial workflow failed because its job omitted project dependency installation; the workflow was corrected. The **Durable event inbox** workflow then passed on commit `55b16a743d558c3e0e70bf352f8d9189ba916d50` (run 49215993513), including inbox store, authenticated API, hosted runtime/launcher composition, dispatcher, and workflow ownership/approval tests.
- PRs #1580 and #1582 remain open draft reference PRs on divergent stacked bases; their patches were not merged wholesale. Continue using the consolidated #1498 branch and reconcile future deltas selectively.
- PR #1498 remains draft and release readiness remains NOT READY. Re-poll exact-head quality checks after the latest documentation/code commit; focused workflow success is not full-suite or production acceptance evidence.


## Cross-branch integration audit — 14 December 2026

The following open draft branches were inspected against the current shared-runtime branch. They are reference implementations, not automatically safe merge candidates.

### PR #1583 — local activation and provider-health worker integration

- The current shared-runtime branch already composes the hosted manifest/activation registry into local Brain workers, passes the shared provider manager into local worker composition, and supplies the persistent provider-health store. The focused hosted specialist and provider-worker workflows pass on the current #1498 head.
- PR #1583 carries a related implementation on the separate `integration/event-inbox-on-bounded-desktop-runtime` lineage. It adds explicit provider-manager and provider-health injection to hosted/local specialist composition and provider identity-aware outcome accounting.
- Treat this as a delta-review source, not a duplicate branch to merge. Compare provider identity capture, failed-probe accounting, per-task provider pinning, and activation-registry preservation against the current implementation before porting any additional code.
- Required tests for any delta: provider switch during an in-flight task, selected-provider identity recorded for both probe and generation, stale/missing probe denial, activation revocation before handler invocation, and concurrent worker clone preservation.

### PR #1574 — descriptor-relative workspace reads

- The patch pins a workspace directory descriptor and uses `O_NOFOLLOW`, `dir_fd`, descriptor-based `scandir`, and `fstat` checks to reduce symlink/TOCTOU exposure on supporting POSIX systems.
- The implementation deliberately fails closed when those primitives are unavailable. In particular, the current capability check does not provide a Windows handle-based equivalent, so the secure read gateway would become unavailable on the project's primary Windows target if this patch were copied without a platform adapter.
- Do not port it as a cross-platform replacement yet. Keep the current bounded path checks, and implement a Windows-specific handle/reparse-point-safe traversal adapter plus platform-specific race tests before enabling descriptor-relative reads on Windows.
- Acceptance matrix: Linux and macOS descriptor traversal, Windows reparse-point/junction handling, symlink swap races, hard-link policy, root replacement, directory rename, and deterministic descriptor cleanup after exceptions.

### PR #1577 — canonical launcher lineage

- The current #1498 branch already keeps `main.py` as a lazy dispatcher and composes the local and hosted runtimes in dedicated factories. PR #1577 is a separate launcher consolidation branch and should be compared for genuine missing commands/runtime paths only.
- Its diff rewrites the CLI test module substantially. Do not transplant that test rewrite wholesale: preserve the broader existing regression suite and add only missing dispatch/packaging cases.

### Current decision

Continue using `architecture/shared-yuki-application-runtime` as the consolidation target. Port only isolated, reviewed deltas with focused tests; do not merge stacked PRs with unrelated bases or treat GitHub's `mergeable` flag as proof of integration safety. Keep all execution, skill loading, and worker activation gates closed until the relevant exact-head tests and target-platform acceptance checks pass.


## Sandbox and desktop execution reconciliation — 14 December 2026

### PR #1585 — approval-bound Docker sandbox execution

- The PR introduces a separate owner-scoped sandbox submission API, one-shot task approvals, a durable execution task model, a supervised Docker worker, and operations documentation. Its base is `integration/digest-bound-sandbox-evidence`, not the shared-runtime consolidation branch.
- The current consolidation branch does **not** contain the PR's `api/sandbox_execution.py`, `automation/sandbox_execution_runtime.py`, `automation/sandbox_execution_submission.py`, or `automation/execution_task.py` composition. The existing `docs/ISOLATED_EXECUTION_THREAT_MODEL.md` still describes the implementation and independent validation as outstanding; the default sandbox setting remains disabled.
- This is a meaningful capability gap, but the PR's own updated release notes explicitly say it does not provide trusted host attestation, independent sandbox validation, quotas, or production isolation. Do not cherry-pick the entire stacked PR or enable the feature based only on container flags and tests.
- Before porting, perform a file-by-file security review of Docker invocation, daemon trust, mount construction, network isolation, rootless enforcement, image digest verification, CPU/memory/PID/disk quotas, workspace snapshot integrity, output import, approval expiry/replay resistance, owner isolation, cancellation, cleanup, and durable evidence. Require an independent host-isolation acceptance test and a Windows-compatible operator story; Docker availability alone is not attestation.
- Keep execution disabled by default and retain the current fail-closed host execution gate. A future port should be isolated behind a dedicated runtime factory, with no execution path added to `main.py` itself.

### PRs #1580 and #1581 — desktop worker and bounded specialist results

- The current consolidation branch contains the bounded JSON result validator in `core/agent_results.py`, applies it in `core/agent_orchestration.py`, and includes local Brain/worker composition. Exact-head CI for desktop task-owner isolation, worker service, unified task runtime, bounded orchestration, and specialist handler worker completed successfully on commit `fc9e0b3f44eb1475c2d114f4aa184779b2600f89`.
- Treat these PRs as substantially reconciled capability sources, not a reason to duplicate modules. Remaining work is application-surface acceptance: desktop UI task submission/status/cancel, authenticated owner context, approval presentation, shutdown/drain behavior, and Windows packaging tests.

### Exact-head CI follow-up

- On `fc9e0b3f44eb1475c2d114f4aa184779b2600f89`, the specialist read-tool integration, supervised recovery, provider worker, hosted control plane, desired-state deployment, durable event inbox, skill quarantine, workflow safety, and desktop wake-word UI workflows all completed successfully.
- The full quality-gates run reached its platform matrix: installed CLI jobs for Python 3.10–3.12 across Windows/macOS/Linux passed, and the Qt offscreen smoke test passed. At the latest inspection, the full Python 3.11 suite jobs on Windows, macOS, and Linux were still running. Do not mark the full suite green until all three complete.


## Branch integration risk — 2026-12-14

A fresh comparison of `architecture/shared-yuki-application-runtime` against `main` reports **763 commits ahead and 6 commits behind**, with a diverged history. The comparison includes the expected shared-runtime, specialist-control-plane, worker-fleet, desktop, provider, security, and documentation work, but this branch must not be merged as a simple fast-forward.

Before release integration:
- Rebase or merge the six current `main` commits into a dedicated integration branch and resolve conflicts by preserving the shared-runtime boundaries.
- Re-run the complete quality workflow after conflict resolution; focused workflow successes from the pre-integration head are not evidence for the rebased tree.
- Review the six incoming `main` commits for changes to launcher, provider setup, migrations, dependency manifests, and security-sensitive APIs.
- Keep `main.py` as a lazy surface dispatcher. Do not move provider, API, desktop, worker, or specialist composition into the launcher.
- Do not mark PR #1498 ready or merge it while the history is diverged and the full quality workflow remains cancelled/incomplete.

The comparison is a branch-level snapshot, not a claim that every historical PR has been recovered. The backlog remains selective: each capability must be reviewed with its dependency chain, platform behavior, tests, and activation defaults before porting.

## Broader historical capability audit — voice, model research, memory and device scope (2026-12-14)

A targeted GitHub PR search was performed beyond the recent specialist-control-plane stack. This is a feature-family audit, not a claim that every closed PR was merged or that every capability is production-integrated.

### Voice and hands-free interaction

- **Merged foundations:** #1009 secure explicit recording-file creation; #1012 privacy-first bounded local transcription; #1016 voice profile metadata; #1017 bounded local TTS playback; #1021 opt-in spoken replies; #1022 truthful backend capability reporting; #1023 optional Kokoro TTS adapter; #1028 local openWakeWord session foundation.
- **Architecture-only or incomplete:** #1010 defines an always-ready companion voice architecture but does not implement always-on listening or camera awareness. #1043 defines consented voice-cloning lifecycle but explicitly has no cloning backend.
- **Integration/release gaps:** physical microphone permission and acoustic false-accept/false-reject testing; clean-machine audio dependency packaging; real voice audition; end-to-end wake-word UI controls; device-specific reliability; and voice cloning remain separate work. Do not enable ambient listening by default or treat the wake-word foundation as a production hands-free assistant.

### First-party model research and provider ecosystem

- **Historical model lineage:** #792 first-party artifact registry; #794 licensed third-party model lineage; #793 Yuki-Core from-scratch training prototype; #795 Safetensors checkpoint format; #797 verified local Yuki-Core inference foundation; #778 hardened model evaluation; #798 local-first provider defaults.
- **Important limitation:** the #793 training work is explicitly a compact research prototype, not a capable assistant. #797 is a bounded inference path for that prototype, not a production general-purpose model server. The artifact registry/inference foundation does not prove model quality, signing, license clearance, or production suitability.
- **Recommended product architecture:** use proven, licensed open-weight models through the provider abstraction for near-term capability; keep Yuki-Core training as a separate research/evaluation track. Require benchmark suites, task-specific quality thresholds, model-card/provenance review, signed manifests, resource budgets, safety evaluations and reproducible performance measurements before promotion.

### Memory, desktop and product runtime

- **Historical capabilities to preserve:** #523 Unicode-aware offline lexical memory retrieval; #524 authenticated consent-gated memory API; #988 private local memory storage; #1002 owner-scoped model-loop and SQLite recovery diagnostics; #1004 Yuki persona and bounded response roles; #1005 native desktop foundation; #1007 atomic task-state/audit transitions; #716 stable CLI packaging.
- These are foundations with explicit boundaries. In particular, consent-gated memory does not imply automatic conversation capture, semantic retrieval or cross-device synchronization. The desktop Qt smoke test does not equal a full signed installer acceptance test on a clean Windows machine.

### Device, spatial and removed capabilities

- #726 is a research/design assessment for spatial awareness; it does not add a live map renderer or agent action adapter.
- #709/#713 proposed LAN calling/signaling foundations but #715 explicitly removed the LAN calling capability and its allowlist. Do not restore calling or media transport by copying the closed PRs.
- Paired-device enrollment and inference foundations remain separate from remote desktop control. Device actions require explicit enrollment, narrow capabilities, visible user approval, revocation and audit.

### Audit coverage and next reconciliation work

- The repository search returned the latest 100 open and latest 100 closed PRs, plus targeted historical searches for voice, wake-word, model registry/training/inference, memory and device capabilities. This is not the complete repository history; older PR pages and every stacked branch still require pagination and dependency analysis.
- PR status alone is not an integration signal. For each candidate, verify merge status, merge-base, changed files, current branch equivalents, exact-head CI, and whether its dependencies exist. Prefer current-main selective ports over wholesale merges of stale stacks.
- Prioritize completing the current shared runtime's memory, provider, desktop and task flows; then integrate voice UI and packaging as a coherent vertical slice. Keep the experimental Yuki-Core research stack isolated from default inference until it meets the same release gates as external providers.


## Follow-up dependency audit — 2026-12-14

A follow-up inspection of the latest integration PR lineage found that several open PRs are **stacked dependency branches**, not independent changes that can safely be cherry-picked onto the current application branch:

| PR | Capability | Base dependency | Current treatment |
|---|---|---|---|
| #1573 | Provider-specific health probes | `integration/web-audit-runtime-bootstrap` | Shared provider health foundations already exist; compare behavior and tests before porting remaining deltas |
| #1575 | Authenticated desktop Brain plans across specialists | `integration/provider-health-attribution` | Requires provider-health lineage and desktop runtime composition |
| #1578 | Provider health and desktop specialists in shared runtime | `integration/web-specialist-control-plane` | Inspect composition against current worker/hosted control plane; avoid duplicate runtime registration |
| #1580 | Approved desktop tasks on shared specialist runtime | `integration/desktop-shared-task-worker` | Candidate for bounded desktop runtime integration; preserve explicit user-triggered cycle and owner scope |
| #1581 | Bounded specialist results and allowlists | `integration/desktop-shared-task-worker` | Depends on #1580's desktop worker runtime |
| #1582 | Authenticated owner-scoped event inbox | `integration/bounded-agent-results-on-desktop-runtime` | Depends on #1581's bounded result contract |
| #1583 | Approved specialist activation in local Brain worker | `integration/event-inbox-on-bounded-desktop-runtime` | Depends on #1582's event inbox lineage |
| #1584 | Sandbox evidence and manifest governance UI | Independent diagnostics/security work | Review components individually; diagnostics are not proof of runtime isolation |
| #1585 | Approval-bound sandbox execution | `main` | Optional, disabled-by-default execution foundation; not production sandbox attestation |

PR #1571 is closed without a merge and must not be treated as the authoritative current specialist registry; the manifest catalog and later activation-gated paths supersede that approach. These PR states and base/head relationships were checked against GitHub metadata on this date. Preserve the dependency order when reviewing future integration work. Do not merge the stacked PRs as a batch or change their bases merely to make them appear mergeable.

The current application branch already contains focused implementations and tests for specialist activation, durable workflow storage, supervised worker fleet, provider health gates, bounded result handling, and manifest-authorized reads. Remaining work is to prove the end-to-end composition on the actual desktop and service entry points, and to close platform security gaps—not to add duplicate catalogs or parallel worker systems.

## Follow-up audit — current open PR stack and worker shutdown race (2026-12-14)

- Re-queried the repository's open PR inventory and reviewed the current stack around shared Brain runtime, persistent skill authorization/quarantine, Knowledge Core, approval-bound sandbox, sandbox evidence/governance UI, specialist activation, authenticated event inbox, desktop approved-task worker, bounded results/allowlists, web/desktop launcher composition, provider health, and Windows descriptor-relative workspace reads.
- The current branch already has substantial implementations for bounded task results, desktop worker composition, owner-scoped durable event storage, provider health gates, specialist manifest/activation governance, and authorized read-only specialist tools. Remaining open PRs must be treated as candidates for *delta review*, not proof that a feature is absent and not safe-to-merge independent branches. Continue checking each PR's base branch, dependency chain, file-level overlap, and exact-head CI before porting.
- Re-inspected `main.py`: it is already the canonical lazy dispatcher. Keep CLI/terminal dispatch there; do not pull service construction, provider selection, worker lifecycle, desktop, API, or specialist registration into this file.
- Found and fixed a shutdown race in `WorkerSupervisor.close()`: setting the closed flag only after obtaining the cycle lock allowed another cycle to begin while close was waiting. The new state-lock protocol sets `closing` first, atomically rejects new cycles, and then drains the active cycle. Regression coverage asserts rejection during the drain window.
- Commits: `55e87adeb8275bfc0b544e2b15bb0cdd772f6b52` and `2d9acc08f224dbc3a863138302f7dda95291ecc9`.
- CI for the new worker-fence code was queued/in progress at inspection. No pass is claimed. The preceding desktop integration head had 20 focused workflows green, with the broad quality gate and several integration workflows still running.


## Follow-up implementation verification — 2026-12-14

- PR #1583's key local activation wiring is already present in the consolidation branch: `core/local_brain_application_runtime.py` builds the hosted specialist runtime, then passes its `activation_registry` and `health_store` into `build_local_worker_runtime`. The local worker factory passes the activation registry to `SpecialistTaskWorker` and the agent-health store to `WorkerSupervisor`. Do not duplicate this composition; inspect PR #1583 only for behavioral deltas and missing tests.
- PR #1574 remains a POSIX-only secure-read candidate. Its explicit fail-closed capability gate means it must not be copied as the Windows implementation. Windows needs handle-relative traversal or an equivalent audited Win32 design that rejects reparse points/junctions and validates opened-handle identity under adversarial rename/swap tests.
- PR #1376's protected Knowledge Core repository, fresh workspace authorizer and POSIX source verifier exist. `knowledge/runtime_dependencies.py` requires host-supplied session, membership, audit, workspace-root, policy-revision and parsed-chunk verification callbacks plus an explicit trusted-mount assertion. The local `YukiApplicationRuntime` still builds `GuardedToolRuntime({}, _DenyAllApplicationTools())`; this is intentional until those trust anchors are composed and request-scoped schemas match executable handlers.
- The canonical `main.py` already dispatches to the shared CLI/terminal runtime. Service construction belongs in the runtime factories, not the entrypoint.
- Current consolidation head at this audit: `022461d679d72e31aac05d2c9bf635a05cbe0403`; PR #1498 remains draft and its branch is 809 commits ahead / 6 behind `main`. Exact-head focused CI is broadly green, but the full Yuki quality gate was still in progress and Phase 90 retry workflow queued. No full-suite or production-readiness claim is warranted.

## Shared runtime hardening follow-up — memory consent and CI evidence (2026-12-14)

- Tightened `OwnerMemoryService` to require the durable `MemoryConsentStore` implementation instead of accepting any duck-typed object with `is_enabled`/`set_enabled`. This prevents accidental composition with ephemeral or non-persistent consent adapters.
- Updated API runtime coverage to construct the real persistent consent store and added a regression test rejecting an ephemeral adapter.
- Hardened consent JSON loading in the shared branch: bounded file size, strict UTF-8, duplicate-key rejection, non-standard constant rejection, owner-key format validation, exact boolean values, and fail-closed handling of malformed data. The invalid-UTF-8 regression fixture now writes actual invalid bytes.
- Latest integration branch head observed during this audit: `c8f8fd24f8690561d2f986efb77c186de50805da` (PR #1498; base `cli/brain-command-surface`). The branch remains substantially divergent from `main`; do not retarget/merge without a deliberate six-commit base reconciliation and full diff review.
- Focused workflows for persistent skill approval and hosted specialist control plane completed successfully in the observed run. The broad quality workflow had successful Linux and macOS installed-CLI jobs and a successful desktop smoke job, but several full-suite and installed-CLI matrix jobs were cancelled while the workflow run remained active. This is not a green full-suite result. A request to rerun cancelled jobs was rejected because GitHub still considered the containing run active.
- `OwnerMemoryService` and `MemoryConsentStore` still use path resolution/open operations that can follow parent symlinks or Windows reparse points and are not race-resistant. Do not describe owner-memory storage as hardened against local filesystem attackers on Windows; implement handle-based reparse-point-safe traversal and adversarial swap tests before claiming that boundary.
- The current `main.py` remains intentionally minimal and lazy. API composition belongs in `api/launcher.py`, shared services in `core/yuki_application_runtime.py` and `api/runtime.py`, and supervised worker startup in an explicit host bootstrap. Do not move provider, desktop, API, or worker construction into the launcher.
- No legacy PR was merged or closed during this review. The old PRs are stacked on divergent bases; compare their unique file-level changes and prerequisite chains before integrating or closing them.

## Launcher PR delta review — PR #1577 (2026-12-14)

A patch-level review of PR #1577 found that its proposed `yuki_cli.py` rewrite is not a safe wholesale port. Relative to the current consolidation branch, the patch removes or bypasses existing command families and behavior, including the Brain plan/task surface, Knowledge Core status/verification/initialization commands, capability inventory, strict provider-readiness reporting, provider selection/catalog runtime handling, and shared application-runtime construction/cleanup paths. Several command branches are reduced to legacy provider calls. This is a functional regression risk despite the PR's launcher-focused title.

Decision:
- Keep the current richer CLI and canonical lazy `main.py` dispatcher.
- Port only independently verified packaging/quickstart improvements from #1577 after comparing the exact tests and command behavior.
- Do not replace `yuki_cli.py` wholesale or close #1577 as integrated until its unique changes are reconciled.
- Added `tests/test_main_dispatch.py` to explicitly cover CLI argument forwarding, terminal fallback, and explicit empty-argument behavior. This is additive to the existing CLI and packaging tests; the repository does not contain a separate `tests/test_main.py`.
- Commit for launcher regression coverage: `0cd64f4c3fe57c03c05e4d4b7e0623cd15b8df18`.

The quality-gates workflow for that commit is queued/in progress. The exact-head dependency manifest audit, workflow-engine safety tests, durable workflow-store tests, and execution-evidence staging tests have completed successfully; these focused passes do not substitute for the full platform matrix.


## Legacy branch comparison and exact-head validation — 2026-12-14 (12:00 UTC+04)

The following legacy heads were compared directly against `architecture/shared-yuki-application-runtime`; they are not clean ancestors of the consolidation branch. Preserve their unique changes through selective integration and regression tests rather than merging their stacked branches wholesale:

| PR | Capability | Compare status | Ahead of consolidation | Behind consolidation | Unique changed files |
|---|---|---:|---:|---:|---:|
| #1492 | 100 specialist profiles/catalog | diverged | 9 | 753 | 8 |
| #1499 | Specialist intent routing | diverged | 15 | 753 | 6 |
| #1523 | Persistent skill authorization | diverged | 109 | 626 | 32 |
| #1524 | Owner-scoped memory API | diverged | 110 | 626 | 36 |
| #1574 | Descriptor-relative workspace reads | diverged | 366 | 626 | 116 |
| #1585 | Approval-bound sandbox foundation | diverged | 497 | 626 | 151 |
| #1582 | Authenticated event inbox / desktop lineage | diverged | 365 | 626 | 119 |
| #1583 | Approved specialist activation | diverged | 371 | 626 | 119 |

These counts are GitHub compare metadata, not a count of independently shippable features. In particular, the high behind counts reflect stacked history and do not imply the PR contains hundreds of new files. Compare file lists and patches before porting each capability.

### Required integration order and guardrails

1. **Specialist catalog and routing (#1492/#1499):** port the unique catalog, handler registration and deterministic routing changes into the existing local Brain composition root. Keep the planner step limit, ambiguous-intent fallback, exact manifest activation checks, and bounded result validation. Do not replace the current CLI wholesale.
2. **Persistent skills (#1523):** reconcile persistent approvals, quarantine lifecycle, revocation and invocation audit against the shared runtime. Candidate discovery must remain AST-only; external skill imports and execution stay disabled until the complete approval and isolation path is tested.
3. **Owner memory (#1524):** preserve authenticated owner scoping and explicit consent. The current JSON parsing hardening does not make filesystem access race-resistant. Windows reparse-point and parent-directory traversal protections remain a release blocker for hostile-local-user threat models.
4. **Workspace reader (#1574):** reuse the descriptor-relative POSIX reader only where its required OS primitives are available. Implement and adversarially test a native Windows handle/reparse-point-safe path before enabling workspace tools on Windows; do not fall back to `Path.resolve()` plus symlink checks.
5. **Event inbox and specialist activation (#1582/#1583):** keep event intake owner-authenticated and metadata-only until a trusted dispatcher, idempotency, bounded payload handling and worker authorization are composed. Approval metadata alone is not execution authority; activation must bind the exact approved manifest version.
6. **Sandbox (#1585):** keep execution disabled by default. A passing unit suite or rootless-Docker self-report is not isolation attestation. Require independent host validation, resource limits, evidence integrity, replay protection and operational recovery before enablement.

### Exact-head CI snapshot

For consolidation commit `a9dd00e61abe4ea6e3b2126d2f7e86685f027465`, dependency manifest audit, durable workflow store, workflow engine safety and execution evidence staging completed successfully. The engineering workflow completed successfully on Ubuntu, Windows and macOS. Desktop Qt offscreen smoke and two installed-CLI matrix jobs completed successfully; the main Python 3.11 cross-platform suite and remaining installed-CLI matrix jobs were still queued or running at the time of inspection. This is not a full quality-gate pass.

The PR remains draft #1498, based on `cli/brain-command-surface`. Its branch is mergeable against that base, but comparison with `main` remains diverged (856 ahead, 6 behind, 259 changed files). Do not merge or retarget until the six-commit base delta and the complete 245-file PR diff have been reviewed and all required checks are green.


## Desktop-to-cloud device client foundation — 2026-12-14

- Added `ui/desktop/remote.py`, a bounded HTTPS-only client for the existing authenticated device-pairing and inference API. Its routes were checked against `api/inference.py`: owner challenge creation, one-time device pairing, owner device listing/revocation, owner inference submission/list/get/cancel, and device-token worker claim/completion.
- Owner-session and paired-device bearer credentials are separate. Redirects are rejected, transport requests are not retried, response/request bodies are bounded, duplicate JSON keys and non-finite constants are rejected, and inference payload validation mirrors the API's byte limits.
- Added `tests/test_desktop_remote_client.py` covering HTTPS/base-origin validation, credential separation, no redirect/retry, strict JSON, pairing credential separation, owner job list/cancel routes, identifier validation and payload bounds.
- The owner client now supports the existing `/v1/auth/login` and `/v1/auth/logout` endpoints. Added `ui/desktop/remote_credentials.py` with separate owner-session and per-device credential stores, both backed by the same fail-closed OS keyring policy used by desktop login. Keyring account identifiers hash the owner ID; bearer tokens are never written to SQLite or application config.
- Added tests for remote login/logout, token redaction, owner/device credential isolation, keyring read/write failure handling and credential deletion. The existing `automation.remote_inference_client.RemoteInferenceJobClient`, `LocalInferenceWorker` and `InferenceWorkerSupervisor` remain the device execution path; the owner control-plane client is deliberately separate from that worker transport.
- The native desktop controller/UI still does not expose cloud login, pairing, device revocation or remote job controls. The desktop session manager authenticates to its configured local account service; it must not reuse a local-only token as a cloud owner token. The new remote login API must be explicitly invoked against the configured trusted cloud origin.
- Next steps: compose the cloud owner session and credential stores into an explicit desktop device-management service; add pair/list/revoke/job controls with user confirmation; construct the existing remote inference worker only after pairing and model allowlisting; add lease-aware graceful shutdown; test the full ASGI API/client round trip and Windows packaging.
- Latest remote-client and credential-store code commit at this note: `0e1b10cbd8650fe3b0884a6200e40f5e89c2afbb` (followed by this documentation update). The PR quality-gates matrix was queued at inspection; push-side quality, dependency, workflow, and execution-evidence jobs were pending/in progress. No full suite pass is claimed.
- PR #1498 remains open and draft, mergeable against its existing base. No legacy PR was merged or closed as part of this change.


## Delta audit — legacy PRs not fully represented in the integration branch (2026-12-14)

A changed-file comparison against PR #1498 is useful for detecting omissions, but file presence alone is not proof that a PR's behavior is correctly integrated. The following deltas were rechecked:

- **PR #1376 — Knowledge Core:** all 33 changed paths are represented in the integration branch. This is code-presence evidence only. The local application composition still intentionally uses deny-all application tools; Knowledge Search must remain unavailable until trusted host identity, workspace membership/root, policy revision, source verification and request-scoped grants are supplied together.
- **PR #1492 — bounded specialist catalog:** all 8 changed paths are represented. Preserve its bounded specialist catalog and routing behavior; do not equate a catalog of 100 profiles with 100 independently validated autonomous agents.
- **PR #1580 — approved desktop tasks:** all 17 changed paths are represented. Its shared runtime path remains subject to activation, task-owner isolation and current-head CI.
- **PR #1583 — approved specialist activation:** all 5 changed paths are represented. Approval must continue to bind the exact manifest version and health gate; do not activate from metadata alone.
- **PR #1582 — owner-scoped event inbox:** 13 of 14 changed paths are represented. Recovered its missing strict-JSON workflow-store regression test as `tests/test_workflow_store_strict_json.py` and wired it into the event-inbox CI workflow. Event inbox remains metadata-only unless a separately authorized dispatcher is explicitly composed.
- **PR #1581 — bounded specialist results:** implementation and tests are present, but its standalone workflow and sample `config.yaml` delta are absent. The active quality gates still need to exercise the exact agent-result regression suite; do not assume the old workflow was merged.
- **PR #1577 — canonical launcher:** launcher implementation is already represented and `main.py` remains a lazy dispatcher. The old PR's dedicated workflow is absent; its `yuki_cli.py` patch removes many existing CLI commands and must not be copied wholesale. The existing CLI packaging tests and full quality gate are the safer acceptance path.
- **PR #1584 — sandbox evidence and manifest governance:** 11 of 15 changed paths are absent, including the evidence verifier, manifest, nonce store, Linux host verifier and their tests. The evidence-envelope design is not host attestation. Do not claim this capability is integrated or enable sandbox execution.
- **PR #1585 — approval-bound sandbox execution:** 20 of 28 changed paths are absent, including its API, approval/submission/runtime services, durable execution worker, and tests. Its remaining code is not a complete execution service. Keep generated-code execution disabled; rootless-Docker self-report is not independent isolation proof.
- **PR #1497 — release gates:** the old root-level checklist path is absent, while the current maintained checklist is `docs/RELEASE_READINESS.md`. Use the maintained checklist as the source of release acceptance requirements; do not add a duplicate stale checklist.

The file-set audit was performed against the existing PR #1498 changed-file list at head `0033892718ea7d3327665ce3c01c55ce1a9c5f9f`. It is not a semantic equivalence proof. Old PRs should remain open until their code is fully reconciled, superseded or explicitly retired.


### Follow-up — strict workflow JSON regression (2026-12-14)

- The recovered regression suite from PR #1582 exposed two contract mismatches in `WorkflowRunStore._bounded_json`: oversized values were reported as generic invalid JSON, and the stable strict-JSON diagnostic used a different word order than the established test contract.
- Updated the validator boundary to preserve a specific encoded byte-limit error when the shared agent-result validator rejects early, while keeping malformed/cyclic/invalid-Unicode inputs fail-closed under a stable strict bounded-JSON message.
- The event-inbox workflow's durable inbox, authenticated API, hosted composition and dispatcher-worker suites passed on commit `1857071`; the strict JSON suite failed only on those two diagnostic assertions. A corrective commit has now been pushed; exact-head CI must rerun before this regression is considered closed.

- Corrected the event-inbox workflow's pull-request path filter as well: the recovered strict-JSON test had been included in the push filter but omitted from the pull-request filter, which would have left PR validation incomplete. Both triggers now select the regression test.


## Current-head legacy delta audit — 2026-12-14

Compared the changed-file sets of the active integration PR #1498 with the still-open legacy PRs (file presence only; semantic equivalence is reviewed separately):

- PR #1581 bounded specialist results: 6/8 changed paths are already represented. Recovered its missing focused CI workflow as `.github/workflows/agent-result-validation.yml`, adapted to this integration branch and its current config paths. The old PR's root `config.yaml` change is not copied: this branch already uses its current configuration contract and the explicit allow-list must remain deny-by-default.
- PR #1577 canonical launcher: 3/5 paths represented; its dedicated launcher workflow and packaging test file are absent from this PR's changed-file set. The launcher behavior is already covered by current dispatch/entrypoint tests and shared quality gates; do not copy the old branch's `yuki_cli.py` replacement, which removes existing commands. A focused launcher workflow can be reconsidered after the packaging contract is checked against current `pyproject.toml`.
- PR #1584 sandbox evidence/governance: 4/15 paths represented. Missing host verifier, nonce store, manifest/evidence verifier, threat model, tests and workflows are material prerequisites. Keep all sandbox execution disabled; the existing evidence staging workflow is not equivalent to host attestation.
- PR #1585 approval-bound sandbox execution: 8/28 paths represented. Its execution API, durable task engine, approval/submission/runtime services, worker, tests and operations guide remain absent. Do not port or enable execution until #1584's independent host evidence and isolation requirements are implemented and accepted.
- PR #1497 release checklist: its old root `RELEASE_READINESS.md` path is absent because the maintained checklist is `docs/RELEASE_READINESS.md`; do not create a duplicate stale checklist.

This audit is a bounded check of the five high-risk/high-value legacy PRs, not a claim that every open PR has been fully reconciled. All PRs remain subject to semantic review, exact-head CI and security acceptance; no legacy PR is merged by file-presence inference.

- Recovered PR #1577's missing focused CI as `.github/workflows/canonical-launcher.yml`, adapted to this branch and expanded to cover the current packaging, lazy-dispatch, entrypoint and API launcher contracts. Deliberately retained the current `api*` setuptools package assertion: the old PR's proposed deletion would weaken packaging coverage and is not compatible with the current package layout.


### Audit correction — verify repository existence, not PR changed-file membership (2026-12-14)

The earlier changed-file comparison is a delta indicator only: a path absent from PR #1498's changed-file list may already exist on its base branch. Directly fetched the candidate paths from the current integration branch and corrected the interpretation:

- PR #1557's `.github/workflows/durable-workflow-store.yml` and `docs/PHASE77_DURABLE_WORKFLOW_STORE.md` both already exist. The durable-store workflow has run successfully on recent code heads; they are not missing implementation.
- PR #1574's `.github/workflows/phase88-authorized-read-tools.yml` already exists. The current Phase 91 workflow adds secure local-file and memory-integrity coverage; no duplicate Phase 88 workflow was needed.
- PR #1581's root `config.yaml` existed but lacked the explicit `agent_allowlist: []` setting present in `core/default_config.yaml`. Recovered that missing fail-closed setting. The focused result-validation workflow was added separately and passed on its initial run.
- PR #1577's `tests/test_cli_packaging.py` already exists; the missing dedicated workflow was recovered. The current test intentionally retains the `api*` package assertion, so the legacy deletion was rejected.
- PR #1584's directly checked paths show that the threat-model document already exists, while host verifier, sandbox evidence/manifest/nonce implementations, their focused tests and both sandbox workflows remain absent. This is still a material gap; evidence staging is not host attestation.
- PR #1585's directly checked paths show that `core/durable_task_engine.py`, `core/sandbox_runtime.py`, `tests/test_durable_task_engine.py`, `tests/test_sandbox_runtime.py`, and `hackback/sandbox.py` already exist. Its execution API, approval/submission/runtime services, worker script, Docker execution tests, execution task tests and operations guide remain absent. These partial foundations do not constitute an enabled or independently validated sandbox.
- The old root `RELEASE_READINESS.md` was directly confirmed absent; `docs/RELEASE_READINESS.md` is the maintained release checklist.

File presence remains a coarse delta check, not semantic equivalence. All claims above are based on direct current-branch file fetches; security and runtime behavior still require code review and exact-head CI.

## SQLite storage hardening — selective recovery from PR #1530 (2026-12-14)

- Recovered the security-relevant parent-directory portion: SQLite database paths now require a validated private parent directory, reject linked/reparse-point path components through the shared path helper, and on POSIX require current-user ownership with no group/world permissions.
- Deliberately fail closed for permissive existing directories rather than silently chmod an arbitrary working directory; this avoids changing permissions on a source checkout or another caller-owned directory as a side effect. Operators must place persistent databases under a private Yuki data directory.
- Wired TaskStore to prepare its persistent SQLite path before SQLite opens it. Added tests for owner-only database mode and symlink/hard-link rejection.
- PR #1530's additional Knowledge Core CLI initialization changes were not copied: this branch's current CLI does not expose that initialization path. Knowledge Core stays disabled until host trust dependencies are composed.
- Exact-head CI is required; no local execution is claimed.

## macOS private-path compatibility correction — 2026-12-14

- Exact-head CI for the prior SQLite parent-directory hardening exposed a macOS-specific compatibility defect: temporary test directories resolve beneath `/var`, which is the operating system's standard symlink alias for `/private/var`. The generic no-symlink policy rejected that system-managed alias and caused unrelated SQLite-backed task, auth, specialist-worker and memory suites to fail on macOS.
- Updated `core.portable_paths` to normalize only the exact `/var` → `/private/var` system alias on macOS before component validation. Arbitrary user-controlled symlinks remain rejected; this does not use broad `Path.resolve()` canonicalization.
- Added focused tests for the known alias and for leaving unrelated symlink paths unchanged.
- The fix is on the active integration branch at `a120270e66e1e9d9`. Push-side durable workflow, execution evidence, dependency audit and workflow-engine safety checks passed after the fix. The macOS Python 3.11 quality job was still queued at the time of this note; the complete cross-platform matrix is not yet green.

## Consent-aware learning and dataset validation — selective recovery from PRs #1380 and #1377 (2026-12-14)

- Recovered the opt-in structured experience ledger from #1380 as `learning.experience_store.ExperienceStore`. It stores bounded task category/outcome/strategy/rating metadata only; local adaptation and model-training consent are distinct exact booleans, both defaulting to no write unless explicitly true. It exposes aggregate counts and deletion, not individual record export.
- Hardened the recovered store beyond the original patch: private parent-directory validation, symlink/hard-link/reparse-point checks, no-follow bounded reads, duplicate JSON-key rejection, strict UTF-8 and non-finite JSON rejection. Added tests for consent, schema limits, secret-like unsupported fields, deletion and linked-file rejection.
- Recovered #1377's training JSONL validator as `knowledge.training_dataset`. It requires explicit provenance, consent, license, privacy, redaction and human-review assertions; rejects unknown fields, duplicate keys/IDs, unsupported roles, oversized records and common credential patterns; deterministically splits by leakage group and binds normalized data and split metadata into SHA-256 digests.
- Added focused tests and operator documentation for both foundations. These are validation/storage primitives only: the experience ledger is not wired to task completion, the ledger is not a training dataset, and the validator does not independently prove legal consent, license rights or complete PII removal. No training scheduler, LoRA/QLoRA runner, candidate model registry or model activation was enabled.
- The additions are included in the existing integration PR #1498. Exact-head CI is pending; no local test execution is claimed.

## Additional legacy capability recovery — 14 December 2026

### Recovered from PR #1389 — aggregate learning insights
- Added `learning.insight_engine.analyze_experience_summary` and focused tests. It consumes content-free per-task aggregates, enforces a minimum sample threshold, excludes partial outcomes from the failure denominator, and emits deterministic review recommendations only.
- Added per-task-type outcome aggregates to `ExperienceStore.summary()` and exposed `yuki learning insights`. The route is advisory, provider-free, and cannot invoke skills, change policy or modify models.

### Recovered from PR #1381 — human-gated evolution lifecycle
- Added immutable `automation.evolution_manager` state transitions for proposed → validated → approved → staged → active → rolled_back, plus terminal rejection.
- Activation requires test/evaluation digests, a human approver, immutable staged and rollback references, and a separate operator identity. This is an in-memory contract only; it does not run tests, install skills, change model weights, apply code or deploy. A durable evidence store and authorized worker are still required.

### Recovered from PR #1385 — desktop wake-word bridge
- Added `voice.desktop_wakeword.DesktopWakeWordBridge` with explicit enable/start, background initialization, event-loop dispatch, queued-wake revocation and terminal cleanup; added lifecycle tests and documentation.
- This is not wired into the desktop UI and does not ship an always-listening control. Microphone consent UI, OS permission handling, global mute, licensed custom "Hey Yuki" model assets and hardware acceptance remain required.

### Recovered from PR #1379 — Windows/OCI deployment strategy
- Added `docs/DEPLOYMENT_AND_SELF_HOSTED_MODELS.md` documenting local-first Windows/Linux operation, single-instance OCI deployment, private networking, SQLite/PostgreSQL boundaries, secret management, self-hosted inference and supervised fine-tuning.
- This is a target architecture/runbook, not infrastructure-as-code or a deployed/accepted OCI environment.

### Selective recovery from PR #1388 — task outcome callback
- Added optional `TaskRuntime.experience_recorder(actor_id, task_type, outcome, strategy_id)`, called only after durable completion/failure. The callback receives no task definition, result, prompt, transcript, artifact or tool payload. Callback failures do not alter committed task transitions.
- The hook is not configured by default. The host must map the authenticated actor to an owner-isolated `OwnerLearningService` and re-check consent at write time. Do not wire a shared cross-owner ledger. API/desktop composition remains a follow-up.

These additions remain in the existing integration PR #1498. Exact-head CI must pass before acceptance. No local test execution is claimed.

## Authenticated learning API and model artifact registry — selective recovery (2026-12-14)

- Recovered the useful artifact-integrity contract from legacy PRs #794/#797 as `core.model_registry.ModelRegistry`, with strict manifest validation, duplicate-key rejection, bounded artifact reads, SHA-256 verification, traversal/link/hardlink/reparse-point rejection, and explicit third-party/fine-tune lineage.
- Added focused model-registry tests and `docs/FIRST_PARTY_MODEL_PROGRAM.md`. Registry verification means schema/provenance metadata/hash checks only; it is not legal approval, tensor loading, inference, training or model activation.
- Deliberately did not recover PR #797's toy byte-level Transformer training/inference prototype into the product runtime. It is not a production assistant and should not be enabled as one.
- Added `api.learning.AuthenticatedLearningAPI` and composed it into `api.runtime` and `api.launcher`. Routes expose owner-authenticated consent, aggregate summaries, deterministic insights and confirmed history deletion. Owner identity comes from the authenticated session; clients cannot choose owner IDs.
- Serialized ledger writes against consent changes with the same cross-process consent lock, so completed revocation prevents subsequent records. Added API and consent regression tests.
- The API is wired, but task outcome callback is still not installed in a task execution host. The API does not create training jobs or change active models.
- Recovered portable-bundle PR #820 remains under review: the old assembler is build-time file copying only and is not sufficient for a signed, installed, updateable Windows application. Do not label it production packaging without launcher, signing, installation, upgrade, rollback and clean-machine acceptance.

## Local task learning and verified model artifacts — integration follow-up (2026-12-14)

- Completed the local task lifecycle connection: `automation.local_worker_runtime` now creates an owner-bound `OwnerLearningService` using the stable local owner identity and passes a metadata-only callback to `TaskRuntime`. Success/failure outcomes are recorded only after the durable state transition and only if current local-learning consent permits it.
- Added local worker tests for disabled-by-default behavior, consented success and failure outcomes, and content-free aggregate summaries.
- Completed the authenticated learning API wiring in `api.runtime` and `api.launcher`, with owner identity resolved from the bearer session. Added route tests for authentication, confirmation, owner isolation, advisory-only insights and confirmed deletion.
- Added consent-write serialization tests. A revocation that acquires/commits the consent lock before a task signal prevents that signal from being persisted.
- Recovered a hardened artifact verifier from the intent of #794/#797: `core.model_registry`, focused integrity/provenance tests, `yuki model-verify` and model-program docs. Verification does not load weights, train, infer or activate.
- The local task integration is active only in the local worker composition; hosted API task execution still does not compose the unified TaskRuntime. The API learning endpoints expose controls and aggregates but are not a remote task executor.


## Installed distribution regression — learning package (2026-12-14)

- The installed-CLI matrix on integration commit `c0177bccb4f41d70956d65d3f2107d5162050fc8` exposed that the source-tree learning package was missing from the explicit setuptools package allowlist. `yuki doctor` failed during CLI import on Linux and Windows with `ModuleNotFoundError: learning`.
- Recovered package wiring by adding `learning*` to `[tool.setuptools.packages.find].include` in `pyproject.toml` (commit `729a48c`), and added a packaging contract assertion in `tests/test_cli_packaging.py` (commit `4da2439`).
- The broad installed-CLI matrix has been retriggered. The fix is not considered validated until the installed-wheel jobs pass on supported Python/OS combinations.
- This demonstrates that source-tree tests alone are insufficient: release validation must install the built wheel into a clean environment and exercise the real console script.


## Learning stack reconciliation — hosted task execution gap (2026-12-14)

- Rechecked open PRs #1377, #1380, #1381, #1385, #1388 and #1389. These remain open draft PRs; their presence is not evidence that they have been merged or fully recovered.
- The content-free outcome callback from #1388 is already represented in the shared `TaskRuntime`; the local worker composition supplies an owner-bound `OwnerLearningService` callback that rechecks consent and stores only task category/outcome/strategy metadata.
- Hosted `api.runtime` and `api.launcher` still do not compose a shared `TaskRuntime` or an authenticated task API. Do not claim hosted task outcomes are being learned. A correct follow-up needs an authenticated user-to-owner binding, a permission resolver sourced from current auth state, exact session-bound approvals/revocation, and owner-scoped workflow storage. Do not add an API adapter that accepts caller-supplied owner IDs or trusts client-provided consent flags.
- #1389's deterministic insight engine is selectively recovered and remains advisory. #1381's evolution lifecycle is an in-memory governance contract only; durable evidence and an authorized deployment worker remain outstanding. #1385's wake-word bridge exists, but OS microphone UX/hardware acceptance remains open.
- #1377's dataset validator does not execute model training. Model training, evaluation gates, artifact promotion and rollback must remain separate, consent-gated workflows.
