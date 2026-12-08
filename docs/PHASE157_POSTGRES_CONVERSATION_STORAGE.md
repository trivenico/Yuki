# PostgreSQL conversation storage and migrations

The PostgreSQL adapter uses psycopg 3 and a bounded connection pool. SQLite remains the default local-first backend.

## Versioned schema

The canonical PostgreSQL schema is represented by `core/migrations/postgres/0001_conversation_storage.sql`. It captures the four conversation tables and their indexes, foreign keys and constraints.

`core.postgres_migrations` validates an explicit ordered manifest, computes SHA-256 checksums, validates that recorded history is a contiguous prefix, serializes concurrent migration attempts with a PostgreSQL advisory lock, and applies each migration and its history record in one transaction. The runner requires an autocommit psycopg connection.

## Compatibility and verified baseline adoption

The application adapter deliberately retains its idempotent inline schema bootstrap for backward compatibility. It does **not** automatically invoke the migration runner: existing deployments may already have the schema but no migration ledger.

The migration runner rejects a database with existing public relations but no `yuki_schema_migrations` ledger. It does not assume that familiar table names prove schema equivalence.

For an existing installation, first take and verify a restorable backup and stop application writers. Then connect with an autocommit psycopg connection and explicitly call:

```python
from core.postgres_migrations import adopt_existing_schema

adopt_existing_schema(connection, confirm_backup=True)
```

The adoption operation:
1. Acquires the same PostgreSQL advisory lock as migration application.
2. Creates the reviewed baseline in a uniquely named temporary schema inside a transaction.
3. Compares the existing `public` schema's relations, columns, defaults, constraints and index definitions against that baseline.
4. Rejects any structural difference and rolls back without writing a ledger.
5. On an exact match, drops only the temporary verification schema and records the baseline version/checksum in the migration ledger.

It does not rewrite conversation data or alter the existing conversation tables. The explicit `confirm_backup=True` argument is an operator acknowledgement, not an automated backup verification. Keep application writes stopped during adoption and retain the backup until post-adoption validation is complete.

The fingerprint is intentionally conservative: unrelated objects in `public` can cause adoption to fail. Do not delete objects to force adoption. Review the schema and design a separate migration if the database has legitimate additional objects.

For a new, empty, isolated PostgreSQL database, invoke `core.postgres_migrations.migrate(connection, apply=True)` using a psycopg connection configured with `autocommit=True`. Run it as a controlled deployment step, not as an implicit application-startup side effect.

## Operational requirements

SQLite remains the default. PostgreSQL is selected explicitly with `YUKI_STORAGE_BACKEND=postgres` and `YUKI_DATABASE_URL`. Remote connections must verify TLS certificates; prefer `sslmode=verify-full`.

Before production use:
1. Provision a dedicated non-superuser migration identity.
2. Back up and verify restore before upgrades and baseline adoption.
3. Run migrations as a controlled deployment step before application rollout.
4. Restrict application role privileges to required tables and operations.
5. Validate adoption against representative legacy databases and review any additional public-schema objects.
6. Test migration interruption, restore and concurrency against each supported PostgreSQL major version.

CI includes a PostgreSQL 16 service job for fresh-database migration, concurrency, idempotency, checksum drift and baseline-adoption tests. Passing that job validates this migration path against PostgreSQL 16; it does not establish production database acceptance, role separation, restore readiness or backup verification.
