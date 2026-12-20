import tempfile
import unittest
import sqlite3
import zipfile
from pathlib import Path

from scripts.backup_yuki import create_backup
from scripts.verify_yuki_backup import BackupVerificationError, verify_backup


class YukiBackupVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "YukiData"
        self.source.mkdir()
        (self.source / "notes.txt").write_text("verified owner data", encoding="utf-8")
        database = sqlite3.connect(self.source / "memory.sqlite3")
        database.execute("CREATE TABLE facts (value TEXT)")
        database.execute("INSERT INTO facts VALUES ('durable')")
        database.commit()
        database.close()
        self.archive = create_backup(self.source, self.root / "Backups")

    def test_verifies_manifest_hashes_and_sqlite_snapshots(self):
        report = verify_backup(self.archive)
        self.assertTrue(report["verified"])
        self.assertEqual(report["file_count"], 2)
        self.assertEqual(report["source_name"], "YukiData")

    def test_rejects_modified_member_even_when_zip_is_valid(self):
        tampered = self.root / "tampered.zip"
        with zipfile.ZipFile(self.archive) as source, zipfile.ZipFile(tampered, "w") as target:
            for item in source.infolist():
                payload = source.read(item.filename)
                if item.filename == "YukiData/notes.txt":
                    payload = b"modified after backup"
                target.writestr(item, payload)
        with self.assertRaisesRegex(BackupVerificationError, "digest_mismatch"):
            verify_backup(tampered)

    def test_rejects_archive_path_traversal(self):
        unsafe = self.root / "unsafe.zip"
        with zipfile.ZipFile(unsafe, "w") as bundle:
            bundle.writestr("../escape.txt", b"outside")
            bundle.writestr("_YUKI_BACKUP_MANIFEST.json", b"{}")
        with self.assertRaisesRegex(BackupVerificationError, "unsafe_member"):
            verify_backup(unsafe)

    def test_rejects_duplicate_archive_members(self):
        duplicate = self.root / "duplicate.zip"
        with zipfile.ZipFile(self.archive) as source, zipfile.ZipFile(duplicate, "w") as target:
            for item in source.infolist():
                target.writestr(item.filename, source.read(item.filename))
            target.writestr("YukiData/notes.txt", b"duplicate")
        with self.assertRaisesRegex(BackupVerificationError, "duplicate_member"):
            verify_backup(duplicate)


if __name__ == "__main__":
    unittest.main()
