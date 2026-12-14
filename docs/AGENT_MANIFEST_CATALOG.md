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

When a specialist coordinator and manifest store are explicitly injected
into `build_conversation_runtime`, the shared ASGI runtime mounts the
authenticated manifest endpoints:

- `POST /v1/agent-manifests`: authenticated owner submits a manifest; owner
  identity is taken from the resolved session, never from request JSON.
- `GET /v1/agent-manifests`: requires `agents:read` and lists approved
  manifests only.
- `GET /v1/agent-manifests/pending`: requires `agents:manage`.
- `GET /v1/agent-manifests/{agent_id}/{version}`: visible to the owner,
  administrators, or authorized readers for approved versions.
- `POST /v1/agent-manifests/{agent_id}/{version}/review`: requires
  `agents:manage` and the exact digest plus a boolean decision.
- `POST /v1/agent-manifests/{agent_id}/{version}/revoke`: requires
  `agents:manage` and the exact approved digest.
- `GET /v1/agent-manifests/{agent_id}/{version}/audit`: owner/admin or
  authorized readers can inspect bounded governance history.

Submission, review and revocation are committed atomically with their
metadata-only audit events. Database writes use an explicit transaction
manager; failed audit persistence rolls back the corresponding catalog
transition. Built-in admin accounts receive `agents:read` and
`agents:manage`; operators receive `agents:read`; ordinary users may
submit but cannot browse or review the catalog.

The API is unavailable unless the caller explicitly composes both the
specialist coordinator and catalog into the application runtime. Catalog
approval remains non-executable metadata and does not activate a worker,
register a handler, or grant runtime permissions.

## Hosted web startup

The explicit `yuki web` launcher composes the hosted specialist governance
runtime and passes its coordinator, manifest store and activation registry into
the shared authenticated API runtime. It registers the curated specialist
profiles and four shared family roles with trusted provider-backed handlers.
Provider-backed handlers use the provider runtime's atomic selection resolver
and persisted provider-health probe gate.

The hosted composition is deliberately control-plane only. It does not start
workers, and its `TaskRuntime` denies all task operations until a separately
designed owner-scoped execution service and supervised host process adapter
are supplied. No specialist is activated automatically. The main `main.py`
entry point remains a lightweight dispatcher; it does not import or start
worker processes. Optional web startup belongs in `api/launcher.py`.

The specialist tool audit ledger is provisioned as a private bounded store.
The manifest-authorized read gateway is available as a separate component but
is not automatically attached to hosted handlers until a trusted workspace
tool principal and lifecycle owner are configured. Therefore an empty audit
ledger does not indicate successful tool operations.

## Explicit supervised worker deployment

The worker lifecycle modules now include a heartbeat registry, finite-cycle
supervisor, host-injected process manager, explicit worker deployment object,
and POSIX multiprocessing adapter. Constructing a deployment does not start
a process. A host must explicitly invoke the bootstrap after validating the
whole fleet. The POSIX adapter requires a single-threaded main-thread startup
phase and uses fork because trusted runtime callables are not generally
pickleable with spawn; this is a deployment constraint, not a sandbox.

Process readiness is published only after the child supervisor initializes.
Shutdown is cooperative and bounded; in-flight provider calls are not forcibly
cancelled. Exited processes are not restarted, and interrupted tasks are not
replayed automatically. Worker heartbeat status is separate from provider
health and task outcomes.

The current hosted web launcher does not start this fleet. It has no production
deployment policy for when/where workers should run, and the process adapter
must be explicitly supplied by a trusted host. Do not enable automatic worker
startup until owner-scoped task authorization, process isolation, quotas,
secret handling, crash recovery policy, and cross-platform startup semantics
have passed acceptance review.
