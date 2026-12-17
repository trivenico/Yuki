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
