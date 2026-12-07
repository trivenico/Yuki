# PostgreSQL Concurrent Generation Lease Claim Race Audit

**Severity:** Medium (P2) — duplicate concurrent generation / stale worker fencing  
**Status:** Fixed in shared store implementation; PostgreSQL concurrency regression test added  
**Affected code:** `core/conversation_store.py::ConversationStore.acquire_generation_lease`

## Finding

The lease claim path previously performed:
1. a read of the current lease expiry;
2. an application-side check that the lease was absent or expired;
3. an unconditional `INSERT ... ON CONFLICT DO UPDATE`.

That sequence is protected by `BEGIN IMMEDIATE` when running on SQLite, but the PostgreSQL adapter translates this to ordinary `BEGIN`. Under PostgreSQL's default READ COMMITTED isolation, two transactions can both observe an absent or expired lease before either writes. The unique-key conflict serializes the writes, but the unconditional `DO UPDATE` lets the second transaction replace the first transaction's newly-created live lease. Both callers can therefore report successful ownership, and the first worker's heartbeat/persistence fencing is invalidated.

This breaks the documented cross-process guarantee that only one worker can generate a response for a conversation at a time.

## Remediation pushed

Replaced the read-then-unconditional-upsert with one conditional upsert:

```sql
INSERT ... ON CONFLICT(conversation_id) DO UPDATE
SET owner_id=excluded.owner_id,
    lease_token=excluded.lease_token,
    expires_at=excluded.expires_at
WHERE conversation_generation_leases.expires_at <= ?
```

The database now evaluates the lease-expiry predicate as part of the atomic write. A concurrent contender whose lease is already live affects zero rows and receives `ConversationConflict`. The change works for both SQLite and PostgreSQL syntax supported by their respective engines.

Added a PostgreSQL integration test that synchronizes two claimants and asserts exactly one succeeds while the other receives a conflict. It runs only when `YUKI_TEST_POSTGRES_URL` is configured.

## Validation status

- Existing SQLite tests already cover active lease exclusion, expired lease reclamation, renewal, and stale-token rejection.
- New PostgreSQL concurrent-claim test is committed but requires the configured integration database.
- No live PostgreSQL instance was available/used in this audit.
- CI status must be checked on the latest commit before treating the fix as verified.
