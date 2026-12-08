from __future__ import annotations

import os
import threading
import unittest

import psycopg
from psycopg.rows import dict_row

from core import postgres_migrations as migrations


DATABASE_URL = os.environ.get("YUKI_TEST_POSTGRES_URL")


@unittest.skipUnless(DATABASE_URL, "requires isolated PostgreSQL integration database")
class PostgresMigrationIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # This test database is disposable and dedicated to this workflow job.
        with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
            connection.execute("DROP SCHEMA public CASCADE")
            connection.execute("CREATE SCHEMA public")

    def test_00_concurrent_fresh_database_migrations_are_serialized_and_idempotent(self):
        outcomes = []
        failures = []
        barrier = threading.Barrier(2)

        def apply_migrations():
            try:
                with psycopg.connect(
                    DATABASE_URL, autocommit=True, row_factory=dict_row
                ) as connection:
                    barrier.wait(timeout=10)
                    outcomes.append(migrations.migrate(connection, apply=True))
            except Exception as exc:  # captured for assertion in the main thread
                failures.append(exc)

        workers = [threading.Thread(target=apply_migrations) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=30)

        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(failures, [])
        self.assertEqual(outcomes, [(), ()])

        with psycopg.connect(DATABASE_URL, row_factory=dict_row) as connection:
            history = connection.execute(
                "SELECT version, name, checksum FROM public.yuki_schema_migrations"
            ).fetchall()
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0]["version"], 1)
            self.assertEqual(history[0]["name"], "0001_conversation_storage.sql")
            for table in (
                "conversations",
                "conversation_messages",
                "conversation_generation_leases",
                "conversation_generation_runs",
            ):
                exists = connection.execute(
                    "SELECT to_regclass(%s) AS relation", (f"public.{table}",)
                ).fetchone()["relation"]
                self.assertIsNotNone(exists)

    def _reset_public_schema(self, connection):
        connection.execute("DROP SCHEMA public CASCADE")
        connection.execute("CREATE SCHEMA public")

    def test_05_baseline_adoption_rejects_schema_drift_without_ledger(self):
        item = migrations.load_migrations()[0]
        with psycopg.connect(DATABASE_URL, autocommit=True, row_factory=dict_row) as connection:
            self._reset_public_schema(connection)
            connection.execute(item.sql)
            connection.execute("CREATE TABLE public.unexpected_table (id INTEGER PRIMARY KEY)")
            with self.assertRaisesRegex(migrations.MigrationError, "does not exactly match"):
                migrations.adopt_existing_schema(connection, confirm_backup=True)
            ledger = connection.execute(
                "SELECT to_regclass('public.yuki_schema_migrations') AS ledger"
            ).fetchone()["ledger"]
            self.assertIsNone(ledger)

    def test_06_baseline_adoption_records_only_verified_legacy_schema(self):
        item = migrations.load_migrations()[0]
        with psycopg.connect(DATABASE_URL, autocommit=True, row_factory=dict_row) as connection:
            self._reset_public_schema(connection)
            connection.execute(item.sql)
            migrations.adopt_existing_schema(connection, confirm_backup=True)
            history = connection.execute(
                "SELECT version, name, checksum FROM public.yuki_schema_migrations"
            ).fetchall()
            self.assertEqual(
                history,
                [{"version": 1, "name": item.name, "checksum": item.checksum}],
            )
            # Adoption is metadata-only: the original conversation schema remains intact.
            for table in (
                "conversations",
                "conversation_messages",
                "conversation_generation_leases",
                "conversation_generation_runs",
            ):
                self.assertIsNotNone(
                    connection.execute(
                        "SELECT to_regclass(%s) AS relation", (f"public.{table}",)
                    ).fetchone()["relation"]
                )

    def test_10_checksum_drift_is_rejected_against_live_ledger(self):
        item = migrations.load_migrations()[0]
        with psycopg.connect(DATABASE_URL, autocommit=True, row_factory=dict_row) as connection:
            self._reset_public_schema(connection)
            migrations.migrate(connection, apply=True)
            connection.execute(
                "UPDATE public.yuki_schema_migrations SET checksum=%s WHERE version=1",
                ("0" * 64,),
            )
            with self.assertRaisesRegex(migrations.MigrationError, "mismatch"):
                migrations.migrate(connection, apply=True)
            connection.execute(
                "UPDATE public.yuki_schema_migrations SET checksum=%s WHERE version=1",
                (item.checksum,),
            )


if __name__ == "__main__":
    unittest.main()
