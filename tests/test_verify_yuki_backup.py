import tempfile
import unittest
import sqlite3
import json
import hashlib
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

    def test_rejects_corrupt_sqlite_even_when_manifest_hash_matches(self):
        tampered = self.root / "corrupt-sqlite.zip"
        with zipfile.ZipFile(self.archive) as source:
            manifest = json.loads(source.read("_YUKI_BACKUP_MANIFEST.json"))
            members = {item.filename: source.read(item.filename) for item in source.infolist()}
        database_record = next(item for item in manifest["files"] if item["path"] == "memory.sqlite3")
        corrupt = b"not a sqlite database"
        database_record["size"] = len(corrupt)
        database_record["sha256"] = hashlib.sha256(corrupt).hexdigest()
        members["YukiData/memory.sqlite3"] = corrupt
        members["_YUKI_BACKUP_MANIFEST.json"] = json.dumps(manifest).encode("utf-8")
        with zipfile.ZipFile(tampered, "w") as target:
            for name, payload in members.items():
                target.writestr(name, payload)
        with self.assertRaisesRegex(BackupVerificationError, "sqlite_integrity_check_failed"):
            verify_backup(tampered)

    def test_rejects_non_regular_zip_members(self):
        unsafe = self.root / "fifo-member.zip"
        with zipfile.ZipFile(unsafe, "w") as bundle:
            item = zipfile.ZipInfo("YukiData/pipe")
            item.external_attr = (0o010600 << 16)
            bundle.writestr(item, b"not a regular file")
            bundle.writestr("_YUKI_BACKUP_MANIFEST.json", b"{}")
        with self.assertRaisesRegex(BackupVerificationError, "unsafe_member"):
            verify_backup(unsafe)

    def test_rejects_archive_path_traversal(self):
        unsafe = self.root / "unsafe.zip"
        with zipfile.ZipFile(unsafe, "w") as bundle:
            bundle.writestr("../escape.txt", b"outside")
            bundle.writestr("_YUKI_BACKUP_MANIFEST.json", b"{}")
        with self.assertRaisesRegex(BackupVerificationError, "unsafe_member"):
            verify_backup(unsafe)

    def test_rejects_ambiguous_or_non_finite_manifest_json(self):
        malformed_manifests = (
            b'{"schema_version":1,"schema_version":1,"source_name":"YukiData","files":[]}',
            b'{"schema_version":1,"source_name":"YukiData","files":[],"extra":NaN}',
            b'{"schema_version":1,"source_name":"YukiData","files":[],"extra":1e999}',
            b'{"schema_version":true,"source_name":"YukiData","files":[]}',
        )
        for index, payload in enumerate(malformed_manifests):
            with self.subTest(index=index):
                malformed = self.root / f"malformed-manifest-{index}.zip"
                with zipfile.ZipFile(malformed, "w") as bundle:
                    bundle.writestr("_YUKI_BACKUP_MANIFEST.json", payload)
                with self.assertRaises(BackupVerificationError):
                    verify_backup(malformed)

    def test_rejects_duplicate_archive_members(self):
        duplicate = self.root / "duplicate.zip"
        with zipfile.ZipFile(self.archive) as source, zipfile.ZipFile(duplicate, "w") as target:
            for item in source.infolist():
                target.writestr(item.filename, source.read(item.filename))
            target.writestr("YukiData/notes.txt", b"duplicate")
        with self.assertRaisesRegex(BackupVerificationError, "duplicate_member"):
            verify_backup(duplicate)


    def test_rejects_nonportable_windows_archive_members(self):
        for index, name in enumerate(("YukiData/CON.txt", "YukiData/CON .txt", "YukiData/trailing./file.txt", "YukiData/space /file.txt")):
            with self.subTest(name=name):
                unsafe = self.root / f"nonportable-{index}.zip"
                with zipfile.ZipFile(unsafe, "w") as bundle:
                    bundle.writestr(name, b"unsafe")
                    bundle.writestr("_YUKI_BACKUP_MANIFEST.json", b"{}")
                with self.assertRaisesRegex(BackupVerificationError, "unsafe_member"):
                    verify_backup(unsafe)

    def test_rejects_case_insensitive_archive_path_collisions(self):
        colliding = self.root / "case-collision.zip"
        with zipfile.ZipFile(self.archive) as source, zipfile.ZipFile(colliding, "w") as target:
            for item in source.infolist():
                target.writestr(item, source.read(item.filename))
            target.writestr("YukiData/NOTES.TXT", b"second spelling")
        with self.assertRaisesRegex(BackupVerificationError, "portable_path_collision"):
            verify_backup(colliding)


    def test_rejects_file_directory_prefix_conflicts(self):
        conflict = self.root / "file-directory-conflict.zip"
        with zipfile.ZipFile(self.archive) as source, zipfile.ZipFile(conflict, "w") as target:
            for item in source.infolist():
                target.writestr(item, source.read(item.filename))
            target.writestr("YukiData/notes.txt/child.txt", b"cannot coexist with notes.txt")
        with self.assertRaisesRegex(BackupVerificationError, "file_directory_collision"):
            verify_backup(conflict)




if __name__ == "__main__":
    unittest.main()
