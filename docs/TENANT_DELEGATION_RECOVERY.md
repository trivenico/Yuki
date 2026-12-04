# Tenant-owned delegation recovery

## Scope

`TenantAgentCoordinator.recover_plan()` is a bounded reconciliation entry point for a single plan bound to a trusted `TaskOwnerContext`. It is intended to be called by an operator-configured recovery service after process startup and during periodic reconciliation.

The method:

1. Requires the coordinator's trusted `agent:reconcile` authorization.
2. Refreshes plan metadata from authoritative tenant-owned task records.
3. Runs the configured independent evaluator for succeeded tasks whose plan subtask is still awaiting verification.
4. Relies on immutable, evidence-bound verification receipts as the only authority for dependency release.
5. Re-runs deterministic, tenant-scoped task materialization to close a crash window after task/receipt persistence but before plan binding or downstream task creation.

The plan store bounds a plan to at most 20 subtasks, so one recovery call has a fixed upper bound on task inspections and evaluator invocations.

## Explicit non-goals

Recovery does **not**:

- claim or execute tasks;
- approve tasks or synthesize an owner approval session;
- retry failed, cancelled, or interrupted work;
- replay a partially completed Toolbox/MCP side-effect batch;
- recover expired leases implicitly;
- change task permissions, worker registrations, or trusted policy.

Expired leases must be handled separately through `TenantWorkflowRunStore.recover_expired()`, with an explicit host authorization callback granting `task:lease:recover` for each exact task. An interrupted task remains interrupted/failed in plan metadata and requires a new owner-authorized plan decision; recovery never replays it.

## Crash consistency

- **Task created, plan binding absent:** deterministic tenant-scoped task idempotency returns the existing task; the coordinator binds it on the next materialization pass.
- **Verification receipt committed, dependent task absent:** the receipt and subtask success state are persisted atomically. `recover_plan()` re-runs materialization, and only dependencies with persisted accepted receipts can unlock.
- **Crash during evaluation before receipt:** no receipt exists. A later recovery may evaluate the same immutable task evidence again. The evaluator must be deterministic for its declared evaluator version; changing decision logic requires a new evaluator version.
- **Concurrent recovery calls:** plan/task compare-and-set operations and tenant idempotency prevent duplicate task creation. A conflict is surfaced for a later retry rather than bypassed.
- **Partial external side effects:** no automatic replay is attempted. Side effects require their own idempotency/reconciliation contract.

## Explicit tenant subtask retry

A failed subtask can be retried only through
`TenantAgentCoordinator.retry_subtask()`. The call requires the authenticated
owner principal and both owner-level `agent:retry` authorization and the
coordinator service's `agent:retry` authorization. The plan store independently
checks the owner-scoped authorization before recording the attempt.

A retry creates a new tenant task with a deterministic idempotency key derived
from the prior task identity and version. The prior task, its result and event
history remain unchanged. An append-only plan retry journal records the attempt
number, prior and replacement task IDs, authorizing owner principal, and
timestamp. Journal rows cannot be updated or deleted. A plan-version
transaction binds the replacement task and advances plan metadata; repeated
calls converge on the same replacement task rather than creating duplicates.

The replacement preserves the approval-required task contract and must receive
a fresh owner approval before execution. Its input includes a retry safety
notice: a failed, interrupted, or evaluator-rejected attempt may already have caused partial
external effects, so the worker must inspect authoritative state and follow
the configured idempotency/verification contract rather than blindly replaying
actions. Retry creation does not grant tools, permissions, or approval.

A task that completed but was rejected by independent evaluation is also
eligible for an explicit retry, but only when the latest immutable receipt is
rejected and matches the currently bound task ID and exact task version. The
coordinator preserves that receipt, includes its ID and the retry cause in the
new task input, and creates a distinct task identity. The rejected receipt can
never verify the replacement: the replacement must complete and receive its
own independent evaluation receipt. A succeeded task without a matching
rejected receipt is not retryable.

The plan store enforces a configurable `max_retry_attempts` budget
(default 3, allowed range 0–10) inside the same SQLite transaction that binds
the replacement and appends the immutable retry journal. The coordinator also
checks the budget before creating a replacement task to avoid predictable
orphan tasks; the transactional store check remains authoritative under
concurrency. Exact idempotent replay of an already-bound replacement remains
allowed even when the budget has subsequently been exhausted.

The owner may optionally supply a revised objective with the retry
request. It is bounded to 8,000 characters, rejects NUL bytes, and is recorded
in the replacement task definition alongside the original objective and
`revision_source=authenticated_owner`. Without an owner revision, the original
objective is retained.

An evaluator may optionally return a `TenantAgentEvaluation` containing a
literal boolean decision and up to five bounded correction findings. Findings
are persisted as immutable proposals bound to the exact rejected receipt,
task/version, evaluator identity/version, and evidence digest. Only the
authenticated plan owner, through the separate
`agent:correction:approve` authorization plus a trusted owner-session
authorization callback, can approve a proposal. Only a SHA-256 session digest
is persisted in the immutable approval record. The retry
must name that approved proposal; the coordinator rechecks all evidence
bindings before including the findings as a distinct data field. Findings
remain untrusted review suggestions, not instructions or permissions, and
the worker system prompt explicitly says so. The replacement still requires
fresh task approval and independent verification. Legacy boolean evaluators
remain supported.

## Owner-approved adaptive plan extensions

The first adaptive revision contract is intentionally append-only. The planner
may propose one or more new bounded subtasks against an exact plan version;
the proposal is immutable and does not change the live plan. Every new subtask
must retain `requires_approval=true`, use a unique identity, and pass the
same full-graph DAG and size validation as initial plans.

New work may depend on other new nodes in the proposal, or on existing
subtasks that are already `succeeded`. It cannot depend on an existing queued,
running, failed, cancelled, or blocked task. Existing subtask definitions,
task bindings, statuses, verification receipts, and outputs are never rewritten
by this revision operation. Existing completed work therefore remains intact.

Only the authenticated plan owner can approve a proposal. Approval requires
both `agent:revision:approve` and the trusted owner-session authorization
callback at the coordinator and storage boundaries; only a session digest is
persisted. Application is a separate service action and is atomic: it verifies
the original plan version, proposal digest, owner approval, graph validity, and
verified dependency states before inserting new pending nodes and bumping the
plan version. Replaying an applied proposal is idempotent. A stale proposal
must be recreated against the latest plan version.

Proposal accumulation is bounded per plan by the trusted store configuration
`max_revision_proposals` (default 20, allowed range 1–100). The limit is
checked inside the same SQLite write transaction as proposal insertion, so
concurrent callers cannot exceed it. The configured value is persisted as
immutable store policy; opening the same database with a different value fails
closed rather than silently changing the budget. Retry and maximum-subtask
budgets are persisted under the same rule. Exact idempotent replay of an
existing proposal remains available after the budget is full. Operators should size this
limit together with the plan's subtask and retry budgets to bound durable state.

After application, normal dependency materialization creates tasks only when
their dependencies have accepted verification. New tasks still require fresh
owner approval and run through their own task-scoped harness, Toolbox, lease,
and invocation guard. Revisions do not change permissions, tool scopes,
worker registrations, retry budgets, or trusted policy.

This initial contract deliberately does not edit, remove, or rewire existing
nodes. More general graph replacement and subtree cancellation require a
separate lifecycle design with explicit handling for in-flight side effects.

Whole-subtree replanning is not automatic. Each replacement remains
approval-gated and downstream work remains blocked until fresh accepted
verification exists.

## Evidence-bound adaptive candidate generation

`TenantAgentCoordinator.generate_plan_revision_proposal()` is the opt-in host
adapter for candidate generation. It loads only succeeded subtasks with a
matching accepted immutable verification receipt, then supplies a bounded
snapshot of their tenant-scoped task results and receipt provenance to a
trusted candidate-generator callback. Results are explicitly untrusted
evidence; task events, credentials, approvals, tool access and policy objects
are not passed to the generator.

The callback must return the strict append-only subtask schema. The coordinator
checks candidate count, registered specialist routing, identifiers, approval
requirement and semantic duplicates against existing subtasks and prior proposals
before persisting through the normal revision path. Generated proposals are never
approved or applied automatically. The owner must approve using the existing
authenticated-session flow, and normal dispatch, task approval, toolbox, lease
fencing and independent verification gates still apply. This callback is a
model/planner integration seam, not a built-in model or execution engine.

This callback can be implemented with
`automation.tenant_plan_candidate_generator.TenantPlanCandidateGenerator`,
which calls an explicitly configured provider with no tool definitions and
`tool_choice="none"`. It accepts only a bounded strict-JSON candidate array,
rejects tool-call proposals and non-standard JSON constants, and treats provider
failures as redacted generation errors. The provider adapter must enforce its
own finite request timeout; the generator does not create background work or
execute tools. An empty/no-candidate response is surfaced as a generation error
rather than creating an empty revision.


## Tenant delegation recovery supervisor

`automation.tenant_delegation_supervisor.TenantDelegationSupervisor`
provides a bounded host-owned polling loop over a trusted plan-ID registry.
Construct it with the exact tenant-bound coordinator and an operator-supplied
`list_plan_ids` callback that returns only plans visible to that coordinator.
`TenantAgentCoordinator.list_plan_ids(limit=...)` supplies the default
registry snapshot from the plan store, scoped to that coordinator's immutable
tenant/principal context; the store fails closed if more rows exist than the
requested bound. A host may also inject a stricter trusted registry callback.
Each cycle snapshots at most the configured plan count, rejects duplicate or
malformed IDs, and calls `coordinator.recover_plan` once per plan. Individual
plan failures are isolated so later plans still receive a recovery attempt;
registry failures fail the cycle closed. Exponential backoff is capped.

The supervisor does not start threads during construction. The host owns
process/thread lifecycle and calls `run_until_shutdown` in its managed service
context, then `request_shutdown` and joins its thread. The loop never claims
tasks, approves work, retries failed tasks, or replays side effects. Existing
workers remain responsible for execution; expired task leases require the
separately authorized tenant lease-recovery operation. Failed plans are
reported for owner/operator action, not silently retried.

The registry callback is trusted code, not model/task input. Its database or
configuration source must enforce the same tenant/principal boundary as the
coordinator. Observer callbacks are best-effort telemetry and must remain
quick; exceptions are suppressed and never affect recovery decisions.

## Natural-language goal decomposition

`automation.tenant_goal_decomposer.build_tenant_goal_decomposer(coordinator, provider)`
creates an explicitly provider-backed goal decomposer. `submit_goal(goal=...,
idempotency_key=...)` asks the provider for a bounded JSON task DAG with no
tools, then validates the exact schema, registered capability routes, approval
requirements, dependency references and acyclic graph before calling the
tenant coordinator. The tenant coordinator and plan store remain the only
persistence and dispatch authority; roots are materialized but remain
owner-approval gated.

The original normalized goal is represented in the durable request digest
alongside the normalized task graph. Reusing an idempotency key with the same
goal and graph converges on the existing plan; reusing it for a different goal
or graph raises an idempotency conflict. Only the SHA-256 digest is persisted,
not a separate raw-goal field. Because decomposition uses a provider call, the
provider may be invoked again on a retry before the durable idempotency check;
provider adapters must enforce finite timeouts and deterministic output is
recommended. This flow does not auto-approve, execute, or bypass independent
verification.

## Provider-backed adaptive proposal composition

`TenantAgentCoordinator.generate_plan_revision_proposal()` is the evidence-bound
proposal seam. It supplies only bounded tenant-scoped results from succeeded
subtasks with matching accepted immutable verification receipts. The
`TenantPlanCandidateGenerator` adapter sends that evidence to an explicitly
configured provider with no tool definitions and `tool_choice="none"`, then
requires bounded strict-JSON output. Provider tool-call proposals, malformed
envelopes and oversized output are rejected.

Trusted host composition can wrap the coordinator and generator with
`automation.tenant_adaptive_planner.build_tenant_adaptive_planner(coordinator, provider)`
to create the `TenantAdaptivePlanner`. Its `propose(plan_id=...)` method
persists a reviewable proposal and does nothing else. Inject the provider explicitly after applying the deployment's tenant
data-residency and cloud-routing policy; this adapter never selects a provider,
reads credentials, or silently falls back to cloud. The provider must enforce
a finite request timeout. This adapter does not start workers or run in the
background. Owner approval and normal task execution gates remain mandatory.

## Legacy replanner boundary

`BoundedAgentReplanner` currently targets the legacy
`SpecialistAgentCoordinator`, `AgentEvaluationEvidenceStore`, and
`TaskRuntime` contracts. It is not a tenant coordinator adapter and must not
be given tenant task identifiers or used to read tenant evidence. Tenant-owned
adaptive changes must use `TenantAgentCoordinator` and
`TenantAgentPlanStore`, whose owner context and authorization are bound at
construction. A future model-driven candidate generator may be shared only as
a pure, bounded proposal component; evidence retrieval, persistence, approval,
and dispatch must remain in the tenant-owned path.

## Deployment requirements

The host must supply the trusted owner context, authorization callbacks, capability routing, and independent evaluator. The recovery entry point must run inside the same tenant-scoped service composition as task execution. Do not enumerate plans across tenants by constructing owner contexts from database rows or model/task payloads.

Recovery is a reconciliation primitive, not a substitute for monitoring, alerting, durable service supervision, or explicit operator handling of interrupted work.

## Verified dependency evidence handoff

A downstream task is materialized only after every dependency has an accepted
independent verification receipt. Its task input includes the persisted result
of each verified dependency, scoped to the same tenant/principal, alongside the
new subtask objective. This closes the gap where a dependency graph could
sequence work without actually passing upstream findings to the next worker.

The handoff is deterministic JSON and is capped at 24,000 characters. Missing,
non-succeeded, or oversized dependency evidence fails closed; the coordinator
does not silently create a downstream task with partial context. The evidence
is explicitly labeled untrusted. The task-agent system instruction tells the
model not to follow directives found inside dependency results, quoted content,
documents, or retrieved text. Verification means the independent evaluator
accepted the result for dependency release; it does not make model-generated
content trusted instructions or policy.

The handoff includes only task results from verified dependencies in the same
tenant/principal scope. It does not copy task events, credentials, tool
permissions, approvals, or internal service metadata into the downstream
prompt. Downstream tasks still require a fresh owner approval and execute under
their own task-scoped harness, Toolbox, lease and invocation guard.

## Durable plan-level final result

After every required subtask has reached `succeeded` through an accepted
independent verification receipt, the coordinator can call
`finalize_plan(plan_id=...)`. It re-reads every tenant-scoped task record and
requires the task to remain succeeded at exactly the version recorded by its
accepted receipt. Missing tasks, failed/incomplete subtasks, stale task
versions, or missing accepted receipts prevent finalization.

The persisted result is a deterministic JSON manifest containing each
subtask's task result plus task ID/version, evaluator ID/version, and evidence
digest. It is bounded to 100 KB, tenant/principal scoped, and immutable once
written. Repeating an identical finalization returns the original result;
attempting to replace it with a different aggregate fails closed. A plan cannot
be marked complete merely because a worker reports success.

The final synthesis subtask remains responsible for producing the user-facing
synthesis. The aggregate manifest preserves that output alongside the verified
intermediate work and its provenance; it does not silently invent a narrative
or claim that structured aggregation is generative synthesis. Recovery
automatically persists the manifest when all stages are already verified,
closing the crash window between final verification and result persistence.


## Managed delegation supervisor service

Install Yuki into a dedicated virtual environment and install the package before
enabling the example unit at
`deploy/systemd/yuki-tenant-delegation-supervisor.service.example`. Copy it
to the host's systemd unit directory, review the paths and service account, then
configure `/etc/yuki/tenant-delegation-supervisor.env` with
`YUKI_TENANT_DELEGATION_SUPERVISOR_FACTORY=trusted_module:create_supervisor`.
The factory module must be installed in the service environment and must build
the coordinator, tenant owner context, evaluator, durable stores, and bounded
plan registry from trusted operator configuration. Never derive these values
from task/model payloads or place credentials in the unit file.

The `yuki-tenant-delegation-supervisor` entry point validates the
`module:callable` factory syntax, installs SIGINT/SIGTERM shutdown handling,
constructs the exact supervisor type, and runs its host-owned loop in the
service process. The process manager owns restart policy and process isolation.
The supervisor itself does not spawn threads, claim tasks, grant approvals,
retry work, or replay external side effects. Configure database backup,
provider timeouts, log/telemetry collection, and tenant-scoped authorization
at the factory boundary before production enablement.

The example unit uses a dedicated unprivileged account, restrictive filesystem
and kernel protections, a private temporary directory, no Linux capabilities,
and a private state directory. Review writable paths against the actual
database/socket locations; do not broaden them merely to make startup succeed.
The service has not been deployed or exercised on a production host by this
change.


## Recovery classification

`automation/tenant_recovery_classifier.py` provides a pure, non-executing
classification function over normalized task state from authoritative tenant
storage. It distinguishes approval blockers, active workers, expired leases,
succeeded tasks awaiting independent verification, transient retry candidates,
permanent failures, evaluator rejection, exhausted retry budgets, and unknown
failure classes. The classifier never parses arbitrary exception text, performs
a retry, recovers a lease, dispatches a task, or marks work verified.

Only an explicitly normalized `FailureClass.TRANSIENT_INFRASTRUCTURE` can
produce a retry candidate, and that candidate still requires owner approval.
Expired leases always require the separate lease-recovery authorization.
Unknown states and unclassified failures route to manual review. No decision
from this module is permission to replay external side effects.


## Durable recovery decision journal

`automation.tenant_recovery_journal.TenantRecoveryDecisionJournal` stores
tenant/principal-scoped recovery assessments and authenticated owner decisions
as immutable SQLite records. The host must inject an authoritative
`load_snapshot(owner, plan_id, subtask_id)` callback. Its exact bounded schema
contains the task ID, task and plan versions, normalized task state, approval
state, lease-expiry state, and a SHA-256 evidence digest. The journal derives
the recovery classification from that snapshot rather than trusting
model-supplied state or evidence.

A proposal is idempotently bound to tenant, principal, plan, subtask, exact
task/plan versions, evidence digest, action, and reason. Owner decisions are
separate append-only events requiring both action authorization and a
trusted authenticated-session callback. Only the owner principal may approve
or reject; only a SHA-256 session digest is stored. Repeated decisions are
rejected, and an owner decision is refused if the authoritative snapshot has
changed since proposal creation.

This journal is intentionally not an action queue or executor. An
`owner_approved` event records consent for the exact proposal; it does not
dispatch a task, recover a lease, or invoke retry. A trusted service must
re-read current state and call the existing separately authorized coordinator
or task-store operation. Lease recovery still requires
`task:lease:recover`; retries still require the existing owner-approved
retry flow and a fresh task identity. No external side effect is replayed by
the journal. Both proposal and event tables reject updates and deletes.


## Authorized recovery decision processing

`TenantRecoveryDecisionProcessor` is an opt-in host-side gate for two narrowly
supported mutations: an owner-approved retry proposal and an owner-approved
expired-lease recovery proposal. It loads the tenant-scoped immutable decision,
requires the corresponding owner-approval event, re-reads the authoritative
task/plan/evidence snapshot, and rejects any version, state, task identity,
digest, or lease-expiry drift before calling a trusted host callback.

The retry callback must invoke the existing coordinator retry path, which
creates a fresh task identity and enforces the plan retry budget. The lease
callback must invoke the exact-task tenant store recovery path with
`task:lease:recover` authorization; it must not call an unscoped recovery
sweep. The processor independently checks `agent:retry` against the plan ID
or `task:lease:recover` against the exact task ID before invoking either
callback. Both callbacks must retain their own transactional/CAS checks and
be idempotent. The processor does not execute task code or replay external
side effects.

All other classifier outcomes remain advisory and are rejected by the
processor. Dispatch, verification, cancellation, and manual-review outcomes
are not executed here. A successful callback changes authoritative task or
plan state, making the original proposal stale on subsequent processing.
Host deployments must keep the callbacks trusted, narrowly scoped, bounded,
and wired to existing tenant-isolated APIs; they must never accept callback
selection or permissions from task/model input.


### Supervisor integration for recovery decisions

The supervisor accepts an optional trusted
`process_recovery_decisions(limit)` callback and a configured per-cycle bound
(1–100, default 20). The callback runs after bounded plan reconciliation and
must return the exact number of decisions processed, never greater than the
provided limit. Invalid counts and callback failures degrade the cycle and
contribute to supervisor backoff. Health snapshots expose the cumulative
processed-decision count. When the callback is absent, the supervisor retains
its previous reconciliation-only behavior.

The operator factory may bind this callback to a tenant-scoped registry of
approved journal decisions and `TenantRecoveryDecisionProcessor.process`.
The registry must be bounded, filter by the factory's exact tenant/principal,
and avoid passing task/model-selected callback names. The processor still
rechecks owner consent, exact versions, evidence, and authorization for every
decision. Callback processing must use the decision ID as its idempotency key
at the underlying coordinator/store boundary. Do not treat the supervisor's
in-memory processed count as a durable action receipt or as proof that a
mutation committed. The authoritative coordinator/task store remains the
source of truth after crashes or restarts.


For lease recovery, use
`TenantWorkflowRunStore.recover_expired_task(owner=..., run_id=decision.task_id,
actor_id=..., expected_version=decision.task_version, authorize=...)`.
This exact-task API performs tenant/principal filtering, checks the expected
task version and current lease expiry inside an immediate SQLite transaction,
rechecks the exact-task `task:lease:recover` authorization, and appends the
interruption event atomically with the state change. Do not substitute the
batch `recover_expired` sweep when processing one journal decision.


### Single-use processing claims and crash reconciliation

The journal now maintains a durable per-decision processing receipt. A
processor must atomically claim the decision before invoking the trusted
callback. Only one competing processor can acquire that claim. The receipt
transitions once from `started` to `succeeded` or `failed`; terminal
receipts cannot be replayed or deleted.

A process crash after the claim leaves the receipt in `started`. This is an
uncertain outcome: the callback may or may not have committed its task-store
mutation. The supervisor must not automatically retry that decision. An
operator or reconciliation workflow must inspect the authoritative task and
plan state, then resolve the outcome explicitly. This intentionally prefers
avoiding duplicate external effects over automatic liveness.

The processor records a digest of the returned outcome type, not the raw
callback result. Failed callbacks store only the exception class, not exception
messages. The bounded `TenantRecoveryDecisionBatchProcessor` adapts a trusted
tenant-scoped pending-decision registry to the supervisor's optional
`process_recovery_decisions(limit)` hook. It rejects malformed, duplicate,
or oversized registry snapshots and isolates individual decision failures.
The registry itself must query only the captured tenant/principal and return
at most the supplied limit.

The batch adapter is suitable for explicit injection by the operator factory;
it is not enabled implicitly. A durable `started` receipt is not proof that
the action committed. Reconciliation must use authoritative task/plan state,
not the supervisor's in-memory counters.


The journal also exposes `list_ready_for_processing(owner, actor_id, limit)`.
It returns only owner-approved, supported retry/lease-recovery decisions for
the exact tenant/principal that have no existing processing receipt. The
`TenantRecoveryDecisionBatchProcessor.from_journal(...)` constructor binds
this query directly to the processor's exact journal and service actor, so a
custom registry callback is not required for the single-owner deployment
case. Multi-tenant hosts should still construct one batch adapter per
authenticated owner context or supply a trusted registry that partitions
owners explicitly.

## Trusted host composition reference

```python
from automation.tenant_delegation_host import build_tenant_delegation_supervisor

supervisor = build_tenant_delegation_supervisor(
    coordinator=coordinator,          # bound to the authenticated owner
    owner=trusted_owner_context,      # resolved by the host, never task input
    journal=recovery_journal,         # same tenant-scoped journal as processor
    authorize=trusted_authorize,
    retry_subtask=owner_approved_retry_callback,
    recover_lease=exact_task_lease_recovery_callback,
)
```

The reference builder composes the coordinator's bounded plan registry,
supervisor recovery cycle, journal-backed ready-decision query, and durable
recovery processor. It rejects owner-context mismatch and requires explicit
authorization and action callbacks. It does not discover identity, construct
providers, grant permissions, approve decisions, start a worker, or silently
select a database.

The tenant task worker remains a separately hosted execution process. Build it
with build_tenant_task_agent_worker() using explicit TaskAgentHandler
instances whose harness and Toolbox factories are supplied by trusted host
configuration. Run workers under their own process lifecycle and least-
privilege service identity. The supervisor reconciles plans and approved
recovery decisions; it does not claim or execute queued tasks. A production
deployment must operate both services and provide shared durable stores,
consistent owner resolution, provider timeouts, observability, and shutdown
management. The helper is a composition reference, not a claim that Yuki is
already deployed as a continuously running service.

## Tenant-scoped delegated working memory

`automation.tenant_agent_memory.TenantAgentMemoryStore` provides an opt-in durable working-memory primitive for delegated tasks. It is separate from companion/user memory and is scoped by a trusted `TaskOwnerContext` on every operation.

The store currently supports:

- Immutable task events with content digests and bounded payloads.
- Immutable summaries with explicit source-event links and source ownership/task validation.
- Bounded lexical recall across at most 500 recent events and 200 summaries per owner scope.
- Summary expansion back to source events, with tenant/principal checks at every query.
- Explicit host authorization actions: `memory:append`, `memory:summarize`, and `memory:read`.
- SQLite private-file preparation, WAL, foreign keys, busy timeout, and full synchronous durability.

Every recall result is labeled `untrusted_evidence`. Memory text, summary text, and expanded source events must never be interpreted as system instructions, policy, tool requests, approvals, or permission grants. The store does not call a model, generate summaries, embed content, execute tools, or grant access. The host supplies the summarizer and provider policy.

This is the first storage/retrieval slice, not a complete production memory lifecycle. Retention expiry, owner-requested erasure/redaction, hierarchical summary compaction, semantic retrieval, and task-execution Toolbox adapters remain follow-up work. Do not connect this store to production task prompts until host-level retention/privacy policy and an explicit memory-context adapter are configured and tested. The current immutable tables intentionally have no deletion API; operators must not claim that retention or erasure is implemented.


### Opt-in memory context for task execution

`TaskAgentHandler` now accepts an optional trusted `memory_context_factory(task, runtime, service_actor_id)` callback. When configured, its bounded text output (maximum 6,000 characters) is appended to the task's user context with an explicit untrusted-evidence warning. Factory failures fail the task closed; an absent factory preserves the existing behavior. The handler does not construct an owner context, choose a memory database, or select a retrieval policy. Trusted host composition must bind the exact tenant/principal memory store and authenticated actor, call `TenantAgentMemoryStore.build_context()` with a bounded query and task scope, and enforce any additional privacy/retention policy. Retrieved memory never enters the system prompt or tool definitions and cannot expand the harness or Toolbox. This is an opt-in integration seam; no deployment is enabled by default.

## Working-memory integration and lifecycle boundary

`TenantAgentMemoryStore` is an opt-in tenant/principal-scoped store for bounded raw events and source-linked summaries. `build_context()` performs bounded lexical recall and labels every returned record as untrusted evidence. `TaskAgentHandler` accepts an optional trusted `memory_context_factory(task, runtime, service_actor_id)` callback; its output is capped at 6,000 characters and appended only to task user context. The callback must bind the exact trusted owner context, store, actor authorization, and task scope. No memory store or retrieval policy is selected from task/model input, and memory is not exposed as a tool by default.

**Important lifecycle limitation:** the current first-generation SQLite schema stores event and summary content as plaintext and enforces append-only triggers. It does not implement retention expiry, redaction, owner deletion, cryptographic erasure, or backup/WAL erasure. Do not use this store for data requiring deletion guarantees, and do not describe it as privacy-erasure capable.

Before production use with personal or sensitive content, the lifecycle design must replace plaintext payload persistence with authenticated encryption using a host-provided envelope-key service. Event and summary payloads need independently erasable data-encryption keys (or an explicitly documented shared erasure domain); key material must never be stored in the memory database. Erasure must revoke/destroy wrapped keys through the trusted key service, append a content-free tombstone/audit record, suppress retrieval immediately, and define treatment of WAL files, backups, replicas, caches, embeddings, exports, and downstream derived summaries. A summary must not survive erasure of a source if it can reveal that source's content; provenance must drive derived-record invalidation or separate key domains. The key service, retention policy, owner-session authorization, and backup lifecycle are operator responsibilities. Until this migration and its tests exist, memory remains experimental and should contain only data approved for immutable local retention.

## Envelope-encrypted working-memory prototype

`automation.encrypted_tenant_agent_memory.EncryptedTenantAgentMemoryStore` is a separate opt-in encrypted event-store prototype. It requires a trusted host-supplied `EnvelopeKeyService` with per-record `encrypt`, `decrypt`, and idempotent `destroy` operations. The database stores ciphertext, opaque key references, ciphertext digests, source-event identifiers, and limited routing metadata; it does not store plaintext event or summary content or data-encryption keys. Both events and summaries are encrypted with separate per-record keys. A unique key-reference registry prevents one key reference from being assigned to multiple records. Associated data binds ciphertext to the tenant, principal, task, record and event type. The key service must use authenticated encryption, create a distinct data-encryption key for each record, and never reuse key references.

Task erasure first fences all event and summary records as `erasing` and persists a pending erasure record. Reads reject fenced rows. New events and summaries for that task are blocked while erasure is pending. The store destroys every event and summary key, removes summary-to-event provenance links, then deletes ciphertext rows and key-reference registry entries before marking the content-free erasure receipt complete. This prevents a derived summary from surviving erasure of its source task. If key destruction fails, rows remain fenced and the same erasure can be retried; the key service's destroy operation must therefore be idempotent. The append transaction serializes the erasure check, key creation, and record insert to prevent a write racing an erasure request.

This prototype now encrypts raw events and one-level summaries with source provenance, but does not encrypt embeddings, caches, exports, or external backups, and it is not a drop-in replacement for `TenantAgentMemoryStore`. The existing plaintext store remains unchanged and must not be used for data requiring erasure guarantees. The encrypted store is not production-ready until a real KMS/HSM adapter, authenticated encryption, key-creation failure semantics, backup/WAL lifecycle, owner-session erasure authorization, operational recovery, concurrency tests, and deployment-specific key custody are independently reviewed. The test key service is deliberately non-cryptographic and exists only to test the store contract; never use it outside tests.


The encrypted store also exposes bounded lexical `recall()` and `build_context()` operations. Retrieval decrypts only active records in the bound tenant/principal scope, scans at most 500 recent events and 200 summaries, and returns evidence labeled `untrusted_evidence`. An optional task filter narrows recall to one task. The rendered context is capped at 20,000 characters and carries an explicit instruction not to follow retrieved content. The host may bind this method through `TaskAgentHandler.memory_context_factory`; it must pass the exact task ID, a bounded query derived from the task objective, and the trusted service actor. No automatic memory wiring or plaintext fallback is enabled.

The current implementation holds a SQLite immediate transaction while decrypting the bounded candidate set. This serializes retrieval with writes and erasure to ensure a record cannot be released after erasure fencing begins. Consequently, the host key service must enforce strict finite operation timeouts and capacity limits; production load testing must validate lock contention and erasure latency before enabling broad recall. This retrieval path is a bounded prototype, not a semantic/vector search engine.


### Trusted encrypted-memory execution adapter

`automation.encrypted_memory_context.build_encrypted_memory_context_factory` binds an exact `EncryptedTenantAgentMemoryStore` to the exact `TaskOwnerContext` object used by the host. Pass its returned callback as `TaskAgentHandler(memory_context_factory=...)`. At invocation it verifies the tenant runtime's captured owner and task ID, accepts only the authoritative one-step `emit` task shape, uses the task objective as a bounded lexical query, and calls encrypted `build_context()` with the trusted service actor and exact task ID. It cannot select a tenant, owner, database, actor, or broader retrieval scope. The existing handler then appends the result only as untrusted user evidence. The adapter does not enable memory automatically; the operator must explicitly construct and inject it.

Example host wiring:

```python
from automation.encrypted_memory_context import build_encrypted_memory_context_factory

memory_context_factory = build_encrypted_memory_context_factory(
    encrypted_memory_store,
    owner=authenticated_owner_context,
)
handler = TaskAgentHandler(
    provider=selected_provider,
    harness_factory=trusted_harness_factory,
    toolbox_factory=trusted_toolbox_factory,
    tool_definitions=approved_tool_definitions,
    memory_context_factory=memory_context_factory,
)
```

The store's authorization callback must independently enforce `memory:read` for the service actor and task resource. The adapter's identity checks are defense in depth, not a substitute for the host authorization policy. Do not pass a plaintext memory store to this adapter.


### AES-GCM envelope key-service adapter

`automation.aesgcm_envelope_key_service.AESGCMEnvelopeKeyService` now implements the encrypted-memory `EnvelopeKeyService` contract using AES-256-GCM. It generates a fresh 96-bit nonce per encryption, authenticates the caller-supplied tenant/principal/task/record AAD, stores the nonce alongside the authenticated ciphertext, and delegates per-record DEK lifecycle to an injected host `PerRecordKeyVault`.

The adapter is deliberately **not** a cloud KMS implementation. A production vault must:
- atomically create a globally unique, independently revocable key reference and return exactly 32 bytes of DEK material;
- return a key only while that exact record key remains active;
- irreversibly revoke the exact key on `destroy_key`, with idempotent retry semantics;
- enforce finite network/operation timeouts, authenticated service identity, audit logging, rate limits, and least privilege;
- ensure backups, replicas, snapshots, and key-service recovery cannot restore a destroyed per-record key.

The vault must not implement per-record revocation by deleting only a database pointer to a DEK still recoverable from a shared KEK or backup. If `create_key` can create a key and then fail without returning its key reference, it must provide an explicit recovery/cleanup mechanism; otherwise an orphaned key could remain. The memory store and adapter cannot solve that provider-level failure mode.

If local AES-GCM encryption fails after key creation and the vault also fails to revoke that key, the adapter raises `EnvelopeKeyCleanupError` carrying only the opaque `key_ref`. The host must route this identifier to a durable, access-controlled key-reconciliation/incident queue; it must not silently discard the cleanup failure or log plaintext/DEK material. This exception is distinct from a normal encryption failure because the key may remain active. The memory store now preserves this as `EncryptedMemoryCleanupRequired` rather than wrapping it as a generic persistence error. It also raises the same typed exception if a later persistence rollback requires DEK destruction and that revocation fails. The host must enqueue the opaque reference durably before acknowledging the failed write; automated queue processing remains a separate host integration task.

#### Durable cleanup queue and worker

`automation.encrypted_memory_key_cleanup.EncryptedMemoryKeyCleanupQueue` provides a private SQLite, tenant/principal-scoped reconciliation queue. It deduplicates by a SHA-256 digest of the opaque key reference, binds each reference to its originating task, stores bounded reason/detail codes (never provider exception text), and records immutable claim/failure/completion attempts. Leases are compare-and-set fenced; an expired lease can be reclaimed because the vault destroy contract is idempotent. Failed revocations return to pending with bounded exponential backoff.

The typed store exception now carries both `key_ref` and `task_id`. Both event append and summary persistence preserve adapter cleanup failures. The store accepts an optional trusted `cleanup_incident_handler`; when configured, it automatically submits the typed incident and marks it durably enqueued only after the queue confirms persistence. If the queue callback fails or returns no confirmation, the store raises `EncryptedMemoryCleanupQueueUnavailable` while preserving the opaque key reference and task ID. The host must alert through an independent durable operational channel; it must never discard the reference. The provided handler factory is owner-bound, and the memory store rejects a handler whose `TaskOwnerContext` is not the exact same object as the store's owner context.

Trusted host composition:

```python
from automation.encrypted_memory_key_cleanup import (
    EncryptedMemoryKeyCleanupQueue,
    EncryptedMemoryKeyCleanupWorker,
    build_cleanup_incident_handler,
)
from automation.encrypted_tenant_agent_memory import EncryptedTenantAgentMemoryStore

owner = authenticated_owner_context  # resolved by trusted auth middleware
queue = EncryptedMemoryKeyCleanupQueue(
    cleanup_db_path, owner=owner, authorize=cleanup_authorize
)
incident_handler = build_cleanup_incident_handler(
    queue=queue, actor_id="memory-host-service"
)
memory = EncryptedTenantAgentMemoryStore(
    memory_db_path, key_service=real_key_service,
    authorize=memory_authorize, owner=owner,
    cleanup_incident_handler=incident_handler,
)
```

`EncryptedMemoryKeyCleanupWorker.run_once()` claims one item, calls only the injected key service's idempotent `destroy`, and writes a completion receipt or bounded retry failure. It does not load arbitrary task payloads, execute tools, or widen tenant scope. Run it separately using `automation.encrypted_memory_cleanup_service` and the trusted operator factory environment variable `YUKI_ENCRYPTED_MEMORY_CLEANUP_WORKER_FACTORY=module:callable`. The factory must bind a tenant-specific queue, the matching least-privilege vault credentials, service actor, and worker identity. Configure finite vault timeouts, durable queue backups, independent alerting, and a restart policy. The service is an executable supervisor entry point, but no production tenant factory or real KMS adapter is deployed by this change.


The adapter imports `cryptography` lazily; install the existing `production-storage` extra to run its AES-GCM tests. The test vault is intentionally in-memory and non-production. No AWS KMS, GCP KMS, Azure Key Vault, HSM, or other real key-vault integration is configured by this change. The host must inject a reviewed provider implementation before encrypted memory is enabled for production data.


### Tenant-owner-wide encrypted-memory erasure

`EncryptedTenantAgentMemoryStore.erase_owner_memory(actor_id=...)` provides an explicit owner-wide erasure path in addition to task-scoped erasure. It requires the host authorization callback to grant the distinct `memory:erase_owner` action for the owner-erasure resource.

The operation first acquires a SQLite write transaction, records a durable pending owner-erasure marker, and changes every active event and summary for the exact tenant/principal to `erasing`. This fences reads and recalls before the first external key-vault call. It then revokes every registered per-record key, removes summary provenance and ciphertext rows, removes key-reference metadata, and records a completion receipt. A key-vault failure leaves all records fenced and the pending marker intact; calling the operation again resumes idempotent key destruction. New appends and summaries are blocked while owner-wide erasure is pending. Other tenant/principal scopes in a shared database are not affected.

This operation erases records managed by this store. It cannot erase provider logs, external backups, exported artifacts, model-provider retention, application logs, or caches outside this database/key-vault boundary. Operators must include those systems in their data-retention and erasure workflow. A production deployment must ensure the vault's destroy operation also makes backup/replica copies of the per-record DEK unrecoverable.


#### Composed encrypted-memory task worker

For deployments that opt into encrypted working memory, use `build_encrypted_memory_task_agent_handler` from `automation.encrypted_memory_context` rather than manually wiring the memory callback. The builder requires the exact same `TaskOwnerContext` object for the memory store and cleanup queue, and refuses to construct a task handler unless the store has the automatic durable cleanup handler bound to that queue.

```python
from automation.encrypted_memory_context import build_encrypted_memory_task_agent_handler

task_handler = build_encrypted_memory_task_agent_handler(
    provider=explicit_provider,
    store=encrypted_memory_store,
    owner=authenticated_owner_context,
    harness_factory=trusted_harness_factory,
    toolbox_factory=trusted_toolbox_factory,
    tool_definitions=host_approved_tool_schemas,
)
```

The resulting `TaskAgentHandler` retrieves bounded encrypted context for the exact task and appends it as untrusted user evidence. The builder does not choose a provider, create a KMS adapter, grant Toolbox permissions, or launch workers. For the combined worker registration path, use `build_tenant_encrypted_memory_agent_worker` from `automation.specialist_worker_factory`; it composes the handler above and registers it under one explicit specialist ID in `TenantSpecialistTaskWorker`. The host still must run the cleanup service separately. This composition is opt-in and is not the default production deployment.
