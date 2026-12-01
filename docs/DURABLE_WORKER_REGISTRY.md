# Durable worker registry

Yuki's automation worker registry is operational metadata, not an authorization
or scheduling system. It records one current process session per worker ID and
supports bounded health inspection.

## Lifecycle

- `register(worker_id, metadata=...)` creates a new random process-session
  token. Re-registering the same worker ID atomically replaces the old session.
- Store only the returned token in the worker process. SQLite persists its
  SHA-256 digest, never the raw token.
- `heartbeat(worker_id, session_token=...)` updates last-seen time only for
  the current session in `active` or `stopping` state. A session whose last
  heartbeat is older than the 60-second authority window is permanently fenced;
  a delayed heartbeat cannot revive it. The process must register a new session.
- Synchronous session assertions and atomic task claim, lease renewal, terminal
  transition, and lease-bound event writes reject stale registered sessions.
  Child sessions additionally require their exact parent session to remain
  active and fresh in the same SQLite transaction.
- `set_status(..., status="stopping")` marks shutdown intent. Heartbeats remain
  valid while stopping so in-flight work can finish safely.
- `set_status(..., status="stopped")` closes the session. Stopped sessions
  cannot heartbeat or change status.
- `list_workers(stale_after_seconds=...)` derives a `stale` health state from
  last-seen time. It does not mutate stored state or claim that a stale worker
  has been safely terminated.

## Security and boundaries

- The database path uses Yuki's private SQLite path preparation. For atomic claim fencing, pass the same database path to `WorkerRegistry` and `WorkflowRunStore`.
- Worker IDs, metadata size, field count, stale threshold, and result count are
  bounded and validated.
- Session replacement and lifecycle updates use SQLite write transactions.
  A delayed process cannot overwrite the replacement process's status because
  every mutation is fenced by the session-token digest.
- Task claims verify the worker session inside the same `BEGIN IMMEDIATE` transaction that selects and leases the task. The registry and workflow store must share one SQLite database file. Claims without a registered session preserve the existing non-registry worker path.
- Registry records do not include session tokens and do not expose task
  arguments, prompts, results, credentials, or provider configuration.
- This registry does not grant task permissions or renew task
  leases, or authorize an execution. Existing task-runtime authorization and
  lease fencing remain authoritative.



## Declarative agent execution specifications

`automation.agent_execution_spec.AgentExecutionSpec` provides an additive,
version-1 contract for describing an agent's role, bounded instructions,
requested capability labels, dependencies, input contract, output types,
approval policy, retry policy, and execution budget. Specs are immutable
dataclasses with strict field/type/size validation and JSON-compatible
`to_dict()` / `from_dict()` serialization. The dependency graph validator
rejects unknown IDs and cycles and returns a deterministic topological order.

Task creation and its initial `task.created` audit event now share the
same SQLite transaction as the optional agent-spec binding. If the audit insert
fails, the task and binding roll back together. An idempotent retry repairs a
missing initial event without creating a duplicate task.

Tasks may now be bound to an execution spec at enqueue time with
`TaskRuntime.enqueue(..., agent_execution_spec_id=...)`. The workflow store
validates the spec and role, captures its digest, and creates the task binding
inside the same SQLite transaction as the task row. The spec ID is included in
the idempotency digest, so a retry cannot silently switch agents. Existing
unbound-task idempotency digests remain unchanged.

At claim time, `required` and `per_action` approval policies keep the task
unclaimable until the existing session-bound approval is recorded;
`not_requested` does not add an approval requirement. Before invoking a
handler, the worker verifies the persisted spec digest, role, and supported
text output contract. Registry reads and approval eligibility also verify the
canonical spec digest, so tampering cannot silently weaken an approval policy.
Missing or altered specs fail closed. Declared capability
labels remain descriptive and do not grant runtime permissions. Execution
budgets are not yet enforced by this worker and must not be treated as OS or
provider resource limits.

Execution specs are persisted in the same private SQLite database as task
records. `WorkflowRunStore.register_agent_execution_spec()` stores a canonical
JSON representation and SHA-256 digest. Re-registering an identical spec is
idempotent; changing the contents under an existing spec ID is rejected. A
changed configuration must use a new ID, preserving immutable audit references.
`TaskRuntime.register_agent_specs()` validates and atomically registers a complete
bounded dependency graph in deterministic topological order. A conflicting
immutable ID rolls back the entire batch; no partial graph is left behind.
`TaskRuntime.register_agent_spec()`, `register_agent_specs()`, `get_agent_spec()`, and
`list_agent_specs()` enforce separate `task:spec:register`,
`task:spec:read`, and `task:spec:list` authorization actions. There is no
unauthenticated registry path through the task runtime.

A spec is descriptive configuration, not an authorization grant or executable
plan. Capability labels must be checked against the authenticated task actor
and deployment policy at dispatch time. The runtime must enforce resource
budgets, approval requirements, cancellation, timeouts, and output contracts;
declaring a budget does not itself impose an operating-system limit. The default
retry policy is `manual_only`; no spec can cause automatic replay of an
interrupted task. The default approval policy is `required`. This contract
does not add a scheduler, provider selection, shell access, or implicit network
access, and it does not change existing workflow persistence.

## Authenticated health API

Pass a `WorkerRegistry` to `build_conversation_runtime(..., worker_registry=registry)`
to expose `GET /v1/admin/workers`. The endpoint requires a valid Yuki bearer
session and the administrator role. It returns at most 200 sanitized operational
records, derives stale status using a 60-second heartbeat threshold, and never
returns session tokens or session digests. Other routes continue to the wrapped
API. The registry must use the same SQLite database file as `WorkflowRunStore`
when it is also used for atomic task-claim fencing.

Metadata should contain only non-sensitive operational labels (for example,
worker role and build version); never store credentials, prompts, user content,
or secrets in it.

## Parallel workers and supervision

Use `RegisteredSpecialistWorker.run_concurrently()` for a registered worker
pool. Each child receives its own registry session before it can claim tasks;
each child also revalidates the parent session immediately before every claim.
Child registry heartbeats atomically verify both the child session and the
current active parent session in one SQLite write transaction. The child's task
lease-renewal loop also revalidates its parent session before each renewal, so
parent revocation stops further child lease renewal and late handler output is
discarded. Closing or replacing the parent session therefore fences in-flight child work:
children cannot renew leases or publish late results, and their own cleanup
retires their child sessions. A task interrupted by this boundary can remain
`running` until its lease expires; the authorized recovery cycle then records
interruption. Shutdown does not forcibly kill arbitrary Python handler code, so
handlers must be side-effect-free unless executed inside the configured sandbox. A child stops claiming new work if its registry heartbeat fails, and
its session is retired when it exits. Calling the underlying
`SpecialistTaskWorker.run_concurrently()` directly from a registered worker
without child-session callbacks fails closed rather than allowing unregistered
parallel claims.

`SpecialistWorkerSupervisor` is an explicit lifecycle owner for up to 64
registered workers. The packaged `yuki-workers` command loads an operator-trusted
factory configured with `YUKI_WORKER_SUPERVISOR_FACTORY=module:callable`.
The factory must construct workers with an authorized service actor, approved
handlers, and a shared workflow/registry database, then return a supervisor.

Before constructing a specialist worker, `build_registered_specialist_worker()`
runs a fail-closed authorization preflight for the service actor's global
`task:lease:renew`, `task:complete`, and `task:fail` capabilities. Missing
grants stop factory construction; the factory never grants permissions itself.
The authorization policy must additionally grant `task:owner:override` only
for the specific owner/task combinations assigned to that worker service
identity. Do not implement this as an unrestricted wildcard or grant it to
ordinary users or model-generated agents. Sandbox-enabled workers separately
require `task:sandbox:execute` and `task:sandbox:audit` for each authorized
task. A supervisor recovery callback separately requires `task:recover`. The finite-cycle `WorkerSupervisor` checks this grant during construction, before its first recovery cycle or task claim.
Create the long-running service callback with
`runtime.build_recovery_callback(actor_id=...)`. This returns an immutable,
pre-authorized `TaskRecoveryCallback` bound to that exact `TaskRuntime`,
service actor, and bounded recovery limit. The dedicated `yuki-workers`
launcher rejects arbitrary callables and rejects any supervisor whose
registered workers do not share the callback's exact runtime object. Gate-first
deployment validation repeats the same binding check independently.
Pass the callback to `SpecialistWorkerSupervisor(recovery_callback=...)`;
the generic supervisor keeps this parameter optional for non-service use, but
the dedicated worker service requires it. The callback runs at startup and then
periodically; it returns the list of recovered task records. Recovery only
marks expired leases `interrupted` and journals the transition. It does not
replay or requeue work, and it does not infer task expiry from a stale worker
heartbeat. Permission is checked when the binding is created and again when it
executes, so later grant revocation is honored. A recovery callback failure
stops supervisor startup/operation and closes registered sessions rather than
silently claiming recovery succeeded.

The launcher handles SIGINT/SIGTERM by requesting graceful shutdown; the
supervisor stops new claims, allows active synchronous handlers to finish, and
closes worker sessions. Importing the service module starts no background work.
The web application does not start specialist workers implicitly. The factory
module must be installed in the deployment environment and treated as trusted
executable configuration.


### Agent capability enforcement

SpecialistTaskWorker accepts an explicit handler_capabilities allowlist for each registered handler. Before invoking a handler for a spec-bound task, the worker verifies that every requested capability is present in that handler's trusted grant set. Missing grants, unknown handler grants, and malformed grant configuration fail closed. Capability labels in an agent spec are requests, not permissions; they never grant access by themselves. This check is a dispatch-time boundary and does not replace authorization inside individual tools or external services.


### Durable task dependencies

Tasks may be enqueued with up to 32 explicit prerequisite task IDs. Dependency edges
are inserted in the same SQLite transaction as the new task and its creation event.
The runtime requires the caller's dedicated `task:dependency` authorization for
each referenced task. Idempotency digests include dependency IDs while preserving
legacy digests for tasks without dependencies.

Workers only claim a task after every prerequisite reaches `succeeded`.
Retryable `failed` and `interrupted` attempts keep dependants queued so an
operator can explicitly retry them. A prerequisite with no successful attempt
blocks its dependants only when every leaf in its retry tree is terminally
`cancelled` or `blocked`. Dependency checks and claims are serialized in the
workflow-store transaction. This is a task-level dependency mechanism;
agent-spec dependencies remain a separate declarative specification graph.


### Retry lineage and dependency recovery

Explicit retries are recorded in `workflow_run_retries` in the same transaction
that creates the retry task and its `task.created` provenance event. Dependency
readiness follows the retry lineage recursively: a prerequisite is satisfied when
the original task or any explicitly linked retry succeeds. A dependent remains
queued while any leaf attempt in that lineage is failed or interrupted and
therefore eligible for an explicit retry. A successful attempt satisfies the
prerequisite; otherwise the dependent is blocked when every leaf attempt is
cancelled or blocked. This leaf-based rule also handles cancelled descendants
without treating an obsolete failed ancestor as an indefinitely retryable attempt.
Retries still require fresh approval where the task contract requires it.


### Agent execution-budget enforcement

The specialist worker enforces the immutable execution spec before and during
handler dispatch:

- `max_steps` is checked against the persisted task definition before invoking
  a handler.
- `max_runtime_seconds` is enforced as a wall-clock handler deadline. On expiry,
  the task is failed with `agent_runtime_budget_exceeded`; any late handler
  result is discarded and cannot complete the terminal task.
- `max_tokens` is currently enforced as a conservative UTF-8 text-byte ceiling
  for handler input and output, not as exact model-token accounting.
- Ollama and OpenAI-compatible non-streaming adapters now expose exact input and
  output token counts when the provider supplies valid usage metadata. Missing
  usage is not guessed; malformed usage is rejected.
- `AgentExecutionLoop(on_usage=...)` forwards validated usage records. Connect
  `TokenUsageTracker.record_provider_usage` as the callback and give each agent
  an isolated ledger path plus task/session ID to persist per-agent metrics.
  Provider-reported counts are marked exact; estimates remain explicitly marked.
- Streaming responses only contribute usage when the provider includes usage in
  its final response event. No count is synthesized from streamed text.
- `AgentExecutionLoop(max_total_tokens=N)` provides a strict cumulative
  token budget: every model turn must return exact provider usage, estimated or
  missing usage fails closed, and a turn that exceeds the cumulative limit is
  stopped before any proposed tools are dispatched or another model turn begins.
  The embedding layer must pass the execution spec's token budget into this
  parameter; the generic loop does not infer a task spec by itself.
- The specialist worker's `ExecutionBudget.max_tokens` remains a UTF-8 byte
  ceiling for its text-only handler contract. It must not be confused with
  provider token counts.
- Timed-out Python handlers cannot be forcibly terminated safely. They run in
  daemon threads, and each worker permits at most four outstanding agent calls;
  exhausted capacity fails closed. Built-in specialist handlers must remain
  side-effect-free. This is a deadline/result fence, not an OS process sandbox.
- `max_memory_mb` is declarative only at this stage. Hard memory/CPU isolation
  requires the separate isolated execution runner; in-process Python cannot
  provide that guarantee.

These limits do not grant capabilities or replace task authorization, lease
fencing, approval checks, or worker-session fencing.


### Wiring usage ledgers into authenticated conversations

The API runtime accepts either a shared `usage_tracker` for a single-agent
runtime or `usage_tracker_for_owner(owner_id)` alongside
`agent_loop_for_owner`. The owner ID is resolved by the authenticated
conversation service; the tracker factory is supplied by the embedding
application and must choose a private, owner-isolated ledger location. The
runtime caches one tracker per owner for its lifetime. Keep each agent's ledger
path distinct when multiple agents share an owner, and do not expose raw usage
files through public static routes.


## Immutable task ownership

New tasks created through `TaskRuntime.enqueue` persist the authenticated actor as
an immutable `owner_id` in the workflow row. The SQLite migration adds the nullable
column without guessing ownership for pre-existing records: legacy rows remain
unowned. Runtime records expose the persisted owner, and explicit retries preserve
the original owner. Idempotency digests include the owner for newly owned tasks,
while legacy unowned digests retain their historical form.

Owned tasks may depend only on tasks with the same owner. Cross-owner and
owned-to-legacy dependency edges are rejected transactionally. This is an
additive persistence boundary; it does not replace the API authorization policy.
The authenticated API must pass its verified principal as `actor_id`, and direct
store access remains a trusted internal interface.

The Docker sandbox refuses tasks without a persisted owner. Its operator-provided
workspace resolver must use `task.owner_id` and `task.task_id` to resolve a
private per-owner workspace, reject symlink/path escapes, and never trust a path
from task input or model output. Legacy unowned tasks cannot execute in the
sandbox until explicitly migrated through a separately authorized ownership
reconciliation process. Yuki does not infer or backfill owners from task contents.

Task detail reads, event streams, task listings, summaries, and user-facing
mutations are owner-scoped. A cross-owner or legacy-unowned task is denied unless
the caller has the separate `task:owner:override` capability for that task.
Global listings require the separate `task:owner:list:any` capability in
addition to `task:list`. These overrides are intended only for explicitly
trusted administrative or worker-service identities; they must not be granted
to ordinary users or model-generated agents. Worker deployments that update
tasks on behalf of their owners must receive the narrowly scoped override
through the trusted authorization policy. The store's unscoped methods remain
internal trusted-service interfaces and must not be exposed directly to clients.

## Private task workspace resolution

`core.task_workspace.TaskWorkspaceResolver` provides the default filesystem
boundary for sandbox profiles. Provision a dedicated absolute workspace root
owned by the Yuki service UID, with no group/world write permissions, and pass
that resolver to the operator-created sandbox profile:

```python
from core.task_workspace import TaskWorkspaceResolver

workspace_resolver = TaskWorkspaceResolver("/var/lib/yuki/workspaces")
```

The resolver derives opaque directory names from SHA-256 digests of the
persisted `owner_id` and durable workflow `run_id` (or an adapter `task_id`). It creates a separate private directory
for each task under its owner's namespace. It uses directory-relative opens
with `O_NOFOLLOW`, validates directory ownership and permissions, rejects
symlinked roots/children, and fails closed on platforms without the required
safe filesystem operations. It does not accept filesystem paths from task
definitions, prompts, or model output. Legacy unowned tasks are rejected.

The root must be provisioned before the worker starts; the resolver does not
create or repair an untrusted root. Mount only the resolved task directory into
the sandbox, never the account parent directory. Workspace cleanup and retention
are separate lifecycle operations and must not recursively delete paths based
on untrusted task input.

## Isolated Docker task execution

`core.sandbox_executor.DockerSandboxExecutor` is an explicit, opt-in execution
backend. It is not started by API imports and does not replace the existing
specialist worker. A deployment must provide an absolute, non-symlink Docker
CLI executable, an existing non-symlink rootless Docker Unix socket path, and
an operator-trusted `runtime_verifier(policy, image)`. The CLI receives only
that explicit `DOCKER_HOST` endpoint plus a minimal environment; it does not
inherit the API process's credentials, Docker context, or arbitrary environment.
The verifier must inspect the actual host daemon/runtime and return
`SandboxVerification` only after verifying the required controls, the exact
immutable image digest, the canonical policy digest, the configured AppArmor
profile, and a short evidence expiry. Docker's own `info` JSON is diagnostic
only and must never be used as the verifier by itself.

The executor rejects absent, expired, mismatched, or incomplete evidence before
launch. It applies a unique container name, retains Docker's default seccomp profile
(without allowing an unconfined override), and selects the configured AppArmor
profile, rootless/non-root execution, dropped Linux
capabilities, no-new-privileges, no network, read-only root, policy-governed
workspace mount, cgroup CPU/memory limits, swap equal to memory, PID limits,
and bounded tmpfs. It uses no shell, passes a minimal environment, bounds
combined stdout/stderr capture, enforces a monotonic wall-clock deadline, kills
the Docker client process group on timeout, and always attempts named-container
removal. If cleanup cannot be verified, the call raises
`SandboxRuntimeError`; the deployment must alert and reconcile the named
container before accepting more work.

This is a backend primitive, not yet a production attestation implementation:
Yuki does not ship a trusted host probe or an AppArmor profile installer. The
deployment must implement and protect that verifier out-of-process and install
the named AppArmor profile before enabling the backend. A verifier that merely
returns hard-coded booleans defeats the trust model. The executor also does
not yet implement an egress gateway, Windows/macOS isolation, VM isolation, or
cross-host scheduling. Allowlisted networking remains fail-closed. Do not wire
untrusted user-supplied commands into this executor until task authorization,
workspace ownership, and an approved command/image policy are integrated.


Worker completion and failure are fenced inside the same SQLite write
transaction that changes task state and appends its terminal event. The store
checks the expected task version, running state, exact lease owner, and
unexpired lease before allowing either transition. A worker cannot use a
successful preflight check to race a lease expiry and commit a stale result.

The workflow store's durable identifier is `WorkflowRun.run_id` (not `task_id`); the authorized executor resolves that identifier when generating labels. This keeps container metadata aligned with the durable task record used by recovery.

## Orphan container recovery

The executor labels managed containers with the non-secret task ID, worker ID,
a SHA-256 fingerprint of the persisted account owner, registered profile ID,
and immutable image digest. These labels are metadata for reconciliation, not
credentials or proof of isolation.
Sandbox orphan recovery requires the atomic session-aware lease-check API; compatibility stores without that API are treated as unknown and their containers are preserved. Before removal, recovery checks the task lease and, when the lease was acquired by a registered worker, verifies the exact persisted worker-session digest and active parent session in one SQLite read snapshot. A replacement process using the same worker ID therefore makes the old container ineligible for cleanup until the task lease is reconciled.

`core.sandbox_recovery.DockerOrphanRecovery` is an explicit operator-invoked
recovery utility. It enumerates only containers carrying the Yuki management
label, inspects each candidate, verifies the generated container name, full
container ID, complete label set, image reference and digest, then consults
the durable task store. It removes a container only when the injected callback
returns explicit `False` for the exact task, worker and owner fingerprint.
Active, unknown, malformed, uninspectable, or mismatched candidates are
preserved. Docker discovery or inspection errors fail closed. The utility
never invokes `docker prune` and is not started implicitly by importing the
API or worker service.

A deployment should construct the callback using
`durable_task_lease_is_active(store, task_id, worker_id, owner_sha256)`.
That check requires a persisted owner, matching owner fingerprint, running
state, exact lease owner, and unexpired lease. Keep recovery under an
operator-controlled maintenance identity and test it against the deployment's
rootless Docker daemon before enabling scheduled recovery.

## Durable sandbox lifecycle audit

Sandbox execution emits `task.sandbox.started` followed by one of
`task.sandbox.completed`, `task.sandbox.cancelled`, or
`task.sandbox.failed`. The specialist worker writes these events through the
task runtime, not directly to SQLite. Event payloads contain only the pinned
image SHA-256 digest, registered profile ID, Yuki-generated container name,
worker ID, exit code, elapsed milliseconds, captured output byte count, and
timeout/cancellation flags. Raw stdout/stderr, environment variables, secrets,
workspace contents, and command arguments are not copied into lifecycle events.

Appending a lifecycle event requires the current running task, matching worker
lease owner, unexpired lease, and expected task version in one
`BEGIN IMMEDIATE` transaction. Lease renewal and event append can race, so the
worker re-reads the version and retries a bounded number of times. Failure to
record the start event prevents launch; failure to record the outcome fails the
worker operation closed. Lifecycle events advance the task version, and the
worker reloads that version before its terminal task transition.

The separate `task:sandbox:audit` action is required. Worker-service identities
also need the narrowly scoped `task:owner:override` grant to act on behalf of
the task owner. Do not grant either capability to model-generated agents or
ordinary user sessions.

### Agent-to-sandbox dispatch contract

The specialist worker can opt into sandbox execution by receiving an explicit
`sandbox_executor` and an operator-owned `sandbox_profiles` mapping keyed by
immutable registered `spec_id`. A spec must request `sandbox.execute`, and the
worker's separately configured `handler_capabilities` must grant that
capability. The runtime authorization callback must also grant the worker
service actor `task:sandbox:execute` for the exact task.

Each `SandboxExecutionProfile` pins one immutable image digest, one validated
`SandboxPolicy`, one fixed command tuple, and a trusted
`workspace_resolver(task)`. Commands and workspace paths are not taken from
the task definition or model output. The resolver is deployment-owned and
must return a private workspace belonging to the task's authenticated owner;
it must not return a shared directory or a path derived from untrusted task
text. The worker checks the task is currently running under its own lease and
that the execution budget fits within the profile's runtime and memory caps.
Only successful bounded UTF-8 stdout is accepted as the specialist result.
Missing profiles, missing grants, failed authorization, invalid leases,
timeouts, nonzero exits, invalid text, or truncated output fail closed.

This integration is opt-in and does not make Docker available by default.
Deployments still need a trusted host verifier, rootless daemon, installed
AppArmor profile, owner-scoped workspace resolver, and an explicit approved
command profile before enabling any sandbox-capable agent.


### Sandbox cancellation and lease loss

During an authorized sandbox task, the specialist worker polls the durable task
record while the Docker client is running. Explicit task cancellation, lease
loss, task deletion, or inability to read the lease state causes the executor
to terminate its Docker client process group and then forcibly remove the
uniquely named container in its cleanup path. A cancellation result is not
converted into task success; the worker returns the already-cancelled task
record. Lease loss is fenced from completion. Cleanup errors remain hard
execution failures and require operator reconciliation. The cancellation
latency is bounded by the worker's polling interval plus Docker teardown time;
this is not a kernel-level instantaneous kill guarantee.


Recovery is deliberately conservative: discovery is limited to Docker's latest 1,001 matching containers and aborts if the cap is exceeded. It removes only containers Docker reports as already stopped; a running container is preserved even when its task lease appears expired, because a lease check alone cannot atomically fence a concurrent worker renewal or reclaim. Older containers outside the discovery window require a separately scoped operator review. This is a bounded cleanup pass, not a complete garbage collector.

The recovery Docker client now streams stdout and stderr with independent hard caps (1 MiB and 64 KiB) and a monotonic wall-clock deadline. It kills and reaps the Docker CLI process if either output cap or deadline is exceeded; tests cover stdout, stderr, and timeout behavior.


## Task-scoped artifact bytes

`core.task_artifacts.TaskArtifactStore` is an additive byte-storage boundary for
outputs produced inside private task workspaces. It is separate from the task
event journal: `TaskRuntime.record_artifact` records the opaque reference and
metadata only after the artifact bytes have been committed.

Construct the store with the same `TaskWorkspaceResolver` used by the sandbox
profile and an authorization callback that delegates to
`TaskRuntime.is_authorized(actor_id, "task:artifact", task_id)`. The store requires a persisted
owner and task identity, rechecks the existing `task:artifact` authorization
on every operation, and resolves every reference inside that task's own workspace. A digest from one
task is not a locator into another task's workspace.

Artifact files are immutable SHA-256-addressed blobs. Creation uses exclusive
file creation, no-follow opens, mode 0600, file and directory fsync, and bounded
writes (16 MiB maximum by default). Reads require a regular service-owned
0600 file, are bounded, and verify the content digest before returning bytes.
Only `yuki-artifact://sha256/<digest>` references are accepted; filesystem
paths and external URLs are not interpreted by this store.

A worker should call `put`, then append the returned reference with
`TaskRuntime.record_artifact` using its current task version and worker
session. If journaling fails after the bytes are committed, the bytes remain
unreferenced; do not expose them to another task or attempt unsafe cleanup.
The current resolver requires safe directory-relative open operations (including `O_NOFOLLOW`); unsupported platforms fail closed rather than falling back to path-based access. Deployments on such platforms must use a separately reviewed secure storage backend before enabling artifact storage.\n\nAutomatic garbage collection, retention expiry, cross-task deduplication, and
external object storage are intentionally not implemented. Deletion must wait
for an explicit retention/reference policy and an operator-reviewed cleanup design.


### Authorized artifact retrieval

Attach a configured `TaskArtifactStore` to `TaskRuntime.artifact_store`.
Its authorization callback should delegate to
`TaskRuntime.is_authorized(actor_id, "task:artifact", task_id)`; this keeps
the store aligned with the runtime's immutable owner checks and existing
task-artifact capability. The runtime's `get_artifact(actor_id, task_id,
reference)` first authorizes the task, then searches the complete paginated
task event history for that exact reference, and only then asks the store to
resolve bytes in the task's own workspace. Journal scanning is paginated and
capped at 10,000 events per retrieval request. A valid digest alone is not enough
to retrieve an artifact: the reference must be journaled on that task.

Task event and task result payloads continue to expose opaque references and
metadata, never filesystem paths or artifact bytes. The authenticated ASGI adapter is `api.task_artifacts.AuthenticatedTaskArtifactAPI`.
Pass the configured runtime as `task_runtime=` to `build_conversation_runtime`
to enable `GET` and `HEAD /v1/tasks/{task_id}/artifacts/{sha256}`. The route
derives the actor from the bearer session, delegates all ownership and journal
checks to `TaskRuntime.get_artifact`, returns an opaque attachment filename,
and sets `private, no-store` and `nosniff` response headers. The artifact store's
16 MiB maximum bounds response size. Without the optional `task_runtime`
argument, existing API deployments are unchanged.


### Recovery health and process lifetime

Recovery health is scoped to one `SpecialistWorkerSupervisor` process instance. Attempt counters and UTC attempt/success timestamps are in-memory operational telemetry; they reset when a replacement supervisor process is constructed and are not a durable recovery audit. The durable task event journal remains the source of truth for task interruption and recovery outcomes.

Recovery callback failures are fail-fast: the supervisor records the exception class (not its potentially sensitive message), marks recovery as `failed`, and unwinds the run loop while closing registered worker sessions. Its terminal snapshot intentionally reports `lifecycle_state="closed"` together with `health_state="degraded"` so operators can distinguish a failed recovery shutdown from a clean `health_state="stopped"`. The failed callback is not automatically retried by that supervisor instance. A new process may construct a new supervisor, but operators should investigate the failure and reconcile task state before restarting service; expired task leases are still recovered as durable `interrupted` events and are never automatically replayed.


## Authenticated approval-session enforcement in worker deployments

The generic `yuki-workers` launcher does not construct authentication, task,
registry, coordinator, or worker objects. It imports the configured
`YUKI_WORKER_SUPERVISOR_FACTORY` and validates the returned supervisor's
recovery callback and shared `TaskRuntime`; it cannot infer which database
the factory selected or whether approval-session claim fencing is enabled.

For deployments that use `BuiltInAuthService` and require approval-session
revocation to fence queued work, the trusted factory must explicitly construct
its task runtime with
`automation.authenticated_task_runtime.build_authenticated_task_runtime(auth_service, authorize=...)`.
That helper binds `WorkflowRunStore` to `auth_service.database_path` and
unconditionally enables `require_active_approval_sessions=True`. The factory
must then pass that exact runtime object to the coordinator, every specialist
worker, and `runtime.build_recovery_callback(actor_id=...)`, and configure
`WorkerRegistry` against the same SQLite file for atomic worker-session claim
fencing. The normal worker factory permission checks still apply; the helper
does not grant service-actor permissions.

Do not treat the helper's existence or its unit test as proof that a deployment
uses it. Before enabling the service, inspect the actual configured factory and
verify at startup/integration-test time that:

1. the auth service, workflow store, and worker registry resolve to the same
   SQLite file;
2. `runtime.store.require_active_approval_sessions` is literally true;
3. all workers, the coordinator, and the recovery callback reference the exact
   same `TaskRuntime` instance;
4. an approval created by a real authenticated session becomes unclaimable
   after that session is revoked or expires; and
5. the service starts and shuts down through the packaged launcher without
   bypassing its preflight checks.

No built-in deployment factory is supplied by the generic launcher. Until an
operator's actual factory passes these checks, describe active approval-session
claim fencing as deployment-unverified, not as an end-to-end worker-service
guarantee. Deployments using a different authentication system need a separately
reviewed transactional session-authority design; do not point the helper at a
different database or weaken strict mode to make startup succeed.


The packaged launcher also supports the explicit deployment guard
`YUKI_REQUIRE_ACTIVE_APPROVAL_SESSIONS=true` (accepted truthy values:
`1`, `true`, `yes`, `on`). When enabled, the launcher rejects a supervisor
before worker startup unless every registered worker's exact shared
`TaskRuntime.store` has `require_active_approval_sessions=True`. The setting
defaults to false for compatibility with deployments using other authentication
authorities. Invalid setting values are rejected. This is a configuration
preflight, not proof that the runtime uses the intended auth database: the
operator must still use the authenticated runtime helper and verify the
database identity and revoked/expired-session behavior in deployment tests.


Strict-mode preflight also compares each registered worker's
`WorkerRegistry.database_path` with its shared workflow store using filesystem
identity (`os.path.samefile`) before any worker adapter starts. This prevents a
multi-worker supervisor from partially registering workers before discovering
a split registry/workflow database. The adapter repeats this check at startup.
Combined with `build_authenticated_task_runtime`, this validates the
auth/workflow/registry storage chain only when the operator uses that helper;
the generic launcher cannot prove that the selected SQLite file contains the
intended authentication tables or that revocation behavior is correct.


### Coordinator composition boundary

`SpecialistAgentCoordinator` is an optional explicit composition dependency
of `SpecialistWorkerSupervisor`. When supplied as `coordinator=...`, the
packaged `yuki-workers` preflight verifies that its `runtime` is the exact
same object as the recovery callback runtime. Each registered worker is
independently checked against that runtime before any worker adapter starts.
A mismatch closes the supervisor and rejects startup.

Factories that use the coordinator should construct the supervisor as follows:

```python
supervisor = SpecialistWorkerSupervisor(
    workers,
    recovery_callback=runtime.build_recovery_callback("worker-service"),
    coordinator=coordinator,
)
```

The coordinator's own `database_path` stores planning/agent-registry metadata;
it is not a substitute for the workflow/worker-registry SQLite authority file.
Do not require those metadata tables to share the workflow database merely
because the coordinator shares the `TaskRuntime` object.

The coordinator argument is optional for deployments that do not use
`SpecialistAgentCoordinator`. A coordinator hidden inside an operator factory
or another application process cannot be discovered automatically; such a
deployment must pass the actual coordinator instance into the supervisor to
receive this preflight protection. Repository audit still found no built-in
production `YUKI_WORKER_SUPERVISOR_FACTORY` implementation, so this contract
does not by itself prove a deployed factory is using the intended instance.
A real packaged-launcher integration test with the deployment's factory
remains necessary.


### Coordinator dispatch/cancellation race fencing

Coordinator subtask dispatch now claims a row with a conditional
`pending|dispatching -> dispatching` update before creating a runtime task.
The runtime's stable idempotency key makes concurrent advances converge on one
task. Attaching the task ID is conditional on the row still being dispatching;
if cancellation won, the dispatcher compensates by cancelling the newly
created task. Cancellation of an unassigned row is also conditional on
`task_id IS NULL`; if a dispatcher attached a task after the cancellation
snapshot, cancellation reloads and cancels that task instead of orphaning it.
Status reconciliation uses compare-and-set updates so stale snapshots cannot
resurrect a cancelled or terminal subtask.

This provides eventual compensation for a dispatch already in flight: a
`cancel_plan` call may return while an enqueue operation is still blocked, but
the dispatching call must cancel the task after enqueue returns. Deployments
should monitor in-flight dispatch operations during shutdown.


### Retry/cancellation race fencing

A failed subtask is conditionally reserved as `retrying` before the runtime retry
is created. Concurrent retry callers use the same original task version, so
TaskRuntime's version-scoped retry idempotency key converges them on one new
task. The coordinator attaches that task only while the subtask remains
`retrying`. If plan cancellation changes the row first, the retry operation
cancels the newly created run as compensation rather than replacing the
cancelled/terminal plan state. Cancellation treats a `retrying` row as a
cancellation intent even though its original task is already failed. A retry reservation left by a process crash can
be resumed safely using the same runtime idempotency key.



### Specialist plan dispatch and retry crash recovery

The coordinator uses durable reservation states to recover a process that exits
between the coordinator database write and the TaskRuntime write:

- A subtask reserved as `dispatching` with no attached task ID is eligible for
  another authorized `advance()`. Dispatch reconstructs the bounded task
  definition and repeats the same plan/subtask idempotency key. If the prior
  process created the task but did not attach its ID, TaskRuntime returns that
  existing task; the coordinator then attaches its ID with a status-conditional
  update.
- A subtask reserved as `retrying` retains the original failed task ID. An
  authorized repeat of `retry_subtask()` uses the original task's immutable
  version and TaskRuntime's stable `retry:{task_id}:{version}` idempotency key.
  This either creates the missing retry or returns the retry already created
  before the crash.
- Cancellation remains terminal. Recovery is entered only for `dispatching`
  or `retrying` rows; cancelled rows are never changed back to active states.
  If cancellation wins while a task creation call is in flight, the caller
  compensates by cancelling the detached task rather than reattaching it.

These are explicit, owner-authorized recovery operations, not a background
scheduler. Operators must call `advance()` or `retry_subtask()` after restart
to resume an in-flight reservation. The coordinator and TaskRuntime databases
must remain durable and shared as configured. Regression tests cover crashes
before and after each task creation boundary and cancellation non-resurrection;
they are committed but require exact-head CI execution before verification.


If the assigned specialist is disabled after a dispatch task was durably created
but before its task ID was attached, `advance()` performs an owner-scoped
idempotency lookup and validates the existing task's name, definition, and
dependency edges against the persisted plan. It may attach that already-created
task, but it does not create new work for a disabled specialist. If cancellation
wins the attachment race, the detached task is compensated by cancellation.


The plan status refresh intentionally skips `retrying` rows. While a retry is
being created, the row still points to the original failed task; copying that
task's `failed` state back into the plan would erase the retry reservation and
cause the retry caller to compensate a valid replacement run. The reservation
remains authoritative until retry attachment or cancellation resolves it.


Plan cancellation now claims each non-terminal subtask under an immediate
SQLite write transaction by moving it to the intermediate `cancelling` state.
This makes the task ID used for cancellation authoritative: if retry attachment
wins first, cancellation sees and cancels the replacement task; if cancellation
wins first, the retry's conditional attachment fails and its caller compensates
the replacement run. Dispatch and dependency evaluation treat `cancelling` as
non-dispatchable, so downstream work cannot reopen while cancellation is pending.

The intermediate state is deliberately not terminal. If the process exits after
the durable claim but before TaskRuntime cancellation, a later authorized
`cancel_plan()` call selects the stored task ID again and resumes cancellation.
Unexpected runtime errors leave the row in `cancelling`; it becomes
`cancelled` only after runtime cancellation succeeds or a concurrent terminal
transition is observed. A `WorkflowConflict` alone is not treated as proof of a
terminal task: the coordinator re-reads the owner-scoped task and keeps the
cancellation reservation pending if the task is still active, allowing a later
call to retry cancellation with its current version. When the coordinator task ID was not attached before a
crash, cancellation uses the stable dispatch idempotency key to find and cancel
the detached run. It also checks the version-scoped retry key when the row still
references the original failed task, so a detached retry replacement is not
left executable. This is an explicit recovery operation, not an automatic
background reconciler, so operators must invoke `cancel_plan()` after restart
for plans with pending cancellation reservations.



### Persisted coordinator state validation

Plan reads validate persisted lifecycle states against the coordinator's known
state machine and decode capability, permission, and dependency collections
as bounded, duplicate-free JSON string arrays. Malformed JSON, invalid array
shapes, invalid task references, and unknown lifecycle states raise a bounded
`AgentPlanError` instead of being exposed as a partially trusted plan.
This is fail-closed validation, not a database-wide repair or migration tool:
operators must preserve the database, inspect the affected row, and repair it
through a reviewed migration or restore before resuming coordinator operations.



### Coordinator schema initialization and migrations

Coordinator construction acquires an SQLite `BEGIN IMMEDIATE` transaction
before inspecting or changing its schema. This serializes additive migrations
across processes sharing the same database and ensures a failed migration is
rolled back rather than leaving a partially applied sequence of DDL changes.
SQLite's configured busy timeout bounds lock waiting; deployments should still
treat initialization lock timeouts as startup failures and investigate database
contention rather than starting with a partially initialized coordinator.


The workflow store and worker registry also initialize the shared
`automation_workers` table under `BEGIN IMMEDIATE`. Their schema definitions
must remain compatible: both components use the same columns and status
constraint. A mixed-startup regression test exercises concurrent construction
against one fresh database so future changes do not introduce incompatible
table definitions or startup races.


### Connection-level SQLite integrity settings

Foreign-key enforcement is connection-local in SQLite. The coordinator, workflow
store, and worker registry therefore enable `PRAGMA foreign_keys=ON` whenever
they open a connection, rather than relying on a one-time database setting.
The worker registry currently has no foreign-key declarations of its own; this
keeps its connection behavior consistent and prevents future declared
constraints from silently running unenforced.


### Foreign-key integrity regression coverage

The workflow-store regression suite verifies that an orphan task-event insert is
rejected with foreign-key enforcement enabled and that
`PRAGMA foreign_key_check` reports no violations in the initialized database.
The coordinator suite separately verifies connection-level foreign-key
enforcement and checks its persisted plan tables for violations. These are
test-time integrity assertions; they do not replace operational database
backup, restore, and integrity-check procedures.


Workflow recovery also has regression coverage for an abrupt interruption
(`KeyboardInterrupt`) while appending the corresponding audit event. The test
asserts that closing the interrupted SQLite connection rolls back the lease
state transition and leaves no partial interruption event. This exercises
connection-level rollback behavior; it is not a substitute for process-kill
and filesystem/power-loss testing on the deployment storage stack.


The coordinator regression suite also injects an abrupt interruption immediately
after `TaskRuntime.enqueue` has durably created a task but before the coordinator
attaches its task ID. A subsequent authorized `advance()` must discover the
owner-scoped idempotent task, attach that same run, and leave exactly one run
for the plan/subtask key.


A cancellation-vs-dispatch regression test pauses the dispatcher after the
runtime has durably created its idempotent task but before the coordinator
attaches the task ID. The test cancels the plan during that window, then lets
the dispatcher resume. Cancellation must remain terminal, the detached runtime
task must be cancelled, and the dispatcher must not attach or resurrect it.

The cancellation recovery tests also cover the opposite crash boundary: the
runtime cancellation commits successfully, then the coordinator process is
interrupted before it can finalize the durable subtask state. The row remains
`cancelling`; a later authorized `cancel_plan()` observes the already-terminal
runtime task and safely finalizes the row without issuing a second cancellation.



### Partial multi-subtask cancellation recovery

Plan cancellation processes subtasks independently and records each unsettled row as
`cancelling` before invoking TaskRuntime. If cancellation fails for one subtask,
that row remains resumable and later subtasks are left untouched for that call.
A subsequent authorized `cancel_plan()` skips already-terminal subtasks, resumes
the `cancelling` row, and continues through the remaining non-terminal rows.
This prevents a partial failure from reopening completed cancellation work or
silently abandoning later subtasks. The regression test injects a one-time
runtime cancellation failure on the second subtask, then verifies that recovery
cancels only the unsettled work and does not re-cancel the first task.
