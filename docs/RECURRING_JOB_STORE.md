# Recurring automation

Yuki's recurring automation foundation is split into two safe layers:

- `automation.recurrence` calculates deterministic daily, weekly, and monthly
  wall-clock occurrences using IANA time zones.
- `automation.recurring_job_store` persists schedule definitions and creates
  unique due-occurrence records. It never executes workflow actions.

## Store lifecycle

Create a `RecurringJobStore` with a private SQLite path, then create a job with a
validated `RecurrenceRule` and a workflow definition accepted by
`WorkflowEngine`. The store calculates the next due instant in UTC.

A scheduler process calls `claim_due(worker_id, now, lease_seconds, limit)`.
Within one SQLite write transaction it:

1. Recovers expired occurrence leases to pending.
2. Creates due occurrence records with a unique `(job_id, scheduled_for)`
   constraint and a stable `recurring:<job_id>:<scheduled_for>` idempotency key.
3. Advances each schedule's `next_run_at`.
4. Claims pending occurrences with a bounded lease.

A reclaimed occurrence retains the same occurrence ID and idempotency key.
`RecurringTaskDispatcher` implements this hand-off: it passes that key to
`WorkflowRunStore.create`, then marks the occurrence dispatched only after the
workflow run is durably created. If the process crashes between those writes,
the next lease retry receives the same workflow run through idempotent create.
The existing workflow store continues to enforce explicit approvals and
worker leases. A recurring schedule does not imply approval.

## Dedicated service process

Run the worker as a dedicated process, not from API startup or an ASGI lifespan.
This avoids starting one scheduler in every API replica. The entrypoint is:

```sh
python -m automation.recurring_scheduler_service
```

Configure it with a protected environment file. The required setting is
`YUKI_RECURRING_DATABASE_PATH`; optional settings are
`YUKI_RECURRING_WORKER_ID`, `YUKI_RECURRING_POLL_SECONDS`,
`YUKI_RECURRING_LEASE_SECONDS`, `YUKI_RECURRING_BATCH_LIMIT`, and
`YUKI_RECURRING_HEALTH_PATH`. The health path defaults to
`<database path>.health.json`; the service atomically publishes a private
heartbeat snapshot after each scheduler cycle. Monitoring can use
`read_health_snapshot` to detect a stale heartbeat (default threshold 30 seconds)
without exposing an unauthenticated API endpoint.
See `deploy/systemd/recurring-scheduler.env.example` and
`deploy/systemd/yuki-recurring-scheduler.service.example` for a single-host
systemd deployment pattern. The service handles SIGTERM/SIGINT and exits
between bounded dispatch cycles. Logs are newline-delimited JSON. A non-blocking host-local file lock prevents a second scheduler process from opening the same configured database on that host. This is not a distributed lock and does not coordinate separate hosts.

Both durable stores use the same SQLite file in this service. SQLite is
appropriate here only when the worker and API processes access that database
on the same host and local filesystem. Do not put this SQLite file on a
network filesystem or share it between hosts. For multi-host scheduling,
move both stores to a shared transactional database and introduce an explicit
single-active scheduler/lease strategy before scaling worker replicas. Running
multiple independent SQLite copies would split schedules and workflow
idempotency state.

The worker only creates queued workflow runs. It never executes workflow
steps, auto-approves actions, or guarantees exactly-once downstream side
effects; downstream handlers still need their own idempotency controls.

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

`RecurringSchedulerWorker` provides a bounded `run_once` cycle, a synchronous
`run_forever` loop controlled by an externally-owned stop event, interruptible
poll waits, and a thread-safe immutable health snapshot with cycle counts,
dispatch totals, timestamps, and the last error class. It never creates its own
thread or executes workflow steps. A process manager owns the process lifecycle
and should monitor process exit status and structured logs.

The worker continues after transient cycle exceptions and records a degraded
health state; successful later cycles restore healthy status. Shutdown is
graceful between cycles, so a currently executing bounded hand-off is allowed
to finish. An authenticated API, tenant ownership model, notification policy,
and multi-host PostgreSQL deployment remain separate integration work.

## Authenticated schedule management API

The optional `AuthenticatedRecurringAutomationAPI` is wired into
`build_conversation_runtime` through the `recurring_jobs` argument. The
embedding application must pass a `RecurringJobStore` backed by the same
persistent database used by the dedicated scheduler service.

All routes require a valid built-in-auth bearer session. The owner identifier
is derived from the authenticated session and is never accepted from request
payloads or query parameters. The current built-in auth model has individual
users and roles, not organization/workspace tenants; this API therefore
enforces per-user ownership and does not claim organization-level tenancy.

- `GET /v1/automation/recurring` lists the caller's schedules.
- `POST /v1/automation/recurring` creates a validated schedule and workflow.
- `GET /v1/automation/recurring/{job_id}` reads one owned schedule.
- `POST /v1/automation/recurring/{job_id}/pause` pauses with
  `{"expected_version": N}`.
- `POST /v1/automation/recurring/{job_id}/resume` resumes with the same
  compare-and-swap version contract.
- `POST /v1/automation/recurring/{job_id}/cancel` cancels pending occurrences
  and disables the schedule.
- `GET /v1/automation/recurring/{job_id}/occurrences` lists owned occurrence
  history.

The store migrates existing rows to owner `system`; older schedules are not
silently assigned to the first authenticated user. The API returns 404 for
unknown and other-user schedule IDs, rejects unknown request fields, and
returns 409 for stale versions. Workflow steps remain allow-listed and
approval-gated. The API does not execute workflows or approve them.

The authenticated web workspace includes a recurring-automation panel. Users can
create daily, weekly, and monthly schedules, review the next run, pause/resume,
cancel, and inspect recent occurrence states. The form uses the browser's IANA
time-zone setting as its initial value and allows the user to change it. Its
starter workflow is a bounded `note` step with `requires_approval: true`;
creating a schedule therefore queues work for the existing approval flow and
does not silently perform external actions. The recurring automation CI job
also runs `node --check ui/web/chat.js` to catch client syntax errors.

## Recurring automation audit history

Schedule creation, pause, resume, cancellation, and successful occurrence
dispatch append audit records in the same SQLite transaction as the associated
state change. Audit records contain hashed owner and job identifiers, bounded
event metadata, UTC timestamps, and a SHA-256 previous-event hash chain. Schedule
names, workflow definitions, bearer tokens, and raw owner identifiers are not
copied into audit metadata.

Authenticated owners can inspect a schedule's recent audit events through
`GET /v1/automation/recurring/{job_id}/audit?limit=50`. The endpoint verifies
schedule ownership before returning events. The store exposes
`verify_audit_chain()` for integrity checks and tests. The chain is
**tamper-evident, not cryptographically immutable**: an attacker able to rewrite
the entire SQLite database can recompute it. Production deployments requiring
stronger non-repudiation should periodically export signed checkpoints to an
independent append-only or WORM-backed system.
