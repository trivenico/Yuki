# Recurring automation

Yuki's recurring automation foundation is split into two safe layers:

- automation.recurrence calculates deterministic daily, weekly, and monthly
  wall-clock occurrences using IANA time zones.
- automation.recurring_job_store persists schedule definitions and creates
  unique due-occurrence records. It never executes workflow actions.

## Store lifecycle

Create a RecurringJobStore with a private SQLite path, then create a job with a
validated RecurrenceRule and a workflow definition accepted by WorkflowEngine.
The store calculates the next due instant in UTC.

A scheduler process calls claim_due(worker_id, now, lease_seconds, limit).
Within one SQLite write transaction it:

1. Recovers expired occurrence leases to pending.
2. Creates due occurrence records with a unique (job_id, scheduled_for)
   constraint and a stable recurring:<job_id>:<scheduled_for> idempotency key.
3. Advances each schedule's next_run_at.
4. Claims pending occurrences with a bounded lease.

A reclaimed occurrence retains the same occurrence ID and idempotency key.
RecurringTaskDispatcher implements this hand-off: it passes that key to
WorkflowRunStore.create, then marks the occurrence dispatched only after the
workflow run is durably created. If the process crashes between those writes,
the next lease retry receives the same workflow run through idempotent create.
The existing workflow store continues to enforce explicit approvals and
worker leases. A recurring schedule does not imply approval.

## Controls and recovery

- pause and resume use optimistic version checks.
- cancel atomically disables the schedule and cancels pending
  occurrences; already-claimed work is considered in-flight and may finish
  its idempotent hand-off.
- occurrence claims expire and can be reclaimed without generating a new
  execution identity.
- catch-up is bounded by the claim limit; repeated scheduler polls advance
  through missed occurrences without an unbounded batch.
- schedule definitions and occurrence history survive process restarts.

RecurringSchedulerWorker provides the supervised polling lifecycle around
RecurringTaskDispatcher. It exposes a bounded run_once cycle, a synchronous
run_forever loop controlled by an externally-owned stop event, interruptible
poll waits, and a thread-safe immutable health snapshot with cycle counts,
dispatch totals, timestamps, and the last error class. It never creates its own
thread or executes workflow steps. A process manager or application lifespan
must own the worker thread/process and monitor its health.

The worker continues after transient cycle exceptions and records a degraded
health state; successful later cycles restore healthy status. Shutdown is
graceful between cycles, so a currently executing bounded hand-off is allowed
to finish. An authenticated API, tenant ownership model, notification policy,
and production process-manager configuration remain separate integration
work.
