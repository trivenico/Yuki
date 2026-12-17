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


## Explicit worker deployment composition

`build_specialist_worker_deployment()` is the single composition entry point for a host-managed specialist worker. It receives the existing `TaskRuntime`, approved activation registry, health store, trusted host handler mapping and host process adapter. It wires one `SpecialistTaskWorker`, one `WorkerSupervisor` and one `WorkerProcessManager` around those exact shared dependencies. Construction is side-effect free: no process is started and no task is claimed until the host explicitly calls `deployment.start()`.

The deployment exposes explicit `start()`, cooperative `stop()` and process-liveness `health()` methods. `health()` reports process-manager state only; it does not assert task, provider or application readiness. The process adapter must start an isolated host process and invoke the worker target with the supplied stop event. The stop event must be process-shareable. No generic adapter is shipped because process creation, spawn semantics, resource limits, secret handling and OS isolation are host-specific. A fake adapter in tests is not a production process implementation.

The canonical `main.py` remains a lightweight dispatcher. It selects the CLI or integrated terminal and does not import or start optional worker processes at import time. Worker deployment is composed in this dedicated host boundary; a future production service entry point must explicitly provide the real process adapter and durable storage configuration before starting workers.


## Manifest-scoped effective specialist authority

Trusted host handler bindings define the maximum capability and permission ceiling for a specialist identity. Activation verifies that an immutable approved manifest requests only grants within that ceiling. Resolution returns a fresh handler binding with the same trusted host callable but capabilities and permissions narrowed to exactly the manifest's declared grants; unused host authority is never exposed as the specialist's effective authority. The catalog digest is revalidated during every resolution, so revocation or a changed host policy fails closed for subsequent invocations.

This is an in-process authority boundary, not an OS sandbox. Downstream privileged adapters must independently enforce the effective permissions at every operation. A change racing an already-running handler cannot retroactively undo work already authorized; each subsequent privileged operation must resolve current authority again.


## Hosted web application composition

The canonical web launcher now composes the specialist registry, immutable manifest catalog, host-trusted activation bindings, private heartbeat store, desired-state supervisor and specialist-tool audit store during explicit `yuki web` startup. It registers the 100 curated specialist profiles plus four shared family roles using the existing provider-backed text-only handlers. Host handler bindings are supplied by application code; manifest data cannot define executable handlers. New manifests start pending and no specialist is activated automatically.

This web composition is intentionally a control plane, not an always-on worker service. The hosted `TaskRuntime` denies task operations until a separate owner-scoped execution service is implemented. No process adapter is silently selected, no worker is launched, and desired-state reconciliation never starts or restarts a process. Heartbeat status remains unknown/stale until a separately configured host worker publishes it. The audit API is reachable, but the audit ledger remains empty until a manifest-authorized tool gateway is explicitly wired into a real specialist handler. This distinction prevents the presence of a dashboard or registry from being mistaken for live execution readiness.


## Web manifest governance console

The web workspace exposes a Specialist Governance panel backed by the authenticated manifest and activation API. Users with `agents:read` can inspect approved manifests and check activation state; authenticated users may submit a built-in specialist manifest for review. Administrators with `agents:manage` can approve/reject pending manifests, explicitly activate/deactivate a specialist against the exact approved digest, and revoke a manifest. Submission, approval, activation and revocation remain separate explicit steps. The UI never auto-approves or auto-activates, and uses text-only DOM rendering for all manifest fields.


## Local Brain execution uses the same activation registry

The local Brain application runtime now opens the same hosted manifest and activation database paths and reconstructs the same trusted provider-backed handler bindings. Local task workers receive that exact activation registry and health store. Consequently, a manifest approved and activated in the authenticated web governance panel is the same digest/activation state checked by the local Brain worker; an inactive or revoked specialist fails closed before its provider handler is called. The local CLI retains its separate single-operator task store and explicit approval session. The hosted API TaskRuntime remains deny-by-default and is not shared with the local worker task store.

For first use, bootstrap the local administrator, start the web interface, submit and approve the built-in specialist manifests, and explicitly activate the specialists required by the plan. Then use the local Brain task approval and bounded run-cycle commands. No activation is seeded automatically. A future owner-scoped hosted task API is still required before web-submitted plans can execute as multi-user jobs.


The local worker factory itself now requires an explicit `AgentActivationRegistry`; callers cannot construct an ungoverned local worker by omitting the registry. The application composition supplies the registry from the shared hosted specialist control plane, and the local worker tests construct the same real control-plane dependency.

Revocation during an already-started provider call cannot forcibly cancel that remote request. The worker re-resolves the activation after the handler returns and before committing its result; if the activation was removed or its approved digest is no longer valid, the task fails with `agent_activation_revoked` and the returned output is not persisted as a successful result. Operators should still treat provider-side cancellation as unavailable unless a provider-specific cancellation adapter is explicitly configured.