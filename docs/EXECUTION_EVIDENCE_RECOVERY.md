# Durable execution evidence recovery

## Lifecycle

Gate-first coding execution can stage its bounded stdout/stderr payload in the
same SQLite database file used by `WorkflowRunStore` before the task transitions
to `succeeded`. The staging record is immutable for an owner/task pair and
contains the byte length and SHA-256 digest. Recovery reads are authorized for
the task owner and are permitted only after the authoritative workflow state is
`succeeded`; stored bytes are re-hashed before release.

`ExecutionEvidenceStager.list_recoverable_tasks()` provides a bounded, owner-scoped
candidate list using a separate `agent:evidence:recover:list` permission. It
returns only tasks whose authoritative state is `succeeded`; candidate scanning
is capped independently from the returned batch.

`ExecutionEvidenceRecovery` promotes the staged bytes through
`ReviewEvidencePersister.persist_content()`, validates that the resulting
evidence receipt is bound to the exact task and staged digest, then attaches
the immutable reference to the completed task journal. A retry accepts only
the exact already-attached reference/digest/metadata tuple. A conflicting
attachment fails closed. Recovery never re-runs the coding task.

## Trusted composition boundary

`build_gate_first_recovery_scheduler()` in
`automation/gate_first_recovery_composition.py` composes the durable
`WorkflowRunStore`, owner-scoped `ExecutionEvidenceStager`, separate
`ReviewEvidenceStore`, evidence persister, recovery service, finite supervisor,
and authenticated scheduler. It rejects a runtime backed by a different
workflow store and rejects aliasing the staging/workflow database with the
review evidence vault.

The factory requires application-owned callbacks for principal-to-owner
resolution, staging authorization and task-state lookup, evidence-vault
authorization and task-state lookup, approved-review membership, and audit.
Those callbacks are security-critical adapters, not defaults. Recovery-cycle observation requires `recovery_observe_authorize`; stale marking and stale resolution require separate `recovery_cycle_interrupt_authorize` and `recovery_cycle_resolve_authorize` adapters. None is inferred from evidence-staging permissions. The factory does
not create a web endpoint, background thread, cron job, queue consumer, or
scheduler identity. The host application must provide and operate those pieces.

## Recovery-cycle observability

The trusted composition installs `RecoveryCycleLedger` in the workflow database.
Each finite cycle reserves one owner-scoped active record before work begins,
updates its heartbeat between tasks, and records terminal status and timestamps.
A partial unique index prevents overlapping active or stale cycles for one owner.
The ledger can mark cycles stale after a bounded heartbeat age; stale detection
is an explicit operator/scheduler action, not an automatic background thread.
A stale cycle continues holding the uniqueness lock until an operator with the
separate `agent:recovery:cycle:resolve` permission explicitly resolves it as
interrupted. Merely marking a heartbeat expired cannot start replacement work.
Completed summaries include attempted/recovered/failed counts and a coarse
failure category.
It deliberately omits task IDs, staged bytes, exception messages, and stack
traces. Reading and writing summaries requires the explicit
`agent:recovery:observe` authorization action through the dedicated
`recovery_observe_authorize` adapter. Marking a heartbeat-expired cycle stale
requires the dedicated `recovery_cycle_interrupt_authorize` adapter and
`agent:recovery:cycle:interrupt` action. Releasing a stale-cycle lock requires
the separate `recovery_cycle_resolve_authorize` adapter and
`agent:recovery:cycle:resolve`; neither observation nor stale marking alone
can release the uniqueness guard.

The cycle report exposes the persisted cycle ID. A ledger write failure is
surfaced to the scheduler caller rather than silently claiming the cycle was
recorded. Interrupted cycles retain their recorded counts; stale cycles are marked with
a `heartbeat_expired` category. A stale cycle must be investigated before an
operator starts replacement work. This is a durable operational lifecycle
primitive, not a replacement for security audit events or a full
metrics/alerting backend. The supervisor accepts a trusted application cancellation probe and checks it
between tasks, recording a cooperative shutdown as `interrupted` with completed
work counts. The authenticated scheduler only forwards this callback; the host
must not expose it as a caller-controlled request field. It cannot stop a recovery call already in progress. Hard execution
deadlines still require a cancellable worker/process boundary; the ledger
heartbeat alone cannot terminate work.

## Bounded process runner foundation

`automation/bounded_process_runner.py` provides a spawn-based primitive for
running a trusted importable `module:callable` handler with a parent-owned
deadline, bounded JSON input/output, cooperative parent cancellation, and
terminate-then-kill cleanup. Handler identifiers must be present in a fixed
operator-supplied allowlist established when the runner is constructed; a
request cannot select an arbitrary import path. On POSIX, the child calls `setsid()` before loading the handler and signals a
parent-side readiness event only after the dedicated session/process group is
established. Timeout, cancellation, and final cleanup signal the entire process
group (TERM, then KILL if it remains) and reap the direct child. This contains
ordinary subprocess descendants that inherit the group; a regression test
spawns a real subprocess and verifies it is no longer running after timeout.
The child remains a multiprocessing daemon, which also prevents nested Python
`multiprocessing` children. This is not a security boundary against a handler
that deliberately escapes into a new session/process group, and process-group
cleanup does not survive an abrupt parent/host crash. There is not yet
restart-safe OS process identity, cgroup/systemd containment, or Windows Job
Object support; the runner currently fails closed on non-POSIX platforms.
A result is accepted only after the direct child exits normally with code 0;
a child that sends a result but remains alive or exits abnormally is treated as
failed. Startup failures close both pipe endpoints. Child exceptions are reduced
to a generic failure envelope; exception text and tracebacks are not sent to the parent.

This primitive is not yet wired into `ExecutionEvidenceRecovery` or the
authenticated scheduler. It does not itself provide tenant authorization,
durable cycle fencing, OS resource limits, filesystem/network isolation, or
a security sandbox. Handler paths and payloads must be selected by trusted
application configuration, never by model or tenant request data. Production
integration must compose the handler's trusted stores/adapters inside the
child process and add OS/container restrictions, worker identity, durable
outcome reconciliation, and crash/restart tests before claiming in-flight
recovery can be safely terminated.

## Durable child-process execution journal

`BoundedProcessExecutionLedger` stores child-attempt lifecycle records in a
SQLite database using the repository's private SQLite path preparation. The
composition host should pass the existing workflow database path so process
attempt metadata shares the established durable storage boundary; the ledger
does not create a second workflow database. Records contain owner and execution
identifiers, a trusted handler identifier, input/result SHA-256 digests,
timestamps, status, and coarse failure categories. Payloads, credentials,
handler import paths, exception messages, and task output are not persisted.

Reservations bind an execution identifier to one owner, handler identifier,
and immutable input digest. Exact terminal outcome retries are idempotent;
conflicting retries fail. The owner-scoped reconciliation operation considers old reserved or
running attempts only after a timezone-aware cutoff. It now requires an
operator-supplied `confirm_process_stopped(owner_id, execution_id)` adapter.
Only an exact boolean `True` from that host supervisor permits the ledger to
mark an attempt `interrupted`; false, exceptions, and unavailable host state
leave it untouched. A stale heartbeat is a candidate-discovery signal, never
proof that an operating-system process died. This adapter must verify the
execution's host-owned process identity and containment boundary, not trust a
tenant/model assertion or the ledger's age alone.

The new `automation/process_identity.py` module provides Linux-only
identity capture and conservative liveness verification using an operator
host ID, kernel boot ID, PID, `/proc/<pid>/stat` start ticks, process-group ID,
and session ID. It requires the child to own its dedicated session. A live or
reused PID, a surviving process group, a host/boot mismatch, or unavailable
inspection fails closed. It does not kill processes.

`BoundedProcessExecutionLedger.register_process_identity()` now persists this
identity in additive nullable SQLite columns and rejects conflicting retries.
The registration is owner-authorized and limited to a reserved execution.
The runner now supports an opt-in two-phase startup: the child creates its
dedicated session and signals readiness, then blocks before importing the
allowlisted handler. The parent captures the Linux process identity and invokes
a trusted `on_process_started` callback; only after that callback returns does
the parent release the child's start gate. A callback failure leaves the handler
unexecuted and the parent tears down the child process group. The callback can
register the identity in the ledger and transition the reserved record to
running before releasing execution.

`BoundedProcessExecutionService` now composes the runner and durable ledger.
Its operator-owned handler registry maps stable handler IDs to paths already
present in the runner allowlist. It reserves the owner/handler/input digest,
registers the captured process identity, marks the record running, and only
then releases the child. It records bounded success digests and coarse failure
categories. A repeated execution ID cannot be used to replay an execution that
has advanced beyond reservation.

The service is a tested library boundary, not yet the deployed recovery
scheduler. The scheduler still uses its existing in-process recovery path;
application authentication, host identity provisioning, service lifecycle,
and process-stop verification remain host-application responsibilities.


The execution ledger now exposes a narrowly scoped internal process-identity
lookup requiring `agent:process:reconcile`. Ordinary owner listings do not
include PID, boot, or host identity. `HostProcessStopVerifier` binds that
lookup to an operator-configured host ID and uses Linux procfs plus process
group inspection. Durable identity registration now rejects non-Linux hosts
before spawning a child, rather than failing after process startup; missing identity, host/boot mismatch, PID reuse, permission
errors, and inspection failures all fail closed. Its regression tests are
included in the execution-evidence workflow.

`build_host_verified_process_ledger` constructs the ledger and
`HostProcessStopVerifier` together, binding the verifier to the same ledger
instance and an operator-supplied host ID. The companion
`build_host_verified_process_execution_service` additionally composes the
bounded runner, that ledger, the same host ID, and the operator handler registry
so normal service construction cannot accidentally use mismatched host IDs. Abandoned reconciliation processes
at most 100 candidates by default (configurable to 1–500), avoiding an
unbounded host-inspection sweep. A durable per-owner rotating cursor advances
across candidates even when a process is still alive or host inspection fails,
so early unverifiable attempts cannot permanently starve later candidates. A reservation without registered process
identity is deliberately not considered stopped by this host verifier; it
requires separate trusted startup-cleanup evidence or operator intervention.

The execution service composes the runner and ledger as a library
boundary, but is not yet wired into the gate-first recovery scheduler or a
deployed application service. The host must still provide distinct execute,
observe, and reconcile permissions, operator-owned host identity provisioning,
and a supervisor that verifies the exact child process group is gone before
restart reconciliation. The process-group implementation remains Linux/POSIX
specific and is not a substitute for cgroup/container isolation or crash-safe
host supervision.

## Authenticated user-to-owner resolution

`AuthenticatedUserRecoveryOwnerResolver` provides a narrow adapter for the
built-in authentication service. It accepts a short-lived principal envelope
containing the resolved user and session token, revalidates the token against
the auth store at cycle invocation, verifies that the session still resolves
to the same user, and permits only configured account roles (admin/operator
by default). It then calls an application-owned `owner_for_user(user_id)`
mapping. The mapping must consult the authoritative tenant/workspace
membership source; it must not infer owner IDs from request data, usernames,
or model output.

The adapter fails closed on revoked/expired sessions, user mismatch,
unauthorized roles, mapping errors, or malformed owner IDs. It does not create
a tenant-membership database, grant the recovery role, or expose a public API.

The existing `core/local_owner_identity.py` is not a substitute for this
mapping: it creates a private identifier for local CLI conversation storage
and explicitly is not an authentication credential or a network identity.
Likewise, `ConversationApplicationRuntime.owner_id` is an optional local
conversation-store scope, not an authoritative tenant-membership registry.
Neither is wired into this recovery adapter.
The host application must explicitly provision the appropriate account role
and supply the real membership resolver. Tests cover session revocation,
principal mismatch, role denial, and mapping failures.

## Integration requirements and limitations

- `ExecutionEvidenceStager` and `ReviewEvidenceStore` must use durable,
  access-controlled storage with appropriate backup and retention policies.
- `GateFirstCodingWorker` now requires an evidence stager at construction and
  validates both staging and recovery methods. The trusted composition must
  still configure owner-scoped stage, recover, and recovery-list permissions.
- `GateFirstCodingRecoverySupervisor` runs a finite batch for one explicitly
  supplied owner and reports per-task successes/failures. It does not create a
  background thread or schedule itself; an application scheduler or operator
  must invoke `run_cycle()` using a trusted owner identity.
- The worker/recovery service actor must be authorized for task reads and
  completed-evidence attachment. The task owner must be authorized to stage,
  recover, and register evidence. Review evidence reads require a separate
  review-scoped permission and approved-manifest membership.
- Staged bytes are retained after promotion. Define and enforce a retention
  policy only after the evidence vault's retention and audit requirements are
  established; do not delete staging records merely because promotion returned.
- The evidence payload is bounded to 2 MiB. Output exceeding the worker's
  configured execution-output limits must be rejected rather than truncated
  silently or treated as complete evidence.

This is a persistence and recovery primitive, not a claim that a production
reconciliation scheduler, retention worker, or fully wired application
composition is already deployed.

## Application lifecycle integration gate

The current ASGI ConversationRuntime owns conversation-resource startup and
shutdown only. It does not own a recovery scheduler, and the recovery
composition factory intentionally does not start threads, timers, queue
consumers, or background tasks. Do not start recovery from the ASGI lifespan
until the host has an explicit deployment-level scheduler contract.

There are two distinct invocation modes, and they must not be conflated:

- **Operator-triggered cycle:** a short-lived authenticated user principal may
  be resolved by AuthenticatedUserRecoveryOwnerResolver immediately before a
  bounded cycle. The session is revalidated at invocation time.
- **Background service cycle:** a long-running scheduler must not retain or
  periodically reuse a human bearer token. It requires a separately provisioned
  workload identity, explicit execute/observe/interrupt/resolve permissions,
  and an operator-owned mapping from that workload identity to exactly one
  tenant or an explicitly enumerated tenant scope. No such workload identity
  or authoritative tenant-membership registry is currently composed by
  ConversationRuntime.

Before enabling background recovery, the host integration must provide all of
the following:

1. An authoritative tenant/workspace membership resolver backed by the
   application's real membership source. Account role alone is not tenant
   membership and must not be treated as it.
2. A workload identity and narrowly scoped authorization policy for scheduled
   execution. A user session token is not a durable scheduler credential.
3. A single scheduler owner per deployment scope, with durable cycle fencing
   retained across process restarts. Multiple ASGI workers must not each start
   an independent loop.
4. Bounded cadence, per-cycle task and scan limits, heartbeat policy, and
   cooperative cancellation. Shutdown must stop new cycles, signal the active
   cycle, await its bounded completion, and leave an interrupted/stale cycle
   fenced if completion cannot be confirmed.
5. Startup reconciliation that verifies the prior host process group is gone
   before resolving abandoned process records or stale cycle locks. A stale
   heartbeat alone is not proof that the worker stopped.
6. Explicit operator procedures and audit events for stale-cycle inspection
   and resolution. Recovery must not silently clear a stale lock on startup.
7. Integration tests covering duplicate scheduler startup, concurrent ASGI
   workers, session/workload identity revocation, shutdown during a task,
   process crash, restart reconciliation, and tenant isolation.

Until these prerequisites are supplied by the host deployment, keep recovery
as an explicitly invoked bounded library operation. Do not add a placeholder
background task, infer tenant ownership from user_id, or claim that ASGI
startup/shutdown integration is complete.

## Worker actor labels are not workload credentials

The existing GateFirstWorkerAuthorizer and local worker runtime use configured
service actor IDs to separate internal worker actions from operator actions.
These IDs are authorization labels inside a trusted process; they are not
bearer credentials, proof of process identity, or a deployable workload
identity protocol. In particular, the local runtime explicitly documents its
operator identity as local-only, and its static worker actor name must not be
reused as a hosted scheduler secret.

The recovery scheduler already accepts an opaque principal through a trusted
resolver, so a future deployment can integrate its actual workload identity
provider without changing the scheduler's tenant boundary. The resolver must
validate the provider's credential or workload attestation, enforce the
dedicated recovery permission set, and map the authenticated workload to an
explicit tenant scope. Until a real provider and membership source are
selected by the host deployment, do not mint a home-grown token or treat a
static actor string as authentication.

## Deployment target assessment

The repository currently documents three different runtime contexts, none of
which is a deployed gate-first recovery service:

- The Docker image in `docker/Dockerfile` starts `main.py` as the guarded
  terminal runtime. Its README explicitly describes it as a convenience image,
  not a sandbox or hosted worker deployment.
- `automation/local_worker_runtime.py` is opt-in local wiring. It creates no
  scheduler, daemon, or background thread and runs work only when explicitly
  invoked.
- `deploy/systemd/yuki-host-runtime-inventory.service.example` is a hardened
  Linux service example for host-runtime inventory. It is not a recovery
  service and does not establish a reusable workload identity contract.

No Kubernetes manifests, Helm chart, cloud task definition, hosted scheduler
configuration, or recovery-specific deployment unit was identified in the
repository inventory. The project also documents external-SSD and desktop
usage, so a hosted multi-tenant scheduler must not be assumed to be the
deployment target.

### Recommended first deployment scope
### Current release decision

For the current MVP, keep gate-first recovery as an explicitly invoked library
operation; do not ship an unattended systemd worker yet. A single-host Linux
service is the preferred future deployment experiment, but the repository does
not yet have a trusted local operator-to-owner mapping or a workload identity
bootstrap contract. The existing `local-operator` and
`yuki-worker-service` strings are authorization labels inside the local
specialist runtime, not proof of OS identity or authority to operate
gate-first recovery.

The first supported integration must therefore be an application-owned
operator action that:

1. authenticates the operator using the existing session service and
   revalidates that session at recovery time;
2. resolves the operator to one canonical owner through an explicit
   application-owned mapping (never `user_id == owner_id` by assumption);
3. constructs the recovery scheduler with trusted authorization, task-state,
   evidence-vault and audit adapters;
4. invokes one bounded cycle with fixed server-side task and scan limits;
5. returns only the bounded cycle summary and cycle ID, not evidence bytes or
   internal exception details; and
6. exposes stale-cycle marking/resolution only through separate, audited
   operator permissions.

No such endpoint or UI action is currently wired. The authenticated owner
resolver is an adapter requiring a real `owner_for_user` mapping callback;
it is not itself a tenant-membership database. Until the application supplies
that mapping and the operator action is integration-tested, the recovery
scheduler must remain unavailable to end users. Hosted multi-tenant scheduling
and unattended local scheduling are both deferred.


Evaluate a **single-host Linux systemd recovery worker** as the first
operational target, but do not deploy it yet. This is the narrowest target
consistent with the existing Linux process-identity implementation and
systemd service precedent. Keep it separate from the interactive CLI and
ASGI conversation runtime. It must use a dedicated OS account, private
state/database paths, restrictive systemd sandboxing, and a workload identity
that is provisioned outside tenant-controlled configuration.

Before implementing that unit, the deployment owner must decide whether the
first release is strictly single-tenant/local or hosted multi-tenant. For a
local single-tenant deployment, an operator-owned local service identity and
workspace mapping can be configured by the installer, with no public endpoint.
For hosted multi-tenant deployment, require a real identity provider and
authoritative tenant membership source; do not reuse the local static actor
IDs or infer tenant ownership from a human account ID.

Do not add a systemd unit that starts the current scheduler until its
authorization adapters, process reconciliation, shutdown behavior, and
operator stale-cycle procedure are implemented and covered by integration
tests. The existing service example is a hardening reference, not a
copy-and-rename deployment recipe.

### Owner-mapping source audit

The current repository does not contain an authoritative user-to-workspace or
user-to-tenant membership store that can safely back `owner_for_user`.
`BuiltInAuthService` stores accounts and sessions, but its schema has no
workspace membership or tenant ownership relation. Its role field grants
application-wide roles; it is not a tenant membership record.

`core/local_owner_identity.py` persists a random `local-*` identifier for
local CLI conversation scoping. Its own contract explicitly says the value is
not an authentication credential and is never accepted from network requests.
It must not be repurposed as a hosted owner resolver or inferred from an
authenticated user's ID.

Consequently, there is no safe implementation of `owner_for_user` to wire
today. The next prerequisite is a deliberate product decision about the
ownership model (single local profile versus multiple workspaces/tenants),
followed by a durable membership source and explicit provisioning/revocation
operations. Resolver tests with a stub callback validate the adapter contract
only; they do not establish that a real membership system exists.


## Explicit authenticated operator API

`api/recovery.py` provides an optional ASGI boundary mounted by
`build_conversation_runtime()`. The endpoint is `POST /v1/recovery/cycles`.
It is mounted but returns `recovery_unavailable` until the host application
injects a `GateFirstAuthenticatedRecoveryScheduler` built with trusted
authorization, task-state, evidence, audit, and principal-to-owner adapters,
and a separate `recovery_authorize` callback. The callback is an explicit
application policy decision for the recovery action; an admin/operator role
alone is not sufficient. Missing or failing authorization fails closed.

The endpoint revalidates the bearer session, permits only the `admin` and
`operator` application roles, and passes an
`AuthenticatedRecoveryPrincipal` to the scheduler. The scheduler's owner
resolver revalidates the session again and must return an authoritative
canonical owner identity. The HTTP body must be empty; caller-supplied owner
IDs, task IDs, handler names, and limits are rejected. Task and scan limits
are fixed by trusted server configuration and bounded at construction.

The response contains only the durable cycle ID, status, and bounded counts.
It does not expose task IDs, staged output, exception text, or stack traces.
No scheduler thread or recurring job is started. The API action is synchronous
and finite. `ConversationRuntime.close()` sets a thread-safe shutdown signal
that the supervisor checks between tasks, so an in-flight cycle stops
cooperatively and records an interrupted outcome. This does not forcibly
terminate a task already being recovered; host shutdown must still allow the
bounded in-flight operation to finish. Until the host supplies a genuine
owner mapping and all recovery adapters, the endpoint remains unavailable.


## Durable workspace membership authority

`core/workspace_membership.py` adds `SQLiteWorkspaceMembershipStore` to the
same SQLite database used by `BuiltInAuthService`. It is the durable source
for user-to-workspace membership; `core/local_owner_identity.py` remains a
local CLI conversation scope and is not reused as tenant identity.

The store supports explicit workspace creation (creator becomes owner),
member/admin assignment, membership revocation, workspace disablement, and
owner-scoped membership listing. Every mutation requires a trusted
authorization callback and an active account in the auth database. Member
assignment also requires an existing active target account. The final active
workspace owner cannot be revoked.

For the current single-workspace MVP, configure
`AuthenticatedUserRecoveryOwnerResolver(owner_for_user=membership_store.resolve_unique_workspace_for_user, ...)`.
The resolver returns a workspace ID only when the user has exactly one active
membership in an active workspace. Zero or multiple active memberships fail
closed; multi-workspace selection needs an explicit, separately authorized
workspace-selection flow and is intentionally not inferred from request data.

This is a persistence primitive, not a complete workspace administration API.
The host must still supply trustworthy authorization policy for workspace
creation and membership administration, and should audit those administrative
actions before enabling them for end users.


## Authenticated workspace administration API

When a host application supplies both \`workspace_memberships\` and a trusted
\`workspace_authorize(user, action, workspace_id)\` callback to
\`build_conversation_runtime\`, Yuki mounts the optional authenticated workspace
API. Supplying only one dependency is rejected.

Routes:
- \`POST /v1/workspaces\` — create a workspace; the authenticated creator
  receives the initial owner membership.
- \`GET /v1/workspaces/me\` — list the authenticated user's active workspace IDs.
- \`POST /v1/workspaces/{workspace_id}/members\` — grant an existing active
  account the \`member\` or \`admin\` membership role.
- \`DELETE /v1/workspaces/{workspace_id}/members/{user_id}\` — revoke membership.
- \`DELETE /v1/workspaces/{workspace_id}\` — disable a workspace.
- \`GET /v1/workspaces/{workspace_id}/audit\` — read bounded membership audit
  events.

Every route requires a live bearer session and an exact-True action decision
from the host callback. Mutations are independently authorized again by the
membership store's trusted callback. Request bodies cannot supply actor or
workspace ownership. The store verifies active actor/target accounts and
records workspace creation, grants, revocations, and disablement in the same
SQLite transaction as the mutation. Audit rows are append-only under database
triggers; this is application-level tamper resistance, not an external
tamper-proof audit service.

The host must implement the callbacks against its actual authorization policy.
Do not authorize all authenticated users by default. For initial provisioning,
the deployment operator must deliberately configure who may create workspaces
and manage each workspace. Multi-workspace recovery selection remains
fail-closed until an explicit workspace-selection contract is added.


### Workspace ownership transfer

The workspace administration API supports
`POST /v1/workspaces/{workspace_id}/owner` with exactly
`{"user_id": "<existing-active-member>"}`. The host policy must explicitly
allow `workspace:owner:transfer`; the store independently requires the
authenticated actor to be the current active workspace owner and the target
to be an active member with an enabled account. The transaction demotes the
previous owner to admin, promotes the target to owner, and appends one immutable
audit event atomically. The target cannot be an outsider or the current owner.


### Explicit workspace selection for recovery

`POST /v1/recovery/cycles` requires exactly one request field, `workspace_id`. The endpoint validates its shape and passes the selected ID alongside the authenticated principal; the ID itself is not authority. The host's `authorize_recovery(user, workspace_id)` callback must make a workspace-scoped policy decision. The configured `AuthenticatedUserRecoveryOwnerResolver` must also receive a `workspace_for_user` adapter backed by `SQLiteWorkspaceMembershipStore.resolve_workspace_for_user`. That adapter revalidates active account, membership, and workspace state before returning the selected workspace as recovery owner. Non-member or inactive selections fail closed. The unique-membership resolver remains available for non-HTTP callers, but the HTTP recovery endpoint requires explicit selection.
