# PostgreSQL Multi-Instance Schema Initialization Race Audit

**Severity:** Medium (P2) — startup availability under concurrent deployment  
**Status:** Fixed in PostgreSQL store  
**Affected code:** `core/postgres_conversation_store.py::PostgresConversationStore._initialize_schema`

## Finding

Every `PostgresConversationStore` constructor opens its own pool and immediately executes the schema's `CREATE TABLE IF NOT EXISTS` and `CREATE INDEX IF NOT EXISTS` statements. There was no database-level lock spanning the complete initialization sequence.

Those statements make repeated initialization idempotent in the ordinary sequential case, but do not serialize two independent application processes performing catalog DDL at the same time. Concurrent startup/rollout can cause catalog-object creation races and abort one instance's initialization. The constructor closes its pool when initialization fails, so that instance fails startup.

## Remediation pushed

Schema initialization now runs inside an explicit PostgreSQL transaction and acquires a transaction-scoped advisory lock before executing any DDL:

```sql
SELECT pg_advisory_xact_lock(0x59554B495343484D)
```

The lock is automatically released at transaction completion or rollback. Every application instance uses the same lock key, so only one can run the schema initialization sequence at a time. The existing idempotent DDL remains in place.

Added a regression test that asserts initialization obtains the transaction-scoped advisory lock before executing the DDL sequence. Also removed a duplicated skip decorator from the optional PostgreSQL concurrency test discovered during review.

## Validation status

- Source and regression test committed.
- The advisory lock behavior is covered with a mocked connection; no live multi-instance PostgreSQL startup test was run.
- No PostgreSQL database was modified during this audit.
- CI status must be checked on the latest commit.
