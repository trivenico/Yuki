# Assistant Append Idempotency Replay After Lease Expiry Audit

**Severity:** Medium (P2, recovery/availability)  
**Area:** Conversation append idempotency and generation lease fencing  
**Status:** Fixed

## Finding

The shared conversation store checked conversation archival state and validated the current generation lease before looking up an existing message by its idempotency key. For a fenced assistant append, a write could commit successfully while the client lost its acknowledgement. If the generation lease expired or was released before the caller retried, the retry was rejected as a stale lease even though the exact message was already persisted.

This made the intended idempotency mechanism unable to recover an ambiguous commit outcome in a normal lease-expiry scenario. It did not create duplicate messages, but it could leave callers unable to confirm the committed result through the supported retry path.

## Remediation

The append transaction now resolves an existing idempotency key first, after verifying that the conversation exists and belongs to the caller. An exact role/content replay returns the original committed message without requiring a still-live lease or an unchanged expected version. Conflicting content under the same key remains rejected. For a new write, archive and live-lease checks still run before any mutation.

This preserves fencing for new assistant writes while making already-committed writes safely retryable.

## Regression coverage

Added a regression test that persists an assistant message under a valid lease, releases the lease, then retries the same message with the same idempotency key and verifies that the original message is returned with `created=False`.

## Validation limits

Source, test, and report changes were pushed. Tests were not executed locally in this pass, and no live PostgreSQL instance was used. The shared store implementation is exercised by both SQLite and the PostgreSQL adapter; CI should validate both paths where the PostgreSQL test DSN is configured.
