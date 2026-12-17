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
