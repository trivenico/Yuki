# Authenticated Event Inbox API

The hosted web runtime mounts the authenticated event inbox API when the host
injects an EventInboxStore.

## Routes

- POST /v1/events accepts exactly event_type, idempotency_key and payload.
- GET /v1/events?limit=50 lists bounded event metadata for the authenticated owner.
- GET /v1/events/{event_id} reads one event only when its owner hash matches the authenticated session.

The server derives owner_id from the authenticated session. Event types are
limited to task.created, task.completed, calendar.event.created and
email.received. The server maps each type to a fixed approval-gated workflow
definition; clients cannot submit workflow names, actions, steps or executable
content. API payloads contain exactly one bounded opaque reference field for
the event type; free-form summaries, email/calendar bodies and other text are
rejected. References are stored as strict bounded JSON and are never
interpolated into a workflow definition. Idempotency keys are scoped to owner
and event type.

The API is an authenticated application intake surface, not an anonymous public webhook. External webhook signature verification and provider-specific source authentication are not implemented. It does not dispatch events or execute tasks on request. New events remain pending until a separately authorized dispatcher runs. `EventDispatcherWorker` provides bounded synchronous cycles and an explicit `run_forever(stop_event)` loop for an external process supervisor; application startup never starts it. The worker accepts an optional owner ID and forwards it to `EventInboxStore.dispatch_pending`, so owner-scoped dispatch cannot claim or reset another owner's leases. An unscoped dispatcher is reserved for a trusted service principal.

The current hosted TaskRuntime remains deny-by-default and no background event
dispatcher is started by web startup. A production event processing service
still needs owner-scoped task execution, explicit approval, a real worker
deployment and durable retry/lease monitoring. SQLite storage is local and
single-host.

The dispatcher creates queued workflow records only. Their fixed definitions remain approval-gated, and the event payload is not copied into task instructions or exposed by the event metadata API. A separate trusted event-payload review contract is required before specialists can consume event content.
