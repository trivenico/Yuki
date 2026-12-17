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
content. Payloads are bounded strict JSON and are never interpolated into a
workflow definition. Idempotency keys are scoped to owner and event type.

The API is an authenticated application intake surface, not an anonymous public webhook. External webhook signature verification and provider-specific source authentication are not implemented. It does not dispatch events or execute tasks on request. New events remain pending until a separately
authorized dispatcher runs. EventInboxStore.dispatch_pending supports an
owner_id filter so an owner-triggered dispatch cannot claim or reset another
owner's leases. An unscoped dispatch is reserved for a trusted service.

The current hosted TaskRuntime remains deny-by-default and no background event
dispatcher is started by web startup. A production event processing service
still needs owner-scoped task execution, explicit approval, a real worker
deployment and durable retry/lease monitoring. SQLite storage is local and
single-host.


Dispatch claims now carry a fresh random fencing token per lease acquisition. Acknowledgement requires the exact claim token as well as the worker ID and unexpired lease; reusing a configured worker ID cannot let a stale process acknowledge a later process's claim. Existing SQLite inbox files are upgraded additively with the nullable claim-token column.
