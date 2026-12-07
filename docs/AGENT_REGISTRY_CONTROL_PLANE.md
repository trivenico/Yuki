# Specialist agent registry control plane

Yuki has one persistent specialist registry: the `specialist_agents` table
owned by `SpecialistAgentCoordinator`. The authenticated API is an adapter
over that registry and does not maintain a second catalog.

## Routes

- `GET /v1/agents` — list sanitized agent IDs, names, actions, capabilities,
  and enabled state.
- `POST /v1/agents` — register an agent. Requires
  `agent_id`, `name`, `capabilities`, `action`, and `enabled`.
- `PATCH /v1/agents/{agent_id}/enabled` — enable or disable a registration.

Only the `admin` role receives `agents:manage`. Both `admin` and
`operator` receive `agents:read`; ordinary users receive neither. The API
checks both the authenticated permission set and the coordinator's trusted
authorization callback. Either layer can deny an operation.

The API accepts only `emit` actions, bounded identifiers, at most 32
capabilities, and bounded JSON bodies. It never accepts executable code,
arbitrary handler references, Python module names, or permission grants from
the client. Agent permissions are deliberately not returned in list responses.
New registrations begin with an empty permission set and therefore cannot
satisfy specialist tasks that require elevated permissions.

## Runtime wiring

Pass the configured `SpecialistAgentCoordinator` as
`agent_coordinator` to `build_conversation_runtime`. The registry API is
mounted only when this trusted dependency is supplied.

The coordinator remains responsible for deterministic capability routing,
plan persistence, dispatch authorization, and task creation. The worker
factory continues to validate enabled registry entries before building
handlers.

## Health and operational status

This registry API reports configuration state, not process liveness. An enabled
agent is not necessarily backed by a running worker or available model provider.
Worker health remains owned by `WorkerSupervisor` snapshots and deployment
monitoring. A later health endpoint must aggregate explicitly injected worker
health snapshots rather than infer health from the enabled flag.

The registry currently uses SQLite and is suitable for one host with a local
filesystem. Multi-host control planes need shared transactional storage and
coordinated deployment/worker lifecycle management.

## Worker liveness

An optional `AgentHealthStore` records one heartbeat per worker/agent pair.
Construct it with a private SQLite path, pass it to `WorkerSupervisor` as
`agent_health_store`, and pass the same store to
`build_conversation_runtime(agent_health_store=...)`. The API exposes
`GET /v1/agents/health` to admin and operator principals.

Health states:

- `unknown`: no worker has ever reported a heartbeat for this registered agent
- `healthy`: at least one worker has a fresh `running` heartbeat
- `degraded`: no fresh running worker exists, but a fresh degraded heartbeat does
- `stale`: heartbeat records exist but none are fresh (including a cleanly stopped worker)

The default freshness window is 90 seconds. Multiple workers are aggregated:
one fresh running worker is enough for healthy status. The API returns active
worker count and a stable error code, never exception text or provider secrets.
Stopped and stale records are retained for operational diagnosis.

Telemetry persistence is best-effort and must not interrupt task execution.
Consequently, absence of a heartbeat means unknown/stale, not proof that the
worker process is down. The heartbeat reports supervisor process liveness only;
it does not probe an LLM provider, prove a handler is usable, or provide
per-agent task success metrics. Those require explicit provider probes and
task outcome instrumentation before they can be reported accurately.

This health signal does not automatically disable or reroute agents. Routing
continues to use the coordinator's enabled/capability/permission registry.
Automatic health-aware routing needs a separate policy with hysteresis and
operator override to avoid oscillation during transient provider failures.

## Worker startup readiness

The host process adapter must create a process-shareable stop event and
readiness event and pass both to the manager-owned worker target. The target
sets readiness only when `WorkerSupervisor.run_forever` publishes its
initialized `running` state. Process creation by itself is not readiness.

The manager waits for this handshake within a bounded timeout and also checks
whether the process exits while startup is pending. It distinguishes immediate
process creation failure, exit before readiness, and readiness timeout. On
timeout it requests cooperative stop. If the process remains alive after the
shutdown grace period, it remains tracked as
`starting_failed_stopping` so an operator can inspect it or request stop again.

This handshake confirms supervisor initialization, not successful provider
access, task completion, or readiness of every downstream integration. Provider
health and task outcomes remain separate signals. The production adapter must
implement genuinely process-shared events; in-process test doubles do not
validate cross-process semantics. No automatic restart or uncertain-task replay
is performed.

## POSIX multiprocessing adapter

`PosixMultiprocessingWorkerAdapter` is a concrete single-host adapter for
POSIX deployments. It uses Python's `fork` multiprocessing context and
process-shared events, and returns the actual child-process handle. It does not
accept commands, executable paths, or environment settings from agent
manifests.

The adapter deliberately refuses to fork unless called from the main thread
while the host has exactly one active thread. Forking a multithreaded API server
can inherit locked state and deadlock; therefore this adapter must be started
during a single-threaded deployment bootstrap, before web servers, telemetry,
or provider libraries create threads. It is not suitable for starting workers
on demand inside an already-running threaded API process.

The worker runtime and configured handler callables are inherited from the
parent process. Deployments must ensure secrets and open resources are handled
appropriately across fork, initialize external clients safely, and keep all
SQLite databases on the same host/local filesystem. The adapter is not a
container boundary or a security sandbox. For Windows, non-POSIX hosts,
threaded bootstrap, or stronger isolation, implement a separate spawn/container
adapter with an importable child bootstrap that reconstructs trusted
dependencies inside the child. Do not silently fall back to threads.

The integration test exercises a real child process, cross-process readiness,
and cooperative stop. It does not establish production suitability for every
provider SDK or application host; those require deployment-specific smoke tests.
Forced termination is used only in test cleanup, never by the runtime manager.


## Multi-worker deployment lifecycle

`SpecialistWorkerFleet` groups already-composed, activation-validated worker
deployments. It starts workers in declared order and requests cooperative
shutdown in reverse order. If a later worker fails startup, the fleet requests
cooperative stop for each worker it had already started and raises a structured
`WorkerFleetStartupError` containing the failed worker, successfully started
workers, confirmed stopped workers, and unresolved workers.

Fleet rollback is best-effort, not transactional: an in-flight handler may
remain alive beyond the shutdown grace period. Such workers are reported as
unresolved and must be inspected and stopped by an operator. The fleet never
force-kills a process, restarts a worker, or replays a task. Start the fleet
during the POSIX adapter's single-threaded bootstrap phase, before starting
threaded API servers or provider clients. Health snapshots report process
liveness only.


## POSIX host bootstrap and fleet preflight

Use `start_posix_worker_fleet(fleet)` from
`automation.worker_host_bootstrap` during the host's single-threaded main
bootstrap, before starting the API server, telemetry exporters, or provider
clients that may create threads. The helper rejects non-main-thread and
multi-threaded invocation, and rejects deployments that do not use the
concrete POSIX multiprocessing adapter. There is no thread fallback.

Before creating the first child, the fleet revalidates every worker's trusted
activation binding and confirms that no member is already managed. This
prevents a later invalid specialist from being discovered only after earlier
workers have started. Each process manager repeats its own activation check
at launch, and the worker rechecks activation before each handler invocation;
revocation can still race with startup, so per-task enforcement remains
authoritative.

Register `stop_worker_fleet(fleet)` with the host's graceful shutdown hook.
It requests cooperative stops in reverse fleet order and returns a result for
every member. A `stopping` or `stop_failed` result is not a confirmed shutdown;
the host must keep the process alive long enough for follow-up inspection and
must not report a clean shutdown while workers remain unresolved.


## Structured fleet lifecycle and health reports

`automation.worker_fleet_observability` provides report-producing wrappers for
explicit fleet start and stop operations, plus a point-in-time health summary.
Lifecycle reports include an ISO-8601 UTC timestamp, operation, outcome,
started/stopped worker IDs, unresolved worker IDs, and per-worker results.
They can be converted to JSON-compatible dictionaries with `as_dict()`.

The health summary reports running, not-managed/stopped, and unresolved
process counts. A mixed running/stopped fleet is degraded; an exited or
otherwise unexpected process state is unresolved. These are process-liveness
signals only—not provider availability, task success, or business readiness.
Reports are in-memory operation results, not a durable event log; persist them
through the host's approved audit/telemetry pipeline if durable history is
required. Never infer a clean shutdown from a requested stop: only a confirmed
`stopped` result counts as stopped.


## Durable worker-fleet lifecycle audit

For durable lifecycle history, construct
`WorkerFleetAuditStore(database_path)` from
`automation.worker_fleet_audit` and pass it as `audit_store` to
`start_worker_fleet_with_report` and `stop_worker_fleet_with_report`.
Each completed lifecycle operation is appended transactionally with a
monotonic local sequence, event ID, UTC timestamp, bounded JSON payload,
previous-entry hash, and SHA-256 entry hash. Use `list_events()` for paginated
operator history and `verify_integrity()` to validate the local chain.

The chain is **tamper-evident, not immutable**. A party able to rewrite the
entire database can recompute the chain, and deletion of the complete history
cannot be detected from that database alone. For stronger forensic guarantees,
export signed checkpoints or ship events to separately controlled immutable
retention. This SQLite store is single-host/local-filesystem only.

Audit persistence happens after the worker lifecycle action. If the audit
write fails, the report returns `audit_recorded=false` and the sanitized
`audit_write_failed` code. The lifecycle operation is never repeated or
automatically retried because the audit write failed; operators must treat
the audit gap as an operational incident. The audit store records only
bounded lifecycle metadata and must not be used to persist secrets, handler
inputs, provider responses, or credentials.


## Authenticated worker-fleet operator API

`AuthenticatedWorkerFleetAPI` in `api.worker_fleet` is an optional ASGI
wrapper. The host must explicitly inject the configured fleet, the same
`WorkerFleetAuditStore` used by lifecycle reporting, and the authentication
service. It exposes:

- `GET /v1/worker-fleet` — point-in-time process-liveness summary and per-worker state.
- `GET /v1/worker-fleet/audit?after_sequence=0&limit=100` — bounded audit history.
- `GET /v1/worker-fleet/audit/verify` — local hash-chain integrity verification.
- `POST /v1/worker-fleet/stop` — cooperative fleet stop, requiring
  `workers:manage` and exact JSON body `{"confirm":true}`.

Read operations require `workers:read` or `workers:manage`; stop requires
`workers:manage`. Startup is deliberately not exposed over HTTP: it remains
a single-threaded trusted host-bootstrap action. Stop is a consequential
operation and is never invoked by GET. A failed shutdown returns HTTP 409
with per-worker unresolved outcomes. All responses are non-cacheable.

The API wrapper is not active until the host composes it into the ASGI stack.
The audit store and fleet must be shared with the host lifecycle integration;
creating a separate store would fragment operational history. Health is
process liveness only. Audit verification is local tamper detection, not proof
against a full database rewrite. This API is not a distributed multi-host
control plane; SQLite and the injected fleet are single-host.


## Worker fleet operator dashboard

When the host explicitly injects both a validated `SpecialistWorkerFleet` and
its `WorkerFleetAuditStore` into `build_conversation_runtime`, Yuki mounts
the authenticated `/v1/worker-fleet` operator API and exposes a worker-fleet
panel in the existing web workspace. Supplying only one dependency is rejected.
Hosts that do not configure a fleet keep the API unavailable; no worker is
created, started, or stopped by dashboard rendering.

The panel displays a point-in-time process-liveness snapshot, per-worker
states, audit-chain verification, and a user-triggered page of recent lifecycle
events. Refresh and history reads are explicit; the panel does not poll or
start workers. The cooperative stop control is shown only to an administrator
in the current UI, while the API independently enforces `workers:manage`
and an exact `{"confirm":true}` request. The read endpoints independently
enforce `workers:read` or `workers:manage`. UI visibility is not an
authorization boundary.

The stop confirmation warns that shutdown is cooperative and does not cancel
or replay tasks. A stop response may report `audit_recorded=false` if audit
persistence failed after the lifecycle operation; the UI surfaces that
condition and does not retry the stop. Audit verification is tamper-evident,
not immutable. Fleet lifecycle and SQLite audit storage remain single-host
features; multi-host operation requires shared transactional storage and
distributed coordination.


## Specialist activation operator panel

The web workspace lists approved specialist manifests from
`GET /v1/agent-manifests` and resolves each agent's current active pin through
`GET /v1/agent-activations/{agent_id}`. Administrators can explicitly
activate or deactivate an exact approved version using its catalog digest.
Each change requires a browser confirmation; the server independently checks
`agents:manage` and validates the version/digest against the approved
catalog. Other users with `agents:read` receive a read-only view.

Activation pins trusted host handler bindings; it does not install code, load
manifest-supplied executable paths, launch workers, or guarantee that a worker
is running. Deactivation causes subsequent worker resolution to fail closed;
it does not forcibly terminate an in-flight handler. Existing worker runtime
checks remain authoritative before each handler invocation. The UI refreshes
the catalog and activation state after a change and on explicit page refresh;
it does not poll or automatically activate anything.


## Specialist manifest governance review console

Administrators can review pending submissions in the web workspace. The panel
uses `GET /v1/agent-manifests/pending`, displays the immutable manifest's
identity, version, declared capabilities, requested permissions, submitter,
submission time and SHA-256 digest, and loads per-version audit events on
explicit request. Approve and reject actions require a browser confirmation
and submit the exact catalog digest to the existing review endpoint; the
server independently enforces `agents:manage` and digest/state compare-and-set
semantics. Non-administrators receive no pending-submission data.

A review decision changes catalog governance state only. Approval does not
activate a manifest, grant its requested permissions, install executable
code, launch a worker, or bypass the separate activation and host capability
controls. Audit history is displayed as text and is not treated as immutable
or cryptographically tamper-proof. The panel refreshes explicitly and after
a review; it does not poll or automatically decide submissions.


## Specialist catalog history and revocation

The administrator governance panel also reads the complete bounded manifest
catalog from `GET /v1/agent-manifests/governance`. This endpoint requires
`agents:manage` and returns pending, approved and revoked records for
operator review. Per-version audit events remain available through the
existing audit endpoint. Approved versions can be revoked with the existing
digest-guarded revocation action after explicit confirmation.

Revocation changes catalog state; it does not delete the active-version row
or forcibly stop a handler already in flight. The activation resolver checks
that the pinned catalog version remains approved, so subsequent resolutions
fail closed after revocation. The stored pin remains visible until an
administrator separately deactivates or replaces it. The UI explicitly warns
when the version being revoked is the currently pinned version and refreshes
the activation view after revocation. SQLite catalog and activation state are
single-host stores; this workflow does not claim distributed atomicity.


## Unified specialist operations overview

The web workspace includes a point-in-time overview combining approved
manifest versions, distinct specialist identities, activation pins, pending
reviews and revoked versions (administrator only), worker process counts, and
worker fleet audit integrity. The summary uses existing authenticated read
endpoints; it does not introduce a privileged aggregate API or broaden role
permissions. Activation reads are issued in bounded batches of eight to avoid
unbounded fan-out as the catalog grows.

The overview degrades per subsystem: unavailable catalog, activation, fleet,
or audit reads are shown as unavailable rather than represented as healthy or
zero. Non-administrators do not request pending-review or full governance
catalog data. Refresh is explicit and the summary is not a live-health
guarantee. Detailed review, revocation, activation, and lifecycle controls
remain in their separate panels and continue to be enforced by server-side
permissions.


## Manifest-scoped effective authority

Trusted host handler bindings define the maximum capabilities and permissions
available to a specialist identity. Activation validates that the immutable
approved manifest's requested grants are subsets of that host ceiling.
Resolution then returns a new handler binding narrowed to exactly the
manifest's declared capabilities and permissions; it does not expose the
host's unused authority ceiling to the specialist. The approved manifest digest
remains pinned and is revalidated at resolution time, so a changed or revoked
version cannot retain effective authority. Host policy reductions therefore
fail closed.

This is an in-process authority boundary: handlers and any downstream tool
adapters must still enforce the supplied effective grants at each privileged
operation. It is not an OS sandbox or a substitute for per-tool authorization.
