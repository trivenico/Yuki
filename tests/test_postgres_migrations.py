from __future__ import annotations

import hashlib
import unittest
from unittest.mock import MagicMock, call, patch

from core import postgres_migrations as migrations


class MigrationManifestTests(unittest.TestCase):
    def test_manifest_is_contiguous_and_checksums_are_sha256(self) -> None:
        items = migrations.load_migrations()
        self.assertEqual([item.version for item in items], list(range(1, 17)))
        for item in items:
            self.assertEqual(item.checksum, hashlib.sha256(item.sql.encode()).hexdigest())
            self.assertTrue(item.sql.strip())

    def test_operations_guide_matches_manifest_range(self) -> None:
        from pathlib import Path

        guide = (
            Path(__file__).resolve().parents[1]
            / "docs/POSTGRES_MIGRATION_OPERATIONS.md"
        ).read_text(encoding="utf-8")
        self.assertIn("0001–0016", guide)
        self.assertNotIn("0001–0015", guide)

    def test_manifest_rejects_unregistered_sql_files(self) -> None:
        registered = migrations.MIGRATION_FILES
        with patch.object(migrations, "MIGRATION_FILES", registered[:-1]):
            with self.assertRaisesRegex(migrations.MigrationError, "manifest mismatch"):
                migrations.load_migrations()

    def test_history_rejects_checksum_drift(self) -> None:
        item = migrations.load_migrations()[0]
        with self.assertRaisesRegex(migrations.MigrationError, "history mismatch"):
            migrations._validate_history({1: (item.name, "0" * 64)}, (item,))

    def test_history_rejects_unknown_versions_and_gaps(self) -> None:
        items = migrations.load_migrations()
        with self.assertRaisesRegex(migrations.MigrationError, "unknown"):
            migrations._validate_history({99: ("future.sql", "0" * 64)}, items)
        with self.assertRaisesRegex(migrations.MigrationError, "gap"):
            migrations._validate_history(
                {1: (items[0].name, items[0].checksum), 3: (items[2].name, items[2].checksum)},
                items,
            )

    def test_history_accepts_exact_prefix(self) -> None:
        items = migrations.load_migrations()
        applied = {item.version: (item.name, item.checksum) for item in items[:4]}
        migrations._validate_history(applied, items)


class MigrationCredentialTests(unittest.TestCase):
    def test_migration_dsn_requires_verified_tls(self) -> None:
        for dsn in (
            "postgresql://migrator:secret@db/yuki",
            "postgresql://migrator:secret@db/yuki?sslmode=require",
            "postgresql://migrator:secret@db/yuki?sslmode=verify-ca",
        ):
            with self.subTest(dsn=dsn):
                with self.assertRaisesRegex(migrations.MigrationError, "sslmode=verify-full"):
                    migrations._require_verified_tls(dsn)

    def test_migration_dsn_accepts_verified_tls(self) -> None:
        migrations._require_verified_tls(
            "postgresql://migrator:secret@db/yuki?sslmode=verify-full"
        )

    def test_migration_systemd_unit_has_restrictive_host_isolation(self) -> None:
        from pathlib import Path

        unit_path = Path(__file__).resolve().parents[1] / "deploy/systemd/yuki-migrate.service.example"
        unit = unit_path.read_text(encoding="utf-8")
        for directive in (
            "NoNewPrivileges=true",
            "ProtectSystem=strict",
            "ProtectHome=true",
            "ProtectClock=true",
            "ProtectHostname=true",
            "ProtectProc=invisible",
            "ProcSubset=pid",
            "RestrictNamespaces=true",
            "SystemCallArchitectures=native",
            "CapabilityBoundingSet=",
            "AmbientCapabilities=",
            "UMask=0077",
            "LoadCredential=database-url:",
        ):
            with self.subTest(directive=directive):
                self.assertIn(directive, unit)
        for forbidden in (
            "Environment=YUKI_DATABASE_URL=",
            "Environment=DATABASE_URL=",
            "Environment=PGPASSWORD=",
        ):
            self.assertNotIn(forbidden, unit)

    def test_systemd_credential_is_loaded_without_environment_dsn(self) -> None:
        with patch.dict("os.environ", {"CREDENTIALS_DIRECTORY": "/run/credentials/yuki-migrate"}, clear=True):
            with patch("core.postgres_migrations.Path.read_text", return_value="postgresql://migrator:secret@db/yuki?sslmode=verify-full"):
                psycopg_module = MagicMock()
                with patch.dict("sys.modules", {"psycopg": psycopg_module}):
                    with patch("core.postgres_migrations.migrate", return_value=()) as migrate:
                        with patch("sys.argv", ["yuki-db-migrate", "--plan"]):
                            self.assertEqual(migrations.main(), 0)
        psycopg_module.connect.assert_called_once_with(
            "postgresql://migrator:secret@db/yuki?sslmode=verify-full", autocommit=True,
        )
        self.assertEqual(migrate.call_count, 1)

    def test_ambiguous_systemd_and_environment_credentials_are_rejected(self) -> None:
        with patch.dict(
            "os.environ",
            {"CREDENTIALS_DIRECTORY": "/run/credentials/yuki-migrate", "YUKI_DATABASE_URL": "postgresql://db/yuki"},
            clear=True,
        ):
            with patch("sys.argv", ["yuki-db-migrate", "--plan"]):
                with self.assertRaises(SystemExit):
                    migrations.main()

    def test_missing_systemd_credential_fails_closed(self) -> None:
        with patch.dict("os.environ", {"CREDENTIALS_DIRECTORY": "/run/credentials/yuki-migrate"}, clear=True):
            with patch("core.postgres_migrations.Path.read_text", side_effect=OSError("missing")):
                with patch("sys.argv", ["yuki-db-migrate", "--plan"]):
                    with self.assertRaises(SystemExit):
                        migrations.main()


class MigrationExecutionTests(unittest.TestCase):
    def test_nonempty_schema_without_ledger_is_rejected(self) -> None:
        cursor = MagicMock()
        cursor.fetchone.return_value = (None,)
        cursor.fetchall.return_value = [("existing_table",)]
        with self.assertRaisesRegex(migrations.MigrationError, "non-empty"):
            migrations._ensure_safe_initialization(cursor)

    def test_empty_schema_without_ledger_is_allowed(self) -> None:
        cursor = MagicMock()
        cursor.fetchone.return_value = (None,)
        cursor.fetchall.return_value = []
        migrations._ensure_safe_initialization(cursor)

    def test_ledger_creation_is_explicitly_apply_only(self) -> None:
        connection = MagicMock()
        cursor = connection.cursor.return_value
        cursor.fetchone.return_value = (None,)
        cursor.fetchall.return_value = []
        with patch.object(migrations, "load_migrations", return_value=()):
            self.assertEqual(migrations.migrate(connection, apply=False), ())
        connection.transaction.assert_not_called()

    def test_apply_failure_stops_before_later_migrations(self) -> None:
        connection = MagicMock()
        cursor = connection.cursor.return_value
        cursor.fetchone.side_effect = [(None,), (None,)]
        cursor.fetchall.return_value = []
        tx_cursor = connection.cursor.return_value.__enter__.return_value
        tx_cursor.execute.side_effect = [None, RuntimeError("ddl failed")]
        first = migrations.Migration(1, "0001_test.sql", "SELECT 1", "a" * 64)
        second = migrations.Migration(2, "0002_test.sql", "SELECT 2", "b" * 64)
        with patch.object(migrations, "load_migrations", return_value=(first, second)):
            with self.assertRaisesRegex(RuntimeError, "ddl failed"):
                migrations.migrate(connection, apply=True)
        self.assertEqual(tx_cursor.execute.call_count, 2)


if __name__ == "__main__":
    unittest.main()
