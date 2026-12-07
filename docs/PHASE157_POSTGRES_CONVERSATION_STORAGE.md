# Phase 157 — PostgreSQL conversation persistence

## What changed

Yuki now has a PostgreSQL implementation of the existing conversation-store contract. The existing SQLite store remains the default and continues to support portable, local-first installs.

The PostgreSQL adapter uses:
- psycopg 3 with dictionary rows.
- A bounded psycopg connection pool (defaults: 1–10 connections).
- The same owner-scoped conversation, message, idempotency, generation lease and durable generation-run tables.
- PostgreSQL transactions for multi-statement operations.
- Parameterized queries and server-side constraints.
- A configuration-driven store factory.

## Configuration

SQLite remains the default:

```yaml
storage_backend: sqlite
workspace: ./yuki_workspace
```

For production PostgreSQL, set secrets through the deployment environment rather than committing credentials:

```bash
YUKI_STORAGE_BACKEND=postgres
YUKI_DATABASE_URL='postgresql://yuki:REDACTED@db.example.net/yuki?sslmode=verify-full'
```

Optional pool sizing is configured in YAML:

```yaml
database_pool_min: 1
database_pool_max: 10
```

Remote PostgreSQL endpoints must use TLS with `sslmode=require`, `verify-ca`, or `verify-full`. Prefer `verify-full` with a trusted CA. Loopback PostgreSQL may use a local non-TLS connection for development only.

Install the production dependencies from `requirements.txt`, which includes psycopg 3 and psycopg-pool.

## Application wiring

The embedding application creates the store once during startup:

```python
from core.config import load_config
from core.conversation_store_factory import create_conversation_store

config = load_config()
store = create_conversation_store(config)
# Inject store into ConversationService using the existing constructor.
```

Call `store.close()` during graceful application shutdown when using PostgreSQL. SQLite requires no explicit shutdown method.

## Migration and deployment safety

The PostgreSQL adapter validates a schema provisioned by the explicit `yuki-db-migrate` command; application startup never creates schema objects with the runtime database role. The migration runner applies a versioned 16-file manifest with SHA-256 history checks, a session advisory lock, a dedicated non-escalating LOGIN executor, and a pre-provisioned NOLOGIN owner role. It refuses to initialize a non-empty schema without its migration ledger. Existing databases created by the earlier unversioned adapter therefore require a separately reviewed, explicit adoption/export procedure; do not point the migration runner at them or assume automatic adoption. Existing installations must use a separately reviewed export/import migration before switching backends; never point the PostgreSQL adapter at a SQLite file or assume data was copied.

Before production rollout:
1. Provision a dedicated database, a non-escalating LOGIN migration executor, a NOLOGIN schema-owner role, and a least-privilege runtime application role. Grant the executor only the ability to SET ROLE to the owner and the minimum database/schema access required by the reviewed migration process.
Before running migrations, provision the roles as a database administrator (adapt database names and role names to the deployment):
```sql
CREATE ROLE yuki_schema_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE yuki_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE yuki_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT yuki_schema_owner TO yuki_migrator;
GRANT CONNECT ON DATABASE yuki TO yuki_migrator, yuki_runtime;
GRANT USAGE, CREATE ON SCHEMA public TO yuki_schema_owner;
GRANT USAGE ON SCHEMA public TO yuki_runtime;
```
After the initial migration, grant the runtime role only the required table operations and set owner-role defaults for future tables:
```sql
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO yuki_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE yuki_schema_owner IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO yuki_runtime;
```
The migration executor must not be a superuser or have role/database creation, replication, or RLS-bypass privileges. Keep its membership limited to the schema-owner role.

2. Supply the migration DSN through the systemd `database-url` credential (under `CREDENTIALS_DIRECTORY`) or `YUKI_DATABASE_URL`, never both. Run `yuki-db-migrate --plan` to inspect pending versions, then `yuki-db-migrate --apply` during a controlled maintenance window. Enable TLS certificate verification and restrict network ingress.
3. Configure encrypted, off-host backups and retention.
4. Test restore into a clean database and verify conversation counts and ownership boundaries.
5. Set pool limits against the database connection budget across all application replicas.
6. Run integration and concurrency tests against the actual PostgreSQL major version.
7. Keep SQLite as the rollback path until the PostgreSQL restore and cutover are verified.

Example backup and restore commands (run in a protected operations environment; never expose credentials in shell history):

```bash
pg_dump --format=custom --no-owner --file=yuki.dump "$YUKI_DATABASE_URL"
pg_restore --no-owner --dbname="$YUKI_RESTORE_DATABASE_URL" yuki.dump
```

## Known limitations

- The current adapter is a pooled single-database implementation, not a distributed database topology.
- Schema creation is idempotent but does not yet provide versioned migration tracking.
- Automated SQLite-to-PostgreSQL data migration is not included.
- Production acceptance still requires real PostgreSQL integration tests, failover/restore drills, load tests, and operational monitoring.
- The conversation API is dependency-injected; deployments must construct the selected store and inject it into ConversationService at startup.

This phase adds a real PostgreSQL storage implementation while being explicit about the operational work still required before claiming production readiness.
