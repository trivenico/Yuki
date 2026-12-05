# PostgreSQL Optimistic Conversation Append Serialization Audit

**Severity:** Medium (P2) — concurrent write consistency / API error normalization  
**Status:** Fixed in shared store implementation

## Finding

The shared `append_message` implementation relies on `BEGIN IMMEDIATE` to serialize its read/check/insert/version-update sequence. SQLite provides the intended writer reservation. The PostgreSQL adapter translates `BEGIN IMMEDIATE` to ordinary `BEGIN`, which does not serialize the initial read.

Two PostgreSQL transactions could therefore both read the same conversation version and calculate the same next message sequence. The unique `(conversation_id, sequence)` constraint prevents duplicate persisted messages, but the losing request could surface a raw database integrity exception rather than the store's documented `ConversationConflict`. This also makes optimistic concurrency behavior backend-dependent.

## Remediation pushed

The shared implementation now claims the next conversation version using a conditional row update:

```sql
UPDATE conversations
SET version = ?, ...
WHERE conversation_id = ? AND owner_id = ? AND version = ?
```

The row update serializes competing PostgreSQL writers. Exactly one transaction can claim a given prior version; a loser returns `ConversationConflict` rather than relying on a later uniqueness failure. If the row update loses to a concurrent retry with the same idempotency key, the implementation re-reads that key and returns the already committed message when its role and content match. All later message and generation-run inserts remain in the same transaction and roll back together on failure.

Added a synchronized two-thread regression test asserting that only one same-version SQLite writer succeeds and the other receives the store-level conflict. The same conditional update is used by the PostgreSQL adapter.

## Validation status

- Source and regression test committed.
- No PostgreSQL integration database was contacted.
- CI status must be checked on the latest commit before treating the fix as verified.
