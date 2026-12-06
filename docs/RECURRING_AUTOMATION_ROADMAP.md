# Yuki recurring automation and proactive intelligence roadmap

## Product direction

Yuki should become a proactive assistant that can remember user-approved goals, notice useful changes, and perform bounded work on a recurring or event-driven basis. Recurrence is a first-class workflow capability, not a collection of untracked cron jobs. The platform's specialist-agent catalog should grow toward 100 distinct capabilities, but agents are task-scoped workers selected by an orchestrator rather than 100 permanently running autonomous processes.

## Architecture principles

1. **Durable intent:** every recurring automation has an owner/workspace, explicit purpose, enabled state, schedule, timezone policy, bounded input, and audit history.
2. **Scheduler is a dispatcher:** a managed host scheduler wakes the due-work scanner. The application does not start hidden background threads or assume a particular cloud provider.
3. **At-least-once delivery, idempotent effects:** claims use leases and fencing tokens; every occurrence has a deterministic run key; downstream side effects receive that key.
4. **Bounded execution:** fixed allowlisted task types, bounded batches, deadlines, retry budgets, payload/output limits, and cooperative cancellation. Tenant or model input never supplies a Python import path or executable callback.
5. **Tenant isolation:** authenticated principals resolve through the central workspace policy. A workspace ID or owner ID supplied by a model, queue message, or request body is never treated as authority.
6. **Least privilege:** each recurring task declares required capabilities. Read-only work can run automatically after opt-in; external writes, purchases, messages, publishing, destructive changes, and sensitive data exports require explicit policy and, where configured, fresh human approval.
7. **User control:** pause, resume, edit, run-now, skip-next, and delete are explicit operations. Show next run, last outcome, retry state, and the permissions granted.
8. **Privacy by default:** schedule and run telemetry contains safe status metadata, not secrets, full provider payloads, or unbounded model traces.
9. **No surprise autonomy:** a recurring schedule is not blanket permission for every future action. Capability scope and consent are checked again at execution time.

## Delivery phases

### Phase 1 — durable recurring-job foundation

- SQLite-backed schedule and occurrence ledger, designed so a later database backend can preserve the same state machine.
- Interval schedules first; calendar/cron expressions only after timezone and daylight-saving behavior is specified.
- Atomic due-claim with lease token, lease expiry, heartbeat, and stale-claim recovery.
- Deterministic occurrence IDs and idempotent create/update operations.
- Bounded due scans, per-workspace fairness, and explicit scheduler invocation by the host.
- Fixed task-type registry with versioned input schemas; no arbitrary code execution.
- Tests for concurrency, duplicate dispatch, lease fencing, cancellation, schedule edits, clock jumps, and tenant isolation.

### Phase 2 — authenticated schedule management

- Workspace API to create, inspect, pause, resume, edit, run-now, skip-next, and delete schedules.
- Central workspace authorization and immutable audit events.
- Explicit consent and capability review at creation and again before every run.
- Safe status dashboard with next-run time, recent outcomes, retry/quarantine state, and owner-visible history.

### Phase 3 — recurring specialist workflows

Start with useful low-risk workflows:
- Daily or weekly research briefs from user-selected sources.
- Scheduled project/repository health checks and dependency/security summaries.
- Recurring evaluation and regression reports.
- Inbox/calendar/task summaries through explicitly connected integrations.
- Follow-up reminders and goal check-ins.
- Periodic workspace automation and integration health monitoring.

Each workflow is a versioned specialist task definition with a bounded result contract, not a free-form agent with unrestricted tools.

### Phase 4 — proactive intelligence

- User-approved event subscriptions and change detection.
- Contextual recommendations based on explicit goals, connected data and prior user feedback.
- Deduplication, relevance thresholds, quiet hours, notification preferences and digesting.
- Explain why Yuki surfaced an insight, what evidence supports it, and what action would follow.
- Feedback controls to tune or disable a recurring recommendation.

### Phase 5 — specialist catalog and orchestration

- Expand toward 100 named specialist capabilities across research, planning, coding, testing, operations, analytics, writing, integrations and personal productivity.
- Maintain a capability manifest: purpose, input/output schema, tool permissions, risk class, cost limits, timeout, owner, version and test suite.
- Orchestrator selects the smallest suitable set of specialists for a task; specialists do not self-assign work or grant each other permissions.
- Independent review for high-impact outputs and explicit approval gates for consequential changes.
- Track quality, latency, cost, failure rates and user acceptance per capability.

## Initial non-goals

- No always-on swarm of 100 agents.
- No hidden recurring jobs or schedules created without user consent.
- No arbitrary cron expressions or shell/Python snippets supplied by users or models.
- No automatic sending, publishing, purchasing, deleting, or production deployment without an explicit capability policy and approval gate.
- No claim of continuous monitoring until a host-managed scheduler and operational monitoring are actually deployed.

## Acceptance bar

A recurring automation is production-ready only when it has durable schedule state, owner/workspace authorization, idempotent occurrence identity, lease fencing, bounded execution and retries, pause/revoke semantics, auditable lifecycle events, operational visibility, and tests proving that retries, concurrency, stale workers and cross-tenant access cannot create duplicate or unauthorized effects.

## Implemented foundation: interval recurring-job store

`automation/recurring_job_store.py` now provides the first durable scheduling primitive:

- Workspace-authorized schedule creation with a host-fixed task-type allowlist and canonical bounded JSON input.
- Idempotent creation keyed by workspace and caller idempotency key; reusing a key with different immutable input conflicts.
- Version-checked pause, resume and soft-delete transitions, with append-only schedule audit events.
- Interval schedules with a bounded 60-second to 31-day interval and a future Unix timestamp for the first occurrence.
- Atomic due claims under SQLite `BEGIN IMMEDIATE`, deterministic occurrence IDs and a coalescing misfire policy that skips old backlog rather than creating a burst.
- One active occurrence per schedule, bounded claim batches, lease expiry, bounded reclaim attempts, heartbeat renewal and lease-token fencing.
- Terminal outcomes store only a SHA-256 result digest, never result content or exception text.
- Workspace-scoped schedule/history/audit reads.

The store deliberately does not start a scheduler, create threads, invoke task handlers, or expose an HTTP endpoint. A host-managed scheduler must supply an authenticated scheduler principal and call `claim_due`; a separate fixed task registry/runner will validate and execute the returned task type. The SQLite ledger is a single-database coordination primitive, not a multi-region distributed scheduler. Calendar/cron schedules, timezone/DST policy, schedule editing, run-now, skip-next, approval workflows and authenticated management routes remain future milestones.

## Implemented dispatcher foundation

`automation/recurring_task_dispatcher.py` connects claimed occurrences to a host-composed, fixed task-type-to-handler mapping.

- Requires a separate trusted authorization callback before claiming work.
- Requires the task handler mapping to be a subset of the store's host-configured task-type allowlist.
- Delegates handler execution to a mandatory host-provided bounded executor callback. The executor receives the trusted handler, canonical input object, deterministic occurrence ID (for downstream idempotency), and timeout budget.
- Persists only a SHA-256 digest for successful output; handler output bytes are not stored.
- Sanitizes handler failures and timeout outcomes to fixed categories.
- Uses the occurrence lease token for heartbeat and terminal completion; stale workers cannot commit a result.
- Supports bounded cycles and cooperative stop checks between occurrences.

This is a dispatcher primitive, not a complete deployed scheduler. The host must provide a bounded executor that actually enforces deadlines, resource limits and process isolation; the dispatcher does not pretend that measuring elapsed time or calling a synchronous function is a timeout. Host composition must also re-check task-specific consent/capabilities and pass occurrence IDs to external systems as idempotency keys. A crash after an external side effect but before the durable success commit can cause at-least-once re-execution; downstream idempotency is therefore mandatory for non-read-only work.



## Implemented authenticated schedule-management API

`api/recurring_automation.py` exposes workspace-scoped schedule management over the existing durable store:

- Authenticated bearer sessions are resolved on every request; caller-supplied actor or owner IDs are never accepted.
- Create uses a strict JSON schema and mandatory `Idempotency-Key` header. Task types remain constrained by the store's host-configured allowlist.
- List/get, pause, resume and soft-delete operations are workspace-authorized. Mutations require an `expected_version` compare-and-swap value to prevent stale clients overwriting newer state.
- Occurrence history exposes status, timestamps, attempt count and result digest only; result bytes and handler exceptions are never returned.
- Audit reads use the store's separate `workspace:audit:read` permission. Responses are no-store and nosniff, with bounded request bodies and pagination limits.
- Runtime mounting requires a `RecurringJobStore` configured with the exact central `WorkspaceAuthorizationPolicy.authorize_user` callback. The recurring API is mounted outside the generic workspace route handler so its routes are not shadowed.
- The API does not run work, start threads, or create a scheduler. A host-managed scheduler and bounded dispatcher remain explicit deployment responsibilities.

Routes: `POST/GET /v1/workspaces/{workspace_id}/automation/recurring`, `GET/DELETE /.../{schedule_id}`, `POST /.../{schedule_id}/pause|resume`, `GET /.../{schedule_id}/occurrences`, and `GET /v1/workspaces/{workspace_id}/automation/recurring-audit`.


## Implemented skip-next control

The recurring schedule store and authenticated API now support a version-checked `skip-next` operation. It advances the next scheduled slot by one interval; when the stored slot is already overdue, it coalesces missed intervals and advances to the first future slot instead of causing an immediate catch-up run. The transition and `schedule.skipped_next` audit event commit atomically, and the schedule version increments so stale clients cannot overwrite newer state. The route is `POST /v1/workspaces/{workspace_id}/automation/recurring/{schedule_id}/skip-next` with exactly an `expected_version` field.

### Implemented manual run-now trigger

The store now persists manual triggers as independent queued occurrence rows. `POST /v1/workspaces/{workspace_id}/automation/recurring/{schedule_id}/run-now` requires an `Idempotency-Key` header and an empty JSON object body. The trigger gets a deterministic occurrence ID derived from workspace, schedule and idempotency key; an exact retry returns the same durable occurrence even after the schedule is subsequently paused. Manual triggers are claimed ahead of new scheduled occurrences and then use the same lease, heartbeat, bounded dispatcher, retry and terminal-result-digest lifecycle. The `trigger_kind` field distinguishes manual from scheduled history. The recurring `next_run_at` and interval cadence are never modified by a manual request. Only active schedules accept new manual triggers; pause/delete cancels queued manual occurrences when the worker scans them. External side effects remain at-least-once and must use the occurrence ID as their downstream idempotency key.


## Implemented recurring execution-time policy gate

`automation/recurring_execution_policy.py` defines explicit task risk classes: `read_only`, `external_write`, and `high_impact`. The host resolves a versioned task policy and supplies trusted callbacks to revalidate current consent, verify a fresh occurrence-specific approval for external writes/high-impact actions, and atomically reserve workspace budget before execution. The dispatcher requires a policy decision for every claimed occurrence immediately before invoking the handler; missing, malformed, denied or exceptional decisions fail closed with the safe `policy_denied` outcome. Read-only tasks still require current consent and budget reservation. Approval artifacts and sensitive policy details are never persisted in occurrence history.

The policy callbacks are host integration boundaries, not built-in approval UI, budget accounting, or a deployed scheduler. Production composition must bind them to durable consent, approval and budget services. Budget reservation must be atomic and idempotent on occurrence ID to avoid double charging on retries; approval checks must be scoped to that exact occurrence and current policy version. The dispatcher does not infer a risk class from task names or model input.


## Workspace recurring operations dashboard

The store exposes an aggregate-only `dashboard(actor, workspace_id)` read and the authenticated API serves it at `GET /v1/workspaces/{workspace_id}/automation/recurring-dashboard`. It reports schedule counts by lifecycle state, occurrence counts by lifecycle state, currently due schedules, expired running leases (stale-running count), and succeeded/failed/policy-denied outcomes over the trailing 24 hours. The endpoint uses the same workspace `automation:read` authorization as schedule reads.

The response intentionally omits schedule IDs, occurrence IDs, task inputs, result bytes/digests, creator identities, provider details and exception text. Stale-running is a detection signal, not proof that a process is dead; lease expiry only permits fenced reclamation. The dashboard does not claim budget utilization, cost, retry distribution, or alert delivery health because those authoritative ledgers are not yet connected to recurring execution. Budget and cost metrics must be sourced from the durable budget ledger rather than inferred from task counts. Operator retry/quarantine actions and alert thresholds remain future work.


## Implemented bounded operator retry

An authorized workspace manager can request a fresh retry for a failed occurrence at `POST /v1/workspaces/{workspace_id}/automation/recurring/occurrences/{occurrence_id}/retry`. The request requires an empty JSON object and an `Idempotency-Key`. The store only accepts failed occurrences with transient handler failure, deadline exceeded, or lease-expired outcomes, and only while the parent schedule remains active. Policy-denied, cancelled, successful, unknown, and already-retried occurrences are not retryable.

Retries are new durable occurrence rows with their own deterministic ID, `trigger_kind=retry`, and `retry_of` provenance. Up to three retry requests are allowed per source occurrence. Retry rows enter the same claim/lease/heartbeat/dispatcher path as manual runs; the dispatcher re-evaluates consent, approval, policy version and budget for the new occurrence immediately before invoking a handler. The retry request itself never executes work or bypasses policy. Idempotent replay returns the same retry occurrence, and each request is audited as `occurrence.retry_requested`. The API returns safe occurrence metadata only.


## Implemented operator cancellation for queued occurrences

Workspace managers can cancel a queued occurrence through `POST /v1/workspaces/{workspace_id}/automation/recurring/occurrences/{occurrence_id}/cancel` with an empty body. The store uses an immediate SQLite transaction and a conditional queued-state update, then writes `occurrence.cancelled` to the append-only audit ledger in the same transaction. Repeated cancellation, missing/cross-workspace occurrences, and state changes conflict safely.

Cancellation deliberately does not terminate running handlers or revoke their lease. Running work must complete under its existing bounded executor and lease-fencing lifecycle, or stop through a future host-integrated cooperative cancellation mechanism. The API cannot signal arbitrary processes. This avoids reporting a task as cancelled while its external side effects may still be running.


## Stale recurring execution inspection

Workspace readers can inspect expired running leases through `GET /v1/workspaces/{workspace_id}/automation/recurring-stale?limit=50`. The bounded result contains occurrence and schedule references, attempt count, start/heartbeat/lease timestamps, elapsed time since lease expiry, schedule lifecycle state, and trigger provenance. It deliberately excludes task input, result bytes/digests, lease tokens and worker credentials.

An expired lease is an investigation signal, not proof that a worker is dead. The existing claim path performs fenced lease reclamation and re-evaluates the recurring execution policy before a reclaimed occurrence invokes its handler. This read API does not mutate state, terminate a process, or mark an execution failed. Stale-worker resolution and host process liveness verification remain separate host responsibilities.


## Durable recurring execution alerts

`automation/recurring_alerts.py` adds a threshold evaluator backed by the same private SQLite database as `RecurringJobStore`. Host configuration supplies bounded positive thresholds for stale running leases, failed occurrences in the trailing 24 hours, and due schedules. Defaults are 1, 3, and 10 respectively. The evaluator reads the store's persisted dashboard aggregates; it does not use process-local counters.

Workspace managers can explicitly evaluate alerts with `POST /v1/workspaces/{workspace_id}/automation/recurring-alerts/evaluate` (empty body). Readers can inspect current and resolved alert records with `GET /v1/workspaces/{workspace_id}/automation/recurring-alerts/alerts` and append-only transition history with `GET /v1/workspaces/{workspace_id}/automation/recurring-alerts/events`. All results are bounded and workspace-scoped. The runtime requires the alert service to use the same recurring store and central workspace authorization policy.

One active alert is maintained per workspace and rule. Repeated evaluations update the active observation without duplicating events; a threshold clearing resolves the alert and records a transition. Event updates and deletes are rejected by SQLite triggers (application-level append-only protection, not tamper-proof against a database administrator). Evaluation is explicit: the host must schedule it or an authorized operator must invoke it. No polling thread, notification sender, worker termination, or automatic retry is started by this service. Notification delivery can be connected through the existing trusted notification outbox in a later integration step.

A stale-lease alert is an investigation signal, not proof that a worker has stopped. It never marks an occurrence failed or cancels running work.


## Rolling recurring execution reliability

The store exposes a bounded rolling reliability report at `GET /v1/workspaces/{workspace_id}/automation/recurring-reliability`. Query parameters are `window_days` (1–30, default 7), `min_sample` (3–100, default 5), and `limit` (1–200, default 100). The report includes workspace and per-schedule succeeded/failed counts, policy-denial counts, raw success rate, average execution duration, and a conservative 95% Wilson lower confidence bound named `reliability_score`.

Only terminal succeeded and failed executions are considered attempts; policy-denied runs are reported separately and excluded from the execution success denominator. Cancelled and queued/running occurrences are excluded. The confidence label is `insufficient_data` until the requested minimum sample is reached; the score remains visible as a statistical estimate but must not be treated as a stable prediction when confidence is insufficient. The score is a descriptive reliability signal, not an SLA or guarantee. Results are workspace-authorized and bounded; the API does not expose task inputs, result content, lease tokens, or worker credentials.


## Recurring execution-duration anomaly reporting

The recurring store now exposes a bounded, workspace-authorized duration anomaly report at `GET /v1/workspaces/{workspace_id}/automation/recurring-duration-anomalies`. Query parameters are `baseline_days` (7–30, default 14), `recent_days` (1–7, default 3), `min_sample` (5–100, default 5), and `limit` (1–100, default 100).

For each schedule with sufficient historical data, the report compares a recent window against a non-overlapping earlier baseline. It uses the baseline median and median absolute deviation (MAD), with a 3.5 scaled-MAD upper fence; when MAD is zero it uses a conservative 50% relative allowance plus one second. Baseline and recent samples include completed succeeded/failed executions only; policy-denied runs, unfinished work and future-dated rows are excluded. At most 1,000 baseline and 1,000 recent durations are examined per schedule, and the schedule list is bounded.

The report is diagnostic, not a failure prediction or SLA. Sparse baselines are reported as insufficient rather than flagged. It returns anomalous-run counts and safe duration statistics, not task inputs or outputs. It never pauses schedules, retries work, terminates workers or takes another automatic action; `automatic_actions_taken` remains zero. Hosts may schedule report collection separately, but no background evaluator is started by this API.


## Recurring failure-pattern intelligence

The store exposes a bounded, workspace-authorized report at `GET /v1/workspaces/{workspace_id}/automation/recurring-failure-patterns`. Query parameters are `window_days` (1–30, default 7), `min_occurrences` (2–20, default 2), and `limit` (1–100, default 100).

The report groups terminal failed/cancelled occurrences by schedule and fixed outcome category. It returns category totals and repeated patterns with a bounded count, latest timestamp, coarse severity and static operational guidance. Guidance is selected only from a fixed mapping for known outcome categories; it does not inspect task input, result bytes, provider payloads, exception messages or stack traces. Workspace scoping is enforced in every query and policy-denied occurrences remain distinct from handler failures.

The report is diagnostic, not root-cause proof. Recommendations are prompts for authorized operators to inspect trusted operational telemetry; they do not automatically retry, pause, cancel or alter schedules. No background analyzer is started. Results are bounded and never include task input, result digests, lease credentials or arbitrary exception text.


The failure-pattern report also correlates categories across schedules: category totals include the number of distinct affected schedules, and a bounded UTC daily trend reports occurrence and affected-schedule counts by day/category. This helps operators distinguish a single schedule's repeated failures from a workspace-wide pattern. The trend is descriptive correlation only; it does not claim a shared root cause or identify an external dependency without separate trusted telemetry.


## Recommendation feedback ledger

Operators with `automation:manage` may record bounded feedback through `POST /v1/workspaces/{workspace_id}/automation/recurring-recommendation-feedback`. The request accepts only a schedule ID, a fixed outcome category, and one of `accepted`, `rejected`, or `deferred`; an `Idempotency-Key` is required. The store verifies that the exact schedule/category still has at least two matching terminal failures in the preceding 30 days before accepting feedback. It derives the pattern ID internally, stores no free-form operator notes, and uses an append-only event ledger with workspace-scoped idempotency.

The corresponding GET route returns bounded counts by pattern and feedback outcome. This is operator sentiment/triage feedback, not verified recommendation effectiveness: acceptance does not prove that a recommendation was implemented or improved reliability, and rejection does not prove it was incorrect. The report deliberately does not rank recommendations or train a model from this signal. A future effectiveness metric must bind to independently observed remediation and subsequent outcomes, with adequate samples and a predeclared evaluation window. No automatic schedule changes or retries are triggered.


## Verified remediation and observational effectiveness

A host may construct `RecurringJobStore` with a trusted `verify_remediation` callback. The authenticated `POST /v1/workspaces/{workspace_id}/automation/recurring-remediation-effectiveness` endpoint accepts only a schedule ID, fixed failure category and opaque evidence reference, plus a required `Idempotency-Key`. The store independently confirms that the schedule/category still has at least two matching terminal failures in the preceding 30 days, then calls the host verifier. Only an exact boolean `True` permits an append-only, workspace-scoped remediation evidence row. If the verifier is not configured or fails, recording is denied. The API never accepts a caller-supplied verified flag.

The corresponding GET endpoint compares successful and failed terminal executions for the same schedule in fixed, non-overlapping windows immediately before and after the verified timestamp. The window is configurable from 1–30 days (default 7); the report remains `insufficient_data` until the entire post-remediation window has elapsed and both windows meet the configured minimum sample. The output reports success rates and whether an observational improvement was seen. It explicitly makes no causal claim: workload mix, seasonality, unrelated deployments and external dependencies may explain a change. It does not train a model, rank recommendations or trigger schedule changes. Host deployments must ensure the verifier resolves evidence references against a trusted change-management or deployment system and binds them to the exact workspace, schedule and remediation scope.


## Recommendation lifecycle tracking

The authenticated `GET /v1/workspaces/{workspace_id}/automation/recurring-recommendation-lifecycle` endpoint joins existing durable failure-pattern records, operator feedback, verified remediation evidence and the corresponding observational before/after assessment. It reports bounded lifecycle stages such as `awaiting_operator_feedback`, `operator_accepted_awaiting_verified_remediation`, `verified_remediation_outcome_pending`, `outcome_assessed_observed_improvement` and `outcome_assessed_no_observed_improvement`. Rejected and deferred feedback remain visible as operator decisions, not model labels. The report derives from existing immutable ledgers; it does not create duplicate mutable lifecycle state, infer causal impact, train a model or perform automatic actions. A pattern may disappear from the current repeated-failure view when it ages out of the selected window, while its durable feedback and remediation history remains available within the report's bounded result set.
