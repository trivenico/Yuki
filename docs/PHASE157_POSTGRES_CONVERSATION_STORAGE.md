# PostgreSQL conversation storage and migrations

The PostgreSQL adapter uses psycopg 3 and a bounded connection pool. SQLite remains the default local-first backend.

## Versioned schema

The canonical PostgreSQL schema is represented by `core/migrations/postgres/0001_conversation_storage.sql`. It captures the four conversation tables and their indexes, foreign keys and constraints.

`core.postgres_migrations` validates an explicit ordered manifest, computes SHA-256 checksums, validates that recorded history is a contiguous prefix, serializes concurrent migration attempts with a PostgreSQL advisory lock, and applies each migration and its history record in one transaction. The runner requires an autocommit psycopg connection.

## Compatibility and adoption

The application adapter deliberately retains its idempotent inline schema bootstrap for backward compatibility. It does **not** automatically invoke the migration runner: existing deployments may already have the schema but no migration ledger, and silently treating those databases as a fresh baseline would be unsafe.

The migration runner rejects a database with existing public tables but no `yuki_schema_migrations` ledger. It cannot infer that an existing schema is equivalent to the baseline. Existing installations require a separately reviewed backup, schema verification and explicit baseline-adoption procedure before they can be managed by versioned migrations. No automatic data rewrite or SQLite-to-PostgreSQL copy is performed.

For a new, empty, isolated PostgreSQL database, an operator can invoke `core.postgres_migrations.migrate(connection, apply=True)` using a psycopg connection configured with `autocommit=True`. Run this as a controlled deployment step, not as an implicit application-startup side effect.

## Operational requirements

SQLite remains the default. PostgreSQL is selected explicitly with `YUKI_STORAGE_BACKEND=postgres` and `YUKI_DATABASE_URL`. Remote connections must verify TLS certificates; prefer `sslmode=verify-full`.

Before production use:
1. Provision a new, empty PostgreSQL database and a dedicated non-superuser migration identity.
2. Back up and verify restore before upgrades.
3. Run migrations as a controlled deployment step before application rollout.
4. Restrict application role privileges to required tables and operations.
5. Complete a separately reviewed adoption path for databases created by the legacy inline bootstrap.
6. Test migration interruption, restore and concurrency against each supported PostgreSQL major version.

CI now has a PostgreSQL 16 service job intended to exercise fresh-database initialization, concurrent migration attempts, idempotency and checksum drift. Passing that job will validate this migration path against PostgreSQL 16; it will not establish production database acceptance, role separation, restore readiness or safe adoption of existing databases.
