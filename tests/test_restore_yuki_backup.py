import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.backup_yuki import create_backup
from scripts.restore_yuki_backup import restore_backup
from scripts.verify_yuki_backup import BackupVerificationError


class YukiBackupRestoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "YukiData"
        self.source.mkdir()
        (self.source / "notes.txt").write_text("owner data", encoding="utf-8")
        nested = self.source / "nested"
        nested.mkdir()
        (nested / "config.json").write_text('{"safe": true}', encoding="utf-8")
        database = sqlite3.connect(self.source / "memory.sqlite3")
        database.execute("CREATE TABLE facts (value TEXT)")
        database.execute("INSERT INTO facts VALUES ('durable')")
        database.commit()
        database.close()
        self.archive = create_backup(self.source, self.root / "Backups")
        self.destination = self.root / "Recovered" / "YukiData"
        self.destination.parent.mkdir()

    def test_restores_regular_files_and_sqlite_into_new_directory(self):
        restored = restore_backup(self.archive, self.destination)
        self.assertEqual(restored, self.destination)
        self.assertEqual((restored / "notes.txt").read_text(encoding="utf-8"), "owner data")
        self.assertEqual(
            (restored / "nested" / "config.json").read_text(encoding="utf-8"),
            '{"safe": true}',
        )
        connection = sqlite3.connect(restored / "memory.sqlite3")
        try:
            self.assertEqual(
                connection.execute("SELECT value FROM facts").fetchone()[0],
                "durable",
            )
            self.assertEqual(connection.execute("PRAGMA quick_check").fetchone()[0], "ok")
        finally:
            connection.close()

    def test_refuses_to_overwrite_existing_destination(self):
        self.destination.mkdir()
        sentinel = self.destination / "keep.txt"
        sentinel.write_text("do not replace", encoding="utf-8")
        with self.assertRaisesRegex(FileExistsError, "already_exists"):
            restore_backup(self.archive, self.destination)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "do not replace")

    def test_requires_destination_basename_to_match_archive_source(self):
        wrong = self.destination.parent / "OtherData"
        with self.assertRaisesRegex(ValueError, "must_match"):
            restore_backup(self.archive, wrong)
        self.assertFalse(wrong.exists())
        self.assertEqual(list(self.destination.parent.glob(".yuki-restore-*")), [])

    def test_rejects_tampered_archive_without_publishing_or_leaving_staging(self):
        tampered = self.root / "tampered.zip"
        with zipfile.ZipFile(self.archive, "r") as source, zipfile.ZipFile(tampered, "w") as target:
            for item in source.infolist():
                payload = source.read(item.filename)
                if item.filename == "YukiData/notes.txt":
                    payload = b"evil data!"
                target.writestr(item, payload)
        with self.assertRaises(BackupVerificationError):
            restore_backup(tampered, self.destination)
        self.assertFalse(self.destination.exists())
        self.assertEqual(list(self.destination.parent.glob(".yuki-restore-*")), [])

    def test_rejects_archive_symlink(self):
        linked = self.root / "linked.zip"
        try:
            linked.symlink_to(self.archive)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with self.assertRaisesRegex(ValueError, "regular_file"):
            restore_backup(linked, self.destination)
        self.assertFalse(self.destination.exists())


if __name__ == "__main__":
    unittest.main()
