# Specialist worker lease lifecycle

Yuki specialist tasks are claimed with a bounded SQLite lease. The worker renews
that lease while a handler is running so slow provider calls do not expire merely
because they outlast the original claim window.

## Execution contract

1. A worker claims one approved task and receives the current task version.
2. A dedicated heartbeat thread waits for the configured renewal interval and
   renews only while the task is still running, owned by that worker, and unexpired.
3. Each renewal uses compare-and-swap against the latest task version. The worker
   serializes heartbeat version updates and waits for the heartbeat thread to stop
   before attempting a terminal transition.
4. Completion uses the latest version returned by the task store, not the stale
   version from the initial claim.
5. If renewal fails for any reason, the worker fences its handler result: it does
   not complete or fail the task. The supervisor's explicit expired-lease recovery
   path later records the task as interrupted. No automatic replay is performed.
6. Cancellation or another state transition invalidates renewal; the worker observes
   the authoritative task state after its handler returns and does not overwrite it.

## Configuration

`SpecialistTaskWorker` accepts `lease_seconds` (1–3600, default 60) and
`lease_renewal_interval_seconds` (positive and shorter than the lease). The default
renewal interval is one third of the lease. `build_local_worker_runtime` exposes
the same settings. Parallel workers inherit the same lease policy while keeping
distinct worker identities.

## Limits and operational guidance

- The heartbeat protects task ownership; it cannot forcibly interrupt a provider
  request or arbitrary handler that is already running.
- A failed heartbeat deliberately favors at-most-once side-effect behavior over
  attempting completion with uncertain ownership.
- SQLite remains a single-host coordination mechanism. Multi-host worker fleets
  require a shared transactional lease store and distributed coordination.
- Process termination may leave a running task until its lease expires; the next
  explicit supervisor cycle journals it as interrupted.
- Retry remains a separate, explicit, newly identified task with fresh approval
  requirements where applicable.

Regression coverage has been added for a handler running beyond its initial lease,
and for fencing a result after lease renewal fails. These tests are committed but
must still run in CI before release.
## Graceful shutdown

`WorkerSupervisor.run_forever` observes its stop event between cycles and passes
that signal into the active bounded cycle. Sequential and parallel workers check
the signal before each new claim, so a shutdown request stops additional queued
work while already-claimed handlers are drained. In-flight provider calls are
not forcibly cancelled: their lease heartbeats remain active until the handlers
return, and the worker then performs its normal ownership/state checks. This is
a graceful drain, not a hard deadline; deployments that need bounded termination
must configure their process manager's termination timeout and accept that a
forced kill can leave a lease to expire and be recovered as `interrupted`.

Regression coverage verifies that two in-flight parallel tasks finish after a
shutdown signal while a third queued task remains unclaimed.
