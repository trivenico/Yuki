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
The scheduler consumer must pass that key to WorkflowRunStore.create, then
mark the occurrence dispatched only after the idempotent workflow hand-off.
The existing workflow store continues to enforce explicit approvals and
worker leases. A recurring schedule does not imply approval.

## Controls and recovery

- pause and resume use optimistic version checks.
- cancel atomically disables the schedule and cancels pending or claimed
  occurrences.
- occurrence claims expire and can be reclaimed without generating a new
  execution identity.
- catch-up is bounded by the claim limit; repeated scheduler polls advance
  through missed occurrences without an unbounded batch.
- schedule definitions and occurrence history survive process restarts.

The store intentionally does not start background threads, execute workflows,
automatically retry workflow failures, or bypass approval. A production
scheduler loop, authenticated API, tenant ownership model, and notification
policy remain separate integration work.
