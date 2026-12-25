# Yuki engineering status — 25 December 2026

This checkpoint records repository facts and release blockers re-verified against GitHub on 25 December 2026. It is an engineering snapshot, not a claim that Yuki is production-ready.

## Canonical source of truth

- Repository: `trivenico/Yuki`
- Canonical branch: `main`
- Verified head: `2e87f755a3925aecf8d48d7bdce640fc038a3924`
- Entry point: `main.py`, intentionally a lightweight dispatcher. Runtime composition stays in domain/application modules; this preserves import safety and keeps business logic out of the entrypoint.
- This audit did not create, merge, close, retarget or modify any PR, and did not modify any side branch.

## Current implementation facts

- The 100 bounded specialist profiles are already integrated on `main` in `automation/specialist_catalog.py`; the read-only `agents catalog list` command is present in `yuki_cli.py`. These are task-routing profiles sharing bounded execution families, not 100 continuously running model instances.
- Worker lifecycle, readiness reporting, an optional authenticated operator API, bounded audit records and lifecycle reports exist. The operator API remains opt-in and is not a general task-execution endpoint.
- The worker process manager still passes a nested `run_worker` closure that captures live supervisor/runtime objects to a host-injected adapter. The current process-manager tests use a thread-backed fake adapter. They do not prove spawn-safe child reconstruction, authenticated IPC, OS resource limits or sandbox isolation. Do not advertise this as production process isolation.
- `main.py` dispatches terminal, desktop, web and CLI surfaces lazily; it does not own business logic. Making it a monolithic application module would increase import-time coupling and weaken the modular architecture.

## CI evidence

For the exact head above, GitHub Actions reports 17 push workflow runs; 4 were queued and 13 pending at the latest check, with no completed result available. The quality-gate, engineering-workflow, specialist-worker and specialist-read-tool jobs inspected were queued. No local test run was performed in this audit. Therefore no test pass or release gate is claimed.

## Legacy PR and branch reconciliation

- Draft PR #1492 proposes the 100-profile catalog, but that catalog and its read-only CLI surface are already on `main`. Its branch is substantially divergent; do not merge it wholesale or duplicate its catalog.
- PRs #1550–#1555 form a stacked specialist authority, read-tool, audit, console and hosted-control-plane lineage. They remain open and based on one another; they must be reviewed as capability slices against current `main`, not merged as independent snapshots.
- PR #1555's hosted-control-plane head is 514 commits ahead and 1,565 behind `main`. PR #1578's provider-health/desktop-specialist integration head is 543 commits ahead and 1,565 behind `main`. Their diffs span application runtime, APIs, specialist activation/catalog, provider health, audit, knowledge search, desktop/CLI composition and tests. They contain potentially valuable capabilities, but their scale and divergence make wholesale merging unsafe. Recover only isolated features after current-main contract comparison and targeted CI.
- The first two pages of branch search already expose a large backlog of architecture, Brain, security, knowledge, provider, UI and annotation branches. A branch's existence or commit count is not evidence that its code is current, safe, or absent from `main`; continue inventorying by capability and compare before any integration.
- PR #1613 changes the OpenAI Python dependency from the 1.x line to 3.x. Optional image/vision integration dynamically imports the SDK and uses the Images API; retain the compatibility gate until supported-version tests cover the actual API calls.
- PR #1612 changes the Playwright dependency. Validate browser automation and packaging on supported Python/OS combinations before adopting it.
- No branch was fast-forwarded or merged during this audit.

## Brain completion assessment

**Status: partially implemented; not complete and not production-certified.**

The current `main` branch contains a real but bounded Brain foundation:

- `core/brain_runtime.py` validates and delegates plan creation to a deterministic planner and durable specialist coordinator. It persists plans and advances dependency-ready work; it does not itself execute specialist code.
- `core/planner.py` now matches planning intent on complete words/phrases rather than arbitrary substrings; regression cases cover false positives such as “latest”, “decode” and “contest”. This improves deterministic routing but does not replace semantic/LLM planning or evaluation.
- `core/local_brain_application_runtime.py` composes provider selection, hosted specialist activation/health state, local workers and the Brain service with reverse-order resource cleanup.
- `automation/specialist_catalog.py` routes bounded intent categories to the existing 100 specialist profiles. Profiles are task-routing metadata and do not represent 100 independent model instances.
- `automation/agent_coordinator.py`, `automation/workflow_store.py` and the worker runtime provide durable task coordination, state transitions and supervised execution boundaries.
- `core/agent_execution_loop.py` implements bounded model/tool turns with cancellation and guarded tool dispatch.
- Memory foundations include `companion/memory.py`, `companion/secure_memory.py`, `companion/memory_intelligence.py`, `core/memory_context.py`, `core/vector_memory.py` and owner-scoped API/services.
- Learning foundations include consent state, owner-isolated task outcomes, preference feedback and advisory improvement proposals.
- Brain is exposed through the CLI and integrated terminal; `main.py` lazily dispatches to these surfaces.

The current Brain is therefore a **bounded planning, memory and supervised-agent foundation**, not a unified autonomous cognitive system. Specific incomplete integration/capability areas include:

1. **One shared conversation-to-Brain memory path:** the local Brain application runtime composes provider/workers/planner but does not itself compose a single owner-authenticated conversation memory context across terminal, desktop, web and CLI. Verify each surface's owner identity, consent epoch, retrieval and erasure behavior.
2. **Context-aware planning:** current specialist intent decomposition is bounded/deterministic. Richer planning needs explicit task context, source/provenance-aware retrieval, constraint extraction, dependency validation, uncertainty estimates and user confirmation for ambiguous/high-impact plans.
3. **Closed-loop execution quality:** connect durable task outcomes and user corrections to evaluation datasets and measurable planner/agent improvements. Current learning proposals are advisory and do not automatically change models or permissions.
4. **Replanning and recovery:** add evidence-based replanning for failed/blocked tasks, idempotent resume semantics and explicit user-visible recovery decisions. Never replay uncertain side effects automatically.
5. **Cognitive capability evaluation:** establish versioned benchmarks for memory recall/forgetting, retrieval precision, planning success, tool-use reliability, calibration, long-horizon task completion, latency and safety regressions.
6. **Production worker execution:** the current closure-based host-injected worker adapter remains a blocker; Brain planning and durable task state do not prove isolated OS process execution.
7. **Cross-surface acceptance:** prove clean installation and end-to-end conversation, memory consent/revocation, planning, approval, execution, cancellation, recovery and account erasure on supported desktop/web/CLI platforms.

Do not describe Yuki Brain as complete until these integration, evaluation, security and release gates have passing evidence. AGI/ASI remains a research aspiration; no current component establishes general or superhuman intelligence.

## Production blockers that remain release-gated

1. **Worker isolation:** replace closure-based process launch with a top-level, versioned child bootstrap and a strict serializable descriptor. Keep task state, claims, leases, owner identity, activation checks and erasure fencing parent-owned. Add authenticated bounded IPC with per-operation parent authorization, child-instance-bound readiness, sanitized environment, scoped secrets, OS limits, filesystem/network policy, cancellation and terminate/kill escalation. Validate real spawn-based children on supported operating systems.
2. **Inference reservation admission:** the authenticated API currently fails closed with 503 when reservation-bound admission is configured. Implement an owner-authorized pre-claim coordinator with durable idempotent intent and crash reconciliation across the jobs and reservation stores. Do not relax the live worker-claim fence to bypass this gap.
3. **Cloud authorization:** keep cloud dispatch disabled unless each provider route enforces request-bound, task-classified consent at the provider boundary. A global confirmation flag is not an equivalent authorization grant.
4. **Account erasure and OAuth:** keep incomplete routes unavailable until authenticated owner derivation, session revocation, durable recovery, trusted stage-specific evidence, provider revocation and complete store/backup cleanup are integrated.
5. **Release validation:** complete clean-install, cross-platform, backup/restore, cancellation/recovery, provider acceptance and security tests. A green unit-test workflow alone is not a production security review.

## Intelligence and implementation strategy

- Treat AGI/ASI as research directions, not present capabilities or release claims. Measure concrete capabilities such as task success, calibration, retrieval quality, planning reliability, latency, robustness and safe tool-use outcomes.
- Everyday conversations can improve Yuki through explicit-consent memory, owner-scoped retrieval, feedback, durable knowledge and evaluated preference updates. They do not automatically train or update foundation-model weights.
- Keep Python as the orchestration and application layer. Add TypeScript for web/desktop interfaces where useful. Introduce Rust or C++ for measured native bottlenecks and CUDA/Triton/JAX for profiled accelerator workloads. Evaluate Mojo/MAX only when hardware, deployment and compatibility requirements justify it. Avoid adding language/toolchain complexity before benchmarks demonstrate a benefit.
- Preserve approval boundaries, least privilege, privacy and human oversight as capabilities expand.

## Next engineering sequence

1. Obtain terminal results for the existing Actions runs and fix verified failures on `main`.
2. Design and test the spawn-safe worker bootstrap and authenticated IPC contract before enabling any production process adapter.
3. Resolve owner-authorized inference reservation admission with cross-store fault-injection tests.
4. Finish request-bound cloud consent and end-to-end erasure/OAuth recovery before enabling those routes.
5. Reconcile old PRs by capability, not by branch age or commit count; do not create replacement PRs for this work.


## Conversation memory and local CLI integration — 25 December 2026

Reviewed and updated canonical `main` through commit `5273eb5080fceb12e2bd76de7334c086cd7c32d3`.

- Fixed the shared `OwnerMemoryService.context_for_owner()` adapter: it now exposes a live, owner-erasure-fenced `context_enabled` property. The shared conversation context builder requires this property before retrieval; without it, opted-in owner memory was silently treated as disabled.
- Added a regression test proving the lazy adapter reflects consent enablement and revocation on the same adapter instance.
- Connected the local CLI conversation runtime to the same owner-scoped memory service, encrypted memory store, consent file and owner-erasure fence used by the authenticated API composition. CLI local identity remains separate from authenticated account identities.
- Added explicit CLI controls: `yuki memory consent status|enable|disable`, `yuki memory remember`, `yuki memory list`, and `yuki memory forget`. Enabling context requires an explicit typed confirmation. Conversation text is not automatically saved; model-weight training is not performed.
- Added focused CLI composition and parser regression coverage.
- Existing API and desktop conversation memory paths remain separately composed; this change does not claim universal cross-device identity synchronization.
- No old branch was merged. The inspected Brain/memory branches are heavily divergent from current main (roughly 1,570 commits behind); their useful concepts are already represented by mainline modules or require individual patch adaptation. No PR or branch state was changed, and no PR was created.
- CI for the exact latest code commit was still 15 queued and 2 pending runs at inspection time, with no completed combined status. Local tests were not run in this session. This change is not represented as CI-verified or production-ready.


## Follow-up checkpoint — conversation memory revocation fence

- Follow-up code commit: `fb8afd07f695fba2537d988ef9114187160316a7`.
- `core/owner_memory_service.py` now exposes a context-lifecycle guard that holds the owner's private lifecycle lock and shared erasure read fence across a model turn.
- `core/conversation_service.py` resolves memory after request ownership/version/replay checks, then rechecks consent while holding that guard through model dispatch. A turn that acquired consent may finish before revocation; revocation/erasure waits for the turn, and later turns cannot dispatch the stale context.
- `tests/test_owner_memory_service.py` adds a concurrency regression test proving consent revocation waits for an active context guard.
- The authenticated API and local CLI already inject the same owner-scoped memory adapter through `ConversationApplicationRuntime`; this change hardens that shared boundary rather than introducing another memory backend.
- CI for the code commit was queued/pending at the time of this checkpoint; no completed passing workflow result or local test execution is claimed.
- Brain memory branches were re-compared against current `main`: `brain/memory-context-provenance-integrity` (64 ahead / 1,579 behind), `brain/consent-gated-memory-conversation-integration` (5 ahead / 1,579 behind), and `brain/owner-memory-context-backend` (68 ahead / 1,579 behind). Their divergent snapshots were not merged; only independently validated changes should be recovered.


## Spawn-process acceptance gap — 25 December 2026

A fresh review of `automation/worker_process_manager.py` and `tests/test_worker_process_manager.py` confirms the specialist process boundary is still not spawn-safe:

- `WorkerProcessManager.start()` defines `run_worker` inside the method. That closure captures the live `WorkerSupervisor`, readiness event and stop event.
- The checked-in `FakeProcessAdapter` starts the supplied target with `threading.Thread`; it does not exercise `multiprocessing.get_context("spawn")`, child-side imports, serialization, or independent process memory.
- `WorkerLaunchDescriptor` validates bounded non-secret metadata, but is not consumed by a child bootstrap.
- `WorkerIPCAuthenticator` authenticates bounded envelopes and replay sequence numbers, but there is no transport, out-of-band directional key provisioning, parent authorization broker, or runtime operation dispatch connected to it.
- The parent therefore has no child-authenticated readiness proof and no per-operation authorization boundary. OS-enforced per-child resource limits and fleet admission are also absent.

Required implementation sequence before enabling a production process adapter:

1. Define a module-level child entrypoint and a fixed, host-owned runtime-profile factory registry. Accept only a validated descriptor and explicitly provisioned IPC channel material; never serialize live runtime/database/lock objects or arbitrary callables.
2. Reconstruct the child runtime from packaged code and least-privilege configuration. Keep task claims, durable state, owner identity, erasure fences and lease authority in the parent.
3. Bind readiness to the exact child instance, descriptor digest and protocol version; authenticate it over a bounded transport with monotonic deadlines.
4. Route every child operation through a parent broker that rechecks worker activation, manifest digest/generation, owner/task scope and cancellation state.
5. Add platform-specific resource enforcement, sanitized environment, bounded framed IPC, cancellation and terminate/kill escalation, plus admission quotas.
6. Add real spawn-context integration tests on supported operating systems, including serialization failures, child crash during readiness, replay, unauthorized operation, resource exhaustion, cancellation and uncertain-task no-replay behavior.

Do not merge the legacy POSIX `fork` adapter as a shortcut. Keep the production worker adapter unavailable until these controls and exact-head cross-platform CI are demonstrated. No local test run or completed CI pass is claimed by this review.


## Open specialist-control-plane lineage audit — 25 December 2026

Reviewed the current open PR inventory and the hosted specialist-control-plane lineage rather than assuming open PR titles indicate missing implementation.

Verified on canonical `main` that the following implementation files already exist:
- `automation/agent_activation.py` — trusted specialist activation registry.
- `automation/manifest_authorized_read_tools.py` — manifest-scoped read-tool authorization.
- `automation/specialist_tool_audit.py` — bounded specialist audit ledger.
- `automation/provider_health.py` — provider probe, outcome and circuit-breaker state.
- `automation/hosted_specialist_runtime.py` — hosted specialist composition.
- `core/local_brain_application_runtime.py` — local Brain/provider/worker composition.

Open PR #1578, "Integrate provider health and desktop specialists into shared runtime", targets `integration/web-specialist-control-plane`, not `main`. Its head branch `integration/provider-health-hosted-control-plane` compares to current `main` as 543 commits ahead and 1,581 behind, with 168 changed files. The branch is highly divergent; GitHub's `mergeable=true` metadata is not sufficient evidence that a wholesale merge is safe.

PR #1536, "Integrate host-injected specialist worker process manager", explicitly describes itself as a host-adapter primitive, not a production process adapter. Its test suite uses a fake adapter and does not establish spawn-based isolation. The canonical mainline has the manager and its fail-closed lifecycle checks, while the production spawn bootstrap remains an independent blocker.

Several PRs in this lineage are stacked or explicitly superseded (including #1573 and #1575 by #1578). Do not merge these side PRs independently or cherry-pick their whole branches. Continue recovering only isolated changes after current-main API, security and test review.

No PR was created, merged, closed, retargeted or modified; no branch was changed or deleted. No runtime code was changed in this audit. Preserve the current mainline controls and require exact-head CI before claiming production readiness.


## POSIX multiprocessing branch and existing spawn reference — 25 December 2026

A fresh comparison of `feat/posix-multiprocessing-worker-adapter` against canonical main reports **385 commits ahead / 1,648 behind** and a broad divergent tree (including API, workflow, worker, provider-health, recurring-automation and UI changes). Its adapter explicitly selects POSIX `fork`, because it depends on inherited live host callables/runtime objects; it refuses startup outside a single-threaded main-thread bootstrap. Its test suite exercises the adapter with a lambda target. This is neither portable spawn support nor an acceptable production worker host for the current threaded application. Do not merge the branch or cherry-pick its adapter.

There is, however, a useful current-main reference implementation at `providers/isolated_ollama.py`: it uses a module-level `_provider_child` target, `multiprocessing.get_context("spawn")`, bounded JSON request/response data, a parent-owned monotonic deadline, cancellation, and terminate/kill cleanup. Its focused tests exercise real spawned provider children. This is a sound pattern for a narrow provider operation, not a ready-made specialist worker runtime: specialist tasks additionally need parent-owned task/lease state, authenticated instance-bound readiness, a per-operation authorization broker, manifest-generation fencing, and fleet admission.

The specialist worker design must therefore adapt the *pattern*, not copy the provider executor wholesale. A safe sequence is:
1. Define a module-level child entrypoint with a fixed host-owned runtime-profile registry.
2. Keep durable workflow storage, owner identity, erasure fences, claim tokens and lease renewal in the parent.
3. Send only bounded task input and non-secret pinned manifest metadata to the child; return bounded result envelopes.
4. Authenticate child instance identity and readiness, then authorize every broker request against current activation, manifest digest/generation, owner/task scope and cancellation.
5. Enforce OS-specific memory/CPU/process quotas and fleet admission before enabling a production adapter.
6. Add real `spawn` integration tests and exact-head Windows/macOS/Linux CI, including crash, startup failure, cancellation, replay, unauthorized broker operations and no uncertain-task replay.

No runtime code or tests were changed in this audit. No local tests were run. No PR or branch was modified. This note does not certify process isolation or production readiness.


## Catalog worker factory branch review — 25 December 2026

Reviewed `feat/catalog-specialist-worker-factory` as a potentially small recovery candidate. Although the branch is only 5 commits ahead, it is **2,454 commits behind** current main. Its five files add a legacy 12-profile catalog, explicit role-to-provider wiring, a convenience factory around `SpecialistTaskWorker`, documentation and mock-provider tests. The files are absent from main, but the branch's profile IDs and role model are not the current canonical 100-profile specialist catalog/runtime. Its test only uses a mocked `TaskRuntime` and fake provider; it does not demonstrate coordinator registration, activation/manifest enforcement, task authorization, process isolation or production lifecycle.

Decision: do not merge or cherry-pick this branch. Reuse only the narrow idea—explicit, reviewed mapping from canonical specialist IDs to existing provider roles—if a current-main implementation gap is demonstrated by integration tests. Do not introduce a second specialist catalog or a parallel worker factory.

A fresh scan of open PR titles shows a large backlog spanning Brain composition, 100 specialist profiles, owner memory/erasure, cloud consent, inference reservations, OAuth, skills, quality gates, and worker deployment. PR title presence is not evidence of missing code: several capabilities are already on main, while others are stale, stacked, or target non-main integration branches. Each PR needs a current-main capability diff and focused test/security review; do not bulk-merge or create replacement PRs. The exact-head Actions runs for `cc982985d438139bd1731681faeab7f878678eb6` were still queued at the latest check (17 runs, no completed conclusions). No tests or runtime code were changed in this review.


## Worker cancellation branch reconciliation — 25 December 2026

Compared `fix/specialist-worker-cancellation-handling` (2 commits ahead / 2,489 behind) with current main. Its only focused change is the expected-cancellation path after a synchronous specialist handler returns: if an operator cancelled the task while the provider call was in flight, return the already-terminal cancelled record rather than attempting completion and surfacing a worker-pool error.

That behavior is already present in current `automation/specialist_worker.py`:
- The normal completion path stops lease renewal before reading current state and returns the cancelled record before attempting completion.
- The exception path re-reads task state and returns the cancelled record if cancellation won the race.
- Current main additionally has activation-registry enforcement, lease-renewal fencing, shutdown/drain coordination, and bounded provider health telemetry that the old branch snapshot lacks.

Decision: no cherry-pick is needed; importing the old branch file would regress current worker lifecycle and health protections. The existing mainline cancellation behavior is the canonical implementation. This is a confirmed example of a useful old-branch capability already recovered into main, not an outstanding feature gap. No runtime code changed and no local tests were run in this pass.


## Spawn-boundary integration gap revalidated — 25 December 2026

Revalidated the current worker boundary across `automation/worker_process_manager.py`, `automation/worker_launch_descriptor.py`, `automation/worker_ipc_protocol.py`, `automation/worker_supervisor.py`, `automation/hosted_specialist_runtime.py` and their focused tests.

The codebase now has three useful but still disconnected layers:
- `WorkerLaunchDescriptor` validates a bounded, versioned JSON descriptor and pinned specialist manifest digests. It deliberately carries no secrets or execution authority.
- `WorkerIPCAuthenticator` authenticates bounded JSON envelopes, direction, worker/instance identity and strictly increasing sequence numbers. Its module documentation explicitly leaves key provisioning, confidentiality, transport and per-operation authorization to the host.
- `WorkerProcessManager` still accepts a live `WorkerSupervisor`, constructs a nested `run_worker` closure over that supervisor and its runtime objects, and passes the closure to an injected adapter. Its current tests use fake adapters and threads. The descriptor and IPC authenticator are not consumed by this manager.

Therefore it would be unsafe to advertise the existing manager as spawn-compatible or simply swap in a `multiprocessing.get_context("spawn")` adapter: the nested closure and captured live SQLite/runtime state are not a portable child bootstrap contract. Likewise, HMAC-valid IPC is not authorization; the parent must independently revalidate each requested operation against current task ownership, activation generation, manifest digest, owner/erasure state and cancellation.

Implementation gate before a production adapter:
1. Add a module-level child entrypoint that accepts only bounded serialized descriptor data, a per-launch instance ID and host-provisioned channel material.
2. Resolve runtime construction only through a fixed, host-owned profile registry; never import paths, callables or provider secrets from the descriptor.
3. Keep task claims, lease renewal, workflow DB handles, owner identity and erasure fences in the parent; broker all child operations through parent-side authorization.
4. Add a real spawn-context integration harness with authenticated readiness tied to the descriptor digest and exact child instance, bounded framed transport, cancellation and terminate/kill escalation.
5. Prove resource limits and fleet admission on each supported deployment OS; add crash/ambiguous-outcome tests that prohibit automatic replay.

The existing provider-specific spawn executor remains a useful pattern but is not the specialist runtime. No production adapter was added in this pass because the missing parent broker and child runtime reconstruction are security boundaries, not safe to approximate with a partial implementation. No local tests were run. No PR or branch was modified.


## Local inference worker branch reconciliation — 25 December 2026

Re-reviewed `feat/local-inference-worker-v2` against canonical `main` and the still-open issue #562.

- GitHub reports the historical branch as 7 commits ahead / 2,387 behind `main`, with five changed files. The branch is a highly divergent snapshot and is not a safe merge candidate.
- Its `LocalInferenceWorker` invokes provider readiness and generation inline, without the current mainline spawned provider executor, lease-heartbeat thread, cancellation signal, or deadline enforcement. Its tests use provider subclasses directly.
- Current `main` already contains the stronger implementation: exact built-in Ollama provider enforcement for production, a fresh `spawn` child per provider operation, bounded JSON IPC, parent-owned claim/lease state, monotonic deadlines, lease renewal, cancellation, and refusal to commit late results. The old branch's basic pull-worker pattern is already superseded by current mainline code; no cherry-pick is warranted.
- Issue #562 remains open. Its remaining acceptance gates are OS-enforced per-child memory/resource limits, fleet-wide process admission quotas, exact-head cross-platform Actions results, process-start/crash/stale-claim/repeated-lifecycle validation, and verified trusted composition of every production local-inference entrypoint. Bounded IPC and a killable child are not equivalent to a complete resource sandbox.
- Decision: preserve current mainline inference controls; do not merge the old branch or relax the issue's release gates. No PR or branch was modified, and no local tests were run during this audit.


## Follow-up branch audit — 25 December 2026

### Bounded parallel specialist worker branch

Compared `feat/bounded-parallel-specialist-workers` against current `main`:

- The branch is only three commits ahead, but its two-file diff is based on an older specialist worker implementation.
- Its `run_concurrently` implementation uses the earlier worker constructor and task runtime contract; current `main` already has bounded parallel execution integrated with activation-registry checks, lease renewal, shared execution-state shutdown fencing, and bounded worker/task counts.
- The old branch's parallel worker implementation does not include the current activation and lifecycle protections. Do not cherry-pick or merge it over main.

Other reviewed worker branches remain highly divergent and are not suitable for wholesale integration:

- `test/wi-6u13g-multiprocess-worker-reliability`: 613 commits ahead / 1,675 behind; broad API, runtime, workflow-store and PostgreSQL changes.
- `test/production-worker-bootstrap-cleanup`: 944 ahead / 1,675 behind; broad production composition and workflow changes.
- `feat/supervised-sandbox-worker-process`: 1,023 ahead / 2,339 behind; broad sandbox, API and runtime changes.
- `feat/worker-process-startup-verification`: 364 ahead / 1,659 behind; broad worker service, API and catalog changes.
- `fix/local-worker-claim-fencing`: 21 ahead / 2,413 behind; mixes useful worker concepts with many unrelated legacy files.

No branch was merged, modified, deleted, or retargeted. No PR state was changed. Continue selective file-level review only where the candidate is compatible with current owner, activation, lease, cancellation and erasure fences.

### Current production boundary reminder

The specialist worker manager still accepts a host-injected process adapter and currently supplies a nested target closure that captures the live supervisor/runtime. That is not a validated spawn-safe serialization boundary. Fake/thread adapters exercise lifecycle logic but do not prove OS process isolation. A production implementation still requires a top-level spawn bootstrap, bounded serializable launch descriptor, trusted host runtime reconstruction, parent-authorized IPC, resource governance, and real cross-platform child-process tests. Do not describe specialist worker process isolation as production-ready until those gates pass.


## Capability and stacked-PR reconciliation — 25 December 2026

Reviewed the intelligence, learning, cloud-consent and conversation-erasure integration lines against canonical `main`.

### Intelligence / ASI assessment — PR #1593

- The mainline already contains `intelligence/benchmark_catalog.py`, `intelligence/status.py`, their focused tests, and `yuki intelligence status|benchmarks` CLI dispatch.
- The benchmark catalog defines nine evidence domains and leaves every score `not_assessed`; it explicitly prevents benchmark scores from automatically promoting models or expanding autonomy.
- The mainline status command is read-only, sanitizes provider/resource metadata, and does not probe providers, invoke tools or claim AGI/ASI.
- PR #1593's branch (`intelligence/evidence-catalog-clean`) is 1,403 commits ahead / 1,594 behind and is a broad divergent snapshot. Its benchmark catalog and benchmark tests are byte-identical to main; the remaining status/package differences are not justification for merging the branch.
- Decision: retain the current mainline intelligence foundation. Future progress should add reproducible benchmark runners, held-out datasets, independent scoring, confidence intervals and regression tracking—not invented scores or self-certification.

### Consent-aware learning — PR #1595

- Mainline already contains the learning package and consent, owner-isolation, experience-store, insight and proposal foundations recorded above.
- The PR branch (`learning/preference-feedback-clean`) is 1,554 commits ahead / 1,594 behind and includes a broad integration history. It is not a safe merge base.
- Decision: do not merge the stacked branch wholesale. Review only specific missing behavior against current learning APIs and tests. Keep local-learning consent separate from model-training consent; proposals remain advisory and never auto-apply.

### Cloud consent and conversation erasure — PRs #1606, #1610 and #1611

- PR #1610's classified-cloud-consent branch is 1,880 commits ahead / 1,595 behind; PR #1611's runtime-composition branch is 1,892 ahead / 1,594 behind. Both are broad stacked integrations, not clean patches against main.
- PR #1606's conversation-erasure branch is 2,756 commits ahead / 1,594 behind. Its scope combines conversation fencing, account erasure, learning, reservations, device revocation and multiple runtime integrations.
- These branches are not safe to merge as complete units. Mainline still blocks cloud dispatch without trusted request-bound authorization and keeps account-erasure/OAuth operations unavailable until their host-owned identity, stage evidence, recovery and all-store cleanup boundaries are complete.
- Decision: retain fail-closed mainline behavior. Extract and independently validate individual adapters only after checking their exact contracts against current owner identity, task binding, consent epoch, revocation, erasure and recovery fences.

### Specialist worker process branch recovery

- The old `feat/posix-worker-host-bootstrap` branch provides a POSIX `fork` adapter that passes live target closures into child processes. Its own documentation requires a single-threaded main-process bootstrap.
- This is not a portable `spawn` implementation and does not solve safe runtime reconstruction, parent-authorized IPC, resource governance or authenticated readiness. Forking a live application with database/provider state is not an acceptable production substitute.
- Decision: do not cherry-pick the adapter or bootstrap. Keep the manager explicitly host-injected and not production-isolated until the spawn-safe boundary described above is implemented and tested with real child processes.

No PR was created, merged, closed, retargeted or otherwise modified. No branch was changed or deleted. No local tests were run during this audit; CI must be checked on the resulting main commit before claiming validation.


## Reservation admission follow-up and legacy branch reconciliation — 25 December 2026

Rechecked issue #576, the current encrypted journal/reservation APIs, and reservation-related branches against canonical main.

### Current mainline safety boundary

- `POST /v1/inference/jobs` remains fail-closed with `503 reservation_bound_admission_unavailable` whenever the production reservation service is composed. It does not create an unbound job.
- `InferenceJobService.claim_next()` only claims queued jobs carrying a reservation ID and positive fencing generation, and validates the exact active reservation under the established pairing/jobs -> reservation-ledger lock order.
- The encrypted reservation operation journal persists intent/outcome metadata, but `begin_reservation_operation()` currently requires a live worker lease for `reserve`, `bind`, and `renew`; provider outcome recording is likewise bound to the original worker lease hash.
- This is intentionally incompatible with pre-claim admission. Do not weaken worker claim checks globally or treat an authenticated browser owner as a worker claim.
- `DeviceResourceReservationService.reserve()` verifies a browser session, then atomically reserves capacity in its separate ledger. Job creation/journal and reservation ledger do not share a transaction.

### Candidate branch audit

Compared these branches directly against current main:

- `feat/wi-6u14-p-dispatch-reservation-recovery`: 766 ahead / 1,678 behind, broad multi-domain API/runtime/agent-coordinator/PostgreSQL/security changes. Not safe to merge wholesale.
- `fix/wi-6u14-s-cancel-before-reservation-fence`: 785 ahead / 1,678 behind, similarly broad and divergent. Reference only.
- `feat/inference-job-reservation-binding-20261121`: 60 ahead / 1,703 behind; touches API/runtime, pairing, reservation and job services plus tests. Historical contracts predate the current encrypted journal and fail-closed claim path.
- `feat/authorized-resource-reservations-v2`: 21 ahead / 2,416 behind; old device/reservation implementation already superseded on main.
- `fix/recoverable-resource-reservations`: 37 ahead / 2,416 behind; old reservation implementation and tests, not an incremental patch.
- `feat/reservation-aware-device-scheduling`: 17 ahead / 2,416 behind; old scheduler/device/reservation tree, superseded by current fractional-capacity and reservation foundations.

No branch was merged, rebased, pushed, force-updated or deleted. No PR was created, merged or closed.

### Correct next implementation boundary

Add a dedicated host-authorized queued-job admission coordinator, separate from worker claim/renew authority. It must:

1. Derive owner identity from the authenticated session and independently verify that the exact device is active/online.
2. Resolve resource requirements from trusted host-side model policy; never trust client-supplied underestimates.
3. Persist an encrypted reserve intent and stable provider idempotency key before mutating the reservation ledger.
4. Execute an idempotent reservation operation, persist its exact reservation ID/fencing generation/secret as encrypted outcome, then bind that exact generation to the still-queued job.
5. Recover crashes after every boundary without guessing provider outcomes or replaying uncertain mutations; compensate late outcomes after cancellation/revocation with exact-fence release.
6. Preserve lock order (pairing/jobs DB before reservation ledger), owner isolation, encrypted AAD, bounded recovery and no uncertain inference replay.
7. Add deterministic crash/fault injection and concurrency tests for reserve/bind/cancel/revoke/idempotency/expiry/restart/ambiguous outcomes before removing the HTTP 503.

The current API accepts only model ID, device ID and input text; there is not yet a trusted host-side resource-requirement resolver in this route. Therefore a superficially working coordinator that accepts resource quantities from the client would be unsafe. The admission gate remains closed until both trusted requirements and the saga are implemented.

### Verification status

This was a source/branch audit and documentation update only. No local tests were run. The exact current-main CI matrix must be checked after implementation; queued/pending workflows are not passing evidence.


## Dependency PR reconciliation — 25 December 2026

Reviewed the open Dependabot dependency updates against current main rather than merging stale PR heads.

- PR #1612 (Playwright `>=1.66.1,<2.0`) is already reflected in `requirements-browser.txt` on main. The current main file is `playwright>=1.66.1,<2.0`; no duplicate edit or PR state change is needed.
- PR #1613 proposes OpenAI Python SDK `>=3.74.1,<4.0` in optional image/vision requirement files. The current repository's provider adapter uses a bounded OpenAI-compatible HTTP implementation, and repository search found no direct `openai` SDK imports or client construction. The SDK major-version bump therefore has no demonstrated runtime integration benefit and was not copied blindly. Keep dependency policy unchanged until a real SDK consumer and v3 compatibility tests are identified.
- `.github/dependabot.yml` currently does not request the missing `dependencies` label mentioned in a historical PR comment; no label configuration change is necessary from that comment alone.

No dependency PR was merged or closed. This is a mainline audit/documentation update only; no local test run is claimed.


## Pairing abuse-control implementation — 25 December 2026

Implemented persistent device-enrollment rate limits on canonical main:

- Owner-authenticated pairing-challenge creation is limited to 10 attempts per owner per 15-minute fixed window.
- Pair-code submissions are limited to 20 attempts per direct ASGI peer address per 15-minute fixed window. The API deliberately does not trust `X-Forwarded-For`; deployments behind a reverse proxy must configure the ASGI server to expose the trusted proxy peer correctly.
- Rate-limit subjects are SHA-256 hashed before persistence. The table is pruned to a one-day retention window to bound storage growth.
- Invalid code submissions consume an attempt before code validation. Pairing code hashes and device bearer-token hashes remain the only credential material persisted; successful tokens are still returned once.
- API returns a generic 429 `pairing_rate_limited` response. Existing generic invalid/expired/reused challenge response remains unchanged.
- Added unit coverage for per-owner/per-source isolation and persistence across service restart, plus API route coverage for both 429 paths.

Commits: `4a3b6a7`, `5558b8f`, `a388b83`, `0fa43d7`, `8fe0647`, `7808fd4` (all on main).

Validation limitation: no local test execution was available in this connector-only session. Exact-head GitHub Actions must complete before treating these tests as passing. This closes the previously missing basic rate-limit requirement, but production deployment still requires correct trusted-proxy configuration, TLS enforcement at the ingress, monitoring/abuse alerting and the remaining enrollment/security acceptance checks.

- API regression coverage now supplies a direct ASGI peer address and verifies that a second peer remains independently eligible after the first peer reaches its attempt limit.


## Yuki Brain progress recheck — 25 December 2026 (main `edada02a2803728308564810a533e4be88759604`)

Re-read the canonical Brain entry points and specialist catalog on the exact main head.

### Verified implementation

- `main.py` remains a standard-library-only lazy dispatcher for the integrated terminal, CLI, desktop and web surfaces. Domain services remain in their own modules.
- `core/brain_runtime.py` validates the planner/coordinator contracts, converts planner tasks into durable `SubtaskSpec` records, submits them with an idempotency key and advances dependency-ready work.
- `core/local_brain_application_runtime.py` composes the selected provider manager, hosted specialist activation/health stores, local durable worker runtime and deterministic specialist-aware planner. Startup rollback and reverse-order resource cleanup are present.
- `automation/specialist_catalog.py` defines 100 curated task-routing profiles across research, coding, testing and reporting. These are profiles mapped to shared execution families, not 100 independent model instances.
- Execution remains supervised; this composition does not start background worker cycles automatically and does not claim autonomous execution.
- Existing memory and consent-aware learning foundations are separate services. This review does not establish unified memory across every interface or automatic model-weight training.

### Brain completion gaps

1. Evaluated task outcomes are not yet a complete closed-loop learning/evaluation system with held-out benchmarks, calibrated confidence and regression promotion gates.
2. Planner work still needs broader dependency-graph, ambiguity, replanning, failure recovery and idempotency acceptance coverage.
3. Specialist worker process isolation is not production complete: the host-injected process manager still needs a spawn-safe module-level bootstrap, bounded serializable launch descriptor, parent-authorized IPC, OS resource governance and real child-process tests.
4. The local runtime's worker cycles remain operator-driven; continuous autonomous scheduling and safe replanning are not claimed.
5. Memory remains consent/owner scoped but is not yet a single verified memory substrate across terminal, desktop, web and all task execution paths.

### Related open PR review

The first 100 most recently updated open PRs were reviewed as a sample (GitHub search returned 100 results; this is not proof that the repository has only 100 open PRs). Relevant Brain and worker candidates include #1578, #1555, #1583, #1577, #1580, #1498, #1492, #1444, #1445, #1579, #1562, #1537, #1536 and #1534. These are stacked integration lines with overlapping runtime, activation, provider, worker and audit contracts. They must be compared at file/contract level against current main; no wholesale merge is justified by titles or branch names. Superseded PRs #1573 and #1575 explicitly defer to #1578.

The branch search returned a first page of 100 names and a continuation cursor; this is a paginated inventory, not an exhaustive branch audit. No branch was merged, rebased, pushed, force-updated or deleted. No PR was created, merged, closed or retargeted.

### Exact-head validation snapshot

- Exact main SHA checked: `edada02a2803728308564810a533e4be88759604`.
- Push-triggered Actions query returned 18 workflow runs, all queued at inspection time; combined commit status returned no status entries.
- No passing CI matrix is established. No local tests were run in this connector-only session.
- This is a source and branch review, not a production-readiness certification.

AGI/ASI remain research objectives. Near-term work should improve measurable planning, retrieval, memory provenance, decision quality, tool reliability and learning evaluation without claiming superintelligence or silently retraining foundation-model weights.


## Evaluation capability recovery audit — 25 December 2026

Compared the historical branch `feat/evaluation-stack-mainline-integration` (head `55441395a55235a1da07cb6607f570ef542324dd`) against main at `1718934a665c62fa6224d4c9280daa6a1c330682`.

- GitHub reports the branch as diverged: 43 commits ahead and 2,361 behind; merge base `48ebbe882c738b36e67790862f177c1cb2212ef6`.
- Its evaluation additions include authenticated evaluation routes, benchmark registry, SQLite evaluation run store, orchestration service and model-evaluator changes.
- Rechecked the corresponding paths on current main: `api/evaluations.py`, `evaluation/benchmark_registry.py`, `evaluation/run_store.py`, `evaluation/service.py` and `evaluation/model_eval.py` all already exist on main with matching file blob SHAs to the branch versions inspected.
- Therefore these evaluation capabilities are already recovered on main; no cherry-pick or merge is needed. The branch's aggregate diff is not safe to merge wholesale.
- Existing evaluation tests are present on main, including model evaluation coverage. This source comparison does not establish that the latest CI is passing or that the evaluation service is mounted in every production deployment.

No PR or branch state was changed. This was a targeted branch comparison, not a complete review of all 2,000+ repository branches.


## Intelligence roadmap and reservation admission recheck — 25 December 2026

- Added `docs/INTELLIGENCE_RESEARCH_ROADMAP.md` on main. It documents a measurable nine-dimension intelligence assessment, consent-controlled application learning (not silent foundation-model retraining), memory/retrieval and decision-quality milestones, performance gates, language/tool adoption criteria, and AGI/ASI research boundaries.
- Verified the corresponding read-only intelligence status and nine-dimension unscored benchmark catalog are already present in `intelligence/status.py`, `intelligence/benchmark_catalog.py`, and the lazy CLI dispatch in `yuki_cli.py`. The catalog correctly leaves all dimensions unassessed and does not claim AGI/ASI.
- Rechecked inference admission issue #576. `POST /v1/inference/jobs` remains fail-closed with `503 reservation_bound_admission_unavailable`; `claim_next()` requires an exact active reservation generation. The owner-authorized pre-claim reserve/bind saga is still missing. Do not relax worker-claim fencing or enable admission until cross-database recovery and fault-injection acceptance are complete.
- Re-reviewed historical PRs #1087 and #1088. They are stacked on older reservation contracts; #1088 has previously observed Windows Python 3.11 quality-gate failures. Their design ideas are useful, but neither branch is safe to merge wholesale into current encrypted-journal/revocation mainline.
- Exact main commit after roadmap documentation: `aecdedf0a318e6b4171b0fbfc15b45968bcdd861`. Push-triggered workflow query returned no runs and combined commit status returned no entries at inspection time. No test pass is claimed; no local tests were run.
- No PR or branch state was changed, and no new PR was created.


## Brain memory-context boundary hardening — 25 December 2026

- Updated `core/planner.py` so `Planner.propose()` rejects scalar `str`, `bytes`, and `bytearray` values for `memory_context`, instead of silently treating the scalar as an iterable of characters/byte integers.
- Non-iterable context values now raise a consistent `ValueError` rather than leaking a raw `TypeError`.
- Preserved the existing ten-item consumption limit and 500-character per-item truncation.
- Added regression cases in `tests/test_planner.py` for scalar text/bytes/bytearray and non-iterable values; existing bounded-generator tests remain unchanged.
- Reviewed historical branch `brain/idempotent-plan-submission`: 107 commits ahead / 1,615 behind current main. Its diff spans launcher, API/runtime, memory, terminal and main.py rewrites; current main already contains the relevant Brain runtime and idempotency boundary. No wholesale merge or cherry-pick is justified.
- Exact code commit: `8f1b53b79af9026d3a44398d0ffcf4392abd2d34`. Its push-triggered workflows were queued at inspection time and combined status had no entries. No tests were executed locally; no passing CI result is claimed.
- No PR or branch state was changed; no new PR was created.


## Specialist approval-boundary recovery from PR #1579 — 25 December 2026

- Re-reviewed PR #1579 at file/contract level. Main already contains bounded JSON result validation, detached dependency results, and task-fingerprint-bound approval request construction. The PR's provider-health connection lifecycle fix is also represented in current main through a context-managed SQLite connection that closes the handle.
- Found one security-relevant PR change that had not reached main: `AgentOrchestrator.execute()` still gated the permission decision on planner-controlled `PlanTask.requires_approval`. This allowed a plan to mark a task as not requiring approval and invoke a trusted handler without a fresh execution-time decision.
- Ported the narrow invariant only: every specialist handler invocation now requires a fresh `PermissionGate` decision bound to the exact task fingerprint, regardless of `requires_approval`. A denied decision stops execution before handler invocation.
- Replaced the contradictory test that expected an unapproved summary task to bypass approval with regression tests proving the plan flag cannot waive approval and denial prevents handler execution.
- Did not port PR #1579's optional `AgentRegistry.from_config(agent_allowlist)` API: current configuration parsing and production registry composition do not expose an end-to-end authoritative agent allowlist. Adding an isolated setting without wiring it into every execution path would create a false security guarantee. Revisit after trusted registry composition is mapped.
- The current specialist worker manager still passes a nested closure over a live supervisor/runtime to its injected process adapter. That is not a spawn-safe production bootstrap contract by itself; the current tests use thread/fake adapters and do not prove OS-process isolation. No real spawn adapter or production resource-isolation claim is made.
- Exact code commit: `3b20920a4a83e2796a54e0cd4b143f3f5bef7b4c`. CI and exact-head workflow status must be checked separately; no local tests were run in this connector-only session.
- No PR or branch state was changed, no PR was created, and no branch was merged or deleted.


## Worker branch and CI recheck — 25 December 2026 (main code commit `3b20920a4a83e2796a54e0cd4b143f3f5bef7b4c`)

- Compared `feat/posix-worker-host-bootstrap` (387 ahead / 1,685 behind), `feat/worker-process-startup-verification` (364 ahead / 1,685 behind), and `feat/specialist-worker-readiness-handshake` (368 ahead / 1,685 behind) against the pre-change mainline. Their aggregate diffs contain hundreds of unrelated API, workflow, runtime and authorization changes. No wholesale merge or cherry-pick is safe from this comparison.
- Compared `feat/supervised-sandbox-worker-process` (1,023 ahead / 2,365 behind). Its broad API, sandbox, OAuth, task-runtime and worker changes are also not a safe wholesale merge candidate.
- The branch search is paginated (100 returned with continuation cursor); it is not an exhaustive branch inventory.
- PR #1579 remains open/draft and unmerged, based on `ui/specialist-manifest-governance`; its allowlist portion remains unported pending authoritative config-to-runtime wiring. The narrow fresh-approval invariant was ported directly to main without changing PR state. PR #1492 also remains open/draft and unmerged; the 100 specialist catalog is already on main.
- Push workflows for code commit `3b20920a4a83e2796a54e0cd4b143f3f5bef7b4c`: 2 queued, 4 in progress, and 11 cancelled at inspection time; no completed successful run was observed. Combined commit status contained no entries. The subsequent documentation commit `a62a52818823e97e7b2b097f412083e281c3a696` had no workflow runs returned.
- No local tests were run. Do not treat queued/in-progress/cancelled workflows as passing evidence.
- No PR or branch state was changed.


## Brain task-graph boundary hardening — 25 December 2026

- Main code commit: `e29ca36675873a1756ee441b8cb621f8f7f5b625`.
- `core/brain_runtime.py` now independently normalizes and validates injected planner output through `Planner.validate_tasks()` before converting it to durable `SubtaskSpec` values. Duplicate IDs, malformed task contracts, invalid capability identifiers, invalid approval flags, missing dependencies and cyclic graphs are rejected before coordinator submission.
- `automation/agent_coordinator.py` now bounds untrusted iterable consumption at `max_subtasks + 1` instead of fully materializing arbitrary iterables. Scalar `str`, `bytes` and `bytearray` are rejected. This prevents an unbounded generator from exhausting memory at the coordinator's own trust boundary.
- Added regressions in `tests/test_brain_runtime.py` and `tests/test_agent_coordinator.py` for malformed graphs, incomplete task contracts, endless iterables and scalar byte inputs.
- Exact-head source re-read confirmed both changes and both test additions are present on main. No local test execution was performed.
- Exact-head push Actions snapshot: 17 runs, 15 queued and 2 pending; no completed conclusions. Combined status has no entries. No passing CI result is claimed.
- Rechecked open draft PRs #1492 (100 specialist profiles), #1595 (consent-gated learning), #1579 (bounded results/allowlisted registry), #1583 (approved activation), and #1610 (request-bound cloud consent). All remain open, draft and unmerged. Existing mainline work overlaps portions of #1492, #1595, #1579 and #1583; their remaining contracts require targeted integration and review. #1610 remains a separate cloud-authorization integration gap; cloud dispatch must stay blocked until request-bound authorization is enforced at every provider boundary.
- No PR was created, merged, closed or retargeted. No branch was modified or deleted.
