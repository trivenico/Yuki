# Durable event inbox

automation.event_inbox.EventInboxStore is the persistence boundary for future event-driven automation. It is intentionally a backend primitive, not a public webhook endpoint.

## Safety model

- Event types must be selected from the server-side ALLOWED_EVENT_TYPES set. Unknown values are rejected.
- Each delivery requires an owner identity supplied by trusted application authentication, not by an untrusted event payload.
- The database stores only SHA-256 hashes of owner and idempotency identifiers. The raw owner ID and caller idempotency key are not persisted in this table.
- The unique key (owner_hash, event_type, idempotency_hash) deduplicates retries for one owner and event type. Reusing that key with a different payload, workflow name, or workflow definition raises EventConflict.
- Payloads are bounded JSON objects. They are stored for audit/debug context but are never interpolated into workflow steps, action names, or handler arguments.
- Workflow definitions are canonicalized through WorkflowRunStore validation. The inbox only creates queued workflow runs; existing workflow approval checks remain authoritative.
- Workflow run idempotency keys include the owner hash and delivery hash, preventing cross-owner collisions despite the current workflow store's globally unique key constraint.

## Dispatch and recovery

dispatch_pending() atomically leases a bounded batch, creates each workflow run using its stable idempotency key, then acknowledges the inbox row only while the worker still owns a valid lease. A crash after workflow creation but before acknowledgement is safe to retry: WorkflowRunStore.create() returns the same run for the same key and identical definition. This deduplicates workflow creation, not arbitrary downstream side effects.

Expired claims return to the pending queue on a later dispatch pass. Failed dispatches retain their lease until expiry. The store uses SQLite and is intended for a single host/local filesystem, consistent with the current workflow and recurring stores. Multi-host deployment requires a shared transactional database and a distributed lease strategy.

## Current boundary

This increment does not expose an HTTP ingestion route, trust arbitrary third-party webhook signatures, or run workflows. A future integration adapter must authenticate its provider, derive owner identity from trusted credentials, normalize provider events into the allowlist, and call this inbox. A separate supervised worker may call dispatch_pending; execution remains approval-gated.

## Supervised dispatcher worker

`automation.event_dispatcher_worker.EventDispatcherWorker` provides bounded `run_once()` and synchronous `run_forever(stop_event, on_health=...)` operations. It does not spawn threads or start on import; the service manager owns its lifecycle. Configuration bounds polling to 0.1–300 seconds, leases to 1–3600 seconds, and batches to 1–100 events. Immutable health snapshots expose cycle counts, dispatch totals, retryable failures, timestamps, and exception class only. A health callback can atomically persist snapshots using the existing scheduler health writer. Callback failures propagate so the supervisor can restart or alert; transient dispatch errors are recorded and the worker continues polling.

## Workflow ownership boundary

Workflow runs now carry an optional `owner_hash` column, added through an additive SQLite migration so existing databases remain readable. The raw owner identifier is not stored; the store accepts a validated SHA-256 owner digest, and exposes `get_for_owner` / `list_for_owner` queries that derive the digest from the authenticated owner identifier. Legacy runs with a null owner remain visible only through legacy administrative/store methods and are not returned by owner-scoped reads. Event dispatch propagates the inbox's existing owner digest into the created workflow run. Owner-scoped idempotency retries must match both the request digest and owner digest. The existing global `get` and `list_runs` methods remain for trusted internal compatibility and must not be exposed directly by authenticated user-facing routes.
