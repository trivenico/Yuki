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

## Authenticated API

When an `AgentManifestStore` is supplied to `build_conversation_runtime`,
the authenticated agent API exposes:

- `POST /v1/agent-manifests`: any authenticated owner may submit a manifest.
  The owner identity is taken from the session, never from request JSON.
- `GET /v1/agent-manifests`: users with `agents:read` can discover approved
  manifests only.
- `GET /v1/agent-manifests/pending`: `agents:manage` administrators can
  review the pending queue.
- `GET /v1/agent-manifests/{agent_id}/{version}`: approved manifests are
  readable to registry readers; pending/revoked records are visible only to
  their submitter or an administrator.
- `POST /v1/agent-manifests/{agent_id}/{version}/review`: administrators
  approve or reject with the manifest digest.
- `POST /v1/agent-manifests/{agent_id}/{version}/revoke`: administrators
  revoke an approved version with the manifest digest.
- `GET /v1/agent-manifests/{agent_id}/{version}/audit`: authorized readers
  can inspect submission, review and revocation events.

Governance writes and their audit events are committed in the same SQLite
transaction. Audit entries record actor, action, manifest identity, digest and
timestamp. They are append-only through the application API; SQLite is not a
tamper-proof or externally anchored audit system. The catalog is optional and
must be explicitly injected at runtime.


## Explicit activation and trusted handler enforcement

`AgentActivationRegistry` is an optional deployment control plane. It requires
an explicit host-configured mapping from agent IDs to callable
`TrustedHandlerBinding` values. A manifest cannot provide a Python import path,
callable, shell command, file path, or secret. Activation is permitted only
when the exact version and SHA-256 digest are approved, a trusted handler is
configured, and the manifest's declared capabilities and permissions are
subsets of that handler's host-defined authority ceiling.

The registry stores one active version pin per agent ID. Activation, rollback,
and deactivation require the caller to be authorized by the authenticated API
(`agents:manage`); rollback is compare-and-set against the expected currently
active version. Every transition writes an audit event in the same SQLite
transaction. A revoked or digest-mismatched pin fails closed during handler
resolution.

When a `SpecialistTaskWorker` is constructed with this registry, it resolves
the active approved pin immediately before invoking the handler. Without a
valid active pin, the claimed task is failed with
`agent_activation_required`; the worker does not execute the fallback handler.
The worker uses the trusted callable from the host binding, not manifest
content or an arbitrary runtime import.

The registry and catalog use SQLite and are single-host/local-filesystem
components. Multi-host operation requires a shared transactional database and
distributed coordination. Existing workers not configured with an activation
registry retain their prior explicit-handler behavior; deployments must inject
the registry into every worker process that should enforce catalog activation.


## Desired-state deployment reconciliation

`AgentDeploymentSupervisor` records operator-declared desired state
(`active` with an exact version/digest pin, or `stopped`) with generation-based
compare-and-set updates and an audit trail. Reconciliation compares that state
with the activation registry and fresh worker heartbeats, reporting
`activation_drift`, `activation_invalid`, `active_without_heartbeat`,
`active_with_degraded_heartbeat`, `active_with_heartbeat`,
`deactivation_required`, or `stopped`.

This component is deliberately a read/reconcile controller, not a process
launcher. It never activates or deactivates an agent, restarts a process, or
replays a task. It returns explicit operator/host actions when drift exists. A worker heartbeat
is only a liveness signal; `active_with_heartbeat` is not a readiness or
security-attestation guarantee. The controller asks the host to verify that
worker processes were configured with activation enforcement.
An active pin whose manifest was revoked or whose host binding no longer
satisfies policy is reported as `activation_invalid`, not healthy. A desired
stop remains `deactivation_required` until an authorized operator performs
the separately audited activation-registry deactivation.

The desired-state store is SQLite and single-host/local-filesystem only. A
multi-host deployment needs shared transactional persistence, distributed
leases, and a real process manager adapter before automated rollout.


## Host worker process adapter

`WorkerProcessManager` delegates OS process creation to an explicitly injected
host adapter; it does not accept shell commands, manifest executable paths, or
untrusted launch configuration. Before launch it verifies that the worker is
bound to the exact configured activation registry and that every configured
specialist currently resolves to an approved trusted host handler.

The adapter contract supplies a process-shareable stop event and a process
handle. Its `start` operation must return only after process creation has
completed; the manager checks that the returned handle is alive before it
records the worker as managed. A process that has already exited is treated as
a startup failure and is not reported as running. This detects immediate
startup failure, not application readiness; readiness still requires separate
health/heartbeat and provider checks. Shutdown is cooperative: the manager signals stop and waits for the
configured grace period. It does not force-kill a process that may be inside an
in-flight provider call. Exited handles can be pruned, but are never restarted
automatically. Task lease recovery remains a separate explicit reconciliation
decision; uncertain side effects are never replayed.

The host adapter must provide OS-level isolation, process supervision, secure
environment construction, and platform-specific signal behavior. A thread or
in-process fake adapter is suitable for tests only, not production isolation.
The manager is not wired into API startup; deployment composition must
explicitly construct it and supply a trusted production adapter.


## Specialist worker deployment composition

`build_specialist_worker_deployment` is the explicit composition boundary for a
supervised specialist worker. The deployment host injects the shared task
runtime, activation registry, agent heartbeat store, trusted handler mapping,
and process adapter. Composition rejects any configured agent that does not
currently resolve through the activation registry, then wires the same
activation registry into the worker and the same heartbeat store into its
supervisor.

Construction does not launch a process. The caller must explicitly call
`deployment.start()`; `deployment.stop()` requests cooperative shutdown.
The deployment's `health()` reports process liveness only. Provider health,
task success, and security attestation remain separate signals.

This factory does not create credentials, environment variables, database
paths, or OS isolation policy. The host deployment must provide those through
its trusted process adapter and secret/configuration manager. The adapter must
be compatible with the host's process model and must not serialize secrets
into command-line arguments or logs. A production adapter and API startup
integration remain host responsibilities.
