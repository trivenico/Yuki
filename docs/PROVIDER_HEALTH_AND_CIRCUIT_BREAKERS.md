# Provider health, circuit breakers and health-aware routing

`automation.provider_health.ProviderHealthStore` keeps provider dependency
health separate from worker liveness. A supervisor heartbeat only establishes
that a worker is alive; a fresh positive provider probe is required before
`provider_available()` returns true.

## Signals

- Explicit provider probes are timestamped and become stale after the configured
  TTL. Missing, stale, negative, or malformed state fails closed.
- Completed task outcomes record provider, agent, success/failure, bounded
  latency, and a stable optional error code. Per-provider history is capped.
- Consecutive failures open a circuit at the configured threshold. The circuit
  transitions to `half_open` after its cooldown, but remains unavailable until
  a caller records a successful explicit probe. A failed probe reopens it.
- Successful probes reset the failure counter and close the circuit.

## Health-aware selection

`automation.health_aware_router.HealthAwareAgentRouter` provides a bounded
selection decision using trusted `provider_by_agent` configuration. When installed,
the coordinator revalidates health immediately before creating a runtime task.
If the originally selected specialist is no longer eligible, it may select a
new eligible specialist while the subtask has no task ID. If no candidate is
healthy, dispatch remains pending and raises a routing error; it does not mark
the subtask failed or create a runtime task. Once a runtime task exists, this
pre-dispatch reassignment path is no longer used. Install it
at trusted application startup with `SpecialistAgentCoordinator.set_health_router`
to make coordinator planning use the health-aware selection policy. Without an
installed router, the coordinator retains its existing capability-only routing. It filters
out disabled agents, capability or permission mismatches, agents without a
fresh running worker heartbeat, and agents whose provider lacks a fresh
positive probe or has an open/half-open circuit.

Eligible candidates are ordered deterministically: least capability
over-provisioning, highest observed success rate (unknown is neutral), lowest
observed median latency (unknown sorts last), then stable agent ID. The returned
immutable decision includes the selected provider, worker count, bounded
outcome metrics, and reason codes.

The router is a selection component, not a dispatcher. When installed, it is
consulted by the coordinator during plan creation; the coordinator still
performs its normal actor authorization, dependency checks, approval gating,
and worker task creation. Workers remain the only execution path. This is a
point-in-time gate, not a guarantee that a provider remains healthy throughout
an invocation; provider adapters must still handle runtime failures safely. Provider associations are trusted configuration, never
model- or task-supplied values. The router does not grant permissions, schedule
probes, retry tasks, or replay uncertain side effects. No fallback is safe once
an invocation may have begun; this component does not attempt fallback.

## Deployment boundary

These stores use SQLite on a single host/local filesystem. Multi-host deployment
requires shared transactional storage and distributed coordination. Worker
heartbeat freshness and provider probe freshness are separate required signals.


## Provider invocation telemetry

`automation.specialist_worker.observe_provider_handler` wraps a configured
provider-backed specialist handler. The wrapper requires a fresh positive
provider health record before invoking the handler, measures elapsed time with
a monotonic clock, and records success or a stable failure code against the
trusted provider and agent IDs. It never retries the handler. An open, stale,
or missing provider health record blocks invocation before the provider call.

`build_handlers_from_provider_manager` can enable this behavior with both
`provider_health_store` and a complete trusted `provider_ids` mapping. The
mapping must cover every configured agent exactly once; it is not accepted
from task input or model output. Existing callers that omit both options retain
their previous behavior.

Outcome persistence is best-effort telemetry: a database failure while writing
metrics does not convert a completed provider response into a task failure.
Provider health gating remains authoritative before invocation. The explicit
probe that establishes freshness is still performed by the trusted health
monitor/application setup; this wrapper does not invent or schedule probes.


## Authenticated provider health diagnostics

When a `ProviderHealthStore` is supplied alongside the specialist coordinator
to `build_conversation_runtime`, the authenticated API exposes
`GET /v1/providers/health`. It requires the existing `agents:read`
permission (read-only operator/admin access) and returns only provider ID,
circuit state, probe freshness, availability, consecutive failures, and
bounded outcome/latency metrics. It does not expose prompts, task payloads,
exception text, credentials, or a control to probe/reset a provider. Missing
configuration returns 503; unauthorized callers receive 403. The endpoint is
diagnostic only and cannot change provider routing or grant execution rights.

## Dashboard diagnostics and alert interpretation

The authenticated web dashboard can read `GET /v1/providers/health` when the signed-in
user has `agents:read`. Its Provider Health panel is intentionally read-only and
evaluates the returned snapshot when the user signs in or manually refreshes it.

The panel highlights:
- a missing or stale positive probe (`probe_fresh=false`);
- an open or half-open circuit;
- three or more consecutive task failures as an early-warning threshold.

These are operator-facing indicators, not a paging or durable notification service.
The failure-warning threshold is a dashboard heuristic and does not change the
provider circuit breaker's configured threshold. No dashboard alert initiates a
probe, retry, replay, provider switch, or circuit reset. An operator must use the
existing separately authorized operational procedures to investigate and recover
a provider. The API response intentionally excludes prompts, task payloads,
credentials, and exception text.

## Persistent provider alerts and acknowledgement

When both `ProviderHealthStore` and `ProactiveAlertStore` are supplied to
`build_conversation_runtime`, the authenticated provider-alert endpoints are
enabled:

- `GET /v1/providers/alerts` observes the current provider snapshot and returns
  the signed-in operator's owner-scoped alert history.
- `POST /v1/providers/alerts/{fingerprint}/acknowledge` acknowledges an alert
  for that same authenticated owner. The actor identity is derived from the
  authenticated session; request bodies cannot choose an owner or actor.

Alert fingerprints deduplicate repeated observations by category and provider.
Acknowledgement is idempotent and remains attached to the alert across repeated
observations. The store migrates existing alert databases by adding nullable
acknowledgement metadata. Alert history is bounded.

The existing proactive notification outbox remains a separate, consent-gated
delivery mechanism. Provider health observations currently set
`notifications_enabled=false`; they do not send email, push, or external
messages until a host explicitly wires a user-consented delivery policy and
authorized recipient channel. No notification delivery is claimed by these
endpoints. Acknowledgement changes alert metadata only; it does not resolve a
provider condition, run a probe, reset a circuit, or retry a task.

The proactive alert SQLite store is a single-host/local-filesystem component.
Use a shared transactional database and distributed coordination before
multi-host deployment.

## Consent-gated notification delivery worker

`automation.proactive_notification_worker.ProactiveNotificationWorker` drains
the persistent outbox for a bounded, startup-configured set of owner IDs. The
host must provide a live consent resolver and a delivery adapter; no default
recipient, email address, push token, or channel is inferred. Consent resolver
errors fail closed and suppress the item rather than sending it.

The delivery adapter receives the stable `notification_id` as its
`idempotency_key`. It must deduplicate that key across repeated calls, process
restarts, timeouts, and expired leases. A transport timeout can occur after a
remote system accepted a message, so delivery is not exactly-once; without
adapter-side idempotency, a duplicate notification remains possible. The
worker records accepted delivery receipts and stable error type names only,
not exception messages or credentials.

Transient delivery failures use bounded exponential backoff (10 seconds
initially, capped at five minutes) and a finite attempt limit. Adapters can raise
`PermanentNotificationDeliveryError` to stop retrying a known non-retryable
failure immediately. Consent revoked
or unavailable at delivery time permanently suppresses that outbox item.
Expired claims can be reclaimed, but the stable idempotency key must make
repeated adapter calls safe. The worker performs notification delivery only;
it cannot dispatch tasks, retry workflows, probe providers, or change circuits.

The outbox and worker currently use SQLite and are single-host/local-filesystem
components. Run one supervised worker instance per host-local store; a
multi-host deployment requires a shared transactional database and distributed
leases. The host owns process supervision, recipient policy, channel secrets,
and consent persistence.

## Notification worker lifecycle and operator history

The host can supervise `ProactiveNotificationWorker.run_forever(stop_event)`
inside its own process manager. The loop runs bounded cycles, waits when the
outbox is idle, uses capped exponential backoff for consecutive infrastructure
errors, publishes immutable health snapshots, and exits after a configured
consecutive-error limit. Shutdown is cooperative between cycles and waits;
an in-flight delivery adapter call is not forcibly interrupted. If a process
is terminated before settling a claimed item, its lease must expire before
another worker can reclaim it, and the adapter's stable idempotency key remains
required.

Authenticated operators with `agents:read` can inspect their own delivery
history through `GET /v1/providers/notifications`. The response contains
bounded delivery metadata and status, not recipient addresses, message bodies,
adapter credentials, or raw exception text. History is owner-scoped and
read-only. It does not trigger delivery, retry, or task execution.


## Persistent owner notification preferences

`core.notification_preferences.NotificationPreferenceStore` persists explicit
per-owner consent for `email`, `push`, and `in_app` channels. Channel
destinations are provisioned only by trusted host code through
`bind_authorized_channel`; user-facing preference requests cannot submit,
replace, or inspect destination references. A new or changed destination
automatically revokes previous consent, requiring a fresh opt-in.

When configured, `ProactiveNotificationWorker` checks the persistent
preference immediately before delivery and passes the host-authorized
destination reference and selected channel to the delivery adapter. Without
an enabled preference it suppresses the outbox item. The host adapter remains
responsible for resolving the opaque reference to a verified provider
destination and protecting channel credentials.

Any authenticated user can read and update only their own channel choices through
`GET /v1/notifications/preferences` and
`PUT /v1/notifications/preferences` with a `channel` and boolean
`enabled`. Enabling an unprovisioned channel returns a conflict; the API
never accepts recipient addresses, push tokens, or destination references.
This store is SQLite and single-host/local-filesystem only.
