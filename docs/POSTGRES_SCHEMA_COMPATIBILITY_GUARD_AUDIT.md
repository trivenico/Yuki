# PostgreSQL Conversation Schema Compatibility Audit

**Severity:** Medium (P2) — incompatible existing schema can cause runtime failures  
**Status:** Fixed with fail-fast schema validation  
**Scope:** `PostgresConversationStore._initialize_schema`

## Finding

The PostgreSQL adapter used `CREATE TABLE IF NOT EXISTS` and `CREATE INDEX IF NOT EXISTS` during startup. These clauses do not reconcile an existing table with the schema the application expects. If an older, manually created, or partially provisioned table already exists with missing columns or incompatible column types, the DDL can leave it untouched and startup could proceed until a later request fails.

This is particularly hazardous for rolling upgrades and manually restored databases: the process had no explicit compatibility check after the DDL sequence.

## Remediation pushed

After acquiring the transaction-scoped schema advisory lock and executing the idempotent DDL, startup now queries `information_schema.columns` in the active schema and verifies every required conversation-store column and PostgreSQL data type across:

- `conversations`
- `conversation_messages`
- `conversation_generation_leases`
- `conversation_generation_runs`

Missing columns or mismatched types produce a bounded diagnostic and raise a startup error. The enclosing transaction rolls back, and the constructor's existing exception handling closes the connection pool. This prevents a known-incompatible schema from silently entering service.

Added unit tests for both incompatible and expected schema metadata.

## Limits / follow-up

This is a compatibility guard, not a versioned migration framework. It validates required column presence and data types; it does not yet prove that all existing constraints, foreign keys, defaults, indexes, or nullability match the intended definitions. The earlier missing `core.postgres_migrations` implementation remains a separate documented blocker; this change does not invent or replace that migration system.

## Validation

- Source and tests committed to PR #1346.
- Tests were not executed locally and no live PostgreSQL database was contacted.
- CI status should be checked against the latest branch head.
