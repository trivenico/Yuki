from __future__ import annotations

import os
import unittest

try:
    import psycopg
except ImportError:  # pragma: no cover - exercised in minimal developer installs
    psycopg = None

from core import postgres_migrations


DSN = os.environ.get("YUKI_TEST_POSTGRES_URL", "").strip()


@unittest.skipUnless(DSN and psycopg is not None, "requires disposable PostgreSQL integration database")
class PostgreSQLMigrationIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.admin_connection = psycopg.connect(DSN, autocommit=True)
        # The workflow provisions a disposable database. Build the same least-
        # privilege LOGIN -> NOLOGIN schema-owner chain used by deployment.
        with self.admin_connection.cursor() as cursor:
            cursor.execute("DROP SCHEMA public CASCADE")
            cursor.execute("CREATE SCHEMA public")
            for role_name in ("yuki_migration_executor", "yuki_schema_owner"):
                cursor.execute(
                    "SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = %s",
                    (role_name,),
                )
                if cursor.fetchone() is not None:
                    from psycopg import sql
                    cursor.execute(
                        sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role_name))
                    )
                    cursor.execute(
                        sql.SQL("DROP ROLE {}").format(sql.Identifier(role_name))
                    )
            cursor.execute(
                "CREATE ROLE yuki_schema_owner NOLOGIN NOSUPERUSER NOCREATEDB "
                "NOCREATEROLE NOREPLICATION NOBYPASSRLS"
            )
            cursor.execute(
                "CREATE ROLE yuki_migration_executor LOGIN NOINHERIT NOSUPERUSER "
                "NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS "
                "PASSWORD 'yuki_migration_test_password'"
            )
            cursor.execute("GRANT yuki_schema_owner TO yuki_migration_executor")
            cursor.execute("ALTER SCHEMA public OWNER TO yuki_schema_owner")
            # A hostile object in public must not shadow pg_catalog built-ins.
            cursor.execute(
                "CREATE FUNCTION public.length(text) RETURNS integer "
                "LANGUAGE sql IMMUTABLE AS 'SELECT 999'"
            )
            cursor.execute(
                "GRANT CONNECT ON DATABASE yuki_migrations_test TO yuki_migration_executor"
            )
        from psycopg.conninfo import make_conninfo
        executor_dsn = make_conninfo(
            DSN, user="yuki_migration_executor",
            password="yuki_migration_test_password",
        )
        self.connection = psycopg.connect(executor_dsn, autocommit=True)

    def tearDown(self) -> None:
        self.connection.close()
        self.admin_connection.close()

    def test_fresh_database_applies_all_migrations_and_is_idempotent(self) -> None:
        expected = tuple(item.name for item in postgres_migrations.load_migrations())
        applied = postgres_migrations.migrate(
            self.connection, apply=True, owner_role="yuki_schema_owner"
        )
        self.assertEqual(applied, expected)
        with self.connection.cursor() as cursor:
            cursor.execute("SET search_path = public, pg_temp")
            cursor.execute("SELECT length(%s)", ("abc",))
            self.assertEqual(cursor.fetchone()[0], 3)
        self.assertEqual(postgres_migrations.migrate(
            self.connection, apply=False, owner_role="yuki_schema_owner"
        ), ())
        self.assertEqual(postgres_migrations.migrate(
            self.connection, apply=True, owner_role="yuki_schema_owner"
        ), ())
        with self.connection.cursor() as cursor:
            cursor.execute(
                f"SELECT version, name FROM {postgres_migrations.LEDGER_TABLE} ORDER BY version"
            )
            rows = cursor.fetchall()
        self.assertEqual([row[0] for row in rows], list(range(1, 25)))
        self.assertEqual([row[1] for row in rows], list(expected))
        # The executor receives only schema USAGE and ledger SELECT after
        # RESET ROLE. It must not inherit schema-owner DDL or ledger mutation.
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT has_schema_privilege('yuki_migration_executor', 'public', 'USAGE'), "
                "has_schema_privilege('yuki_migration_executor', 'public', 'CREATE'), "
                "has_table_privilege('yuki_migration_executor', %s, 'SELECT'), "
                "has_table_privilege('yuki_migration_executor', %s, 'UPDATE')",
                (postgres_migrations.LEDGER_TABLE, postgres_migrations.LEDGER_TABLE),
            )
            self.assertEqual(cursor.fetchone(), (True, False, True, False))
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                cursor.execute(
                    "CREATE TABLE public.executor_must_not_create (id INTEGER)"
                )
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                cursor.execute(
                    f"UPDATE {postgres_migrations.LEDGER_TABLE} SET checksum = %s WHERE version = 1",
                    ("0" * 64,),
                )
        with self.admin_connection.cursor() as cursor:
            cursor.execute(
                "SELECT r.rolname FROM pg_catalog.pg_class c "
                "JOIN pg_catalog.pg_roles r ON r.oid = c.relowner "
                "WHERE c.oid = 'public.workflow_runs'::regclass"
            )
            self.assertEqual(cursor.fetchone()[0], "yuki_schema_owner")
            cursor.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema='public' AND table_name='workflow_runs' "
                "AND column_name='dependency_ready'"
            )
            self.assertIsNotNone(cursor.fetchone())
        with self.admin_connection.cursor() as cursor:
            cursor.execute(
                "SELECT tgname FROM pg_catalog.pg_trigger "
                "WHERE NOT tgisinternal AND tgname IN "
                "('workflow_goal_ownership_immutable', 'workflow_goal_events_append_only')"
            )
            trigger_names = {row[0] for row in cursor.fetchall()}
        self.assertEqual(
            trigger_names,
            {"workflow_goal_ownership_immutable", "workflow_goal_events_append_only"},
        )
        with self.admin_connection.cursor() as cursor:
            for table in ("conversations", "conversation_messages", "conversation_generation_leases", "conversation_generation_runs", "workflow_goals", "workflow_goal_tasks", "workflow_goal_dependencies", "workflow_goal_events"):
                cursor.execute("SELECT to_regclass(%s)", (f"public.{table}",))
                self.assertIsNotNone(cursor.fetchone()[0], table)

    def test_checksum_drift_fails_closed_without_applying_pending_work(self) -> None:
        postgres_migrations.migrate(
            self.connection, apply=True, owner_role="yuki_schema_owner"
        )
        with self.admin_connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE {postgres_migrations.LEDGER_TABLE} SET checksum = %s WHERE version = 1",
                ("0" * 64,),
            )
        with self.assertRaisesRegex(postgres_migrations.MigrationError, "history mismatch"):
            postgres_migrations.migrate(
                self.connection, apply=False, owner_role="yuki_schema_owner"
            )


if __name__ == "__main__":
    unittest.main()
