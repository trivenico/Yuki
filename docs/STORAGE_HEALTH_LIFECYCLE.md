# Storage health lifecycle

Storage registration is not a health check. A route marked healthy by a caller must only be admitted after a trusted probe has actually succeeded.

- `StorageHealthController` accepts explicitly injected trusted zero-argument probes.
- Probes are never started automatically or run in a background thread by this module.
- Registering a probe immediately marks its route unhealthy until a successful check.
- Only the literal boolean `True` marks a route healthy. False, non-boolean results, and exceptions mark it unhealthy.
- Probe failures do not revoke approval; approval and health are independent trust decisions.
- `withdraw(route_id)` serializes with any in-flight check, marks the route unhealthy, and removes its probe so it cannot later re-enable a revoked route.
- The controller does not close resources, retry, schedule probes, or infer health from object construction.

The owning Linux/Windows runtime must provide bounded, non-secret-leaking probes and invoke checks from its own lifecycle/monitoring system. Do not use a successful no-op probe as evidence of database connectivity.



## Built-in read-only SQLite probes

The module provides concrete probes for the SQLite `ConversationStore` and
`WorkflowRunStore` facades. Each opens the store's existing connection path
and executes only `SELECT 1`; it does not create, migrate, or mutate domain
records. The factories reject other implementations. These probes are not
automatically registered or scheduled. Their bounded behavior inherits the
stores' configured SQLite connection/busy timeouts.


## PostgreSQL owner coordinator probe

The module also provides `postgres_owner_coordinator_probe` for the concrete
`PostgresOwnerOperationCoordinator`. It executes read-only `SELECT 1` through
the coordinator-owned connection pool and returns only a boolean health result.
The probe factory rejects non-coordinator objects or instances without the
expected owned pool. It does not expose the pool or perform schema migrations.
Its connection acquisition is bounded by the finite pool timeout configured
when the coordinator is constructed. A successful connectivity probe does not
replace schema-version, audit-integrity, authorization, or operational checks.


## Explicit periodic supervisor

`StorageHealthSupervisor` is an opt-in lifecycle helper. Construction is inert.
The owner runtime must call `start()` after all resources and route approvals
are established. It registers probes, marks routes unhealthy, performs
synchronous initial checks, then starts a daemon thread for periodic checks.
The configured interval is bounded to 1–3600 seconds.

During shutdown, call `stop()` before closing any probed resource. A `True`
result means the worker stopped and routes were withdrawn. A `False` result
means a probe is still in flight: the caller must keep those resources open
and retry shutdown rather than closing them underneath the probe. The
supervisor is single-use and cannot be restarted. It does not grant route
approval or create resources. The API runtime composes it around actual
configured repositories and owns its start/stop lifecycle.


## ASGI runtime lifecycle integration

`build_conversation_runtime(..., storage_health_supervisor=...)` accepts an
explicitly composed supervisor. The ASGI lifespan startup calls its synchronous
initial checks before reporting startup complete. If any initial check is
unhealthy, startup fails and runtime cleanup is attempted. Shutdown stops the
monitor and withdraws all its routes before the shared `ResourceLifecycle`
closes the application store or API-owned dependencies.

If the monitor cannot stop within its bounded timeout, runtime shutdown raises
and the resource lifecycle remains retryable; dependent resources are not
closed. In every runtime composition, the runtime builds a monitor from the actual
`application.store` when one is not explicitly injected. The composition accepts only the concrete SQLite
`ConversationStore` or PostgreSQL `PostgresConversationStore` plus the
`BuiltInAuthService`. It probes the actual conversation and authentication
SQLite databases with read-only `SELECT 1` checks, registers both observations,
and keeps router approval disabled. If task runtime or specialist coordinator dependencies are configured, their actual
stores are registered as optional health observations. A concrete PostgreSQL
owner-operation coordinator is also monitored through its owned pool; unsupported
adapters and test doubles are not assigned synthetic health status. Missing optional
services are omitted, not marked failed. It does not redirect traffic or grant
storage-router access. The monitor runs before ASGI startup completes and is
stopped before the application store closes.


## Readiness reporting

The controller and supervisor expose immutable snapshots of the latest per-route
observations, including explicit `not_checked` and `withdrawn` states. In strict
production mode, `/health/ready` now requires both authorization-audit integrity
and a configured, non-empty storage-health snapshot in which every route is
healthy. Missing storage monitoring is reported as `not_configured` and returns
HTTP 503 rather than presenting audit integrity alone as full readiness. The
the runtime composes trusted probes only for repositories actually supplied to
it; absent optional subsystems are not treated as failed dependencies.


## Actual conversation-store composition

`build_conversation_storage_health_supervisor` receives the repository instance
owned by `ConversationApplicationRuntime` and the actual `BuiltInAuthService`
owned by the API runtime; it does not reconstruct stores from configuration or
create parallel connection pools. SQLite uses the concrete
store's existing connection path for `SELECT 1`. PostgreSQL uses the concrete
store's existing pool for `SELECT 1`, bounded by that pool's configured
acquisition timeout. Unknown store implementations fail composition rather
than receiving a synthetic probe.

The health-only registrations use their matching domain contracts, expose
only the READ capability, and remain `approved=False`. Their purpose is
observability of already-configured application dependencies, not activation
of the separate storage router. ASGI startup requires every configured probe to
succeed; strict readiness additionally requires the complete current snapshot
to remain healthy.
