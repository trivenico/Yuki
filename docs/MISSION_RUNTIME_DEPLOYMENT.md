# Opt-in mission runtime deployment

The web launcher can mount Yuki's reviewed first specialist cohort and durable
mission proposal/task services without starting a worker.

## Enable the API composition

Provision exactly one owner first, then set:

```text
YUKI_MISSION_RUNTIME_ENABLED=true
```

The same setting is supported by the Windows and OCI web deployment because
both use `scripts/run_web.py`. The runtime stores mission data at
`<YUKI_HOME>/missions.sqlite3` (or the configured workspace directory).

When enabled, the launcher:

- registers the four reviewed text-only specialists from
  `automation.initial_specialists`;
- mounts the authenticated mission proposal, approval and materialization APIs;
- exposes `GET /v1/tasks` as a bounded, owner-authenticated, redacted task summary;
- keeps the normal deny-all tool policy unchanged;
- does not create a provider-backed specialist worker;
- does not start background execution or automatically dispatch tasks.

When the setting is absent or not exactly `true`, mission services are not
mounted. Enabling this flag with zero or multiple owner records fails startup.

## Read-only mission control

`GET /v1/tasks` returns at most 50 recent task summaries, including lifecycle
state, version, attempts, timestamps and lease metadata. `GET /v1/tasks/{id}`
returns the same redacted metadata for one task and additionally requires the
`task:read` capability. Both endpoints intentionally omit workflow definitions,
step arguments, results, and error payloads. They do not execute, approve,
cancel, or mutate tasks. `GET /v1/tasks/{id}/events` exposes a bounded,
sequence-paginated activity feed under the same `task:read` capability. The
feed returns event identity, type, actor and timestamp only; event payloads are
withheld to avoid leaking prompts, progress text, artifact references or results.
Use `after_sequence` and `limit` (1-100) to poll incrementally.
`POST /v1/tasks/{id}/cancel` requires `{\"confirm\":true,\"expected_version\":N}` and the dedicated `task:cancel` capability. It only cancels queued or approval-waiting tasks that have not been claimed. Running tasks are not force-cancelled because changing their journal state cannot reliably stop an in-flight handler or undo side effects; cancellation returns `execution_stopped: false` to make that boundary explicit.

## Execution is a separate future gate

This setting does **not** authorize specialist task execution. Do not treat
proposal approval or task materialization as permission to run a worker.
The reusable `WorkerSupervisor` is a finite-cycle service, not a daemon: a
trusted host must explicitly invoke `run_cycle()` under its own lifecycle and
schedule. It applies bounded task/concurrency limits, records expired leases as
`interrupted`, and deliberately does not replay them. When composed with a
provider-backed worker, the mission runtime creates this supervisor but never
starts it. The supervisor uses a distinct `yuki-worker-supervisor` service
principal with only `task:recover`; the specialist worker cannot recover leases
or approve, create, cancel, or dispatch tasks. The host must supply an explicit
execution permit before the supervisor can recover leases or the worker can
claim tasks. Without it, a cycle is read-only
and returns `status=disabled`; even lease recovery remains disabled. A permit callback exception returns `status=permit_error`. An enabled empty cycle returns `status=idle`. Once shutdown is requested, supervisor cycles return `status=stopping` without recovery or new claims. Specialist handlers now renew their lease through a bounded heartbeat interval while running. Heartbeats require the worker's dedicated `task:lease:renew` permission, reject expired or reassigned leases, and update lease metadata without incrementing the task state version, so they do not invalidate the worker's completion compare-and-swap. A heartbeat failure makes task ownership uncertain and the result is not accepted. Hosts can call `request_shutdown()` to stop new claims and signal active handlers explicitly registered as cancellation-aware. Those handlers receive a `SpecialistCancellationToken` and should poll or wait on it before or after provider operations. A cooperative shutdown ends the task as failed with `worker_shutdown`; the owner may separately authorize a fresh retry. Legacy one-argument handlers remain supported but cannot be interrupted mid-call. Expired leases cannot be completed or failed by a stale worker; recovery records them as interrupted. The composed `SingleOwnerMissionRuntime.shutdown(timeout)` signals the worker and waits up to the supplied 0–300 second bound for active handlers and heartbeat threads to exit. The ASGI `ConversationRuntime` invokes this during lifespan shutdown and emits `lifespan.shutdown.failed` if the bound expires; a timeout does not mean the handler was forcibly stopped. The worker remains signalled, and outstanding task leases are left for expiry recovery.

`SpecialistTaskWorker.health_snapshot()` provides a process-local, redacted diagnostic view: worker ID, lifecycle status (`disabled`, `idle`, `busy`, `unhealthy`, or `stopping`), registered handler count, active handler count, whether an execution permit was configured, last successful lease heartbeat, a fixed error code, and whether lifecycle telemetry has degraded. It never returns task IDs, prompts, results, provider exception text, or credentials. The snapshot is diagnostic only, is not persisted across restarts, and is not exposed as a public API; durable fleet monitoring and alert delivery remain future work.

A future production execution profile must additionally provide owner-controlled
permit management, durable cancellation signalling, health monitoring, graceful
shutdown, and operational alerting. Cloud providers must remain explicit opt-in
and must never be used as silent fallback.

## Durable worker lifecycle journal

When a provider-backed worker is composed, `WorkerHealthEventStore` records
redacted `worker_configured`, `worker_stopping`, `worker_stopped`, and
`worker_shutdown_timeout` events in the same private `missions.sqlite3` database.
Each row is scoped to the single owner and includes a monotonic sequence, worker
identifier, event kind, actor, timestamp, and a strict allow-listed metadata
object. Specialist lease-heartbeat failures append lease_heartbeat_lost with
only the fixed error_code=lease_lost; parallel workers are attributed by their
actual worker identity. If this append fails, the worker marks its in-process
telemetry state degraded while preserving the lease-loss cancellation and task
failure path. SQLite triggers reject event updates and deletes. The journal rejects
arbitrary metadata; task IDs, prompts, arguments, results, provider exception
text, credentials, and other task payloads are never written. The store's
owner-scoped inspection method uses an `after_sequence` cursor and a maximum
page size of 100. `GET /v1/workers/events` exposes the same bounded feed only to
the authenticated administrator whose ID matches the composed single owner;
query parameters are limited to `after_sequence` and `limit` (1-100).

The finite-cycle supervisor records redacted `lease_recovered` counts and a
`supervisor_cycle_completed` summary, including disabled, permit-error and
stopping outcomes. The summary contains only bounded counts and fixed status
codes, never task identifiers. A journal write failure does not grant or revoke
execution permission and does not interrupt the worker cycle; the returned
cycle report marks `telemetry_degraded` so the host can alert on missing
observability.

The cursor/page bound limits each read, not total database growth. The
`automation.worker_health_archive` module now provides a signed archive
bundle format and verifier. An export contains only the already-redacted event
fields, a monotonically ordered event list, per-event SHA-256 hash chaining, a
manifest digest, and an Ed25519 signature. The caller must provide a signer
backed by the owner-controlled key store; this module never loads or persists
private keys. Verification checks the owner, signing key's public key, signature,
event hashes, sequence bounds, and optional previous-archive/sequence anchors.
The final event hash is the anchor to supply when creating the next segment.

This is an export/verification primitive, **not an automated archival or
retention system**. It does not persist checkpoints, upload archives, mark rows
archived, restore rows, or prune source records. Keep all SQLite rows intact;
verify exported bundles independently and retain tested backups. Physical
retention remains disabled until a transactional checkpoint protocol, signed
archive storage, restore drill, and owner-authorized pruning procedure are
implemented and reviewed. Monitor disk capacity in the meantime.

## Operational notes

- Keep the workspace on a persistent, access-controlled volume.
- Back up `missions.sqlite3` with the other Yuki state databases.
- SQLite is intended for one Yuki process/instance; use a reviewed PostgreSQL
  deployment before running multiple API replicas.
- Keep the web API bound to loopback unless deployed behind the documented
  trusted TLS reverse proxy and explicit public-bind gate.
