# Phase 156 — Durable generation recovery

## Durable run records

Conversation user-message insertion can now create a generation-run record in the same SQLite transaction. This closes the crash window between recording a user turn and recording that generation began.

Each run records:
- Authenticated owner and conversation scope.
- The idempotent request ID and corresponding user-message ID.
- A constrained lifecycle state: running, completed, interrupted, failed or cancelled.
- A small JSON checkpoint (maximum 4 KiB).
- Start, update and terminal timestamps.

Checkpoints deliberately contain execution metadata only. Generated text, credentials, tool arguments and provider payloads are not copied into checkpoint storage.

## Recovery behavior

Before a new reply or idempotent retry proceeds, the service reconciles running records while holding the conversation generation lease.

- If an assistant response was already persisted before a crash, the run is marked completed.
- If the user message has no assistant response, the service appends a fixed, sanitized interrupted response and marks the run interrupted.
- An idempotent retry returns the persisted interrupted response.
- A new user turn can proceed after reconciliation.

## Side-effect safety

Recovery never replays the provider request or tool calls. A crash may occur after a tool has already caused an external side effect but before Yuki persisted the final assistant response. Automatically rerunning that work would risk duplicate actions. The user is asked to submit a new request instead.

## Operational boundary

This is durable interruption detection and safe transcript reconciliation, not automatic continuation from an arbitrary model-token checkpoint. True resumable execution requires tools with durable idempotency keys and explicit checkpoint contracts, plus provider-specific resumability where available.

The current store remains SQLite-oriented. PostgreSQL migrations and cross-host operational validation remain a separate production milestone.

## Operator and owner review surfaces

Interrupted conversation tool executions retain a bounded aggregate recovery summary in the generation checkpoint. The authenticated owner can inspect those summaries through `GET /v1/conversations/{conversation_id}/tool-operations`. The response is read-only, omits tool arguments and opaque execution identifiers, and never retries a tool.

Task-scoped approved tool actions use a separate administrator-only recovery workflow. That workflow checks the audit chain and ledger together, requires an operator reason, and can record only `executed`, `not_executed`, or `unresolved` decisions when the ledger evidence permits. It does not re-run the action.

## Conversation retention boundary

Archiving a conversation is a reversible visibility/lifecycle flag; it does not delete messages, generation checkpoints, or memory-operation receipts. There is currently no conversation deletion endpoint and no independent TTL cleanup for memory receipts. The receipts are foreign-key children of the conversation and would cascade if a future physical deletion path is introduced.

Do not add automatic expiry or physical deletion until the product defines user-visible deletion semantics, backup treatment, legal retention requirements, and a policy for unresolved operations. In particular, unresolved receipts must not be silently discarded by a generic cleanup job before a user or operator can review them.

## Limits

Owner-facing tool-operation summaries report the recovery classification captured during interrupted-generation reconciliation. They are not a live query of external providers and do not prove that a third-party side effect occurred. `automatic_replay` is always false. An `operator_review_required` state remains uncertain until separately reconciled through an evidence-backed workflow.

### Live ledger reconciliation

When the conversation runtime is composed with the durable tool execution ledger, the owner-facing review endpoint derives the execution identity from the authenticated owner, conversation, and request ID, then reads the current ledger records and verifies completed-result checksums. It reports aggregate state and counts only; call IDs, tool names, arguments, and result bodies remain private. If the ledger is unavailable or records expected by the checkpoint are missing, the response is `outcome_unknown` rather than an inferred success or non-execution.

This reconciliation is read-only. It does not fence calls, modify ledger state, replay a tool, or declare an external effect successful merely because a checkpoint claims it. The durable ledger remains a local SQLite coordination boundary and is not a cross-host transaction with external providers.


### Conversation recovery audit foundation

A dedicated `SQLiteConversationToolRecoveryAuditLog` now provides a separate append-only, hash-chained journal for future conversation-level operator decisions. Each event is bound to owner, conversation, request, execution, call, action digest, tool identity, actor hash, decision, reason hash, and the expected prior event ID. The journal verifies its full chain inside the append transaction and rejects stale per-call event IDs. Read access is owner/conversation scoped and exposes hashes rather than raw operator identity or reason text.

This now includes a first `ConversationToolRecoveryService` foundation. It enumerates candidates only from interrupted generation summaries already scoped to an owner and conversation, derives the opaque execution identity from that scope and request ID, and binds each decision to the exact call, tool, payload digest, and current per-call audit event ID. An `executed` decision requires `get_result` to validate the durable result checksum and identity; this confirms ledger completion only, not a third-party side effect. A `not_executed` decision is limited to prepared/claimed states and commits the ledger fence before writing the audit event. An `unresolved` decision is an uncertainty receipt and never changes ledger state. If audit insertion fails after fencing, the service raises the explicit `execution_fenced_but_audit_incomplete` outcome; the fence is not rolled back and no replay is attempted. The execution ledger retains an `audit_pending` marker in the same database as the fence. A later owner-scoped scan exposes that pending state to administrators. If the audit event committed but the ledger receipt update was interrupted, a later scan verifies the audit chain and reconciles the receipt idempotently. The fence is never cleared.

At the time this audit foundation was introduced, the operator-resolution service and API were not yet wired. The authenticated administrator API and runtime composition are now described below. Regression tests are authored but have not been run. The local hash chain is tamper-evident against accidental or partial record modification, not independently tamper-proof against an attacker who can replace the complete database. External immutable anchoring and cross-store atomicity remain separate requirements.

### Administrator conversation recovery API

The ASGI runtime can enable the operator surface by setting
`conversation_tool_recovery_audit_path` in its runtime config and configuring
the shared `tool_execution_ledger_path`. Runtime composition creates the
conversation recovery service against the exact conversation store and exact
execution ledger used by the application; supplying an independently
constructed service is also supported only when both object identities match.

The administrator-only routes are:

- `GET /v1/conversation-tool-recovery/{owner_id}/{conversation_id}`
- `GET /v1/conversation-tool-recovery/{owner_id}/{conversation_id}/history`
- `POST /v1/conversation-tool-recovery/{owner_id}/{conversation_id}/{execution_id}/{call_id}`

All routes require a valid administrator session. The history route verifies the complete audit chain before returning a bounded, read-only event list; it includes decision metadata and hashes, never raw operator identities or reason text. The operator identity is
taken from that session, never from the request body. Owner and conversation
scope are explicit in the route and passed unchanged to the owner-scoped store
query. The response exposes bounded ledger metadata and opaque digests only;
tool arguments and result bodies are not returned. The API does not expose an
owner-facing recovery-resolution route and never invokes a tool.

The operator API is an ASGI-host capability only. The root `main.py` interactive CLI and desktop launcher do not start an HTTP server or expose these routes. A deployment must explicitly host `build_conversation_runtime`, provide its authenticated session service, and set both storage paths; merely setting a CLI environment variable does not enable the endpoints.

The audit path is optional; without it, the operator API is not composed. This
keeps the feature disabled unless the host deliberately configures durable
audit storage. The local SQLite audit and execution stores are single-host
coordination boundaries, not a distributed transaction with external effects.
