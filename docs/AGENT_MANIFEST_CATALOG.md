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


## Authenticated web integration

The loopback web launcher persists the manifest catalog and mounts its
authenticated governance routes independently of the specialist worker
runtime. Owners can submit and inspect their own pending manifests; users with
the registry-read permission can browse approved metadata; administrators
can review, reject, revoke and inspect governance history. Owner identity is
taken from the authenticated session, never request JSON.

This does not enable executable agents. The legacy `/v1/agents` registry and
health routes return an unavailable response until a trusted
`SpecialistAgentCoordinator` and its host-owned worker lifecycle are
explicitly composed. A reviewed manifest remains inert: activation still
requires a separate digest-pinned registry, trusted host handler binding,
capability ceiling, worker enforcement and deactivation/recovery controls.


## Digest-pinned activation boundary

The optional `AgentActivationRegistry` adds a second, explicit transition
after catalog approval. A host supplies an immutable mapping of trusted
handler bindings and each binding's capability/permission ceiling. Activation
requires the exact approved manifest digest and rejects any declaration that
exceeds that host ceiling. The registry stores a version pin and audit events. Activation is a
compare-and-set operation: the caller must provide `expected_active_version`
(the currently pinned version, or `null` when no pin exists), and stale
operator state is rejected. Rollback is also compare-and-set, and deactivation
is guarded by the expected version and digest. The authenticated activation
API requires the same `expected_active_version` field in its request body.

When supplied to the authenticated API runtime, administrators can activate,
roll back and deactivate a pin; readers can inspect active state and audit
history. The specialist worker can be configured with the same registry. In
that mode it ignores fallback handler mappings for dispatch and resolves only
the active trusted host binding. Missing, revoked or mismatched pins fail the
task with `agent_activation_required`.

Activation remains opt-in at host composition time. The default web launcher
does not invent or automatically enable trusted handler bindings, and a
manifest cannot provide Python import paths or executable source. Production
deployment still requires an explicit host handler inventory, worker lifecycle,
resource limits, end-to-end approval tests and operational recovery evidence.

## Local Brain activation and provider-health composition — 25 December 2026

The local Brain now builds its worker from the hosted specialist control-plane composition rather than creating a second, local-only activation registry. The activation registry's exact trusted handler objects are passed to the worker; the worker does not substitute separately constructed handlers. The same AgentHealthStore is supplied to WorkerSupervisor, and the activation-bound handlers are wrapped with ProviderHealthStore probes and outcome recording.

No profile is activated by this composition. Manifest approval and digest-pinned activation remain separate explicit administrator actions. The local worker still starts no task cycle automatically.

This integration is scoped to the workspace passed to build_local_brain_application_runtime. Cross-process web/desktop approval sharing requires both hosts to use the same protected specialist-state directory and the same underlying manifest/activation SQLite files; a separate workspace means a separate governance ledger. This change does not introduce a multi-host coordination service or production OS process adapter.

## Host-injected specialist worker process lifecycle — 25 December 2026

`automation.worker_process_manager.WorkerProcessManager` now provides an
explicit process lifecycle boundary for specialist workers. Before launch it
requires the exact configured activation registry and verifies that every
configured specialist currently resolves to an active trusted handler. It
checks immediate process liveness after the adapter returns, rejects duplicate
starts, supports cooperative stop/join, reports process liveness, and prunes
exited handles without restarting them or replaying uncertain work.

`automation.specialist_worker_deployment.build_specialist_worker_deployment`
composes a SpecialistTaskWorker, WorkerSupervisor, shared AgentHealthStore,
activation registry, and host-injected process adapter. Construction is
side-effect free. The caller must explicitly call `deployment.start()`.

This is a lifecycle interface and composition factory, **not a production
process adapter**. No adapter is supplied by the standard launcher, and the
worker is not automatically started by `main.py` or the web API. A deployment
must still provide and validate genuine OS process isolation, process-shared
stop signaling, bounded CPU/memory/process quotas, a sanitized environment,
secret delivery, startup/readiness reporting, and platform-specific cleanup.
A test fake or thread adapter does not satisfy production isolation. Worker
process liveness is not application readiness, provider health, task success,
or security attestation. No automatic restart or uncertain-task replay is
performed.


## Startup readiness handshake — 25 December 2026

The host process manager now distinguishes process liveness from application readiness. Its adapter contract includes a process-shared readiness event. The child signals readiness only when `WorkerSupervisor.run_forever` publishes its initialized `running` health state. Startup is bounded by a configurable monotonic timeout; early child exit is rejected, and an unresponsive child remains tracked as `starting_failed_stopping` if cooperative shutdown does not finish within the join timeout.

This is a readiness/lifecycle improvement only. It does not establish an OS sandbox, memory/CPU quotas, sanitized environment, secret isolation, or production adapter availability. The legacy POSIX fork adapter branch has a compatible event shape but still requires single-threaded main-thread bootstrap and must not be treated as a production web-server adapter.


## Structured fleet lifecycle reports and durable audit

`automation.worker_fleet_observability` provides report-producing wrappers for
explicit fleet start/stop operations and point-in-time health summaries.
Lifecycle reports include a UTC timestamp, operation, outcome,
started/stopped worker IDs, unresolved worker IDs and per-worker results.
Health reports count running, stopped/not-managed and unresolved process
states. These are process-liveness signals only, not provider availability,
task success or business readiness.

For durable lifecycle history, construct
`WorkerFleetAuditStore(database_path)` and pass it as `audit_store` to
`start_worker_fleet_with_report` and `stop_worker_fleet_with_report`.
The store uses private single-host SQLite, bounded JSON payloads, fixed
capacity, deterministic connection cleanup and a SHA-256 hash chain.
History is paginated; `verify_integrity()` checks sequence continuity,
canonical payloads, links and entry hashes.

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

These APIs do not start workers automatically. Host startup remains explicit,
and the lightweight `main.py` dispatcher stays free of process side effects.


## Authenticated worker fleet operator API

An optional host can mount the authenticated fleet API by supplying both a
precomposed SpecialistWorkerFleet and its WorkerFleetAuditStore to the
conversation runtime. Partial configuration is rejected. The runtime uses
the exact configured built-in authentication service.

Operators with workers:read can inspect process-liveness summaries, paginated
lifecycle history and hash-chain verification. Administrators with
workers:manage can request one explicitly confirmed cooperative fleet stop.
The API intentionally exposes no start, restart, task dispatch or arbitrary
worker-control route. Startup remains an explicit host-bootstrap operation.

Requests use bounded query/body parsing, reject duplicate authorization
headers and duplicate JSON keys, and return no-store responses. A malformed,
oversized or disconnected stop request cannot stop the fleet. The stop
operation is performed once; audit failure is reported rather than causing
the stop to be repeated. This optional API does not create or start a worker
fleet, provide OS process isolation, or make process liveness equivalent to
provider/task readiness. Keep it unmounted unless the host has independently
reviewed and provisioned the fleet and its audit store.
