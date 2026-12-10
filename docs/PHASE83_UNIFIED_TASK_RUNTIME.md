# Phase 83 — Unified task runtime

## Scope

Phase 83 adds a task-oriented facade over Yuki's SQLite workflow journal and a durable append-only event stream. It records task state and progress; it does not execute arbitrary code or provide an autonomous worker service.

- Idempotent task creation using the existing workflow store.
- Structured task records and existing workflow state/lease semantics.
- Versioned progress and artifact events stored in SQLite.
- Worker lease checks for completion and rejection of expired leases.
- Explicit authorization callback; missing, non-True, or failing authorization fails closed.
- Terminal events for completion, failure, and cancellation.
- Bounded event payloads and optimistic version checks.

## Security boundary

The `authorize(actor_id, action, task_id)` callback must be supplied by trusted application code that resolves a real authenticated principal and checks task ownership/tenant access. Never derive actor identity or permissions from task payloads, request bodies, model output, or client-supplied role fields.

This is a service boundary, not HTTP middleware. Hosted authentication transport integration remains separate work.

## Recovery semantics

- Task creation is idempotent by caller-supplied key.
- State updates and event appends use optimistic version checks.
- A worker must own an active lease to complete a task.
- Expired leases must be marked interrupted by the existing store; side-effecting tasks are not automatically replayed.
- If a worker heartbeat fails, the coordinator treats lease ownership as uncertain and refuses both retryable requeue and ordinary failure transitions; recovery must establish the durable task and side-effect state before another attempt.
- Agent task handlers propagate the persisted absolute task deadline into the agent loop as a per-run duration budget. Provider socket/stream timeouts are capped by the remaining task budget, and an already-expired task is rejected before model dispatch. Task-plan handlers receive the same deadline-aware cooperative cancellation check.
- Cancellation updates lifecycle state. A future worker/adapter must observe cancellation and safely stop long-running operations.
- Task events record progress and artifacts as metadata; references do not prove an artifact's content or integrity.

## API sketch

```python
store = WorkflowRunStore("state/tasks.sqlite3")
runtime = TaskRuntime(store, authorize=trusted_authorization_callback)
task = runtime.enqueue(
    actor_id=principal.actor_id,
    idempotency_key=request_id,
    name="research-summary",
    steps=[{"name": "collect", "action": "emit", "argument": "collect sources",
            "requires_approval": False}],
)
```

Use `record_progress`, `record_artifact`, `complete`, `fail`, `cancel`, `get`, and `events` to manage lifecycle and metadata. The facade does not execute declared steps itself.

## CI

The Phase 83 workflow runs the new task runtime tests and existing workflow-store/engine regression suites on Ubuntu, Windows, and macOS with Python 3.11, and checks dependency consistency.


### Cancellation at approval handoff

The agent loop checks cancellation again after receiving and validating a model-proposed
structured tool call and immediately before creating a task approval handoff. This
prevents a cancellation observed at that boundary from persisting a stale approval.
The task worker also re-reads the durable task state after an approval-pending
handler result; if cancellation won the race and the task is already terminal,
the worker reports `cancelled` rather than reporting a pending approval. The
TaskStore approval transaction independently rejects requests after cancellation,
and cancellation expires pending approval records. These checks do not undo or
replay a tool action that has already crossed the durable execution-start boundary.

Task completion enforces a storage-level result ceiling of 1,000,000 UTF-8
bytes, independent of worker-side limits. Results must serialize as finite JSON
and encode as strict UTF-8; oversized or invalid-Unicode results are rejected
before the task's terminal state or success event is written.

### Task-state persistence failures

If the coordinator cannot persist a retry or failure transition (including a
transient SQLite/storage error), it returns `recovery_required` with
`worker_state_transition_failed`. It does not assume that the transition
committed, and it does not allow the worker loop to crash with an unclassified
storage exception. The durable task record remains authoritative; an operator
or recovery worker must inspect it before another attempt is scheduled.

### Cancellation at approved-tool dispatch

Task cancellation is checked before consuming an approved action and again after
the durable execution-start boundary. If cancellation is observed before the
boundary, the handler is not invoked. If it arrives after the ledger records
`started`, the dispatcher records an opaque unknown-outcome audit event and
returns `recovery_required`; it never assumes the side effect did not happen.
The task worker preserves that classification rather than converting it into a
normal task failure. Recovery must reconcile the ledger before any retry.


### Durable task-plan step dispatch and crash recovery

Task-plan checkpoint initialization is transactionally bound to the immutable
task submission. The store reloads and validates the submitted `task_plan`
inside the same transaction that checks the worker lease and creates or
resumes the checkpoint, then compares its canonical digest with the caller's
plan. Generic tasks cannot acquire task-plan checkpoints, and a caller cannot
initialize a different valid plan under an existing task ID. This check occurs
before any handler can be invoked.

The shared checkpoint validator also enforces task-plan state invariants before
any store path consumes a snapshot: plan digests must be lowercase SHA-256,
schema versions must be supported, completed-step IDs and result maps must have
bounded valid shapes, and persisted progress requires an immutable plan
identity. A dispatch-capability digest is valid only alongside a pending step.
Malformed state is rejected before resume, recovery inventory, or checkpoint
mutation can treat it as usable progress.


Before invoking a trusted task-plan handler, the orchestrator now commits the
step ID as the checkpoint's pending step using optimistic version control.
A replacement worker that finds a pending step does not dispatch it again:
the prior worker may have completed an external side effect before crashing.
Handler exceptions, unconfirmed outcomes, cancellation after the durable dispatch
intent (including cancellation immediately before handler invocation), and
completion-checkpoint failures all preserve the pending marker and return
`recovery_required`. Ordinary checkpoint writes cannot mutate or clear any
checkpoint while a step is pending; only the authenticated recovery service or
the exact trusted completion transition can resolve it. The in-flight orchestrator also holds an ephemeral random dispatch capability;
only its hash is persisted. Normal completion requires that capability, which
is lost on worker restart, so a replacement worker cannot impersonate the
original dispatch. Completion also requires the exact pending step and current
checkpoint version.
This is an at-most-once automatic-dispatch boundary, not proof that an external
effect completed; operators or an idempotent downstream system must reconcile
the outcome before explicitly authorizing further progress.

After a step's result and completed-step marker are durably committed, the
checkpoint remains authoritative. Failure to append the secondary
`step_completed` progress event is isolated and cannot mark the task failed or
make that step eligible for replay. In contrast, failure to append
`step_started` occurs after the dispatch intent but before the handler and
therefore remains a recovery-required condition.


### Discoverable pending task-plan recovery

The task store exposes a bounded, read-only inventory of non-terminal
checkpoints. Valid pending-step entries include lifecycle/lease metadata,
checkpoint version and timestamp, pending step identifier, and immutable plan
digest. The inventory validates the checkpoint's pinned plan digest against the
canonical task plan in the stored submission, not merely its digest format.
Checkpoint digest/schema failures and plan-identity mismatches are returned as
sanitized `integrity_status=invalid` review entries with no checkpoint bytes,
pending-step claim, or plan digest. The inventory never repairs or authorizes a
corrupted checkpoint. The transactional recovery-claim and resolution paths
independently reload the submitted task plan, recompute its canonical digest,
and require the checkpoint identity to match; claim also verifies that the
pending step is dependency-ready. This prevents an inventory-to-action gap or
a caller-supplied alternate plan from authorizing recovery. Task payloads,
result contents, owner/session hashes, and dispatch capability material are
never included.

`TaskExecutionRuntime.refresh_recovery()` refreshes both the existing
approved-tool recovery scan and this task-plan inventory. Its health summary
reports whether review is required, candidate counts, and a separate count of
invalid checkpoints requiring integrity review; it never exposes checkpoint
bytes or task payloads. Detailed sanitized candidate records are available
through the trusted host method `get_task_plan_recovery_candidates()`, not the
public health projection.
The inventory is bounded to the latest 1,000 checkpointed non-terminal tasks.
A listed task is not automatically resumed or resolved: an operator workflow
must still authenticate the actor, verify the downstream outcome, and invoke
the existing `TaskPlanRecoveryService` against the current worker lease and
checkpoint version. The inventory is discovery, not authorization or evidence.

The trusted host can acquire a recovery lease through
`TaskExecutionRuntime.claim_task_plan_recovery()` after authenticating and
authorizing the operator. The host must pass the authenticated `actor_id`; the
claim audit event records it alongside the worker, checkpoint version, and
pending step. Resolution events also bind the actor, plan digest, checkpoint
version, and bounded evidence reference. The claim requires the exact checkpoint
version and pending step, rejects an active worker lease and uncertain
approved-tool outcomes, and does not increment the normal task attempt counter.
It may acquire a reconciliation lease after the task deadline: the operator
must still establish the external outcome, but resolution leaves the task failed
(or cancelled) and never requeues it for execution. When an ordinary worker encounters an expired lease, it
checks the persisted checkpoint in the same queue transaction. A pending plan
step is moved to `failed` with a recovery-required event instead of being
requeued for ordinary execution; the dedicated recovery claim can still take
over that failed task without consuming another attempt. A checkpoint whose
digest or schema is invalid is also quarantined and surfaced as a sanitized
integrity-review inventory item. There is no automatic or in-product repair path;
it remains unavailable for execution until an out-of-band trusted integrity
investigation establishes a safe disposition. It is never treated as retryable.
A cancellation requested while a step is in flight does not bypass outcome
reconciliation: the recovery claim remains available, and successful resolution
finalizes the task as `cancelled` rather than returning it to the execution queue.

After the existing `TaskPlanRecoveryService` verifies the outcome and commits
the checkpoint update, the same transaction releases the recovery lease and
returns the task to `queued` only while its deadline remains valid (unless
cancellation was requested). Deadline-expired tasks may still be reconciled,
but remain failed and cannot be claimed for execution. The next ordinary worker claim resumes from the
resolved checkpoint. A confirmed-not-executed outcome clears the pending
dispatch fence so the step may be dispatched again; confirmed-completed records
the verified result and advances the plan. No uncertain action is automatically
replayed, and recovery claims do not spend task attempts.


### Explicit task-plan recovery resolution

After an operator verifies that an interrupted pending step did not execute,
recovery clears only that pending dispatch marker and requeues the task (unless
a deadline or cancellation makes it terminal). A replacement worker reloads the
same checkpoint, validates the immutable plan digest and completed result
records, skips all previously completed steps, and continues with the remaining
ready steps. An unresolved pending marker is never bypassed by a normal worker.


A trusted recovery workflow can resolve a durable pending step in exactly one
of two ways: `confirmed_completed` records a verified result and advances
the plan, while `confirmed_not_executed` clears the pending marker without
marking the step complete. Both require the active worker lease, exact pending
step, immutable plan digest, expected checkpoint version, and a bounded
resolution reference. The store emits a distinct audit event for each outcome.
The recovery API enforces storage and identity invariants; it does not itself
authenticate an operator, inspect an external system, or establish the truth
of the supplied resolution. Those checks must occur in the authenticated
application recovery service before calling it. The composed
`ConversationRuntime` retains this service only as a trusted host integration
surface; it is not mounted as an HTTP endpoint. The service is fenced
unavailable as soon as runtime shutdown begins and re-enabled during ASGI
startup before recovery reconciliation. Calls attempted while the host is
unavailable fail before reading or mutating task state.

For `confirmed_completed`, the TaskStore transaction independently validates the
full step-result envelope, including task/step/plan identity, digest, bounded
size, and `operator_recovery` provenance. The envelope's actor and resolution
reference must exactly match the transaction's authenticated audit fields. A
direct caller cannot persist a raw result or forge a different recovery
identity; malformed results leave the pending checkpoint unchanged.


The application-facing `TaskPlanRecoveryService` requires two trusted callbacks:
an authorization callback that must explicitly return `True`, and an outcome
verifier that must return a verified result matching the requested resolution.
Authorization runs before outcome verification; the service fails closed if
either check is absent, rejects mismatched or unsupported verifier output, and
only then invokes the transactional TaskStore recovery method. Deployments must
bind these callbacks to their authenticated operator/approval system and
authoritative downstream evidence sources; permissive callbacks are not safe.


### Authenticated actor binding and runtime composition

The application recovery service now requires an explicit bounded `actor_id` on
every resolution attempt and passes that identity to the authorization adapter.
The actor must be derived by the host from its authenticated principal; it must
never come from task payloads or model output. The API runtime accepts the
authorization and authoritative evidence adapters only as a pair and binds the
resulting service to the exact `TaskStore` owned by the configured
`TaskExecutionRuntime`. Partial configuration and configuration without that
task runtime are rejected.

This composition does not expose a public HTTP resolution endpoint. The host
must invoke the service from an authenticated operator workflow, derive
`actor_id` from its verified session, and provide an evidence adapter that
independently queries the authoritative downstream system. No client-supplied
resolution or step result is treated as evidence. When adapters are absent,
task-plan recovery remains unavailable rather than falling back to permissive
behavior.



Terminal success validation also compares every returned task-plan result
envelope against its independently validated durable checkpoint record. The
terminal projection must partition all plan step IDs between included and
explicitly omitted records, preserve exact task/step/plan identity and
provenance, and remain within its 4 KB projection budget. A worker cannot
substitute a different result envelope after checkpoint commit, even if the
replacement envelope is structurally valid and claims the same completed
step IDs.

### Task-plan execution composition

Worker coordinator claims use a fresh opaque lease identity for every
claim, derived from the configured worker label plus cryptographically random
claim material. The task store's existing worker-ownership checks therefore
fence stale handlers, heartbeats, checkpoint writes, and terminal transitions
even when a replacement process reuses the same configured worker label. The
lease identity is passed only through the claimed worker task and its internal
execution path; it is not used as an authenticated user identity.

Trusted task-plan recovery claims apply the same fencing rule. The operator's
worker label is retained only as bounded audit metadata; each successful
recovery claim receives a new cryptographically random lease identity, which
must be used for checkpoint reads, outcome resolution, and subsequent store
operations. If a recovery lease expires and another reviewer reclaims the
same task using the same label, the previous lease identity is rejected before
authorization or outcome verification callbacks can run.


The terminal success transition is guarded inside the same SQLite write
transaction as the result and success event. For task-plan payloads, the store
revalidates the canonical plan digest and checkpoint digest, requires no pending
dispatch or process-local dispatch capability, requires every plan step to be
recorded complete in plan order, and requires the terminal result's step IDs and
result-record keys to match. A caller cannot mark a plan successful by supplying
an optimistic result while its durable checkpoint is incomplete or corrupted.


The composed `TaskExecutionRuntime` can be reconstructed around the same
persistent `TaskStore` after a worker process exits. Its new worker claims only
ordinary queued work; interrupted dispatches remain quarantined until a trusted
recovery service verifies the external outcome and resolves the exact checkpoint
version. Once safely requeued, the replacement runtime's registered handlers
resume from persisted completed-step IDs and result envelopes rather than
replaying earlier steps. Runtime reconstruction alone never clears a pending
step or grants recovery authority.


The durable task execution composition root now accepts an optional
application-owned `task_plan_handlers` registry. When supplied, it constructs
one `TaskOrchestrator` over the exact same `TaskStore` used by the worker,
approval dispatcher, and recovery service, and injects it into
`AgentTaskHandler`. Tasks containing a `task_plan` payload therefore execute
only through this trusted registry; the plan's step IDs select registered
handlers but cannot introduce executable code or new permissions. If the
registry is omitted, plan-bearing tasks fail closed rather than falling back
to model execution or an implicit handler.

### Dependency-scoped task-plan results and provenance

Completed step outputs are persisted as versioned result envelopes bound to the
task ID, step ID, immutable plan digest, and SHA-256 digest of the canonical
result JSON. The envelope records whether the result came from a trusted
registered handler or an authenticated operator recovery workflow. Recovered
results retain the authenticated actor ID and bounded resolution reference.
Both origins are explicitly marked `untrusted_data`: provenance describes
where a result came from; it does not make result text authoritative,
instructional, or permission-bearing.

Before a handler is invoked, the orchestrator validates each declared
dependency's result envelope and digest, then passes only those direct
dependency results in `prior_results`. Results from unrelated steps are not
included. Missing, legacy-unenveloped, mismatched, oversized, or digest-invalid
dependency results fail closed before the dependent handler runs. Handler
implementations must continue to treat all result fields as untrusted input and
must not interpret them as instructions or authorization.


On successful plan completion, the orchestrator returns validated result envelopes
to `AgentTaskHandler`, which includes them in the ordinary durable task result.
The projection is capped at 4 KB; omitted step IDs are explicit, while full
records remain in the checkpoint for dependent-step execution. The
owner/session-scoped `TaskResultContextProvider` projects these same provenance
fields into the Brain's existing untrusted task-result context block. Before
projection, the provider revalidates envelope shape, task/step identity, common
plan identity, provenance allowlists, result digests, and aggregate size. It does
not promote step output into trusted system instructions or automatically
create factual evidence claims.


### Conversation assembly budget for selected task results

Conversation assembly reserves 512 characters inside the selected-task source
allocation for application-owned trust framing and JSON encoding. The task
provider receives only the remaining payload budget, and the conversation
boundary independently rejects any provider result that exceeds that smaller
allocation before wrapping it. This prevents a provider from consuming the
entire source budget and causing otherwise valid task context to fail only
after framing; no provider can spend the reserved application framing budget.


### Provider-reported token usage accounting

The OpenAI-compatible and Ollama chat adapters preserve provider-reported input/output token counts in a strict `usage` envelope when the provider returns both counts. `ProviderAgentAdapter` validates the envelope and can forward exact counts to an explicitly injected `TokenUsageTracker`. Provider counts are never inferred from transcript character length; absent usage metadata remains unrecorded rather than mislabeled as exact. Streaming providers now attach usage to the normalized terminal response: OpenAI-compatible SSE requests opt into usage chunks, and Ollama reads counts from its terminal NDJSON record. `ProviderAgentAdapter` validates and records those counts through the same opt-in tracker. If a provider omits terminal usage, no estimate is substituted. Usage tracking remains opt-in through explicit adapter injection and does not alter provider dispatch or tool authorization.



### Executive planning proposal boundary

Intent-classified planning requests now take a deterministic proposal-only path in
`ConversationService`. The bounded `Planner.decompose()` output is returned as
`plan_proposal` (`yuki.capability-plan-proposal.v1`) with dependency edges,
requested capability identifiers, and per-task approval requirements. The
proposal is persisted as the assistant response, but is not converted into a
durable executable task plan.

This path returns before resolving an owner model, retrieving memory, assembling
provider context, or entering model/tool dispatch. It reports
`execution_started=false`, `model_turns=0`, `tool_calls=0`, and
`memory_status=not_accessed`. Execution remains a separate explicitly
authorized workflow; a proposal is not permission to run a specialist, tool, or
external action.


The proposal is enriched by the read-only `ExecutivePlanner`: each bounded
task includes matching capability-catalog candidates (identifier, descriptive
name/domain/status, execution mode, and approval metadata). Candidate entries
are explicitly marked `dispatchable=false`; they are discovery hints only and
are never converted into handler registrations or permissions. The proposal
also exposes the executive layer's goal digest, a separate SHA-256 digest
over the exact task graph, and non-dispatchable activation state. Proposal
submission recomputes the task-graph digest after structural validation and
rejects changed task descriptions, capability requirements, dependencies, or
approval flags even when the original goal digest is unchanged. Catalog
candidate hints are intentionally excluded from the execution digest and are
never treated as authority.

The Brain execution handoff is now compiled against the explicit
`TaskExecutionRuntime` composition. The host supplies a trusted mapping from
each registered task-plan handler ID to its supported capability IDs; the
mapping must exactly cover the configured handler registry. The executive
compiler rejects a task unless its exact step ID has a registered handler and
that handler's trusted capability declaration covers every requested
capability. It then emits only the validated `schema_version=1` task-plan
shape. No candidate catalog entry is used to select or authorize a handler.

`ExecutivePlanner.submit_proposal_for_approval()` revalidates both proposal
digests, invokes the host's fail-closed `agent:plan` authorization callback,
and submits the compiled plan to the exact `TaskExecutionRuntime.task_store`
using its configured agent task type. The durable payload binds the normalized
goal, exact proposal task graph, request/proposal/task-plan digests, and
per-step capability requirements. TaskStore binds the task to the authenticated
owner/session and sets `approval_required=true`; submission alone cannot be
claimed by a worker. The authenticated API/host must derive owner and session
identifiers from its verified session and call the owner/session-scoped
`TaskStore.approve_owner_task()`; those identifiers must never be accepted
from an untrusted request body. This MVP approval is one owner approval for
the whole compiled plan, not a separate approval checkpoint for each step.
Capability-bound workers reject a missing proposal binding. The worker
recomputes request and task-graph digests, verifies that the compiled plan
matches the proposal semantics, and checks the step-to-capability binding
against the trusted handler manifest before entering `TaskOrchestrator`. The
orchestrator then retains its existing lease, checkpoint, dependency,
idempotency, recovery, and untrusted-result provenance controls.

The authenticated HTTP surface is composed only when the host supplies all
three of: the exact `TaskExecutionRuntime`, an `ExecutivePlanner`, and a
`task_plan_submission_authorize(user, action, proposal_digest)` callback.
The callback is the host's authorization authority; it must derive its
decision from the authenticated principal and configured policy. The API
does not infer authorization from a caller-provided owner ID or role field.

Routes under `/v1/agent/tasks` provide:
- `POST /` with exactly `goal` and `idempotency_key` to create a proposal
  and enqueue it as approval-required (HTTP 202).
- `GET /` with bounded optional status/limit filters to list only the exact
  authenticated owner/session's tasks of the configured agent task type; unrelated task types in a shared store are excluded.
- `GET /{task_id}` and `GET /{task_id}/events` for owner-scoped task status,
  bounded result projection, a safe proposal preview (goal, digest, and exact task descriptions/capabilities/dependencies), and cursor-based event reads. Raw task payloads, owner/session hashes, and oversized results are not exposed.
- `POST /{task_id}/approve` and `POST /{task_id}/cancel` with empty JSON
  objects to approve or request cancellation.

The bearer session token is used only as an input to the TaskStore's one-way
session hash; it is never returned or persisted in task payloads. The API
never accepts owner/session identifiers in request bodies. Cross-owner and
cross-session task IDs return the same not-found response. Owner task listing,
event reads, approval, and cancellation all use owner/session predicates at
the SQLite boundary. Owner task-detail reads revalidate task-plan result envelope identity, provenance, per-record digest, and proposal plan digest before returning the result; integrity failures fail closed with a sanitized API error.

Event pages are bounded to 200 records; their exclusive cursor accepts the full
non-negative signed 64-bit SQLite sequence range so long-lived histories do not
become unpageable after six digits. Task lists are bounded to 100; result reads
to 16 KiB. The API does not expose worker leases, internal
owner/session hashes, or raw execution-ledger records.


## Supervised Brain worker deployment

`core.task_worker_deployment.TaskWorkerDeployment` is the optional host
polling supervisor for the composed `TaskExecutionRuntime`. Construction is
inert. It starts exactly one daemon polling thread only when the host calls
`start()`; the ASGI runtime does this during lifespan startup when the
deployment is explicitly supplied to `build_conversation_runtime()`.

The supervisor drains available tasks through the runtime's existing
`run_once()` boundary, sleeps for a bounded idle polling interval, and applies
bounded exponential backoff after unexpected worker-loop errors. Task lease
heartbeats and cooperative cancellation remain the responsibility of
`TaskWorkerCoordinator`; the supervisor never bypasses them or reclaims a
lease itself. A running handler must still cooperate with cancellation and
must not assume thread termination can safely interrupt external effects.

Health reports supervisor state, thread liveness, processed/idle counts,
consecutive/total errors, last error type (not exception text), and the last
result status. It does not expose task IDs, owner identifiers, or payloads.
Readiness is not reported as ready before the worker loop is running. A failed
supervisor is not silently restarted; restart the process after investigating
the failure.

ASGI shutdown requests stop and waits for the configured bounded timeout. If
the worker does not stop in time, the runtime reports a shutdown error and
does not mark the task execution runtime closed underneath an in-flight
handler. The application store is closed once, but the runtime retains its
incomplete-shutdown state; a subsequent host `close()` call retries worker
shutdown and closes the task runtime only after the worker has exited. The
ASGI host receives `lifespan.shutdown.failed` rather than a false completion
when shutdown remains incomplete or cleanup raises. The incident scheduler
deployment health is checked after its stop request; a still-live scheduler
also remains an incomplete shutdown and can be stopped again on a later host
`close()` call. HTTP requests are rejected with a sanitized 503 response once
shutdown begins, including while workers are draining. Hosts must not
interpret a timeout as cancellation or rollback. This is a cooperative
shutdown contract, not a hard kill guarantee.
Leave the deployment unset when a separate external worker process owns
polling; in that mode the API runtime remains inert and can still serve task
submission and approval requests.

This API is a host integration surface, not an autonomous worker deployment.
TaskExecutionRuntime remains inert until the host explicitly supervises
`run_once()`; no worker thread is created by API construction or request
handling. Per-step approval gates remain distinct from this plan-level owner
approval and are a future workflow extension.

The older specialist coordinator remains a separate workflow subsystem. Its
`advance()` path is not used as a substitute for the Brain's durable task
orchestrator. This separation prevents a specialist catalog route or legacy
workflow action from silently becoming a Brain handler.

### Owner-scoped token usage composition

The authenticated API accepts an optional `token_usage_tracker_for_owner`
factory only alongside an owner-loop resolver. The runtime caches one tracker
per authenticated owner in process memory and binds it to that owner's
`ProviderAgentAdapter`; it rejects reuse of one agent-loop instance or tracker
across different owner usage scopes, and rejects persistent log-path reuse. The host owns tracker storage paths and should
use opaque session identifiers rather than persisting raw owner IDs. No tracker
or usage file is created by default, and the API does not expose token totals.

The local CLI accepts an explicitly constructed `TokenUsageTracker` and
injects it into its single local provider adapter. Persistent logging remains
opt-in: callers must deliberately construct a tracker with a private path.


### Terminal completion and cancellation race ordering

For a running task, the TaskStore terminal transaction is the lifecycle
linearization point. If a cancellation request commits before terminal
completion, the completion transaction observes `cancel_requested` and
finalizes the task as cancelled without persisting a success result. If terminal
completion commits first, a later cancellation request observes a terminal task
and cannot rewrite its status or result. The coordinator's cooperative
cancellation poll is an optimization for stopping work early; correctness at
the final boundary is enforced atomically by TaskStore. This ordering does not
make an in-flight external side effect reversible: ambiguous tool or task-plan
dispatches still require their dedicated recovery workflows.


A worker crash after the final task-plan step checkpoint commits but before the
task's terminal success transaction is recoverable without redispatching any
step. Once the lease expires, ordinary claim may resume a valid checkpoint
whose pending-step marker is clear. The orchestrator recognizes that every
step is already complete, reconstructs the bounded terminal projection from
the durable checkpoint, and attempts only the task-level terminal commit. This
is distinct from a checkpoint with a pending dispatch, which remains quarantined
for authenticated outcome reconciliation and is never automatically replayed.


### Deadline expiry while a worker heartbeat is active

The heartbeat deadline path applies the same recovery fences as terminal
completion and expired-lease reclamation. A deadline cannot turn an approved
tool action with an unresolved dispatch outcome into an ordinary failure or
cancellation, and it cannot hide a pending task-plan dispatch or an invalid
checkpoint. Those states become failed-but-recovery-required with a sanitized
event and no worker lease. A completed approved action without a cancellation
request also requires continuation recovery. Cancellation is finalized at the
heartbeat deadline only when no ambiguous side effect or task-plan checkpoint
requires reconciliation.


### Task-plan recovery fences during worker finalization

Worker finalization applies the same task-plan recovery boundary as heartbeat deadline handling and expired-lease reclamation. Before a failed or cancelled terminal transition, the store verifies an existing task-plan checkpoint digest, schema, and pinned plan identity. A pending step or dispatch capability is quarantined as a failed task requiring recovery; an invalid checkpoint is quarantined for integrity review. Neither condition is converted into ordinary cancellation or retry. This also applies to cooperative `finish_cancelled()` acknowledgements, so cancellation cannot erase an uncertain step outcome. Tasks that have not yet created a checkpoint can still be cancelled normally.


### Shared task-plan recovery classification

Lease reclamation, deadline heartbeat handling, and worker finalization now call the same TaskStore classifier for task-plan checkpoint state. It validates the checkpoint digest and schema, revalidates the canonical task plan, and checks the immutable plan digest before deciding whether a dispatch is pending or the checkpoint requires integrity review. A missing checkpoint remains valid before plan initialization; malformed or mismatched persisted checkpoint state is quarantined. This prevents lifecycle paths from drifting in how they interpret pending dispatch capabilities or plan identity.


### Task-plan resume-state consistency

Before any resumed task-plan handler can be dispatched, the orchestrator validates
the complete persisted progress snapshot against the canonical submitted plan.
Completed step IDs must form the deterministic dependency-ready execution prefix;
every completed ID must have exactly one durable result envelope, and no orphan
result records are accepted. Each envelope is revalidated for task, step, plan,
provenance, and result digest. A pending step must be the next dependency-ready
step and must retain its dispatch-capability digest; a capability without a
pending step is rejected. Any inconsistency stops resume before extension code
runs. The generic top-level checkpoint completion field remains separate from
these task-plan-specific progress records.


Terminal task-plan completion now validates more than set membership. The
checkpoint's completed IDs must be the exact dependency-ready execution order,
its task-plan schema version and result map must be complete, and the terminal
result must report the same ordered progress and an explicit completed status.
This check runs inside the task finalization transaction before a task can be
marked succeeded; malformed terminal data leaves the task running for safe
reconciliation rather than persisting a false success.


### Operator-confirmed task-plan completion through terminal persistence

A recovery decision of `confirmed_completed` stores the verified step result as a normal durable task-plan result envelope with explicit `operator_recovery` provenance, authenticated actor identity, and the resolution reference. The task is then eligible for a normal worker claim; the orchestrator validates and consumes the recovered completion without invoking that step handler again. Terminal task completion projects the same envelope from the checkpoint and validates it against the durable record before success is committed. This preserves the recovery audit trail in the owner-scoped durable task result. A `confirmed_not_executed` decision instead clears the pending dispatch marker and allows a later worker to dispatch the step again; cancellation and deadline state still take precedence when the recovery transaction releases the lease.


Verified non-execution recovery returns the pending step to the normal dependency-ready queue only after the recovery verifier confirms that no external effect occurred. The replacement worker dispatches that step with the same stable task-and-step idempotency key, while previously checkpointed dependency results remain available and completed dependencies are not replayed. A later terminal result records the replacement execution with ordinary handler provenance; the recovery decision itself remains in the task event history. Cancellation or an expired deadline takes precedence over requeueing, so a cleared pending marker does not override lifecycle policy.


### Owner-visible task recovery audit projection

The authenticated task-events API does not expose the internal event JSON verbatim.
Owner/session-scoped event reads project details through a fixed allowlist of audit
fields (including bounded actor and resolution references, step identity, plan
digest, and checkpoint version). Worker identifiers, owner/session hashes, raw
checkpoint or step-result contents, tool arguments, and arbitrary event metadata
are omitted. Event detail JSON is read only when its stored UTF-8 representation
is at most 4 KiB; malformed or oversized details produce an explicit
`details_omitted` marker while preserving the event envelope and sequence.
The projection is applied at the storage read boundary, so internal event
producers cannot accidentally expand the public audit schema. Task result reads
remain separately owner/session scoped and byte bounded.

The projection also preserves the fixed `approval_scope=authenticated_owner_session`
marker for owner approval events; other arbitrary scope values are not surfaced.


Recovery-candidate inventory reads are bounded before SQLite materializes stored JSON: task payloads above 1 MiB and checkpoints above 64 KiB are represented only as sanitized invalid-integrity candidates. The inventory never returns those serialized fields, and an oversized record is not treated as a repairable candidate.


Owner-scoped task reads select only bounded JSON aliases, not the original payload/result columns. Oversized payloads and results are omitted from the returned record while their byte lengths remain visible for explicit truncation handling; list reads use the same bounded projection.


### Lease checks after SQLite lock acquisition

Lease-sensitive task transitions now acquire SQLite's write lock before
sampling the current time and deriving lease deadlines. This prevents a worker
or recovery claimant that waited on database contention from authorizing itself
with a timestamp captured before the wait. The rule applies to ordinary claims,
heartbeats, task finalization, checkpoint initialization and writes, task-plan
step completion, and recovery claim/resolution. The regression suite includes
a completion attempt blocked behind a write lock until its lease expires; the
stale worker must be rejected and the task must remain non-terminal.


Approved-tool lifecycle operations apply the same transaction-time lease fence.
Requesting owner approval for a tool action requires the worker lease and task
deadline to remain valid after the SQLite write lock is acquired; an expired
worker cannot move its task back to the approval queue. Approval expiry,
one-time action claiming, execution confirmation, and sanitized execution-event
writes likewise sample their decision time inside the write transaction.


### Cancellation of queued approved-tool actions

Cancelling a queued task now expires both pending owner approvals and approved
but not-yet-claimed tool actions in the same SQLite transaction as the task's
terminal cancellation. A claimed action is not rewritten by this path: claimed
external work remains subject to the existing execution-ledger recovery rules.
Cancellation timestamps are sampled only after acquiring the write lock, keeping
the event and state transition ordered at the transaction boundary.


### Durable task-event write boundary

Every task event is appended within the same SQLite transaction as the state
transition it describes. The event writer now requires a bounded task ID and
event name, serializes finite JSON with strict UTF-8 encoding, and caps encoded
details at 4 KiB. Invalid or oversized event details abort the enclosing
transaction rather than allowing a state transition without its durable event.
Owner-facing event reads remain sequence-ordered and paginated with a bounded
page size; oversized historical detail payloads are omitted from that projection.


Owner-scoped event pagination reads the task ownership record and event page
inside one SQLite read transaction. This gives each page a consistent snapshot:
the authorization check and returned sequence range cannot observe different
committed database states while another worker appends events.


Worker shutdown is cooperative and bounded. If an in-flight `run_once()` call
outlives the deployment shutdown timeout, `stop()` returns false and the
deployment remains in `stopping` while its worker thread is alive. The host
must not close the task execution runtime in that case. Once the in-flight
poll exits, the deployment transitions to `stopped`; a cleanly stopped
deployment may then be started again. A timed-out shutdown is not evidence
that the in-flight task was cancelled or rolled back.


### Task-plan recovery startup gate

The host-composed `TaskPlanRecoveryService` is created unavailable. During
ASGI startup, approval and task recovery inventories are reconciled first,
then explicitly supplied worker deployments complete their startup handshakes.
Only after all startup steps succeed does the host enable operator task-plan
recovery. If any earlier step fails, recovery remains fenced while cleanup
runs. Standalone recovery-service construction remains available by default
for direct trusted-host integrations; hosts that manage a lifecycle should
construct it with `available=False` and enable it only after initialization.


### Shared task-store identity at the API boundary

When the API host composes operator task-plan recovery, the recovery service
must reference the exact `TaskStore` instance owned by the configured
`TaskExecutionRuntime`. The host rejects mismatched stores during runtime
construction rather than allowing recovery and worker execution to observe
different task/checkpoint state. Task-result context projection is likewise
constructed from that same runtime-owned store.


### Exclusive worker deployment ownership

A `TaskExecutionRuntime` may have only one live `TaskWorkerDeployment`
owner. Constructing a second deployment wrapper for the same runtime is
rejected, preventing duplicate polling threads from racing on one worker
identity. The runtime also refuses direct closure while its supervised worker
thread is alive; the host must stop and join the worker before closing task
execution resources. The same deployment object may be stopped and restarted
while its runtime remains open.


### Serialized API host shutdown

`ConversationRuntime.close()` is guarded by a per-host shutdown lock. Concurrent
callers now serialize through the same retryable shutdown path, so application
storage and task execution resources cannot be closed twice by racing shutdown
calls. A worker shutdown timeout still leaves the task runtime open and allows
a later close call to retry.


A task execution runtime also has one API-host owner. A second
`ConversationRuntime` cannot compose the same task runtime, and direct
runtime closure is rejected while an API host owns it. The owning host passes
its identity when performing the final close after worker shutdown. This keeps
one host from invalidating another host's task execution resources.


### Exclusive incident scheduler deployment ownership

A specialist incident scheduler worker may be attached to only one live
`SpecialistIncidentSchedulerDeployment`. A second deployment wrapper is
rejected during construction, before any process is started. The scheduler's
durable scan lease remains the cross-process protection; this ownership guard
prevents duplicate in-process lifecycle wrappers from competing for one
worker object's process and shutdown state.
