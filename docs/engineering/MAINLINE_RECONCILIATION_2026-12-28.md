# Yuki mainline reconciliation — 28 December 2026

## Scope and method

This is a source-level checkpoint against canonical `main` at commit
`e2cab07ca878c5a1e5bcfa6e54cb1b118cb05a27`. Files, selected historical PRs,
targeted branches, and the exact-head push workflow snapshot were inspected
through GitHub. This was not a local checkout or test execution. Branch search
was targeted, not an exhaustive inventory of every branch.

Do not interpret this document as a production-readiness certification.

## Canonical entry point

`main.py` remains a small lazy dispatcher for chat, standby/terminal, desktop,
web/API and CLI. Application composition belongs in the domain/runtime modules.
Do not turn `main.py` into a monolithic implementation file.

## Device pairing and heartbeat

The authenticated device HTTP API is already integrated on current `main`
through `api/runtime.py` and `api/inference.py` (`AuthenticatedInferenceAPI`).
It is not missing from `api/conversations.py`; reviewing that file alone led to
an incorrect earlier assessment.

Current routes include:
- owner-session `POST /v1/devices/pairing-challenges`;
- one-time-code `POST /v1/devices/pair`, returning the bearer token once;
- device-bearer `POST /v1/devices/heartbeat`;
- owner-session device listing, registry/history and revocation.

The API derives owner identity from the authenticated session, separates device
bearers from browser sessions, applies pairing/challenge rate limits, rejects
unexpected request fields, bounds request bodies, and omits token material from
device history. `AuthenticatedInferenceAPI._respond` applies
`Cache-Control: no-store` to JSON responses. The standard launcher binds to
loopback only and rejects public bind addresses; public deployment requires a
separately reviewed reverse proxy.

`tests/test_inference_api.py` contains coverage for one-time pairing, rate
limits, owner isolation, heartbeat replay rejection, device-vs-owner
authentication, revocation, and non-secret history. These tests were inspected,
not executed in this session.

Remaining acceptance: exact-head CI; ingress TLS; trusted reverse-proxy peer
configuration and monitoring/abuse alerting; and end-to-end deployment checks.
Inference job creation remains fail-closed with
`reservation_bound_admission_unavailable` until the owner-authorized
reservation/bind coordinator and crash-recovery acceptance suite are complete.

Historical device PRs #531–#533 and branches
`feature/device-agent-api`, `feature/device-agent-registry`, and
`fix/device-agent-runtime-composition-20261121` are based on older histories.
Current main has newer device pairing, agent, client and scheduler code. Do not
replace it with the older branch snapshots or merge them wholesale.

## Consent-aware learning

The core learning lifecycle is already present on main:
- `learning/consent.py`: separate local-learning and model-training consent,
  including a consent epoch;
- `learning/experience_store.py` and `learning/preference_store.py`: bounded,
  owner-scoped structured signals rather than conversation prompts/responses;
- `learning/service.py`: consent, insights, preferences, proposals and shared
  owner-erasure fencing;
- `api/learning.py`: authenticated consent, feedback, preference, insight and
  proposal routes;
- `automation/local_worker_runtime.py`: learning reconciliation worker and
  bounded supervisor, explicitly started by the host;
- `api/launcher.py` and `api/runtime.py`: application composition.

PR #1595 is based on an older integration branch and is not mergeable against
current main. The principal learning modules, API and worker composition it
describes are already present on main. Review any residual test/doc differences
selectively; do not merge or cherry-pick the stale branch wholesale.

Everyday adaptation is through explicitly consented memory, feedback,
retrieval and evaluated strategy preferences. It does not silently retrain or
rewrite foundation-model weights. Training eligibility metadata is not model
training.

## Memory lifecycle issue

A remaining race is documented in issue #339. In
`core/conversation_service.py`, the memory snapshot is retrieved and composed
before the later `context_guard()` is acquired. The guard prevents dispatch
when consent is currently disabled and serializes an in-flight turn against
revocation, but a disable/erase followed by re-enable between retrieval and
guard acquisition can make a pre-revocation snapshot appear authorized again.

`MemoryConsentStore` currently persists booleans without a generation/epoch.
The learning consent store demonstrates an epoch pattern, but memory needs its
own carefully designed snapshot-generation fence. Add a deterministic
retrieve -> revoke/erase -> re-enable -> resume regression test. Do not solve
this by holding a SQLite write transaction across model/network inference or
by nesting the current file locks; the latter risks cross-process lock
re-acquisition/deadlock. No patch was made in this session.

## Skills and self-improvement

Current main already contains the approved-skill runtime and skill-improvement
proposal/evidence/promotion-gate modules and authenticated proposal API. PR
#1592 therefore needs a file-level diff review, not wholesale restoration. Its
governance documentation should be compared and selectively recovered if it
adds requirements not already documented.

The old self-healing branch
`production/phase132-resilience-self-healing-primitives` contains a small
health monitor and approval-callback recovery registry. It is not production
self-healing: callbacks are arbitrary registered functions, approval is a
boolean callback rather than a one-time authenticated approval bound to an
immutable proposal digest/scope, and no timeout/rollback contract is enforced.
Do not wire it into autonomous mutation. Recovery proposals must remain
human-supervised, exact-scope and independently approved for testing and
deployment.

## Intelligence capability program

Main has model-independent intelligence status and benchmark catalog
foundations. The old `feature/yuki-intelligence-orchestrator` branch contains
a small owner-context-to-agent-loop wrapper, while
`feature/task-aware-model-routing` contains a task router. Both branches are
diverged from current main and require interface/security reconciliation before
any selective port. In particular, a boolean `allow_cloud` is not a substitute
for a trusted execution-bound cloud-consent grant.

The current `providers/factory.py` explicitly requires a trusted authorization
gateway, authenticated principal and policy revision for hybrid cloud routing.
The standard launcher must not silently bypass that boundary.

AGI/ASI are not achieved or verified product capabilities. Track memory
retrieval quality, reasoning/task success, planning reliability, tool-use
correctness, specialist coordination, calibration, creativity, latency/resource
use, robustness and human benefit as reproducible outcomes. Benchmark scores
must never grant permissions. Python remains the orchestration baseline;
Rust, C++, CUDA, Triton, JAX, Mojo/MAX and TypeScript should be added only for
measured workloads with reproducible benchmarks and tested fallbacks.

## Selected branch comparison snapshot

GitHub compare results against current main:

| Branch | Ahead | Behind | Disposition |
|---|---:|---:|---|
| `feature/device-agent-api` | 9 | 2,977 | Older device stack; do not wholesale merge |
| `feature/device-agent-registry` | 5 | 2,977 | Older registry foundation; main is newer |
| `fix/device-agent-runtime-composition-20261121` | 41 | 2,264 | Older composition; compare individual tests only |
| `feature/agent-learning-orchestrator` | 94 | 2,977 | Broad stale branch; selective audit only |
| `feature/specialist-outcome-learning-integration` | 191 | 2,977 | Broad stale branch; selective audit only |
| `feature/yuki-intelligence-orchestrator` | 2 | 2,977 | Small candidate; interface reconciliation required |
| `feature/task-aware-model-routing` | 2 | 2,977 | Cloud-consent boundary must be reconciled |
| `feature/native-intelligence-assessment-v1` | 1,310 | 2,157 | Very broad divergence; no wholesale merge |
| `production/phase108-device-pairing` | 20 | 3,132 | Older device/memory-conflict branch |
| `production/phase132-resilience-self-healing-primitives` | 16 | 3,130 | Approval semantics insufficient for autonomous mutation |

These comparisons are targeted examples, not a complete branch audit. No branch
was rewritten or deleted.

## CI and release status

The exact-head push workflow snapshot for
`e2cab07ca878c5a1e5bcfa6e54cb1b118cb05a27` contained 17 runs: 14 queued and 3
pending, with no completed result. Tests were not executed locally in this
connector-only session. Do not claim a passing test suite.

`core/production_release_gate.py` currently reports requirements as
unverified and `production_ready=false`; the release gate is an inventory, not
an evidence collector. `docs/RELEASE_READINESS.md` continues to describe Yuki
as a restricted developer preview, with significant packaging, provider,
inference-admission, memory/learning and operations work outstanding.

## Changes made during this checkpoint

- Updated existing issue #566 with the corrected device API implementation
  evidence and remaining deployment/CI acceptance criteria.
- Updated PR #1595 with the mainline learning reconciliation.
- No source implementation was changed; no tests are claimed as run.
- No PR was created, merged, closed, retargeted or deleted. No branch was
  rewritten or deleted.


## Follow-up repository sweep — 28 December 2026

A second sweep retrieved two pages of branch names (200 branch names total),
the first 100 updated open pull requests, and the current updated open-issue
shortlist. This is a broader inventory than the selected comparison table
above, but it is still not a complete audit of every repository object.

The default branch remains `main`. The latest observed main commit at this
sweep was `ae84b968ca2ee1e5271d36a8b85e041aeec166c4`. `main.py` remains a
small lazy dispatcher for chat, terminal, desktop, web/API and CLI. Do not
replace it with the much larger historical launcher variants.

### Additional PR and branch dispositions

| Existing PR / branch | Source-level finding | Safe disposition |
|---|---|---|
| #1597 owner-scoped conversation deletion | 11 files; branch is 1,394 ahead / 2,158 behind main and targets an older integration base | Compare deletion semantics, API authorization and tests against current conversation store; no wholesale merge |
| #1610 / #1611 classified cloud consent | #1611 targets #1610's branch, not main; #1610 itself is divergent | Reconcile exact request-bound grants with current provider factory and runtime composition before recovery |
| #1087 reservation-bound inference claims | Candidate branch is 60 ahead / 2,265 behind; changes inference jobs, runtime and device reservation tests | Reconcile against current reservation and job lease contracts; keep admission fail-closed |
| #1492 100 specialist profiles | 8-file candidate branch is 112 ahead / 2,158 behind and changes catalog, worker runtime and CLI | Compare catalog schema, activation policy, task contracts and tests with current specialist runtime |
| #1545 POSIX worker fleet | Broad branch, 488 ahead / 2,158 behind | Recover only portable process-supervision primitives after host capability and isolation review |
| #1484 memory provenance | 7-file candidate branch is 64 ahead / 2,158 behind; changes memory context and conversation composition | Review provenance/conflict invariants and deterministic tests; do not replace current conversation service |
| #450 hybrid memory retrieval | Small branch adds hybrid retrieval and a collective vault; branch is 10 ahead / 3,029 behind | Evaluate retrieval quality, tenant isolation, source provenance, deletion and local-only privacy before any port |
| #435, #437, #438 evolution lifecycle | Separate planner, execution gate and sandbox supervisor candidates; each is highly divergent from current main | Keep proposal, test and deployment approvals distinct; never enable autonomous code mutation or deployment |
| #1600 OAuth erasure adapters | Six-file candidate branch, but based on a stale integration base | Check connector-specific revocation, credential ownership and idempotent erasure before recovery |
| #1498 shared application runtime | Very broad 301-file change set on a stale base | Preserve current lightweight main entry point; compare only missing runtime contracts and tests |
| #1606 conversation erasure integration | Very broad 272-file change set on a stale base | No wholesale merge; extract narrowly scoped owner-erasure integration only after interface review |

A PR's GitHub `mergeable` flag is not sufficient to merge it. In particular,
a PR whose base is another feature branch is not a direct mainline candidate.
No PR was merged, closed, retargeted or rewritten during this sweep.

### Updated open issue priorities

The current open-issue shortlist continues to include:
- #339: local persistence and failure semantics; includes the memory snapshot
  generation/revocation concern recorded above.
- #568 and #576: atomic device capacity reservation and reservation-bound
  inference job claims.
- #562 and #561: worker wall-clock deadlines, lease renewal and stale-worker
  fencing.
- #347 and #367: desktop onboarding, Linux/Windows packaging and release
  smoke tests.
- #368: safe Agent Skills installation and managed updates.
- #559: missing inference modules required by checked-in tests.
- #327 and #331: approval/security and rootless sandbox acceptance.

These are open-issue search results, not proof that every issue is currently
actionable or that the list is exhaustive. Issue state and acceptance evidence
must be rechecked before closing anything.

### Exact-head CI snapshot

The latest observed push-workflow snapshot for
`ae84b968ca2ee1e5271d36a8b85e041aeec166c4` still contained 17 runs: 16 queued
and 1 pending, with no completed conclusions in that response. This does not
establish whether runners are healthy or whether tests pass. No local checkout
or test execution was available in this connector-only session.

### Follow-up actions

1. Implement a memory snapshot generation fence with deterministic race tests.
2. Reconcile reservation-bound inference claims and crash recovery with current
   device/resource lease APIs.
3. Integrate account-wide and conversation deletion through the shared owner
   erasure fence, including backups, OAuth credentials and restore tombstones.
4. Reconcile specialist catalog and worker supervision with authenticated
   activation, exact task contracts, isolation and lifecycle ownership.
5. Review hybrid retrieval for privacy, provenance, deletion and measured
   retrieval quality.
6. Complete desktop first-run, packaging, upgrade/rollback and smoke-test gates.

No source implementation was changed in this follow-up sweep. No test suite is
claimed as passing. No new PR was created, and no existing PR or branch was
merged, closed, retargeted, rewritten or deleted.


## Runtime-level verification follow-up — 28 December 2026

A focused second-pass source inspection verified the inference path against
current `main` rather than relying on old PR descriptions.

### Device and inference runtime: integrated API, intentionally blocked admission

The authenticated device API is already composed in `api/inference.py` and
mounted through the runtime. Browser owner sessions and device bearer
credentials are distinct; pairing challenge creation is owner-authenticated,
device pairing is one-time, and heartbeat/registry/revocation routes exist.
The API constructor rejects mismatched pairing, authentication, reservation
and inference-job service instances. It also requires an encrypted reservation
journal when reservation-backed inference is enabled.

The inference-job service already has:
- owner/device/task-bound reservation binding;
- active-reservation and fencing-token checks during worker claim, renewal and
  completion;
- a hashed worker lease token and explicit expiry behavior;
- encrypted durable reservation-operation intent/outcome journaling;
- bounded reconciliation of terminal reservation releases.

However, the owner-facing `POST /v1/inference/jobs` and retry routes deliberately
return HTTP 503 with
`reservation_bound_admission_unavailable` when the production reservation
service is enabled. This is correct fail-closed behavior, not a missing API
route. The remaining work is the authenticated reserve/bind orchestration:
validate the owner session and active device, create an idempotent queued job,
reserve capacity using an execution-scoped secret and exact owner/device/job
identity, bind the returned reservation ID and fencing token, and durably
reconcile every partial-failure/crash window. Do not enable the endpoint until
that workflow and its race/crash tests are complete.

### Memory consent snapshot race: exact acceptance contract

`CompanionMemory.context_entries()` reads and ranks the bounded snapshot under
its in-process lock and owner read fence, then returns it. The conversation
service composes that text before appending the user turn. The later
`context_guard()` serializes session consent changes with provider execution,
but does not identify which consent generation produced the already-built
snapshot. A disable followed by re-enable between retrieval and dispatch can
therefore make an old snapshot appear authorized by the new consent state.

The corrective change must add a monotonic, durable consent/erasure generation
(or an equivalent unforgeable snapshot revision) to the retrieval result.
Immediately before dispatch, the conversation service must validate that the
snapshot's generation is still current while holding the short lifecycle
guard. A mismatch must discard the snapshot and either rebuild under the
current generation or proceed without memory. Do not hold a SQLite write
transaction across model/provider execution. Add a deterministic barrier test
for retrieve -> disable/erase -> re-enable -> resume, plus normal consent,
contention, cross-process fencing and provider-failure cleanup tests.

### Current workflow and change status

For commit `6a06e3cfff8a2ae66ee389c2ec392d4c3837e0fb`, the latest queried push
workflow response still showed 16 queued runs and 1 pending run, with no
completed conclusions. No local checkout or test runner was available through
the connected repository interface, so no tests are claimed as executed.

This pass made no source-code changes. It corrects and sharpens the integration
status: device API routes are present; reservation-bound job admission remains
deliberately unavailable until orchestration is complete. No PR was created,
merged, closed or retargeted.

## Follow-up source and legacy-branch audit — 28 December 2026

### Memory consent generation: refine the implementation boundary

A second source pass compared the current memory and learning consent stores and the authenticated owner-memory adapter.

- `companion/memory.py:MemoryConsentStore` persists only a mapping from owner digest to a boolean. It has no revision/epoch, so a disable -> re-enable transition is indistinguishable from the earlier enabled state.
- `learning/consent.py:LearningConsentStore` already implements a schema-versioned `consent_epoch`, including migration from schema v1 and monotonic increments on consent changes/deletion. This is a useful migration pattern, not a reason to couple the two consent domains.
- `core/owner_memory_service.py:LazyOwnerMemoryContext.context_entries()` takes the per-owner `.lifecycle` file lock and owner read fence while retrieving the snapshot. The conversation service later enters `context_guard()`, which independently takes the lifecycle lock and checks the current boolean consent.
- The retrieval adapter rechecks consent after retrieval I/O, but a disable followed by re-enable after retrieval and before the later guard can still make the earlier snapshot look current. This remains a source-level race hypothesis, not a reproduced exploit.
- Do not simply call retrieval while already inside `context_guard()`: the current adapter's lifecycle locking contract must be made explicitly re-entrant/lease-aware before changing lock nesting. Do not hold the owner-erasure SQLite write transaction or lifecycle file lock across provider/network execution.

A safe next patch should make retrieval return an immutable bounded snapshot with its exact consent epoch, then compare that epoch under the short pre-dispatch lifecycle guard. A mismatch must discard the snapshot and rebuild under the current epoch or proceed without memory. Preserve separate consent domains and owner erasure fencing. Acceptance must include the deterministic retrieve -> disable -> re-enable -> resume test, plus cross-process serialization, tombstone races, provider failure and lock-order/deadlock tests.

### Legacy PR and branch comparison

- PR #1492's 100 bounded specialist profiles are already integrated on main through `automation/specialist_catalog.py`, `automation/local_worker_runtime.py` and the read-only CLI catalog command. Its historical branch is based on `brain/local-brain-application-runtime`; do not merge its older worker wiring over the current activation/approval/runtime contracts. The catalog represents task-routing profiles, not 100 independent always-running agents.
- PR #1610/#1611 remain a stacked cloud-consent integration on historical integration bases. PR #1611's existing review correctly identifies a critical identity-lifetime concern: a provider-construction-time principal can become stale after owner switch, logout, expiry or revocation. Keep the current per-request authenticated principal at the actual cloud dispatch boundary; do not copy a long-lived principal into a shared provider instance. Cloud dispatch remains fail-closed until the full host-to-dispatch path is composed and tested.
- PR #1598's 64-file account-erasure integration is based on an older integration branch and overlaps many current mainline files. Its coordinator/worker/API/backup slices require exact interface and restore-tombstone review; no wholesale merge.
- The branch-name inventory has now been extended through three pages (up to 300 names); a continuation cursor remains. This is a broad sample, not an exhaustive inventory of all branches or PRs.

### Exact-head CI checkpoint and change boundary

For main commit `eab0779e640f37c6e0186ffa4b013f3a964f365e`, the latest queried push-workflow response contained 17 runs (14 queued, 3 pending) and the combined commit-status response contained no entries. No completed passing run was returned. No local test runner or checkout was available through this connected repository session; no tests are claimed as executed.

No source implementation, PR state, or branch state was changed in this follow-up. No PR was created. Keep inference admission and cloud dispatch fail-closed until their stated acceptance gates pass.

## Yuki Brain-first integration checkpoint — 28 December 2026

### What is already on canonical main

A focused review of the Brain composition root, planner, specialist catalog, worker runtime, terminal command surface and their checked-in tests confirms the following mainline wiring:

- `main.py` remains the single lightweight dispatcher. Its chat route lazily enters `core.yuki_application_runtime.run_local_chat`; terminal/standby enters `integrated_terminal.main`. Keep heavy application composition out of `main.py`.
- `core/yuki_application_runtime.py` owns one `YukiApplicationRuntime` composition joining `LocalBrainApplicationRuntime`, durable conversation runtime, owner-scoped memory and a shared provider manager. Its resource lifecycle closes borrowers before provider owners.
- `core/local_brain_application_runtime.py` composes provider selection, hosted specialist runtime, durable local workers and `BrainRuntime`. It wraps the bounded deterministic planner in `SpecialistIntentPlanner`.
- `core/brain_runtime.py` validates planner output as a bounded acyclic DAG, persists it through the durable specialist coordinator with an idempotency key, then advances the plan. It does not execute specialist work itself.
- `core/planner.py` provides deterministic bounded decomposition (maximum 10 tasks), explicit dependencies, capability identifiers and approval defaults.
- `automation/specialist_catalog.py` contains 100 bounded task-routing profiles (25 each in research, coding, testing and reporting). `SpecialistIntentPlanner` maps clear intent to catalog capabilities and preserves family-level fallback when ambiguous.
- `automation/local_worker_runtime.py` composes the durable task runtime, specialist handlers, activation registry, supervised worker and consent-gated learning maintenance. It creates no background execution cycle automatically.
- `integrated_terminal.py` exposes `/brain plan GOAL` and `/brain status PLAN_ID`. Plans are persisted; approval-required execution remains a separate supervised dashboard action.

The corresponding mainline test files include `tests/test_planner.py`, `tests/test_brain_runtime.py`, `tests/test_local_brain_application_runtime.py`, `tests/test_yuki_application_runtime.py`, and `tests/test_specialist_catalog.py`. Source presence and test presence were inspected; this connector-only session did not execute them.

### Brain integration gap — do not confuse a plan with completed execution

Normal persistent conversation turns currently use `AgentExecutionLoop` with an empty `GuardedToolRuntime` allowlist and `_DenyAllApplicationTools`. This is an intentional no-implicit-tool-execution boundary. The durable Brain planner is available through the explicit terminal Brain command, but ordinary chat does not yet perform a conversational, user-confirmed handoff into Brain planning. The supervised dashboard remains the separate execution/approval surface.

The next Brain milestone is therefore not to duplicate planner/catalog/runtime files. It is to design and test an explicit conversational Brain handoff:
1. detect a request that genuinely needs multi-step work without treating every chat message as a task;
2. show the bounded plan, dependencies, specialist assignments, data scope and side effects;
3. require the owner's explicit approval for the exact plan digest and execution scope;
4. submit idempotently to the existing durable coordinator;
5. keep specialist execution behind the existing activation, lease, capability and per-action approval checks;
6. return evidence-backed task status and results into the same owner-scoped conversation;
7. preserve cancellation, owner switch/logout, erasure, timeout and restart recovery behavior.

No model-generated plan may directly grant a capability or mark its own tasks approved. Keep planning, approval, execution and verification as separate states. Add deterministic tests for chat-to-Brain handoff, duplicate request/retry, approval mismatch, owner isolation, cancellation, restart recovery and result provenance before wiring the handoff into the interactive runtime.

### Existing Brain PR reconciliation

- PR #1499 (specialist intent routing) is based on PR #1492's branch, not main. Its `SpecialistIntentPlanner`, conservative intent rules and associated tests are already present on main in `automation/specialist_catalog.py` and `core/local_brain_application_runtime.py`. Do not merge the stacked historical branch.
- PR #1492 (100 specialist profiles) is likewise already represented on main. The profiles are bounded catalog entries, not 100 independent always-running agents.
- PR #1491 (local Brain application runtime) and #1480 (dedicated Brain runtime service) target older architecture branches. Their core composition and tests are already on main; compare only any unique test or lifecycle behavior before considering closure.
- PR #1475 adds Brain commands to `main.py`; its historical patch duplicates the current terminal Brain commands. Keep `main.py` as a lightweight dispatcher and retain Brain command handling in `integrated_terminal.py`.
- PR #1498's shared application runtime is a broad historical integration branch. The current `core/yuki_application_runtime.py` already composes Brain and durable chat; do not merge the stale branch wholesale.

These PRs remain open until their unique residuals and repository policy are reviewed. No PR was created, merged, closed or retargeted in this checkpoint.

### CI and source-change boundary

The latest observed push workflow response for main commit `1c4cfedfc04661df5c4164539cf2363105b35a71` contained 17 queued/pending runs and no completed result. Combined commit status had no entries. No tests were executed locally. No application source was changed in this checkpoint.

### Conversational Brain handoff — exact approval boundary

The detailed runtime path confirms that the handoff must be a separate application command/service, not a model-exposed tool:

- `YukiApplicationRuntime` constructs `GuardedToolRuntime({}, _DenyAllApplicationTools())`; normal chat's `AgentExecutionLoop` receives `tools=[]`.
- `ConversationService.reply()` validates owner, conversation version, idempotent request replay and generation lease, then retrieves consented memory and runs the model. It persists the answer; it has no Brain dispatch hook.
- `BrainRuntime.create_plan()` validates a bounded DAG, calls coordinator `submit()`, then `advance()`. If the caller omits an idempotency key, it generates a random key; a conversational adapter must supply a stable request-derived key to make retries safe.
- `SpecialistAgentCoordinator.advance()` persists dependency-ready task records. Each step inherits its `requires_approval` value from the plan; therefore the adapter must not assume every planned task is approval-gated.
- `WorkflowRunStore.transition(..., to_state="running")` rejects tasks requiring approval unless an owner approval is recorded with matching request digest, owner, timestamp and approval-session hash. `TaskRuntime` also revalidates the approval session and delegates the final approval-execution decision to the host at the worker boundary.

Required bridge contract before implementation:
1. Only an explicit owner action in the conversation UI/terminal may request Brain planning; model text alone is never a dispatch instruction.
2. Bind a stable idempotency key to owner ID, conversation ID and request ID. Reuse it only for an identical plan digest; changed plans must conflict rather than silently reuse.
3. Treat all conversationally generated specialist subtasks as approval-required, including apparently read-only steps, until a separately reviewed policy can classify narrowly safe operations.
4. Show the canonical plan, task descriptions, specialist assignments, capability/permission requirements, data scope and side effects before approval.
5. Bind approval to the immutable plan/request digest and authenticated owner/session. Approval of one plan must not authorize a modified plan or another owner.
6. Keep plan persistence, task approval, worker execution and result verification separate. No model tool-call, plan text or benchmark result may mint an approval.
7. Persist the handoff/request mapping so process restart and duplicate chat retries replay the existing plan and status rather than create another plan.
8. On owner logout, session revocation, cancellation or erasure, stop new dispatch and use existing task/plan cancellation and erasure fences; do not replay side effects after worker interruption.

### Additional legacy Brain branch sweep

Compared seven historical Brain branches against current `main`:
- `integration/100-specialist-local-brain`: 13 ahead / 2,156 behind; its specialist catalog and terminal composition are already represented on main.
- `brain/consent-gated-memory-conversation-integration`: 5 ahead / 2,162 behind; only conversation/memory consent composition and tests differ, and current main already contains later lifecycle/consent integration. No direct merge.
- `brain/idempotent-plan-submission`: 107 ahead / 2,162 behind; Brain runtime, application composition, idempotent planning and tests are already on main.
- `brain/api-memory-consent-integration`: 78 ahead / 2,162 behind; stale API/runtime composition and old Brain/memory implementations, not a mainline merge candidate.
- `brain/owner-memory-context-backend`: 68 ahead / 2,162 behind; old owner-memory and conversation composition, superseded by current mainline implementation.
- `integration/local-brain-approved-specialists`: 591 ahead / 2,162 behind; a very broad historical branch containing specialist activation, manifests, hosted runtime, tool audit, provider health, worker supervision, sandbox evidence and knowledge repository changes. These are not safe to merge as a single unit.
- `integration/canonical-launcher-with-hosted-brain`: 611 ahead / 2,162 behind; another broad divergent branch with overlapping launcher/runtime and specialist changes. It includes optional compute backends and an intelligence roadmap, but must be reviewed file-by-file against the current mainline contracts.

These comparisons are branch-level evidence, not proof that every historical commit has been audited. No branches were merged, deleted or rewritten. No PR was created, merged, closed or retargeted.

### Phase 108 legacy conversation-to-agent bridge audit — 28 December 2026

Inspected PR #417 and branch `phase/108-conversation-agent-bridge`, including `core/conversation_agent_bridge.py`, its integration tests and Phase 108 design note.

Useful behavior worth preserving:
- Explicit agent-task submission; ordinary conversation does not become implicit tool execution.
- Trusted caller-supplied actor and workspace scope.
- Stable request ID reused as the plan idempotency key.
- Durable conversation turn and completed-request replay.
- User-visible plan summary including approval requirements.
- Tests for durable plan creation, replay, unauthorized actor and worker blocking before approval.

Historical CI at PR head `45c5301d91c3c2ec7f8950eed2924c47c0ab4a39` had 17 completed successful jobs. This validates only that historical branch's own tree, not current main.

Current comparison: branch is 712 commits ahead / 3,069 behind main, targets `phase/107-agent-execution-service`, and introduces a parallel legacy `ConversationRuntime`, `ConversationStore`, `AgentExecutionService` and `ModelAgentPlanner`. The bridge file is absent on main. Do not merge the branch or its old service graph wholesale.

Current-main port requirements:
1. Use an explicit owner action; no model text may dispatch tasks.
2. Bind request ID/idempotency to authenticated owner + conversation + request, and reject digest mismatch.
3. Persist a handoff intent/outbox to reconcile the separate conversation and Brain/task stores after a crash.
4. Default every generated subtask to approval-required until an independently reviewed safe-read policy exists.
5. Bind approval to immutable plan digest, authenticated owner and live session.
6. Reuse current `YukiApplicationRuntime`, `BrainRuntime`, specialist coordinator, worker lifecycle and erasure fences.
7. Preserve cancellation, logout, owner erasure, result provenance and verification.

Commented on existing PR #417 with the comparison and port recommendation: https://github.com/trivenico/Yuki/pull/417#issuecomment-8138207122. PR remains open; no branch mutation or merge.

Latest main commit at the start of this checkpoint was `4c7b5daabf11debc8c5782e54f930e0a81e8cd99`. Its 17 push workflow runs were queued and combined status had no entries. No current-main source tests were executed in this session.

## Memory-consent snapshot race — deeper source audit, 28 December 2026

Rechecked current-main `core/conversation_service.py`, `core/owner_memory_service.py`, `companion/memory.py`, `tests/test_conversation_service.py`, and issue #339.

Confirmed ordering in `ConversationService._reply_unleased()`:
1. `memory_for_owner(owner_id)` returns the owner-scoped lazy adapter.
2. `build_memory_context_system_text(memory, user_text)` calls `context_entries()` and materializes the prompt snapshot.
3. The user turn is persisted.
4. Only later does the service enter `memory.context_guard()` around model execution.

The guard in `OwnerMemoryService.context_for_owner()` serializes the later model call against consent updates and owner erasure, but it cannot retroactively validate the earlier snapshot. If consent is revoked/erased and then re-enabled between steps 2 and 4, the guard sees the new enabled state while the prompt still contains the old pre-erasure memory snapshot. This is a genuine stale-snapshot authorization gap, not merely a missing post-read consent check.

Important design constraint: do not solve this by naively calling `context_entries()` again from inside the existing `context_guard()`. Both paths acquire the same per-owner lifecycle file lock, and nested cross-process lock acquisition is not a safe assumption. Also do not hold the SQLite `OwnerErasureFence.owner_read_guard()` write transaction across model/network inference.

Required safe correction:
- Introduce an owner-memory turn-snapshot API that acquires the per-owner lifecycle lock once, checks the erasure fence and consent, retrieves a bounded snapshot, and returns an opaque snapshot generation/digest with it.
- Revalidate that generation under the same owner lifecycle boundary immediately before dispatch. A revoke/erase/re-enable must invalidate the snapshot; on mismatch, discard the memory context and either continue without memory or rebuild a fresh snapshot under the proper boundary.
- Avoid nested acquisition of the same lifecycle lock and avoid holding the SQLite erasure transaction across remote model inference. Keep any authorization transaction short and separate from the long-running provider call.
- Preserve current prompt-size rejection before user-turn persistence, replay behavior, owner isolation, and fail-closed behavior when lifecycle support is absent.

Required deterministic regression:
1. Save a uniquely identifiable memory entry and enable consent.
2. Pause after retrieval has produced the old prompt snapshot but before the model-dispatch authorization boundary.
3. Revoke consent and erase memory, then re-enable consent.
4. Resume the request and assert the erased marker is absent from the provider's system prompt.
5. Add companion cases for revoke-only, erase without re-enable, concurrent owner isolation, and a failure while reading the generation/erasure fence.

No source patch was made in this checkpoint: a safe fix requires a deliberate snapshot API and lifecycle refactor rather than a second retrieval nested under the current locks. No local test runner or checkout is available through the connected repository interface, so source changes should be gated on deterministic tests and exact-head CI. Issue #339 remains open.

### Memory snapshot lock mechanics — follow-up design clarification

The lock implementation confirms why a naive nested read is unsafe:
- `file_lock(path)` takes a process-local non-reentrant lock keyed by the sibling `.lock` file, then takes an OS-level exclusive file lock.
- The lazy owner adapter's `context_entries()` acquires `file_lock(namespace / ".lifecycle")` and then the owner erasure read guard.
- Its `context_guard()` acquires that same lifecycle lock and erasure read guard, and is currently acquired only after the prompt snapshot has already been materialized.

Therefore the safe refactor must provide one outer turn-scoped context manager that owns the lifecycle lock and erasure read guard, and a distinct internal retrieval primitive that explicitly assumes those guards are already held. The latter must not reacquire either lock. Conversation orchestration must enter the turn scope before retrieval, calculate and validate the exact prompt budget before persisting the user turn, and retain the scope through model dispatch/completion. This preserves the existing linearization policy (an already-authorized in-flight turn may finish; revocation waits) without a stale snapshot gap.

Do not implement the shortcut of moving the existing `context_entries()` call inside `context_guard()`: its nested `file_lock` would block on the same process-local non-reentrant lock. Do not replace the file lock with a long-lived SQLite write transaction around inference.

Additional acceptance tests should assert lock acquisition count/order (exactly one lifecycle lock per turn), that retrieval and prompt-budget rejection occur before the user message is persisted, that revocation blocks until a model call already inside the turn scope finishes, and that a turn starting after revocation/erasure observes no memory. Include lock/read/fence exceptions and verify fail-closed behavior.


## Conversation-to-Brain owner binding — follow-up source trace, 28 December 2026

A deeper composition trace of current-main `core/yuki_application_runtime.py`, `core/local_brain_application_runtime.py`, `automation/local_worker_runtime.py`, `core/brain_runtime.py`, `core/conversation_application_runtime.py` and `core/local_owner_identity.py` found a concrete owner-identity integration gap.

- `build_yuki_application_runtime()` creates/loads the local conversation owner ID, but does not pass it into the Brain runtime factory.
- `build_local_brain_application_runtime()` does not currently expose an `owner_actor_id` argument and calls `build_local_worker_runtime()` without one.
- `build_local_worker_runtime()` therefore uses its `LOCAL_OPERATOR_ACTOR` default. Its API explicitly documents `owner_actor_id` and `approval_session_id` as trusted host inputs that must never come from prompts, request bodies or workspace configuration.
- `BrainRuntime` captures `workers.operator_actor_id`, whereas persistent chat scopes `ConversationService` by the local owner ID. A future handoff cannot safely assume those identities are equivalent.
- The worker runtime also creates/accepts a distinct approval-session credential and validates it at the execution boundary. Owner identity is not an approval session and must never be substituted for one.

This makes the next integration sequence more precise:

1. Thread trusted owner identity from the local identity provider through `build_yuki_application_runtime()` → `build_local_brain_application_runtime()` → `build_local_worker_runtime()`. Preserve compatibility for standalone CLI/runtime callers, but make the combined Yuki application path explicit and validated.
2. Define the real approval-session lifecycle for the local interface. Approval must be a deliberate user action in an authenticated/live session; session end/revocation must invalidate approvals and prevent subsequent execution. Do not treat local owner-file possession, model output or a request parameter as approval.
3. Add a durable handoff-intent/outbox that binds owner + conversation + request ID + immutable goal/plan digest. Reconcile crashes between conversation persistence and the Brain/task stores; same request and same digest replay, changed digest conflicts.
4. Force `requires_approval=True` for every subtask created from a conversational handoff. Keep planning, task approval, worker execution, cancellation and result verification separate.
5. Add deterministic tests for composition owner propagation, cross-owner denial, session expiry/revocation, approval digest mismatch, duplicate request replay, modified-request conflict, crash recovery at each persistence boundary, cancellation and result provenance.

The legacy Phase 108 bridge is not a safe shortcut: it uses a separate legacy conversation store/runtime and old agent service graph. Its useful explicit-handoff behavior remains a reference only. PR #417 received this additional owner-binding finding in comment 8138418013; it remains unmerged and unmodified.

No source code was changed and no tests were executed in this checkpoint. This is a source-level architecture/security finding; implementation must land with the deterministic tests above and exact-head CI evidence.
