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
