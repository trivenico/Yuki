from __future__ import annotations

import hashlib
from unittest import TestCase
from unittest.mock import MagicMock, patch

from core import postgres_migrations as migrations


class MigrationManifestTests(TestCase):
    def test_manifest_contains_real_baseline_and_sha256_checksum(self):
        items = migrations.load_migrations()
        self.assertEqual([item.version for item in items], [1])
        self.assertEqual(items[0].name, "0001_conversation_storage.sql")
        self.assertEqual(items[0].checksum, hashlib.sha256(items[0].sql.encode()).hexdigest())
        for table in (
            "conversations", "conversation_messages",
            "conversation_generation_leases", "conversation_generation_runs",
        ):
            self.assertIn(f"CREATE TABLE {table}", items[0].sql)

    def test_manifest_rejects_unregistered_sql_files(self):
        with patch.object(migrations, "MIGRATION_FILES", ("0001_conversation_storage.sql", "0002_unreviewed.sql")):
            with self.assertRaisesRegex(migrations.MigrationError, "manifest mismatch"):
                migrations.load_migrations()

    def test_history_rejects_unknown_versions(self):
        items = migrations.load_migrations()
        with self.assertRaisesRegex(migrations.MigrationError, "unknown"):
            migrations._validate_history({2: ("future.sql", "0" * 64)}, items)

    def test_history_rejects_gaps(self):
        items = migrations.load_migrations()
        with self.assertRaisesRegex(migrations.MigrationError, "gap"):
            migrations._validate_history({2: (items[0].name, items[0].checksum)}, items)

    def test_history_rejects_checksum_drift(self):
        item = migrations.load_migrations()[0]
        with self.assertRaisesRegex(migrations.MigrationError, "mismatch"):
            migrations._validate_history({1: (item.name, "0" * 64)}, (item,))

    def test_history_accepts_exact_applied_prefix(self):
        items = migrations.load_migrations()
        migrations._validate_history({1: (items[0].name, items[0].checksum)}, items)

    def test_baseline_adoption_requires_explicit_backup_acknowledgement(self):
        connection = MagicMock()
        connection.autocommit = True
        with self.assertRaisesRegex(migrations.MigrationError, "backup confirmation"):
            migrations.adopt_existing_schema(connection, confirm_backup=False)
        connection.execute.assert_not_called()

    def test_apply_requires_autocommit_connection(self):
        connection = MagicMock()
        connection.autocommit = False
        with self.assertRaisesRegex(migrations.MigrationError, "autocommit"):
            migrations.migrate(connection, apply=True)
        connection.execute.assert_not_called()

    def test_plan_does_not_create_ledger(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (None,)
        cursor.fetchall.return_value = []
        with patch.object(migrations, "load_migrations", return_value=(migrations.Migration(1, "001.sql", "SELECT 1", "a" * 64),)):
            self.assertEqual(len(migrations.migrate(connection, apply=False)), 1)
        connection.transaction.assert_not_called()
        connection.execute.assert_not_called()


    def test_history_reader_supports_psycopg_dictionary_rows(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = {"ledger_table": "yuki_schema_migrations"}
        cursor.fetchall.return_value = [
            {"version": 1, "name": "0001_conversation_storage.sql", "checksum": "a" * 64}
        ]
        exists, history = migrations._read_history(connection)
        self.assertTrue(exists)
        self.assertEqual(history, {1: ("0001_conversation_storage.sql", "a" * 64)})

    def test_existing_untracked_schema_fails_closed(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (None,)
        cursor.fetchall.return_value = [("conversations",)]
        with self.assertRaisesRegex(migrations.MigrationError, "untracked"):
            migrations._read_history(connection)


    def test_existing_untracked_views_sequences_and_foreign_tables_fail_closed(self):
        for relation_name, relation_kind in (
            ("audit_view", "v"),
            ("audit_materialized_view", "m"),
            ("audit_sequence", "S"),
            ("audit_foreign_table", "f"),
            ("partitioned_table", "p"),
        ):
            with self.subTest(relation=relation_name):
                connection = MagicMock()
                cursor = connection.cursor.return_value.__enter__.return_value
                cursor.fetchone.return_value = (None,)
                cursor.fetchall.return_value = [(relation_name, relation_kind)]
                with self.assertRaisesRegex(migrations.MigrationError, relation_name):
                    migrations._read_history(connection)
