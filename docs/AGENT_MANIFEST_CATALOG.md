# Versioned specialist-agent manifests

`automation.agent_catalog.AgentManifestStore` is the governance foundation
for a future specialist-agent catalog. It stores immutable, versioned manifest
documents with a canonical SHA-256 content digest.

## Manifest contract

Each manifest contains exactly:

- `agent_id`: stable bounded identifier
- `name`: display name
- `version`: numeric semantic version in `major.minor.patch` form
- `capabilities`: 1–32 unique capability identifiers
- `action`: currently restricted to the existing specialist worker's
  `emit` action
- `permissions`: up to 32 unique, bounded permission identifiers

Unknown fields, malformed versions, unsupported actions, duplicate values,
and oversized documents are rejected. Capability and permission values are
metadata declarations; they do not grant runtime authorization.

## Lifecycle and trust boundaries

A submitter can create a new immutable version in `pending` state. A separate
trusted reviewer can approve or reject it by supplying the expected digest.
Review uses a transaction and compare-and-set state check, so stale reviews
cannot overwrite a prior decision. Rejected versions become terminal
`revoked` records. A new version requires a new version identifier.

Approval is catalog governance only. It does not register an agent with
`SpecialistAgentCoordinator`, install a provider handler, grant permissions,
enable routing, or execute code. Runtime installation remains a separate,
explicitly authorized deployment operation. This separation prevents a
catalog submission or approval from becoming executable code.

The digest is a content-integrity identifier, not a cryptographic publisher
signature or proof of publisher identity. Reviewer authorization must be
enforced by the API/application boundary before calling `review`.

## Storage

The store uses private SQLite storage and is intended for a single host with
local filesystem semantics. Multi-host deployments need a shared transactional
database and distributed coordination before using this store across workers.


## Authenticated application API

When `agent_coordinator` and `agent_manifest_store` are explicitly injected
into `build_conversation_runtime`, the shared ASGI runtime mounts the
authenticated manifest API:

- `POST /v1/agent-manifests`: any authenticated owner may submit a manifest;
  the owner identity comes from the session, never request JSON.
- `GET /v1/agent-manifests`: requires `agents:read` and returns approved
  manifests only.
- `GET /v1/agent-manifests/pending`: requires `agents:manage`.
- `GET /v1/agent-manifests/{agent_id}/{version}`: approved manifests require
  `agents:read`; pending/revoked records are visible only to their owner or
  an administrator.
- `POST /v1/agent-manifests/{agent_id}/{version}/review`: requires
  `agents:manage` and a digest-bound approval/rejection decision.
- `POST /v1/agent-manifests/{agent_id}/{version}/revoke`: requires
  `agents:manage` and the exact approved manifest digest.
- `GET /v1/agent-manifests/{agent_id}/{version}/audit`: owner/admin or
  authorized registry readers can inspect bounded audit history.

Submission, review and revocation are committed atomically with their
metadata-only audit events. The API never treats a manifest as executable
code. Built-in admin accounts receive `agents:read` and `agents:manage`;
operators receive `agents:read`; ordinary users may submit but cannot browse
or review the catalog. The API remains unavailable unless the caller
explicitly injects the coordinator and catalog into the application runtime.


## Explicit specialist activation

Approval and activation are separate control-plane transitions. An approved
manifest is still not executable and does not automatically register a worker.

The host must construct an `AgentActivationRegistry` with an explicit mapping
from agent IDs to `TrustedHandlerBinding` instances. Each binding contains a
host-owned callable plus the maximum capabilities and permissions the host is
willing to grant. Manifest declarations must be subsets of that ceiling.
Manifest JSON never supplies import paths, source code, commands or handler
implementations.

The activation store pins an exact approved version and content digest. It
supports explicit activate, compare-and-set rollback, guarded deactivation,
active-state inspection and bounded audit history. Every worker invocation
that is configured with this registry resolves the current pin against the
catalog again; a revoked manifest, changed digest, missing host binding or
authority escalation fails closed. When activation enforcement is enabled,
the worker's fallback handler map is not used as an alternate execution path.

Authenticated API routes (mounted only when the coordinator, catalog and
activation registry are explicitly injected):

- `POST /v1/agent-activations/{agent_id}`: administrator-only activation,
  requiring the exact approved version and digest.
- `GET /v1/agent-activations/{agent_id}`: read-only active pin inspection.
- `GET /v1/agent-activations/{agent_id}/audit`: read-only activation audit.
- `POST /v1/agent-activations/{agent_id}/rollback`: administrator-only
  digest-bound rollback with expected active-version compare-and-set.
- `DELETE /v1/agent-activations/{agent_id}`: administrator-only guarded
  deactivation requiring the current version and digest.

This is trusted in-process handler selection, not a process or container
sandbox. Untrusted third-party skill or agent code must remain disabled until a
separate isolated execution boundary, pinned artifact verification and
revocable execution lease are implemented.


## Agent health and finite worker supervision

`AgentHealthStore` records private SQLite heartbeats for each worker/agent
pair. Snapshots aggregate multiple workers, distinguish healthy, degraded and
stale signals, and retain stale records for diagnostics. Heartbeats are bounded
to a finite set of validated agent IDs and error codes. A heartbeat is a
liveness signal only; it does not prove provider availability, task quality,
readiness, or that a process is isolated.

`WorkerSupervisor.run_cycle()` remains a finite, explicitly invoked recovery
and task-processing cycle. `run_forever()` is an opt-in service lifecycle
that must be run inside a host-managed process with an explicit stop event.
It publishes bounded health state, applies bounded exponential backoff, and
stops on authorization failure or a configured consecutive-error threshold.
It does not create a hidden thread or process, forcibly cancel in-flight
provider calls, or automatically restart a process. Heartbeat persistence
failures do not stop task processing, but operators must monitor the health
store independently.

## Desired-state reconciliation

`AgentDeploymentSupervisor` persists operator desired state with generation
compare-and-set and an audit record. An active desired state must reference a
currently approved digest and a trusted host handler binding within its
authority ceiling. Reconciliation compares desired state to the current
activation pin and fresh worker heartbeats; it only reports bounded status and
operator actions. It never starts, stops, restarts, activates, deactivates, or
replays work.

A revoked or otherwise invalid candidate is reported as
`activation_invalid`, distinct from a valid but not-yet-activated desired
version (`activation_drift`). A desired stop remains
`deactivation_required` until an authorized operator deactivates the pin.
SQLite stores are single-host/local-filesystem components; multi-host
deployment requires shared transactional persistence and distributed
coordination.


When an `AgentDeploymentSupervisor` is explicitly injected alongside the
same activation registry and specialist coordinator, the authenticated API
also exposes:

- `PUT /v1/agent-deployments/{agent_id}`: administrator/operator with
  `agents:manage` sets desired `active` state using an expected generation,
  exact approved version and digest, or desired `stopped` state using the
  expected generation.
- `GET /v1/agent-deployments/{agent_id}`: `agents:read` observes current
  reconciliation state without triggering deployment side effects.
- `GET /v1/agent-deployments`: `agents:read` lists a bounded set of managed
  deployment states.
- `GET /v1/agent-deployments/{agent_id}/audit`: `agents:read` reads bounded
  desired-state audit history.

The API records desired state only. It never performs activation, process
launch, shutdown or restart; those remain explicit operations of the trusted
deployment host and activation API.


## Host-injected worker process management

`WorkerProcessManager` starts and cooperatively stops only a
`WorkerSupervisor` whose worker is configured with the exact same activation
registry and whose every configured specialist currently resolves to an
approved host handler. The host supplies the process adapter and its
process-shareable stop event. The manager never constructs shell commands,
chooses an executable, imports agent code, restarts an exited worker or
replays uncertain tasks.

The adapter must return a process handle only after OS process creation and
must expose `is_alive()` and `join(timeout)`. Startup verifies that the
returned process is alive; immediate exit or a failed liveness check triggers
cooperative cleanup and startup failure. This is process-start verification,
not application readiness. Worker heartbeats and provider health remain
separate checks.

Shutdown sets the stop event and waits for the configured grace period. If a
provider call is still in flight, the process may remain in `stopping` state;
the manager does not force-kill it. Exited handles can be pruned but are never
automatically restarted. The adapter is a host trust boundary: production
must supply and validate a real OS process implementation, process isolation,
environment/secret policy, and platform-specific behavior. The fake adapter
used in unit tests is not a production process implementation.


## Explicit specialist worker deployment composition

`build_specialist_worker_deployment` composes the task runtime, trusted
handler mapping, activation registry, heartbeat store, worker, finite-cycle
supervisor and host-injected process manager into one deployment object.
Construction verifies that every configured specialist currently resolves
through the supplied activation registry and has no process/task side effects.
The same activation registry is enforced at worker execution and process
startup; the same health store is used by the worker supervisor.

The returned deployment exposes explicit `start()`, cooperative `stop()`
and process-liveness `health()` operations. Construction does not start a
thread or process. `health()` reports only process-manager liveness and must
not be interpreted as provider readiness, task success or security
attestation. The supplied process adapter remains a host trust boundary and
must provide actual process isolation and secret/configuration policy.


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

This is an in-process authority boundary. Handlers and downstream tool adapters
must still enforce the supplied effective grants at each privileged operation.
It is not an OS sandbox or a substitute for per-tool authorization.


## Specialist manifest governance console

Administrators can review pending submissions in the web workspace. The panel
uses `GET /v1/agent-manifests/pending`, displays manifest identity, version,
declared capabilities, requested permissions, submitter, submission time and
content digest, and loads per-version audit events only on explicit request.
Approve and reject actions require browser confirmation and submit the exact
catalog digest to the review endpoint. The server independently enforces
`agents:manage` and digest/state compare-and-set semantics.

A review decision changes catalog governance state only. Approval does not
activate a manifest, grant its requested permissions, install executable code
or launch a worker. Activation remains a separate administrator operation
guarded by the host handler authority ceiling and manifest-scoped grants.

The administrator-only `GET /v1/agent-manifests/governance` endpoint returns a
bounded catalog view including pending, approved and revoked states. The UI
shows approved/revoked history and allows digest-guarded revocation after
explicit confirmation. Revocation changes catalog state; it does not delete
the activation pin or forcibly stop a handler already in flight. The activation
resolver fails closed on subsequent resolutions after revocation. An
administrator must separately deactivate or replace the stored pin. SQLite
catalog and activation state remain single-host stores.


## Process readiness, POSIX adapter and worker fleet

The host process adapter contract now includes process-shareable stop and
readiness events. `WorkerProcessManager` reports a worker as running only
after the child process signals that `WorkerSupervisor.run_forever` has
initialized and published its running health state. It separately detects
immediate process exit, exit before readiness, readiness timeout and
liveness-check failure. An unready process that ignores cooperative shutdown
remains tracked as `starting_failed_stopping` for operator follow-up.

`PosixMultiprocessingWorkerAdapter` provides a real POSIX child process using
the `fork` context and process-shared events. It refuses to fork unless called
from the single-threaded main thread. Start the fleet before starting API,
telemetry or provider threads. This adapter is intentionally POSIX-only; there
is no thread fallback. A Windows host or a multithreaded host must supply a
separately designed spawn-based child bootstrap that reconstructs runtime
dependencies inside the child.

Forking is still a deployment-specific trust boundary: provider SDK clients,
database libraries and other native resources may not be safe to inherit after
initialization. Run deployment smoke tests with the exact provider/runtime
combination and initialize clients only at a safe point. The adapter does not
provide container isolation, OS sandboxing, CPU/memory limits, filesystem
confinement or secret isolation.

`SpecialistWorkerFleet` validates every member's activation and manager state
before starting the first process, starts in declared order, and requests
cooperative rollback in reverse order if a later start fails. Shutdown is also
requested in reverse order. Rollback is best-effort, not transactional: an
in-flight provider call can leave a process in a stopping state. Structured
errors report started, stopped and unresolved workers; the host must not claim
clean shutdown while any worker remains unresolved.

Use `start_posix_worker_fleet()` from `automation.worker_host_bootstrap`
during the single-threaded main bootstrap and register
`stop_worker_fleet()` with the host's graceful shutdown hook. These functions
are explicit and are not called automatically by importing modules or by the
lightweight `main.py` launcher.


## Structured fleet lifecycle reports and durable audit

`automation.worker_fleet_observability` provides report-producing wrappers for
explicit fleet start/stop operations and point-in-time health summaries.
Lifecycle reports include UTC timestamp, operation, outcome, started/stopped
worker IDs, unresolved worker IDs and per-worker results. Health reports count
running, stopped/not-managed and unresolved process states. These are
process-liveness signals only, not provider availability, task success or
business readiness.

For durable lifecycle history, construct
`WorkerFleetAuditStore(database_path)` and pass it as `audit_store` to
`start_worker_fleet_with_report` and `stop_worker_fleet_with_report`. The
store uses private single-host SQLite, bounded JSON payloads, fixed capacity,
deterministic connection cleanup and a SHA-256 hash chain. History is
paginated; `verify_integrity()` checks sequence continuity, canonical payloads,
links and entry hashes.

The hash chain is tamper-evident, not immutable: an attacker able to rewrite
the complete database can recompute it. Stronger forensic retention requires
signed checkpoints or export to independently controlled immutable storage.
At capacity, new events fail closed; the store never silently deletes history.

Lifecycle operations happen before report persistence. If audit persistence
fails, the returned report contains `audit_recorded=false` and the sanitized
`audit_write_failed` code. The operation is never repeated because its audit
write failed; operators must treat that gap as an operational incident. Do not
place secrets, task payloads, provider responses or credentials in lifecycle
reports.


## Unified specialist operations overview

The web workspace provides an on-demand point-in-time overview of approved
manifest versions, distinct specialist identities, active activation pins,
pending reviews and revoked versions (administrator only), worker process
counts, and fleet audit entry/capacity metadata. It composes existing
authenticated read endpoints; it does not add a privileged aggregate API or
broaden role permissions.

Activation reads are issued in bounded batches of eight. Non-administrators do
not request pending-review or full governance catalog data. The overview
degrades per subsystem: unavailable catalog, activation, fleet or audit reads
are shown as unavailable rather than represented as healthy or zero.

The overview does not automatically run full audit-chain verification because
that scans the complete ledger. It is refreshed on demand and is not a live
health guarantee. Detailed review, revocation, activation and worker lifecycle
controls remain in their separate panels and continue to be enforced by
server-side permissions.


## Specialist activation operator panel

The web workspace lists approved manifest versions and resolves each
specialist's current activation pin. Administrators can explicitly activate
or deactivate an exact approved version using its catalog digest; each change
requires browser confirmation and the server independently enforces
`agents:manage`. Users with `agents:read` receive a read-only view.

Activation pins trusted host handler bindings. It does not install code, load
manifest-supplied executable paths, launch workers or guarantee that a worker
is running. Deactivation makes subsequent worker resolution fail closed but
does not forcibly terminate an in-flight handler. The panel refreshes after a
change and on explicit refresh; it does not poll or automatically activate.
Activation state remains separate from manifest review and worker process
lifecycle.
