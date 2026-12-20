# Storage Router integration contract

**Status:** The policy and deterministic registry primitives exist. The router is not yet wired into the default launcher, task runtime, conversation runtime, or device executor. No database migration or new dependency is introduced by this module.

## Module boundary

- `core/storage_routing.py` defines typed data domains, privacy classifications, operations, registration contracts, a thread-safe registry and a fail-closed resolver.
- The registry holds repository objects explicitly supplied by trusted composition code. It does not discover arbitrary modules, inspect prompts, open connections or execute SQL.
- A route is returned only when exactly one registration matches the domain and locality policy, is approved, is marked healthy and explicitly exposes the requested operation.
- Registration rejects a second authoritative repository for a domain. Device inference is the exception: one registration per exact device identity is permitted.
- Health is set by trusted composition/health-monitor code. The router does not claim that a successful registration means the database is reachable.
- A missing, ambiguous, unhealthy, unapproved or incapable route raises a typed error. There is no fallback path.

## Canonical domain contracts

| Domain | Required service | Allowed backend(s) |
|---|---|---|
| conversation | conversation_repository | postgres, sqlite |
| authentication | authentication_service | sqlite |
| task_lifecycle | task_runtime | sqlite |
| owner_coordination | owner_coordinator | postgres |
| personal_memory | owner_memory | encrypted_files |
| knowledge | knowledge_core | sqlite |
| specialist_control | specialist_control_plane | sqlite |
| device_inference | device_inference | device_local |
| cache | derived_cache | local_files, sqlite |

The backend list is a contract allow-list, not proof that a specific adapter is configured. In particular, the conversation repository's concrete backend must be verified in runtime composition. The personal-memory adapter must continue to enforce encryption, owner scope, consent and operation fencing outside this resolver.

## Privacy enforcement

- `local_only`: selects only local or device-local registrations. It cannot route to a cloud registration.
- `cloud_only`: selects only cloud registrations. It cannot silently fall back to a local database.
- `this_device_only`: requires an exact target device ID and a registration bound to that device. It can be used for device-local personal memory as well as device inference.
- `any_approved`: considers only explicitly approved registrations. It does not permit the model to override domain ownership or select an unapproved service.
- Device-inference requests always require a target device ID, even when the classification is `local_only` or `any_approved`.
- Owner-scoped domains require an owner ID in the request. The owning repository/service must still authenticate and authorize that owner; the router is not an authorization substitute.

## Trusted composition sequence

1. Construct the concrete repository through its existing owning service and lifecycle manager.
2. Verify configuration, credentials, schema version and the repository's authorization boundary.
3. Register the repository using the exact canonical domain, service name, backend kind and locality.
4. Mark the registration approved only after policy review and mark it healthy only after the real health check succeeds.
5. Pass typed `StorageRequest` values from trusted application code. Do not accept raw domain, backend, SQL, connection string or repository names from model output.
6. Pass the resolved repository only to the owning service operation. Keep owner checks, parameterized SQL, transaction boundaries and audit behavior in that service.
7. On shutdown or credential revocation, stop admission and withdraw/mark unhealthy the registration before closing its resource.

## Remaining integration work

- Task lifecycle now has an explicit composition adapter in `core/storage_composition.py`. It registers the `TaskRuntime` facade (not its raw SQLite store), exposes only READ/WRITE, and defaults approval/health to false. It is not yet injected into the default launcher or task API request path.
- Add adapters for specialist, Knowledge Core and conversation services without bypassing their existing APIs.
- Compose the PostgreSQL owner coordinator and encrypted-memory service only after their respective security prerequisites are satisfied.
- Connect health state to actual startup probes and runtime failure monitoring.
- Add API/task-runtime integration tests proving that classified requests resolve to the correct service and that unavailable stores do not trigger fallback.
- Define outbox/reconciliation contracts before any cross-store propagation.
- Validate the route policy in Linux OCI and Windows companion compositions independently.

The task adapter is a composition primitive and regression-tested source change; it is not yet a live runtime route. Until launcher/API injection, route-health lifecycle, and request-path integration are complete, callers must continue using their current owning services directly. The registry must not be treated as a runtime-wide storage abstraction or as proof that every domain is production-ready.


## Owner coordinator adapter

`register_owner_coordinator_storage` registers an already-constructed `PostgresOwnerOperationCoordinator` as cloud PostgreSQL. It exposes the coordinator facade, never the connection pool, and permits only READ/WRITE/COORDINATE. Approval and health default to false. Unit tests use an uninitialized concrete instance to verify registration policy without opening a database connection; they do not validate PostgreSQL connectivity or schema health.


## Conversation storage adapter

`register_conversation_storage` verifies the concrete store selected by `create_conversation_store`: SQLite maps to LOCAL and PostgreSQL maps to CLOUD. PostgreSQL is checked before the shared `ConversationStore` base class. The adapter exposes READ/WRITE only; permanent deletion remains on its dedicated owner-erasure path because the store facade does not provide a delete operation. Unit tests validate backend classification and fail-closed routing without claiming live PostgreSQL health.


## Knowledge Core adapter

`register_knowledge_storage` registers the concrete `KnowledgeGenerationRepository` facade as local SQLite. It exposes READ/WRITE/SEARCH only, not DELETE, and never exposes the caller-owned SQLite connection. The repository's fresh-session authorization, workspace/source grants, secure-reader verification, and trusted parser callbacks remain mandatory at operation time. Unit tests use an uninitialized concrete instance to verify routing metadata only; they do not validate schema v4, callback behavior, or database health.


## Specialist control-plane adapter

`register_specialist_control_storage` registers the concrete `SpecialistAgentCoordinator` facade as local SQLite. It exposes READ/WRITE/COORDINATE only; it does not expose the database connection, start workers, or grant tool execution. The coordinator retains its own authorization gateway/callback, delegation checks and task-runtime boundaries. Tests validate facade identity and fail-closed routing using an uninitialized concrete instance; they do not validate the database, worker fleet, or hosted runtime lifecycle.
