import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.backup_yuki import create_backup
from scripts.restore_yuki_backup import _publish_directory_no_replace, restore_backup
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
        # macOS resolves /var to /private/var and Windows may normalize
        # the runner profile path casing. Compare canonical filesystem paths.
        self.assertEqual(restored.resolve(), self.destination.resolve())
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

    def test_atomic_publish_never_replaces_an_empty_destination(self):
        import os
        import sys

        if os.name != "nt" and not (sys.platform.startswith("linux") or sys.platform == "darwin"):
            self.skipTest("no-replace directory rename primitive is unsupported")
        source = self.destination.parent / ".staged"
        source.mkdir()
        (source / "restored.txt").write_text("restored", encoding="utf-8")
        self.destination.mkdir()
        with self.assertRaises(FileExistsError):
            _publish_directory_no_replace(source, self.destination)
        self.assertTrue((self.destination).is_dir())
        self.assertEqual(list(self.destination.iterdir()), [])
        self.assertTrue((source / "restored.txt").is_file())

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

    @unittest.skipUnless(__import__("os").name == "posix", "POSIX fsync semantics")
    def test_file_fsync_failure_cleans_staging_and_never_publishes(self):
        from unittest.mock import patch

        with patch("scripts.restore_yuki_backup.os.fsync", side_effect=OSError("simulated disk full")):
            with self.assertRaisesRegex(OSError, "simulated disk full"):
                restore_backup(self.archive, self.destination)
        self.assertFalse(self.destination.exists())
        self.assertEqual(list(self.destination.parent.glob(".yuki-restore-*")), [])

    @unittest.skipUnless(__import__("os").name == "posix", "POSIX directory fsync semantics")
    def test_parent_fsync_failure_reports_published_restore_as_uncertain(self):
        from unittest.mock import patch
        from scripts.restore_yuki_backup import _fsync_directory as real_fsync_directory

        def fail_parent(directory):
            if Path(directory).resolve() == self.destination.parent.resolve():
                raise OSError("simulated directory durability failure")
            return real_fsync_directory(Path(directory))

        with patch("scripts.restore_yuki_backup._fsync_directory", side_effect=fail_parent):
            with self.assertRaisesRegex(OSError, "simulated directory durability failure"):
                restore_backup(self.archive, self.destination)

        self.assertTrue(self.destination.is_dir())
        self.assertEqual((self.destination / "notes.txt").read_text(encoding="utf-8"), "owner data")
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
