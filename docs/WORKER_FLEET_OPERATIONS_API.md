# Authenticated worker fleet operations API

The host may inject a fully constructed `SpecialistWorkerFleet` and its
`WorkerFleetAuditStore` into `build_conversation_runtime`. When both are
provided, the runtime mounts `AuthenticatedWorkerFleetAPI`.

## Permissions

- `admin`: `workers:read` and `workers:manage`
- `operator`: `workers:read` only
- `user`: neither permission

The server checks the authenticated session permission set for every route.
The browser is not an authorization boundary.

## Routes

- `GET /v1/worker-fleet`: point-in-time worker process liveness report.
- `GET /v1/worker-fleet/audit?after_sequence=0&limit=100`: bounded lifecycle
  audit history and capacity metadata.
- `GET /v1/worker-fleet/audit/verify`: full hash-chain integrity verification.
- `POST /v1/worker-fleet/stop`: administrator-only cooperative shutdown,
  requiring the exact JSON body `{"confirm": true}`.

There is deliberately no HTTP start/restart route. Fleet startup is an explicit
single-threaded host-bootstrap responsibility through
`start_posix_worker_fleet()`. The API can request stop, but never force-kills
a process or replays uncertain tasks. A response with `stopping` or
`stop_failed` is not a clean shutdown.

Audit history and integrity are read-only. A stop operation persists a
structured lifecycle report through the injected audit store. If that
post-operation audit write fails, the report says `audit_recorded=false`;
the API does not repeat the stop operation.

All responses are no-store JSON with bounded query/body sizes and pagination.
The underlying SQLite fleet audit remains single-host and tamper-evident,
not immutable.


## Worker fleet sidebar controls

The web workspace provides a read-only process summary, per-worker status rows,
recent lifecycle audit events, and an explicit full-chain verification button.
Administrators also see a cooperative `Stop all workers` action. It requires a
browser confirmation and calls the same server-side `workers:manage`-gated
stop endpoint. Operators can inspect but cannot stop; ordinary users receive
no worker permissions.

The panel does not expose a start button. Worker startup remains the explicit
single-threaded host bootstrap operation. Audit verification is not run
automatically on login because it scans the complete local ledger.
