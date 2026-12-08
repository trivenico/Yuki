# Specialist tool invocation audit ledger

## Recorded evidence

Each manifest-authorized specialist handler invocation receives a UUID correlation
ID. The durable ledger records invocation start/completion/failure, authorization
allow/deny decisions, and tool execution start/completion/failure. Events include
the specialist ID, authenticated worker-service actor, tool name, required
permission, call index, and bounded reason/error codes. Raw task text, tool
arguments, workspace file contents, and provider prompts are deliberately omitted.

The gateway writes an authorization decision and execution-start event before
calling the underlying tool registry. The existing registry independently
writes its own audit preflight and outcome records. If the specialist ledger
cannot persist a required event, the gateway fails closed and does not start
the corresponding tool operation. A failed completion write is surfaced to
the caller rather than reported as a clean completion.

## Retention and integrity

The SQLite ledger has a configurable fixed event capacity (default 100,000,
maximum 1,000,000). It refuses further appends when full; it does not silently
delete old events or break the chain. Reads are paginated with a maximum page
size of 200. Each canonical event is SHA-256 chained to the preceding event,
and the verifier checks sequence continuity, canonical payloads, links, and
hashes.

The hash chain is tamper-evident, not immutable: an attacker able to rewrite the
entire database can recompute it. Export signed checkpoints to an independently
controlled immutable store for stronger forensic guarantees. SQLite is
single-host/local-filesystem storage and is not a multi-host coordination
mechanism.

## Privacy and operational limits

Do not put secrets or raw user/workspace content into audit payloads. The ledger
stores metadata needed to reconstruct authorization decisions, not the data
being read. At capacity, new specialist tool calls fail closed until an
operator provisions a new audited store or performs a separately designed
verified archival procedure. Do not delete rows manually.

## Authenticated operations inspection

When the host injects this store into `build_conversation_runtime`, the
read-only `AuthenticatedSpecialistToolAuditAPI` exposes:

- `GET /v1/specialist-tool-audit?agent_id=research&after_sequence=0&limit=100`
  for bounded history, optionally filtered by specialist ID or correlation ID
- `GET /v1/specialist-tool-audit/correlations/{uuid}` for one invocation trace
  (paginated with `after_sequence` and `limit`)
- `GET /v1/specialist-tool-audit/integrity` for a full chain verification
- `GET /v1/specialist-tool-audit/status` for entry count and remaining capacity

All routes require an authenticated session with `agents:read` or
`agents:manage`; they are read-only and return no-store responses. The API
does not expose capacity mutation, row deletion, export, or archival. The
runtime does not create a database automatically: the host must provision and
inject the same store instance used by the invocation gateway. SQLite remains
single-host/local-filesystem storage.

## Specialist audit console

The authenticated web sidebar includes a Specialist Tool Audit panel. It loads
capacity and integrity status after sign-in, supports a manual status refresh,
and lets an operator filter the latest 100 events by specialist ID or
correlation UUID. Each event can open its invocation correlation trace. The
console renders event fields as text, not HTML, and does not expose write,
delete, reset, or archive controls. If the host has not injected the audit
store, the panel reports the API as unavailable without blocking the rest of
the application.

## Linking specialist traces to task history

A trusted orchestrator that receives the specialist handler's correlation UUID
can call `AgentTaskJournal.record_specialist_invocation(agent_id=...,
correlation_id=...)` while it still owns the active task lease. This appends a
compare-and-swap task progress checkpoint containing only the validated
specialist ID and correlation UUID. Operators can copy that UUID from the task
timeline into the Specialist Tool Audit console to inspect the corresponding
authorization and tool-execution events.

The correlation value must come from the trusted invocation result, never from
user task text or an untrusted request field. The journal rechecks the active
worker lease and current task version before recording the link. It does not
change task state, grant authority, replay work, or imply that an invocation
succeeded; the audit trace remains the source of invocation outcome evidence.
The orchestrator must explicitly call this method—the existing specialist
handler and task journal are not automatically coupled.

## Administrator workflow timeline

The web sidebar includes a manual-refresh, administrator-only workflow lifecycle
panel backed by the authenticated read-only `GET /v1/workflows?limit=25` and
`GET /v1/workflows/{run_id}/events?limit=100` routes. Operators can expand a
run to inspect event kind, sequence, timestamp, and actor. The panel does not
render workflow definitions, result payloads, or arbitrary progress messages.

When an event contains the exact validated specialist invocation checkpoint
format written by `AgentTaskJournal.record_specialist_invocation()`, the panel
offers a direct action that fills the specialist ID and correlation UUID into
the Specialist Tool Audit filters and loads the matching audit history. This
connects the task lifecycle and tool evidence without treating a task event as
proof of tool success. Both views remain read-only; workflow history is
administrator-only under the current workflow API authorization policy.


## Automatic task-to-invocation correlation

The manifest-authorized read-tool handler returns a trusted string result carrying its internally generated audit correlation ID as out-of-band Python metadata. The specialist worker recognizes only this host-defined result type, stops its lease heartbeat, creates a task journal against the current lease/version, and writes a metadata-only checkpoint containing the registered specialist ID and canonical correlation UUID. The task result text remains unchanged; model output and tool evidence are never used as correlation metadata.

The worker records the checkpoint before completing the task. If the journal write fails after the specialist invocation has run, the task is failed visibly and is not automatically replayed: the audit ledger may contain the invocation while the task timeline lacks the link. This is an observable partial outcome, not an exactly-once guarantee. The worker service principal must have task read/progress permissions for the checkpoint operation.


## Owner-scoped unified task trace API

When the runtime composes the workflow API with the same `SpecialistToolAuditStore` used by the trusted invocation gateway, owners can request `GET /v1/workflows/{run_id}/specialist-traces?after_sequence=0&limit=20`. The endpoint first authorizes access to the workflow through the existing `workflow:read` owner boundary, then scans at most 20 task events and recognizes only the exact journal checkpoint format with a canonical UUID. For each valid checkpoint it retrieves at most 50 audit events from that correlation. The response contains specialist IDs, correlation UUIDs, audit event metadata, and ledger payloads; it does not return workflow definitions, task arguments, prompts, or task result text. Task-event pagination uses `task_events_next_after_sequence`; if an individual audit trace exceeds 50 entries, use the existing correlation endpoint with its returned audit cursor. If the audit store is not configured alongside workflows, this route returns 503 rather than presenting an incomplete trace as complete. SQLite remains a single-host storage option.


## Unified specialist execution view

The administrator workflow lifecycle panel includes an `Inspect specialist execution` action for each workflow run. It calls the owner-authorized specialist trace endpoint and displays the specialist ID, correlation UUID, and bounded audit event metadata. It does not render audit payloads, prompts, task results, or workspace evidence. If the task-event page has more records or the audit trace reaches its 50-event bound, the panel labels the view as partial and offers a link into the existing audit-history search for that correlation. An empty trace page is described as no linked invocation in the scanned events, not as proof that no invocation ever occurred. The feature is read-only and does not poll automatically.


## Invocation reliability metadata

Gateway-level `invocation_completed` and `invocation_failed` audit records now include a bounded `duration_ms` measurement derived from a monotonic clock (capped at 24 hours). Failed invocations carry a stable, low-cardinality `failure_class`: `authorization_denied`, `invalid_input`, or `execution_failed`. These fields avoid persisting exception messages or provider/task content. They measure the gateway invocation window, not end-to-end task latency, and do not establish exactly-once execution. Existing audit rows remain valid; these fields are additive payload metadata.


## Specialist reliability metrics API

Authorized operators with `agents:read` or `agents:manage` can read `GET /v1/specialist-tool-audit/metrics?window_seconds=86400`. The window must be between 60 seconds and 7 days. Per-agent invocation-started, completed, and failed counts are exact counts of matching audit events whose timestamps fall inside the requested window. Latency min/max/average use valid `duration_ms` values from the newest 5,000 terminal events in that window; these are gateway invocation durations, not end-to-end task durations. The response reports the window boundaries, sampled terminal-event count, and `sample_truncated` indicator so operators can distinguish exact event counts from sampled latency statistics. Invalid or missing agent IDs are excluded from per-agent aggregates. This endpoint is read-only and does not infer unfinished invocations by subtracting event counts across window boundaries.


## Daily reliability trends and degradation signals

Authorized operators can read `GET /v1/specialist-tool-audit/trends?days=7` (2–30 UTC calendar days). Daily per-specialist counts are aggregated directly from the audit ledger, not sampled. Completed, failed, and denied events are terminal outcomes; denied invocations count as failures. A day is marked `insufficient_data` until it reaches five terminal events by default. At or above that threshold, a failure rate of 20% is marked `degradation`, and 50% is marked `severe_degradation`. These are operational heuristics, not an SLO or proof of causality. Missing days are not synthesized as zero-traffic days, and the response includes the exact date window and policy thresholds. The endpoint is read-only and requires the existing audit-read permission.

## Persistent specialist reliability incidents

The authenticated `POST /v1/specialist-tool-audit/incidents/evaluate` operation requires `agents:manage`. It evaluates today's UTC daily trend signals, opens one incident per specialist after degradation is observed on at least two of the last three UTC days, or immediately when a sufficiently sampled current day reaches the severe threshold (50%). It updates an existing open incident rather than duplicating it, and marks an open incident recovered when a sufficiently sampled current day returns below threshold. Insufficient-data and missing-agent days do not open or recover incidents. The default minimum is five terminal events per day; a 20% failure rate is degradation and a 50% rate is severe. The operation is idempotent for an unchanged ledger snapshot.

Operators with `agents:read` or `agents:manage` can inspect the bounded `GET /v1/specialist-tool-audit/incidents?status=open&limit=100` history. Incident records contain specialist ID, severity, failure rate, terminal-event count, timestamps, and the compact daily aggregate evidence; they do not include prompts, arguments, or provider exception text. Incidents are persisted in a separate SQLite table in the same single-host database; they are operational projections, not part of the append-only audit hash chain. Evaluation is explicit/on-demand in this slice; no background scheduler or automatic notifications are implied.

## Durable scheduled incident scans

Incident scans can be configured through `GET /v1/specialist-tool-audit/incidents/schedule` and the `PUT` variant with `enabled=true|false` and `interval_seconds`. Configuration requires `agents:manage`; intervals are bounded from 60 seconds to seven days. The schedule is persisted in the specialist audit SQLite database, disabled by default, and uses transactional leases so multiple supervised workers cannot claim the same due scan concurrently. A failed scan releases its lease and retries with capped exponential backoff; successful scans advance the next run by the configured interval.

`automation.specialist_incident_scheduler.SpecialistIncidentSchedulerWorker` is a host-supervised worker. It does not start on import, during API construction, or as a side effect of enabling the schedule. The deployment host can inject a `SpecialistIncidentSchedulerDeployment` into `build_conversation_runtime`; ASGI lifespan startup then starts the host-adapter process and lifespan shutdown requests a cooperative stop and joins it. The deployment is not constructed implicitly. The host adapter must provide process-shareable stop/readiness events and a handle with liveness/join methods. The deployment host must monitor its health snapshot and apply an appropriate termination grace period. Its operations use the same single-host SQLite constraint as the audit store; multi-host deployments need shared transactional persistence and distributed leases. The recurring workflow dispatcher remains enqueue-only and is not repurposed to execute incident scans.

## Owner-scoped specialist incident subscriptions

`core.specialist_incident_subscriptions.SpecialistIncidentSubscriptionStore`
provides a persistent opt-in relationship between an authenticated owner and
a specialist ID. Subscriptions are disabled until explicitly enabled, are
isolated by owner, and can be disabled immediately. The store exposes a
bounded identity-only subscriber lookup for a specialist; it does not expose
incident payloads or grant access to audit history. This is a separate SQLite
store and is single-host/local-filesystem only.

This is the ownership foundation for future incident notification projection,
not an automatic delivery integration. The host must derive the owner from its
authenticated session before calling `set_subscription`; clients must never
supply another owner's identity. The incident evaluator does not yet emit a
durable transition event or call this store, and no notification is sent by
subscription changes. The next integration must atomically persist incident
open/escalation/recovery transitions, project them only to subscribed owners,
check each owner's enabled notification preference at dispatch time, and use
the existing owner-scoped outbox with its lease and uncertain-delivery
semantics. No provider destination or consent is inferred from a subscription.


## Durable incident lifecycle transitions

Incident creation, severity changes, and recovery now append compact lifecycle
events in the same SQLite transaction as the incident state mutation. Each
event has a UUID, incident ID, specialist ID, transition kind, severity, and
timestamp; repeated evaluation of unchanged evidence does not create another
transition. The bounded read-only
`GET /v1/specialist-tool-audit/incidents/transitions?limit=100` endpoint
supports a cursor using `after_event_id`. Reads require the existing
`agents:read` or `agents:manage` permission.

These events are a durable lifecycle projection, not part of the specialist
tool audit hash chain. They contain no task text, prompts, tool arguments,
provider destinations, or notification content. The current event feed is
ordered by timestamp and UUID; use the returned event UUID as the next-page
cursor. The feed is not yet connected to owner subscriptions or notification
delivery. A future projector must establish owner visibility and channel
consent before creating owner-scoped outbox entries. No automatic broadcast
or delivery is implied.


## Authenticated incident subscription authorization

The `PUT /v1/agent-incident-subscriptions` endpoint derives the owner from the
authenticated session; clients cannot submit an owner ID. Enabling a
subscription requires that the same owner currently hold an approved
`AgentManifestStore` version for the specialist. A pending or revoked
manifest is insufficient, and administrators do not bypass this ownership
check. The endpoint returns not-found for an agent the caller does not own,
avoiding disclosure of another owner's catalog entries.

The endpoint is host-configured: both the manifest catalog and
`SpecialistIncidentSubscriptionStore` must be injected, otherwise it returns
service unavailable. Owners can still disable an existing subscription after
their manifest is revoked. The subscriber store's
`authorized_subscribers_for_agent` method requires a callback to the
authoritative `AgentManifestStore.owner_can_observe_agent` check; projection
must use this method, never the raw opt-in subscriber list. It revalidates
ownership at dispatch time so revocation removes notification eligibility.
This is a single-host SQLite integration. Notification preferences and trusted
channel bindings remain independent prerequisites for any future delivery.


## Incident notification projection

`SpecialistIncidentNotificationProjector` reads the durable incident lifecycle
feed and creates in-app notification outbox entries only for owners who have
an enabled specialist subscription, still own an approved manifest version,
and have explicitly enabled the host-provisioned `in_app` notification
channel. Ownership is rechecked at projection time. A missing channel binding,
disabled consent, revoked manifest, or disabled subscription prevents enqueue.

The projector stores a durable event cursor in the proactive alert database.
Each outbox notification ID is derived from the owner and lifecycle event ID,
so a crash after enqueue but before cursor advancement can replay safely
without duplicating that owner's notification. Cursor advancement occurs only
after all eligible owners for an event have been evaluated. Run one projector
instance per SQLite database; the SQLite stores are single-host only.

Projection does not send messages or resolve destinations. The existing
outbox dispatcher must claim entries and use host-authorized channel adapters.
External provider delivery remains at-least-once/uncertain across a crash
between provider acceptance and local settlement; do not automatically replay
an uncertain side effect without provider idempotency or reconciliation.


## Dispatch-time specialist incident authorization

The existing `ProactiveNotificationWorker` accepts an
`authorize_delivery` policy callback. For specialist incident outbox entries,
`SpecialistIncidentDeliveryAuthorizer` checks that the owner still has the
specialist subscription enabled and still owns an approved manifest version
immediately before invoking the host delivery adapter. Policy exceptions and
negative results fail closed and suppress the queued entry. The worker also
rechecks the enabled host-provisioned channel binding and consent before
authorization and delivery.

The host supplies the bounded owner set and the delivery adapter. The adapter
must use the stable notification ID as its provider idempotency key. If a
provider accepts a message but the worker loses its lease before recording
success, a later attempt can occur; the host must rely on provider idempotency
or reconciliation rather than assuming exactly-once delivery. This change
does not configure provider credentials, resolve arbitrary destinations, or
start a worker automatically.


## Supervised incident notification pipeline

The existing host-managed `SpecialistIncidentSchedulerDeployment` can supervise
the complete incident notification cycle by injecting both a
`SpecialistIncidentNotificationProjector` and a
`ProactiveNotificationWorker` into `SpecialistIncidentSchedulerWorker`.
They must be supplied together and share the same `ProactiveAlertStore`.
For each due scan, the worker evaluates incidents, projects lifecycle events
into owner outboxes, then runs one bounded dispatcher cycle over its
host-configured owner batch. Health reports whether the pipeline is configured
and the configured owner batch size.

This path remains opt-in: the deployment must be explicitly injected into the
ASGI runtime and started through lifespan, and the durable incident scan
schedule is disabled by default. Without both pipeline dependencies, the
scheduler only evaluates incidents as before. No delivery adapter or worker
starts during import or construction.

The dispatcher cycle is bounded by its configured owner batch (maximum 500),
and the projector limits each event page to 500. Hosts with larger owner
populations should partition work across explicitly provisioned worker
instances with non-overlapping ownership and shared transactional storage;
the current SQLite setup is single-host only. External provider acceptance
followed by a crash before settlement remains an uncertain outcome: provider
idempotency or reconciliation is required; this lifecycle does not promise
exactly-once delivery.


## Notification outbox operations visibility

When the runtime injects both the specialist audit store and the same `ProactiveAlertStore` used by the incident projector and dispatcher, operators with `agents:manage` can read `GET /v1/specialist-tool-audit/notification-operations`. The endpoint returns aggregate counts by outbox status, due and delayed pending counts, active and expired lease counts, oldest queue timestamps, and exhausted-pending count. It does not return owner IDs, notification IDs, subjects, messages, destinations, lease tokens, or provider payloads. It is read-only; it cannot claim, retry, settle, or delete an entry. Requests without `agents:manage` are denied, and the route returns 503 when the proactive store is not configured.

An expired `claimed` lease is a warning, not proof that delivery failed: the provider may have accepted the notification before the worker lost its lease or process. The dispatcher no longer reclaims expired claims. They remain quarantined in `claimed` state and appear in the expired-lease aggregate until an explicit reconciliation workflow is implemented. The diagnostics do not reconcile provider state and do not authorize a manual replay. SQLite remains single-host/local-filesystem storage.


## Expired notification claim quarantine

The outbox dispatcher now leases only due `pending` entries. It never reclaims an expired `claimed` entry. An expired lease can represent a provider-accepted message whose local settlement was lost, so automatically sending it again could create a duplicate external effect. The entry remains visible in aggregate operations diagnostics and owner history as `claimed`; operators must not interpret that state as confirmed delivery or confirmed failure. This slice intentionally provides no manual retry or settlement control. A later reconciliation workflow must verify provider state (or a provider-enforced idempotency guarantee), record an auditable operator decision, and only then resolve the quarantined entry. This is a deliberate safety-over-availability tradeoff: without reconciliation, the notification may remain undelivered indefinitely.


## Operator reconciliation for expired notification claims

Operators with agents:manage can inspect expired notification claims through GET /v1/specialist-tool-audit/notification-reconciliation/expired?limit=100. The bounded response contains notification ID, category, creation time, attempt count, lease expiry and sanitized last-error class; it excludes owner IDs, message text, destination references, lease tokens and provider payloads.

To resolve one item, submit POST /v1/specialist-tool-audit/notification-reconciliation/{notification_id} with exactly decision and evidence_ref. Decisions are confirmed_delivered or confirmed_not_delivered. Evidence references are bounded opaque identifiers, not free-form notes or secrets. The authenticated operator identity, decision, evidence reference and timestamp are persisted in a separate reconciliation ledger in the same transaction as the outbox state transition. SQLite triggers reject application-level UPDATE and DELETE operations against reconciliation rows, and regression coverage verifies both constraints. This provides database-enforced immutability for normal store access, not cryptographic tamper evidence against an administrator who can replace the database file or alter its schema. Each reconciliation is also written atomically to a separate SHA-256 chain with a canonical JSON record, previous-entry hash and sequence number. Existing records are deterministically backfilled when the chain is first initialized. `GET /v1/specialist-tool-audit/notification-reconciliation/integrity` verifies sequence continuity, each hash link, canonical serialization and equality with the reconciliation source rows; the operator console displays the verification result. The chain is tamper-evident, not externally anchored: an actor able to rewrite the whole database can rebuild it. A host may configure a checkpoint signing key (at least 32 random bytes) and stable key ID when constructing the runtime; the secret is injected separately and is never stored in SQLite or returned by an API. Authorized operators can request a portable signed checkpoint from POST /v1/specialist-tool-audit/notification-reconciliation/checkpoint. The checkpoint contains version, HMAC-SHA256 algorithm, key ID, generation time, chain sequence and head hash. Checkpoint creation refuses to sign a ledger that fails verification. The host/operator must promptly export each returned checkpoint to independently controlled, append-only storage; this endpoint does not itself provide remote retention. Offline signature verification uses ProactiveAlertStore.verify_notification_reconciliation_checkpoint() with the corresponding host-managed secret. When a local database is available, verify_notification_reconciliation_checkpoint_against_store() additionally checks that the checkpoint sequence exists in the verified local chain and that its head hash matches that exact prefix; it accepts an older valid checkpoint when the local chain has since grown, and rejects checkpoints ahead of or divergent from the local chain. HMAC verification requires protecting the shared secret and does not provide public-key non-repudiation; rotate keys by key ID and retain old verification keys for historical checkpoints. The API does not call the provider. Confirmed delivery marks the outbox item delivered; confirmed non-delivery returns it to pending for a subsequent normal worker cycle. The latter decision is an explicit authorization to retry and must only be made after the operator has verified provider-side non-delivery using the referenced evidence. Reconciliation rejects active leases, non-claimed items, and repeated decisions. This is an operator-trust boundary, not automated provider reconciliation; deployments should restrict agents:manage to trained operators and retain evidence references in their incident system.


## Immutable checkpoint archival adapter

A host may inject `NotificationReconciliationCheckpointArchiver` into
`build_conversation_runtime` alongside the same `ProactiveAlertStore` and
checkpoint signing key. The authenticated
`POST /v1/specialist-tool-audit/notification-reconciliation/checkpoint/archive`
operation requires `agents:manage` and returns a sanitized archive receipt.
It performs signed checkpoint creation, immutable object write, exact-version
read-back, SHA-256 content verification, signature verification, and local
chain-prefix verification before returning success. It does not expose
credentials or accept a client-selected object key or retention period.

The provider-neutral adapter requires `supports_immutable_retention = True`,
a create-only `put_immutable(...)` operation, and version-specific
`get(...)`. The flag is a host assertion, not a security proof: the adapter
must map it to provider-enforced retention/immutability and reject overwrites
at the storage boundary. Receipts are checked for object key, content digest,
version ID, timestamps, and retention no shorter than requested. A failed
read-back or verification never produces a successful archive receipt.
Repeating the same checkpoint key must be rejected by the provider rather
than overwritten; ambiguous write outcomes require reconciliation, not blind
overwrite/retry.

No cloud SDK, credentials, or remote storage implementation is bundled.
Archive receipts are returned to the caller and should themselves be retained
in an independently controlled operations system. Restore verification
requires the checkpoint signing key and a local chain containing the referenced
prefix. Validate the adapter's immutable-retention guarantee during deployment
review.


## Restore-time archive verification

An operator with `agents:manage` can submit a previously exported archive
receipt to
`POST /v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/verify`.
The JSON request body is the complete receipt returned by the archive operation.
The verifier fetches the exact object version, checks its SHA-256 digest, parses
the checkpoint, verifies the configured key ID and receipt sequence/head hash,
then verifies the checkpoint signature and its referenced prefix against the
current local reconciliation chain. The endpoint is read-only: it does not
restore database contents, modify the chain, or replay notification effects.

A successful result distinguishes a checkpoint that is the current local head
from a valid historical prefix. A signature or local-prefix mismatch is
reported as `valid: false`; malformed receipts, missing objects, or digest
mismatches are rejected. The signing key must be the key associated with the
receipt's key ID. For disaster recovery, verify against a restored copy of the
ledger before promoting it; this endpoint does not reconstruct missing ledger
rows from a checkpoint.

The archive receipt is an operational locator and integrity summary, not a
provider-signed retention attestation. The provider adapter must independently
enforce immutable retention and preserve object-version metadata. A successful
read-back proves the bytes returned for that version match the receipt digest;
it does not independently prove the provider's retention policy remains in
force. Preserve receipts in a separate trusted operations system and validate
retention controls out of band.


## Recovery readiness assessment

Operators can compare a bounded set of exported archive receipts with
`POST /v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/assess`.
The request body is `{"receipts":[...]} `; 1–25 receipts are accepted. The
assessment fetches and verifies each exact object version independently, then
reports authenticated candidates, invalid receipts, local-prefix matches,
missing local history, and divergence. Multiple authenticated checkpoints
claiming different hashes at the same sequence are treated as a conflict and
suppress candidate selection.

The recommendation selects the highest-sequence authenticated checkpoint only
when the signed checkpoints do not conflict. It distinguishes a candidate that
matches the current local head, a historical local prefix, a checkpoint ahead
of local history, and a divergent local chain. A candidate ahead of the local
chain may be useful during recovery, but the assessment does not reconstruct
missing ledger rows or prove that a restored database is safe to promote.
Operators must preserve the original database, verify provider retention and
key custody, investigate conflicts, and perform recovery through a separately
reviewed backup/restore procedure.

This endpoint is read-only and explicitly reports that no automatic restore
was performed. It does not mutate the ledger, retry notifications, or trigger
external side effects.
