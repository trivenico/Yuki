import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.backup_yuki import _copy_regular_file, create_backup


class YukiBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "YukiData"
        self.source.mkdir()
        self.destination = self.root / "Backups"

    def test_backup_contains_consistent_sqlite_snapshot_and_manifest(self):
        database = self.source / "conversations.sqlite3"
        writer = sqlite3.connect(database)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE messages (body TEXT)")
        writer.execute("INSERT INTO messages VALUES ('committed in WAL')")
        writer.commit()
        # Keep the writer open so the committed transaction remains in WAL.
        archive = create_backup(self.source, self.destination)
        writer.close()

        with zipfile.ZipFile(archive) as bundle:
            manifest = json.loads(bundle.read("_YUKI_BACKUP_MANIFEST.json"))
            self.assertEqual(manifest["schema_version"], 1)
            record = next(item for item in manifest["files"] if item["path"] == "conversations.sqlite3")
            self.assertEqual(record["kind"], "sqlite_snapshot")
            extracted = self.root / "restored.sqlite3"
            extracted.write_bytes(bundle.read("YukiData/conversations.sqlite3"))
        restored = sqlite3.connect(extracted)
        try:
            self.assertEqual(
                restored.execute("SELECT body FROM messages").fetchone()[0],
                "committed in WAL",
            )
            self.assertEqual(restored.execute("PRAGMA quick_check").fetchone()[0], "ok")
        finally:
            restored.close()

    def test_corrupt_database_aborts_without_publishing_archive(self):
        (self.source / "broken.sqlite3").write_bytes(b"not sqlite")
        with self.assertRaises(Exception):
            create_backup(self.source, self.destination)
        self.assertEqual(list(self.destination.glob("yuki-data-*.zip")), [])

    def test_symlinked_source_file_is_rejected(self):
        target = self.root / "outside.txt"
        target.write_text("private")
        try:
            (self.source / "linked.txt").symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with self.assertRaisesRegex(RuntimeError, "unsafe_file"):
            create_backup(self.source, self.destination)

    def test_preserves_ordinary_files_with_sqlite_sidecar_like_suffixes(self):
        sidecar_like = self.source / "operator-notes-wal"
        sidecar_like.write_text("ordinary file, not a SQLite sidecar", encoding="utf-8")
        archive = create_backup(self.source, self.destination)
        with zipfile.ZipFile(archive) as bundle:
            self.assertEqual(
                bundle.read("YukiData/operator-notes-wal").decode("utf-8"),
                "ordinary file, not a SQLite sidecar",
            )

    def test_backup_destination_cannot_be_inside_source(self):
        with self.assertRaisesRegex(ValueError, "separate"):
            create_backup(self.source, self.source / "backups")

    def test_rejects_source_mutation_during_copy_and_removes_partial_output(self):
        from unittest.mock import patch
        source = self.source / 'mutable.txt'
        source.write_text('before', encoding='utf-8')
        expected = source.lstat()
        destination = self.root / 'partial.txt'
        def mutate_during_copy(source_stream, target_stream, length):
            target_stream.write(source_stream.read())
            # Change the size as well as contents so filesystems with coarse
            # timestamp resolution still expose the concurrent mutation.
            source.write_text('after-mutated', encoding='utf-8')
        with patch('scripts.backup_yuki.shutil.copyfileobj', side_effect=mutate_during_copy):
            with self.assertRaisesRegex(RuntimeError, 'source_changed_during_snapshot'):
                _copy_regular_file(source, destination, expected)
        self.assertFalse(destination.exists())
    def test_archive_verifier_must_accept_before_publication(self):
        from unittest.mock import patch
        with patch('scripts.verify_yuki_backup.verify_backup', side_effect=ValueError('rejected')):
            with self.assertRaisesRegex(ValueError, 'rejected'):
                create_backup(self.source, self.destination)
        self.assertEqual(list(self.destination.glob('yuki-data-*.zip')), [])

    @unittest.skipUnless(__import__('os').name == 'posix', 'POSIX symlink semantics')
    def test_sqlite_source_replacement_during_open_aborts_backup(self):
        from unittest.mock import patch
        database = self.source / 'replace.sqlite3'
        connection = sqlite3.connect(database)
        connection.execute('CREATE TABLE facts (value TEXT)')
        connection.execute("INSERT INTO facts VALUES ('source')")
        connection.commit()
        connection.close()
        outside = self.root / 'outside.sqlite3'
        connection = sqlite3.connect(outside)
        connection.execute('CREATE TABLE facts (value TEXT)')
        connection.execute("INSERT INTO facts VALUES ('outside')")
        connection.commit()
        connection.close()
        original_connect = sqlite3.connect
        replaced = False
        def replace_before_sqlite_open(*args, **kwargs):
            nonlocal replaced
            if not replaced and kwargs.get('uri') is True:
                replaced = True
                database.unlink()
                database.symlink_to(outside)
            return original_connect(*args, **kwargs)
        with patch('scripts.backup_yuki.sqlite3.connect', side_effect=replace_before_sqlite_open):
            with self.assertRaisesRegex(RuntimeError, 'source_changed_during_snapshot'):
                create_backup(self.source, self.destination)
        self.assertEqual(list(self.destination.glob('yuki-data-*.zip')), [])
    def test_same_second_backups_publish_distinct_archives(self):
        first = create_backup(self.source, self.destination)
        second = create_backup(self.source, self.destination)
        self.assertNotEqual(first.name, second.name)
        self.assertTrue(first.is_file())
        self.assertTrue(second.is_file())

    @unittest.skipUnless(__import__('os').name == 'posix', 'POSIX fsync semantics')
    def test_archive_file_fsync_failure_does_not_publish_backup(self):
        from unittest.mock import patch
        with patch('scripts.backup_yuki.os.fsync', side_effect=OSError('simulated disk failure')):
            with self.assertRaises(OSError):
                create_backup(self.source, self.destination)
        self.assertEqual(list(self.destination.glob('yuki-data-*.zip')), [])

    @unittest.skipUnless(__import__('os').name == 'posix', 'POSIX directory fsync semantics')
    def test_directory_fsync_failure_reports_published_archive_as_uncertain(self):
        import os
        from unittest.mock import patch
        from scripts.verify_yuki_backup import verify_backup

        original_fsync = os.fsync
        calls = 0

        def fail_directory_fsync(descriptor):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated directory durability failure")
            return original_fsync(descriptor)

        with patch("scripts.backup_yuki.os.fsync", side_effect=fail_directory_fsync):
            with self.assertRaisesRegex(OSError, "simulated directory durability failure"):
                create_backup(self.source, self.destination)

        published = list(self.destination.glob("yuki-data-*.zip"))
        self.assertEqual(len(published), 1)
        self.assertTrue(verify_backup(published[0])["verified"])
        self.assertEqual(list(self.destination.glob(".yuki-backup-*.zip.tmp")), [])


    def test_retention_is_bounded(self):
        with self.assertRaisesRegex(ValueError, "retention_days_invalid"):
            create_backup(self.source, self.destination, retention_days=0)


    def test_interrupted_archive_write_cleans_staging_and_never_publishes(self):
        from unittest.mock import patch

        with patch("scripts.backup_yuki.zipfile.ZipFile.write", side_effect=OSError("simulated disk exhaustion")):
            with self.assertRaisesRegex(OSError, "simulated disk exhaustion"):
                create_backup(self.source, self.destination)

        self.assertEqual(list(self.destination.glob("yuki-data-*.zip")), [])
        self.assertEqual(list(self.destination.glob(".yuki-backup-*.zip.tmp")), [])


if __name__ == "__main__":
    unittest.main()
