# PostgreSQL conversation storage and migrations

The PostgreSQL adapter uses psycopg 3 and a bounded connection pool. SQLite remains the default local-first backend.

## Versioned schema

The canonical PostgreSQL schema is represented by `migrations/postgres/0001_conversation_storage.sql`. It captures the four tables and indexes previously created inline by the adapter: conversations; messages with sequence/idempotency constraints; generation leases; and generation runs with status constraints.

`core.postgres_migrations` validates an explicit ordered manifest, computes SHA-256 checksums, validates that recorded history is a contiguous prefix, serializes concurrent migration attempts with a PostgreSQL advisory lock, and applies each migration and its ledger row in one transaction. The runner requires an autocommit psycopg connection.

## Safe adoption policy

A database with existing public tables but no `yuki_schema_migrations` ledger is rejected. The runner cannot infer that an existing schema is equivalent to the baseline and will not silently mark it as migrated. Existing installations require a separately reviewed backup and baseline-adoption procedure. No automatic data rewrite or SQLite-to-PostgreSQL copy is performed.

The adapter will invoke migrations during initialization. A new, empty database therefore needs permission to create the migration ledger and baseline schema. A future least-privilege split between schema-owner and application roles remains deployment work; never grant superuser to the application.

## Operational requirements

SQLite remains the default. PostgreSQL is selected explicitly with `YUKI_STORAGE_BACKEND=postgres` and `YUKI_DATABASE_URL`. Remote connections must verify TLS certificates; prefer `sslmode=verify-full`.

Before production use:
1. Provision a new, empty PostgreSQL database and a dedicated non-superuser migration identity.
2. Back up and verify restore before upgrades.
3. Run migrations as a controlled deployment step before application rollout.
4. Restrict application role privileges to required tables and operations.
5. Test migration interruption, restore and concurrency against each supported PostgreSQL major version.

The baseline has not yet been validated against a live PostgreSQL service in CI. Versioned migration support does not imply production database acceptance.
