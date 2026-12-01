import importlib.util
import base64
import hashlib
import json
import tarfile
from io import BytesIO
import os
import stat
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from ui.desktop.backup import BackupError, create_encrypted_backup, restore_encrypted_backup


@unittest.skipUnless(importlib.util.find_spec("cryptography"), "cryptography optional extra is not installed")
class DesktopBackupTests(unittest.TestCase):
    def test_interrupted_backup_does_not_publish_partial_archive(self):
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

        class BrokenAESGCM:
            def __init__(self, key):
                pass

            def encrypt(self, nonce, plaintext, associated_data):
                raise OSError("simulated encryption interruption")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            source.mkdir()
            (source / "profile.json").write_text('{"owner": true}', encoding="utf-8")
            destination = root / "interrupted.yukibak"
            with patch("ui.desktop.backup._crypto", return_value=(BrokenAESGCM, Scrypt)):
                with self.assertRaisesRegex(OSError, "simulated encryption interruption"):
                    create_encrypted_backup(
                        source, destination, "a sufficiently long passphrase",
                    )
            self.assertFalse(destination.exists())
            self.assertEqual(
                [path.name for path in root.iterdir()],
                ["data"],
                "interrupted backup must not leave a published or temporary artifact",
            )

    def test_restore_reports_publication_when_staging_cleanup_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            source.mkdir()
            (source / "profile.json").write_text('{"owner": true}', encoding="utf-8")
            backup = root / "complete.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
            )
            destination = root / "restored"
            with patch(
                "tempfile.TemporaryDirectory._rmtree",
                side_effect=OSError("simulated staging cleanup failure"),
            ):
                with self.assertRaisesRegex(
                    BackupError, "was published.*cleanup failed",
                ):
                    restore_encrypted_backup(
                        backup, destination, "a sufficiently long passphrase",
                    )
            self.assertEqual(
                (destination / "profile.json").read_text(encoding="utf-8"),
                '{"owner": true}',
            )

    def test_interrupted_restore_cleans_staging_and_preserves_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            source.mkdir()
            (source / "profile.json").write_text('{"owner": true}', encoding="utf-8")
            backup = root / "complete.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
            )
            destination = root / "restored"
            with patch(
                "ui.desktop.backup.shutil.copyfileobj",
                side_effect=OSError("simulated restore interruption"),
            ):
                with self.assertRaisesRegex(BackupError, "contents are invalid"):
                    restore_encrypted_backup(
                        backup, destination, "a sufficiently long passphrase",
                    )
            self.assertFalse(destination.exists())
            self.assertEqual(
                {path.name for path in root.iterdir()},
                {"data", "complete.yukibak"},
                "interrupted restore must clean its staging directory",
            )

    def test_encrypted_backup_restores_files_and_preserves_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            source.mkdir()
            (source / "memory.json").write_text('{"private": true}', encoding="utf-8")
            backup = root / "yuki.yukibak"
            result = create_encrypted_backup(source, backup, "correct horse battery staple")
            self.assertEqual(result["file_count"], 1)
            self.assertNotIn(b"private", backup.read_bytes())
            destination = root / "restored"
            restored = restore_encrypted_backup(backup, destination, "correct horse battery staple")
            self.assertEqual(restored["file_count"], 1)
            self.assertEqual((destination / ".yuki" / "memory.json").read_text(), '{"private": true}')
            self.assertTrue((source / "memory.json").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_encrypted_backup_file_is_private(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "desktop"
            source.mkdir()
            (source / "private.json").write_text('{"private": true}', encoding="utf-8")
            backup = root / "private.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
            )
            self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_restore_applies_private_permissions_to_profile_files_and_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "desktop"
            (source / "nested").mkdir(parents=True)
            (source / "nested" / "memory.enc.json").write_text("ciphertext")
            backup = root / "profile.yukibak"
            create_encrypted_backup(source, backup, "a sufficiently long passphrase")
            destination = root / "restored"
            restore_encrypted_backup(backup, destination, "a sufficiently long passphrase")
            profile = destination / ".yuki"
            self.assertEqual(stat.S_IMODE(profile.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((profile / "nested").stat().st_mode), 0o700)
            self.assertEqual(
                stat.S_IMODE((profile / "nested" / "memory.enc.json").stat().st_mode),
                0o600,
            )

    def test_restore_flushes_staged_tree_before_publication(self):
        from ui.desktop import backup as backup_module
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            source.mkdir()
            (source / "nested").mkdir()
            (source / "nested" / "notes.txt").write_text("durable")
            backup = root / "backup"
            create_encrypted_backup(source, backup, "a sufficiently long passphrase")
            destination = root / "restored"
            original = backup_module._fsync_staged_tree

            def verify_then_sync(stage):
                self.assertTrue((stage / ".yuki" / "nested" / "notes.txt").is_file())
                self.assertFalse(destination.exists())
                original(stage)

            with patch("ui.desktop.backup._fsync_staged_tree", side_effect=verify_then_sync) as sync:
                restore_encrypted_backup(backup, destination, "a sufficiently long passphrase")
            sync.assert_called_once()
            self.assertEqual((destination / ".yuki" / "nested" / "notes.txt").read_text(), "durable")

    def test_restore_rejects_hard_linked_backup_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            source.mkdir()
            (source / "private.txt").write_text("private")
            backup = root / "backup.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
            )
            alias = root / "backup-alias.yukibak"
            try:
                os.link(backup, alias)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"hard links are unavailable: {exc}")
            with self.assertRaisesRegex(BackupError, "no hard links"):
                restore_encrypted_backup(
                    alias, root / "restored", "a sufficiently long passphrase",
                )
            self.assertFalse((root / "restored").exists())

    def test_restore_rejects_symbolic_link_backup_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            source.mkdir()
            (source / "private.txt").write_text("private")
            backup = root / "backup.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
            )
            alias = root / "backup-link.yukibak"
            try:
                alias.symlink_to(backup)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symbolic links are unavailable: {exc}")
            with self.assertRaisesRegex(BackupError, "must not be symbolic links"):
                restore_encrypted_backup(
                    alias, root / "restored", "a sufficiently long passphrase",
                )
            self.assertFalse((root / "restored").exists())

    def test_wrong_passphrase_does_not_create_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            source.mkdir()
            (source / "x.txt").write_text("secret")
            backup = root / "backup"
            create_encrypted_backup(source, backup, "a sufficiently long passphrase")
            destination = root / "restore"
            with self.assertRaises(BackupError):
                restore_encrypted_backup(backup, destination, "a different passphrase")
            self.assertFalse(destination.exists())

    def test_nonempty_destination_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            source.mkdir()
            (source / "x.txt").write_text("source")
            backup = root / "backup"
            create_encrypted_backup(source, backup, "a sufficiently long passphrase")
            destination = root / "restore"
            destination.mkdir()
            (destination / "keep.txt").write_text("keep")
            with self.assertRaises(BackupError):
                restore_encrypted_backup(backup, destination, "a sufficiently long passphrase")
            self.assertEqual((destination / "keep.txt").read_text(), "keep")

    def test_legacy_schema_one_backup_restores_into_yuki_home_layout(self):
        from ui.desktop import backup as backup_module
        AESGCM, Scrypt = backup_module._crypto()
        passphrase = "a sufficiently long passphrase"
        payload = b"legacy private profile data"
        manifest = json.dumps({
            "schema_version": 1,
            "product": "Yuki Desktop",
            "files": [{
                "path": "memory.json",
                "size": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }],
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        archive_file = BytesIO()
        with tarfile.open(fileobj=archive_file, mode="w:") as archive:
            item = tarfile.TarInfo("memory.json")
            item.size = len(payload)
            archive.addfile(item, BytesIO(payload))
            item = tarfile.TarInfo("YUKI_BACKUP_MANIFEST.json")
            item.size = len(manifest)
            archive.addfile(item, BytesIO(manifest))
        salt = os.urandom(backup_module.SALT_BYTES)
        nonce = os.urandom(backup_module.NONCE_BYTES)
        key = backup_module._derive(passphrase, salt, Scrypt)
        encrypted = AESGCM(key).encrypt(nonce, archive_file.getvalue(), backup_module.MAGIC)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = root / "legacy.yukibak"
            backup.write_bytes(backup_module.MAGIC + salt + nonce + encrypted)
            destination = root / "restored"
            restore_encrypted_backup(backup, destination, passphrase)
            self.assertEqual(
                (destination / ".yuki" / "memory.json").read_bytes(),
                payload,
            )

    def test_portable_memory_key_round_trips_inside_encrypted_archive_only(self):
        from companion.secure_memory import EncryptedMemoryStore
        from core.profile_identity import load_or_create_profile_id, profile_memory_keyring_account

        class Keyring:
            def __init__(self):
                self.values = {}
                self.backend = type("Backend", (), {"priority": 1})()
            def get_keyring(self):
                return self.backend
            def get_password(self, service, account):
                return self.values.get((service, account))
            def set_password(self, service, account, value):
                self.values[(service, account)] = value
            def delete_password(self, service, account):
                self.values.pop((service, account), None)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "desktop"
            source.mkdir()
            profile_id = load_or_create_profile_id(source)
            source_keyring = Keyring()
            store = EncryptedMemoryStore(
                source / "memory.enc.json",
                keyring_module=source_keyring,
                keyring_account=profile_memory_keyring_account(profile_id),
            )
            store.add("portable private memory")
            encoded_key = source_keyring.get_password(
                "yuki-companion-memory", profile_memory_keyring_account(profile_id),
            ).encode("ascii")
            export = store.export_key_for_encrypted_backup(profile_id)
            backup = root / "portable.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
                memory_key_export=export,
            )
            self.assertNotIn(encoded_key, backup.read_bytes())
            destination = root / "restored"
            destination_keyring = Keyring()
            result = restore_encrypted_backup(
                backup, destination, "a sufficiently long passphrase",
                keyring_module=destination_keyring, import_memory_key=True,
            )
            self.assertTrue(result["memory_key_imported"])
            self.assertFalse((destination / ".yuki" / "memory_key_export.json").exists())
            restored_id = load_or_create_profile_id(destination / ".yuki")
            restored = EncryptedMemoryStore(
                destination / ".yuki" / "memory.enc.json",
                keyring_module=destination_keyring,
                keyring_account=profile_memory_keyring_account(restored_id),
            )
            self.assertEqual(restored.list()[0]["text"], "portable private memory")

    def test_failed_profile_publication_rolls_back_new_keyring_entry(self):
        from companion.secure_memory import EncryptedMemoryStore
        from core.profile_identity import load_or_create_profile_id, profile_memory_keyring_account

        class Keyring:
            def __init__(self):
                self.values = {}
                self.backend = type("Backend", (), {"priority": 1})()
            def get_keyring(self):
                return self.backend
            def get_password(self, service, account):
                return self.values.get((service, account))
            def set_password(self, service, account, value):
                self.values[(service, account)] = value
            def delete_password(self, service, account):
                self.values.pop((service, account), None)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "desktop"
            source.mkdir()
            profile_id = load_or_create_profile_id(source)
            source_keyring = Keyring()
            store = EncryptedMemoryStore(
                source / "memory.enc.json", keyring_module=source_keyring,
                keyring_account=profile_memory_keyring_account(profile_id),
            )
            store.add("rollback test")
            backup = root / "portable.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
                memory_key_export=store.export_key_for_encrypted_backup(profile_id),
            )
            destination_keyring = Keyring()
            destination = root / "restored"
            with patch(
                "ui.desktop.backup._rename_directory_noreplace",
                side_effect=OSError("simulated publication failure"),
            ):
                with self.assertRaisesRegex(BackupError, "invalid"):
                    restore_encrypted_backup(
                        backup, destination, "a sufficiently long passphrase",
                        keyring_module=destination_keyring, import_memory_key=True,
                    )
            self.assertEqual(destination_keyring.values, {})
            self.assertFalse(destination.exists())

    def test_restore_refuses_to_overwrite_an_existing_profile_key(self):
        from companion.secure_memory import EncryptedMemoryStore
        from core.profile_identity import load_or_create_profile_id, profile_memory_keyring_account

        class Keyring:
            def __init__(self):
                self.values = {}
                self.backend = type("Backend", (), {"priority": 1})()
            def get_keyring(self):
                return self.backend
            def get_password(self, service, account):
                return self.values.get((service, account))
            def set_password(self, service, account, value):
                self.values[(service, account)] = value

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "desktop"
            source.mkdir()
            profile_id = load_or_create_profile_id(source)
            source_keyring = Keyring()
            store = EncryptedMemoryStore(
                source / "memory.enc.json", keyring_module=source_keyring,
                keyring_account=profile_memory_keyring_account(profile_id),
            )
            store.add("profile collision")
            backup = root / "portable.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
                memory_key_export=store.export_key_for_encrypted_backup(profile_id),
            )
            destination_keyring = Keyring()
            account = profile_memory_keyring_account(profile_id)
            existing = base64.b64encode(b"z" * 32).decode("ascii")
            destination_keyring.set_password("yuki-companion-memory", account, existing)
            destination = root / "restored"
            with self.assertRaisesRegex(BackupError, "could not be safely installed"):
                restore_encrypted_backup(
                    backup, destination, "a sufficiently long passphrase",
                    keyring_module=destination_keyring, import_memory_key=True,
                )
            self.assertEqual(
                destination_keyring.get_password("yuki-companion-memory", account),
                existing,
            )
            self.assertFalse(destination.exists())

    def test_invalid_memory_ciphertext_never_installs_portable_key(self):
        from companion.secure_memory import EncryptedMemoryStore
        from core.profile_identity import load_or_create_profile_id, profile_memory_keyring_account

        class Keyring:
            def __init__(self):
                self.values = {}
                self.backend = type("Backend", (), {"priority": 1})()
            def get_keyring(self):
                return self.backend
            def get_password(self, service, account):
                return self.values.get((service, account))
            def set_password(self, service, account, value):
                self.values[(service, account)] = value

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "desktop"
            source.mkdir()
            profile_id = load_or_create_profile_id(source)
            source_keyring = Keyring()
            store = EncryptedMemoryStore(
                source / "memory.enc.json", keyring_module=source_keyring,
                keyring_account=profile_memory_keyring_account(profile_id),
            )
            store.add("integrity protected")
            export = store.export_key_for_encrypted_backup(profile_id)
            envelope = json.loads((source / "memory.enc.json").read_text())
            envelope["ciphertext"] = "eHh4eHh4eHh4eHh4eHh4eA=="
            (source / "memory.enc.json").write_text(json.dumps(envelope))
            backup = root / "tampered.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
                memory_key_export=export,
            )
            destination = root / "restored"
            destination_keyring = Keyring()
            with self.assertRaisesRegex(BackupError, "Portable memory key could not be safely installed"):
                restore_encrypted_backup(
                    backup, destination, "a sufficiently long passphrase",
                    keyring_module=destination_keyring, import_memory_key=True,
                )
            self.assertEqual(destination_keyring.values, {})
            self.assertFalse(destination.exists())

    def test_plaintext_archive_staging_contains_only_wrapped_memory_key(self):
        from companion.secure_memory import EncryptedMemoryStore
        from core.profile_identity import load_or_create_profile_id, profile_memory_keyring_account

        class Keyring:
            def __init__(self):
                self.values = {}
                self.backend = type("Backend", (), {"priority": 1})()
            def get_keyring(self):
                return self.backend
            def get_password(self, service, account):
                return self.values.get((service, account))
            def set_password(self, service, account, value):
                self.values[(service, account)] = value

        class CaptureBuffer(BytesIO):
            def __exit__(self, exc_type, exc, traceback):
                self.seek(0)
                self.captured = self.read()
                return False

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "desktop"
            source.mkdir()
            profile_id = load_or_create_profile_id(source)
            keyring = Keyring()
            store = EncryptedMemoryStore(
                source / "memory.enc.json", keyring_module=keyring,
                keyring_account=profile_memory_keyring_account(profile_id),
            )
            store.add("wrapped secret")
            raw_key = base64.b64decode(
                keyring.get_password("yuki-companion-memory", profile_memory_keyring_account(profile_id))
            )
            captured = CaptureBuffer()
            with patch("ui.desktop.backup.tempfile.TemporaryFile", return_value=captured):
                create_encrypted_backup(
                    source, root / "capture.yukibak", "a sufficiently long passphrase",
                    memory_key_export=store.export_key_for_encrypted_backup(profile_id),
                )
            self.assertNotIn(raw_key, captured.captured)
            with tarfile.open(fileobj=BytesIO(captured.captured), mode="r:") as archive:
                member = archive.extractfile(".yuki/memory_key_export.json")
                wrapped = json.loads(member.read().decode("utf-8"))
            self.assertEqual(set(wrapped), {"schema_version", "profile_id", "nonce", "ciphertext"})
            self.assertEqual(wrapped["profile_id"], profile_id)

    def test_portable_memory_key_restore_requires_explicit_import(self):
        from companion.secure_memory import EncryptedMemoryStore
        from core.profile_identity import load_or_create_profile_id, profile_memory_keyring_account

        class Keyring:
            def __init__(self):
                self.values = {}
                self.backend = type("Backend", (), {"priority": 1})()
            def get_keyring(self):
                return self.backend
            def get_password(self, service, account):
                return self.values.get((service, account))
            def set_password(self, service, account, value):
                self.values[(service, account)] = value

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "desktop"
            source.mkdir()
            profile_id = load_or_create_profile_id(source)
            source_keyring = Keyring()
            store = EncryptedMemoryStore(
                source / "memory.enc.json", keyring_module=source_keyring,
                keyring_account=profile_memory_keyring_account(profile_id),
            )
            store.add("private")
            backup = root / "portable.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
                memory_key_export=store.export_key_for_encrypted_backup(profile_id),
            )
            destination = root / "restored"
            with self.assertRaisesRegex(BackupError, "Explicitly enable memory-key import"):
                restore_encrypted_backup(
                    backup, destination, "a sufficiently long passphrase",
                    keyring_module=Keyring(), import_memory_key=False,
                )
            self.assertFalse(destination.exists())

    def test_restore_reconstructs_yuki_home_profile_and_workspace_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "desktop"
            source.mkdir()
            (source / "owner-profile.json").write_bytes(b"opaque-profile-data")
            workspace = root / "workspace"
            workspace.mkdir()
            (workspace / "notes.json").write_text('{"saved": true}', encoding="utf-8")
            backup = root / "profile.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
                additional_files={"workspace/notes.json": workspace / "notes.json"},
            )
            destination = root / "restored-home"
            restore_encrypted_backup(backup, destination, "a sufficiently long passphrase")
            self.assertEqual(
                (destination / ".yuki" / "owner-profile.json").read_bytes(),
                b"opaque-profile-data",
            )
            self.assertEqual(
                (destination / "workspace" / "notes.json").read_text(encoding="utf-8"),
                '{"saved": true}',
            )

    def test_additional_workspace_database_is_included_and_snapshotted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "desktop"
            source.mkdir()
            (source / "auth.txt").write_text("owner profile")
            workspace = root / "workspace"
            workspace.mkdir()
            database_path = workspace / "conversations.sqlite3"
            (workspace / "notes.json").write_text('{"workspace": true}', encoding="utf-8")
            writer = sqlite3.connect(database_path)
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, body TEXT)")
            writer.execute("INSERT INTO messages(body) VALUES ('durable conversation')")
            writer.commit()
            backup = root / "profile.yukibak"
            try:
                create_encrypted_backup(
                    source, backup, "a sufficiently long passphrase",
                    additional_roots={"workspace": workspace},
                )
            finally:
                writer.close()
            destination = root / "restored"
            result = restore_encrypted_backup(
                backup, destination, "a sufficiently long passphrase",
            )
            self.assertEqual(result["file_count"], 3)
            self.assertEqual(
                (destination / "workspace" / "notes.json").read_text(encoding="utf-8"),
                '{"workspace": true}',
            )
            restored = sqlite3.connect(destination / "workspace" / "conversations.sqlite3")
            try:
                self.assertEqual(restored.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(
                    restored.execute("SELECT body FROM messages").fetchone()[0],
                    "durable conversation",
                )
            finally:
                restored.close()

    def test_additional_workspace_root_rejects_symlink_and_backup_output_inside_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "desktop"
            source.mkdir()
            workspace = root / "workspace"
            workspace.mkdir()
            (workspace / "notes.txt").write_text("private")
            with self.assertRaisesRegex(BackupError, "outside every source data directory"):
                create_encrypted_backup(
                    source, workspace / "backup.yukibak",
                    "a sufficiently long passphrase",
                    additional_roots={"workspace": workspace},
                )
            link = root / "workspace-link"
            try:
                link.symlink_to(workspace, target_is_directory=True)
            except OSError:
                self.skipTest("symlinks unavailable")
            with self.assertRaisesRegex(BackupError, "symbolic link"):
                create_encrypted_backup(
                    source, root / "backup.yukibak",
                    "a sufficiently long passphrase",
                    additional_roots={"workspace": link},
                )


    def test_additional_workspace_root_rejects_symlinked_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            desktop = root / "desktop"
            desktop.mkdir()
            real_parent = root / "real-parent"
            real_parent.mkdir()
            workspace = real_parent / "workspace"
            workspace.mkdir()
            (workspace / "notes.txt").write_text("private")
            linked_parent = root / "linked-parent"
            try:
                linked_parent.symlink_to(real_parent, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"directory symlinks unavailable: {exc}")
            with self.assertRaisesRegex(BackupError, "symbolic links"):
                create_encrypted_backup(
                    desktop, root / "backup.yukibak",
                    "a sufficiently long passphrase",
                    additional_roots={"workspace": linked_parent / "workspace"},
                )
            self.assertFalse((root / "backup.yukibak").exists())

    def test_additional_backup_file_cannot_shadow_reserved_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "desktop"
            source.mkdir()
            extra = root / "manifest.json"
            extra.write_text("not the archive manifest")
            with self.assertRaisesRegex(BackupError, "reserved backup manifest"):
                create_encrypted_backup(
                    source, root / "backup", "a sufficiently long passphrase",
                    additional_files={"yuki_backup_manifest.json": extra},
                )
            self.assertFalse((root / "backup").exists())

    def test_additional_backup_file_rejects_unsafe_or_colliding_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "desktop"
            source.mkdir()
            (source / "config.json").write_text("{}")
            external = root / "extra.txt"
            external.write_text("extra")
            with self.assertRaises(BackupError):
                create_encrypted_backup(
                    source, root / "unsafe.yukibak", "a sufficiently long passphrase",
                    additional_files={"../escape.txt": external},
                )
            with self.assertRaises(BackupError):
                create_encrypted_backup(
                    source, root / "collision.yukibak", "a sufficiently long passphrase",
                    additional_files={".yuki/CONFIG.JSON": external},
                )
            self.assertFalse((root / "unsafe.yukibak").exists())
            self.assertFalse((root / "collision.yukibak").exists())


    def test_sqlite_snapshot_rejects_path_replacement_before_connection(self):
        from unittest.mock import patch
        from ui.desktop import backup as backup_module

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database_path = root / "source.sqlite3"
            original = sqlite3.connect(database_path)
            original.execute("CREATE TABLE records (value TEXT)")
            original.commit()
            original.close()
            replacement_path = root / "replacement.sqlite3"
            replacement = sqlite3.connect(replacement_path)
            replacement.execute("CREATE TABLE records (value TEXT)")
            replacement.execute("INSERT INTO records VALUES ('attacker-controlled')")
            replacement.commit()
            replacement.close()

            real_connect = backup_module.sqlite3.connect
            calls = 0

            def replace_before_open(*args, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 1:
                    database_path.rename(root / "original.sqlite3")
                    replacement_path.rename(database_path)
                return real_connect(*args, **kwargs)

            with patch.object(backup_module.sqlite3, "connect", side_effect=replace_before_open):
                with self.assertRaisesRegex(BackupError, "changed during snapshot"):
                    backup_module._snapshot_sqlite_source(database_path)

    def test_sqlite_snapshot_rejects_symlinked_source_path(self):
        from ui.desktop import backup as backup_module

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            actual = root / "actual.sqlite3"
            db = sqlite3.connect(actual)
            db.execute("CREATE TABLE records (value TEXT)")
            db.commit()
            db.close()
            link = root / "linked.sqlite3"
            try:
                link.symlink_to(actual)
            except OSError as exc:
                self.skipTest(f"symlinks unavailable: {exc}")
            with self.assertRaises(BackupError):
                backup_module._snapshot_sqlite_source(link)

    def test_sqlite_is_snapshotted_and_integrity_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            source.mkdir()
            db = sqlite3.connect(source / "tasks.sqlite3")
            db.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, name TEXT)")
            db.execute("INSERT INTO tasks(name) VALUES ('preserved')")
            db.commit()
            db.close()
            # A stale WAL sidecar must not be restored beside the SQLite backup snapshot.
            (source / "tasks.sqlite3-wal").write_bytes(b"stale-wal")
            backup = root / "backup"
            create_encrypted_backup(source, backup, "a sufficiently long passphrase")
            destination = root / "restore"
            restore_encrypted_backup(backup, destination, "a sufficiently long passphrase")
            restored = sqlite3.connect(destination / ".yuki" / "tasks.sqlite3")
            self.assertEqual(restored.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(restored.execute("SELECT name FROM tasks").fetchone()[0], "preserved")
            restored.close()
            self.assertFalse((destination / ".yuki" / "tasks.sqlite3-wal").exists())

    def test_orphan_sqlite_sidecar_is_rejected_instead_of_archived(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            source.mkdir()
            (source / "orphan.sqlite3-wal").write_bytes(b"unattached wal data")
            with self.assertRaisesRegex(BackupError, "orphan SQLite sidecar"):
                create_encrypted_backup(
                    source, root / "backup", "a sufficiently long passphrase",
                )
            self.assertFalse((root / "backup").exists())

    def test_sqlite_wal_committed_data_is_included_in_consistent_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            source.mkdir()
            database_path = source / "live.sqlite3"
            writer = sqlite3.connect(database_path)
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, value TEXT)")
            writer.commit()
            writer.execute("INSERT INTO events(value) VALUES ('committed-in-wal')")
            writer.commit()
            wal_path = Path(str(database_path) + "-wal")
            self.assertTrue(wal_path.exists())
            self.assertGreater(wal_path.stat().st_size, 0)

            backup = root / "live-backup.yukibak"
            try:
                create_encrypted_backup(source, backup, "a sufficiently long passphrase")
            finally:
                writer.close()

            destination = root / "restored"
            restore_encrypted_backup(backup, destination, "a sufficiently long passphrase")
            restored = sqlite3.connect(destination / ".yuki" / "live.sqlite3")
            try:
                self.assertEqual(restored.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(
                    restored.execute("SELECT value FROM events").fetchone()[0],
                    "committed-in-wal",
                )
            finally:
                restored.close()
            self.assertFalse((destination / ".yuki" / "live.sqlite3-wal").exists())
            self.assertFalse((destination / ".yuki" / "live.sqlite3-shm").exists())

    def test_rejects_cross_platform_archive_path_traversal(self):
        from ui.desktop.backup import _safe_archive_path
        for name in ("../escape", "..\\\\escape", "C:/Windows/system.ini", "/absolute/path", "folder/./file", "CON", "nul.txt", "LPT1.log", "trailing. ", "name:stream", "bad?.txt"):
            with self.subTest(name=name):
                with self.assertRaises(BackupError):
                    _safe_archive_path(name)

    def test_rejects_case_colliding_archive_paths(self):
        from ui.desktop.backup import _portable_archive_key, _safe_archive_path
        first = _portable_archive_key(_safe_archive_path("Config.json"))
        second = _portable_archive_key(_safe_archive_path("config.json"))
        self.assertEqual(first, second)

    def test_portable_archive_keys_normalize_unicode_compatibility_collisions(self):
        from ui.desktop.backup import _portable_archive_key, _safe_archive_path

        composed = _portable_archive_key(_safe_archive_path("caf\u00e9/data.json"))
        decomposed = _portable_archive_key(_safe_archive_path("cafe\u0301/data.json"))
        compatibility = _portable_archive_key(_safe_archive_path("Ａudit/log.json"))
        ascii_name = _portable_archive_key(_safe_archive_path("audit/log.json"))
        self.assertEqual(composed, decomposed)
        self.assertEqual(compatibility, ascii_name)

    def test_backup_inventory_rejects_hard_linked_source_file(self):
        if not hasattr(os, "link"):
            self.skipTest("hard links unavailable")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            source.mkdir()
            original = source / "state.json"
            original.write_text('{"state": true}', encoding="utf-8")
            linked = root / "linked-copy.json"
            try:
                os.link(original, linked)
            except OSError as exc:
                self.skipTest(f"hard links unavailable: {exc}")
            with self.assertRaisesRegex(BackupError, "hard-linked"):
                create_encrypted_backup(
                    source, root / "backup.yukibak",
                    "a sufficiently long passphrase",
                )
            self.assertFalse((root / "backup.yukibak").exists())

    def test_rejects_symbolic_link_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            source.mkdir()
            link = root / "link"
            try:
                link.symlink_to(source, target_is_directory=True)
            except OSError:
                self.skipTest("symlinks unavailable")
            with self.assertRaises(BackupError):
                create_encrypted_backup(link, root / "backup", "a sufficiently long passphrase")


    def test_schema_three_includes_approved_native_root_file_and_restores_canonically(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            desktop = root / ".yuki"
            desktop.mkdir()
            native_memory = root / "yuki_memory.json"
            native_memory.write_text('{"notes": ["private"]}', encoding="utf-8")
            if os.name == "posix":
                native_memory.chmod(0o600)
            backup = root / "backup.yukibak"
            create_encrypted_backup(
                desktop, backup, "a sufficiently long passphrase",
                additional_files={"yuki_memory.json": native_memory},
            )
            destination = root / "restored"
            restore_encrypted_backup(backup, destination, "a sufficiently long passphrase")
            self.assertEqual(
                (destination / "yuki_memory.json").read_text(encoding="utf-8"),
                '{"notes": ["private"]}',
            )
            self.assertFalse((destination / ".yuki" / "yuki_memory.json").exists())

    def test_schema_three_rejects_unapproved_root_level_additional_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            desktop = root / ".yuki"
            desktop.mkdir()
            arbitrary = root / "arbitrary.json"
            arbitrary.write_text("not allowlisted", encoding="utf-8")
            with self.assertRaisesRegex(BackupError, "approved Yuki profile"):
                create_encrypted_backup(
                    desktop, root / "backup.yukibak",
                    "a sufficiently long passphrase",
                    additional_files={"arbitrary.json": arbitrary},
                )


    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_additional_native_source_rejects_broad_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            desktop = root / ".yuki"
            desktop.mkdir()
            native = root / "yuki_memory.json"
            native.write_text("[]", encoding="utf-8")
            native.chmod(0o644)
            with self.assertRaisesRegex(BackupError, "private"):
                create_encrypted_backup(
                    desktop, root / "backup.yukibak",
                    "a sufficiently long passphrase",
                    additional_files={"yuki_memory.json": native},
                )

    def test_additional_backup_reader_accepts_relative_private_path(self):
        from unittest.mock import patch
        from ui.desktop.backup import _read_additional_backup_file

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "native.json"
            source.write_text('{"relative": true}', encoding="utf-8")
            if os.name == "posix":
                source.chmod(0o600)
            with patch("pathlib.Path.cwd", return_value=root):
                payload = _read_additional_backup_file(Path("native.json"))
            self.assertEqual(payload, b'{"relative": true}')

    def test_additional_native_source_rejects_symbolic_link(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            desktop = root / ".yuki"
            desktop.mkdir()
            actual = root / "actual.json"
            actual.write_text("[]", encoding="utf-8")
            if os.name == "posix":
                actual.chmod(0o600)
            link = root / "yuki_memory.json"
            try:
                link.symlink_to(actual)
            except OSError:
                self.skipTest("symlinks unavailable")
            with self.assertRaises(BackupError):
                create_encrypted_backup(
                    desktop, root / "backup.yukibak",
                    "a sufficiently long passphrase",
                    additional_files={"yuki_memory.json": link},
                )


    @unittest.skipUnless(os.name == "posix", "POSIX descriptor-relative path semantics only")
    def test_additional_native_source_rejects_symlinked_parent_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            desktop = root / ".yuki"
            desktop.mkdir()
            actual_dir = root / "actual"
            actual_dir.mkdir()
            native = actual_dir / "yuki_memory.json"
            native.write_text("[]", encoding="utf-8")
            native.chmod(0o600)
            linked_dir = root / "linked"
            try:
                linked_dir.symlink_to(actual_dir, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"directory symlinks unavailable: {exc}")
            with self.assertRaises(BackupError):
                create_encrypted_backup(
                    desktop, root / "backup.yukibak",
                    "a sufficiently long passphrase",
                    additional_files={"yuki_memory.json": linked_dir / "yuki_memory.json"},
                )
            self.assertFalse((root / "backup.yukibak").exists())


    def test_backup_and_restore_reject_symlinked_parent_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            real_parent = root / "real"
            real_parent.mkdir()
            source = real_parent / "desktop"
            source.mkdir()
            (source / "profile.json").write_text("{}")
            linked_parent = root / "linked"
            try:
                linked_parent.symlink_to(real_parent, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"directory symlinks unavailable: {exc}")

            with self.assertRaisesRegex(BackupError, "symbolic links"):
                create_encrypted_backup(
                    linked_parent / "desktop", root / "backup.yukibak",
                    "a sufficiently long passphrase",
                )

            backup = root / "valid.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
            )
            with self.assertRaisesRegex(BackupError, "symbolic links"):
                restore_encrypted_backup(
                    backup, linked_parent / "restore",
                    "a sufficiently long passphrase",
                )
            self.assertFalse((real_parent / "restore").exists())



    @unittest.skipUnless(os.name == "posix", "POSIX directory descriptor semantics only")
    def test_restore_publication_directory_walk_rejects_symlink_components(self):
        from ui.desktop.backup import _open_directory_nofollow

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            real = root / "real"
            real.mkdir()
            linked = root / "linked"
            try:
                linked.symlink_to(real, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"directory symlinks unavailable: {exc}")
            with self.assertRaises(BackupError):
                _open_directory_nofollow(linked)

    def test_restore_publication_refuses_concurrent_destination_without_overwrite(self):
        from unittest.mock import patch
        from ui.desktop import backup as backup_module

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "profile.json").write_text('{"safe": true}', encoding="utf-8")
            archive = root / "backup.yukibak"
            create_encrypted_backup(source, archive, "a sufficiently long passphrase")
            destination = root / "restored"

            real_publish = backup_module._rename_directory_noreplace

            def create_competing_destination(stage, target):
                target.mkdir()
                sentinel = target / "concurrent.txt"
                sentinel.write_text("must survive", encoding="utf-8")
                return real_publish(stage, target)

            with patch.object(
                backup_module, "_rename_directory_noreplace",
                side_effect=create_competing_destination,
            ):
                with self.assertRaisesRegex(BackupError, "appeared during publication"):
                    restore_encrypted_backup(
                        archive, destination, "a sufficiently long passphrase",
                    )

            self.assertEqual(
                (destination / "concurrent.txt").read_text(encoding="utf-8"),
                "must survive",
            )
            self.assertFalse((destination / ".yuki" / "profile.json").exists())


    def test_backup_file_read_rejects_inode_replaced_after_inventory(self):
        from ui.desktop import backup as backup_module

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "profile.json"
            source.write_text('{"original": true}', encoding="utf-8")
            info = source.lstat()
            inventoried = (
                info.st_dev, info.st_ino, info.st_size,
                info.st_mtime_ns, info.st_ctime_ns,
            )
            source.rename(root / "original.json")
            source.write_text('{"attacker": true}', encoding="utf-8")

            with self.assertRaisesRegex(BackupError, "changed after inventory"):
                backup_module._read_backup_source_file(source, inventoried)

    def test_sqlite_snapshot_rejects_inode_replaced_after_inventory(self):
        from ui.desktop import backup as backup_module

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "tasks.sqlite3"
            db = sqlite3.connect(source)
            db.execute("CREATE TABLE tasks (name TEXT)")
            db.commit()
            db.close()
            info = source.lstat()
            inventoried = (
                info.st_dev, info.st_ino, info.st_size,
                info.st_mtime_ns, info.st_ctime_ns,
            )

            source.rename(root / "original.sqlite3")
            replacement = sqlite3.connect(source)
            replacement.execute("CREATE TABLE tasks (name TEXT)")
            replacement.execute("INSERT INTO tasks VALUES ('replacement')")
            replacement.commit()
            replacement.close()

            with self.assertRaisesRegex(BackupError, "changed after inventory"):
                backup_module._snapshot_sqlite_source(source, inventoried)


    def test_failed_publication_reports_keyring_rollback_failure(self):
        from unittest.mock import patch
        from companion.secure_memory import EncryptedMemoryStore
        from core.profile_identity import load_or_create_profile_id, profile_memory_keyring_account

        class Keyring:
            def __init__(self):
                self.values = {}
                self.backend = type("Backend", (), {"priority": 1})()
            def get_keyring(self):
                return self.backend
            def get_password(self, service, account):
                return self.values.get((service, account))
            def set_password(self, service, account, value):
                self.values[(service, account)] = value
            def delete_password(self, service, account):
                raise RuntimeError("simulated keyring deletion failure")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "desktop"
            source.mkdir()
            profile_id = load_or_create_profile_id(source)
            source_keyring = Keyring()
            store = EncryptedMemoryStore(
                source / "memory.enc.json", keyring_module=source_keyring,
                keyring_account=profile_memory_keyring_account(profile_id),
            )
            store.add("rollback recovery test")
            backup = root / "portable.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
                memory_key_export=store.export_key_for_encrypted_backup(profile_id),
            )
            destination_keyring = Keyring()
            destination = root / "restored"
            with patch(
                "ui.desktop.backup._rename_directory_noreplace",
                side_effect=OSError("simulated publication failure"),
            ):
                with self.assertRaisesRegex(
                    BackupError, "newly imported key could not be removed",
                ):
                    restore_encrypted_backup(
                        backup, destination, "a sufficiently long passphrase",
                        keyring_module=destination_keyring, import_memory_key=True,
                    )
            account = profile_memory_keyring_account(profile_id)
            self.assertIsNotNone(
                destination_keyring.get_password("yuki-companion-memory", account),
            )
            self.assertFalse(destination.exists())


    def test_memory_key_import_reports_uncertain_keyring_write(self):
        from companion.secure_memory import EncryptedMemoryStore
        from core.profile_identity import load_or_create_profile_id, profile_memory_keyring_account

        class Keyring:
            def __init__(self):
                self.values = {}
                self.backend = type("Backend", (), {"priority": 1})()
                self.fail_readback = False
            def get_keyring(self):
                return self.backend
            def get_password(self, service, account):
                if self.fail_readback and (service, account) in self.values:
                    raise RuntimeError("simulated keyring read failure")
                return self.values.get((service, account))
            def set_password(self, service, account, value):
                self.values[(service, account)] = value
                self.fail_readback = True
            def delete_password(self, service, account):
                self.values.pop((service, account), None)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile_dir = root / "profile"
            profile_dir.mkdir()
            profile_id = load_or_create_profile_id(profile_dir)
            source_keyring = type("SourceKeyring", (), {
                "get_keyring": lambda self: type("Backend", (), {"priority": 1})(),
                "get_password": lambda self, service, account: self.value,
                "set_password": lambda self, service, account, value: setattr(self, "value", value),
            })()
            source_keyring.value = None
            store = EncryptedMemoryStore(
                profile_dir / "memory.enc.json", keyring_module=source_keyring,
                keyring_account=profile_memory_keyring_account(profile_id),
            )
            store.add("verify keyring write recovery")
            payload = store.export_key_for_encrypted_backup(profile_id)
            destination_keyring = Keyring()
            with self.assertRaisesRegex(RuntimeError, "outcome is uncertain"):
                EncryptedMemoryStore.import_key_from_encrypted_backup(
                    payload, profile_id, keyring_module=destination_keyring,
                    memory_path=profile_dir / "memory.enc.json",
                )
            self.assertEqual(len(destination_keyring.values), 1)

    def test_restore_reports_post_publication_and_cleanup_failures_together(self):
        from unittest.mock import patch
        from ui.desktop import backup as backup_module

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "profile.json").write_text('{"safe": true}', encoding="utf-8")
            archive = root / "backup.yukibak"
            create_encrypted_backup(source, archive, "a sufficiently long passphrase")
            destination = root / "restored"

            with patch.object(
                backup_module, "_fsync_directory",
                side_effect=OSError("simulated parent fsync failure"),
            ), patch.object(
                tempfile.TemporaryDirectory, "_rmtree",
                side_effect=OSError("simulated staging cleanup failure"),
            ):
                with self.assertRaisesRegex(
                    BackupError,
                    "post-publication durability confirmation and temporary staging cleanup both failed",
                ):
                    restore_encrypted_backup(
                        archive, destination, "a sufficiently long passphrase",
                    )

            self.assertTrue((destination / "profile.json").exists())

if __name__ == "__main__":
    unittest.main()
