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
    def test_backup_manifest_parser_rejects_duplicate_keys_and_nonfinite_values(self):
        from ui.desktop.backup import BackupError, _load_backup_manifest

        invalid_manifests = (
            b'{"schema_version":1,"schema_version":2,"files":[]}',
            b'{"schema_version":1,"files":[{"path":"a","path":"b"}]}',
            b'{"schema_version":1,"files":[],"metadata":{"score":NaN}}',
            b'{"schema_version":1,"files":[],"metadata":{"score":Infinity}}',
            b'[]',
            b'{"schema_version":',
        )
        for raw in invalid_manifests:
            with self.subTest(raw=raw):
                with self.assertRaises(BackupError):
                    _load_backup_manifest(raw)

        valid = b'{"schema_version":1,"files":[]}'
        self.assertEqual(_load_backup_manifest(valid), {"schema_version": 1, "files": []})
        with self.assertRaises(BackupError):
            _load_backup_manifest(b" " * (2 * 1024 * 1024 + 1))


    @unittest.skipUnless(os.name == "nt" or (os.name == "posix" and __import__("sys").platform in {"linux", "darwin"}), "exclusive directory rename is not supported")
    def test_restore_publication_never_replaces_concurrently_created_empty_directory(self):
        from ui.desktop.backup import _publish_directory_noreplace

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            staged = root / "staged"
            staged.mkdir()
            (staged / "private.txt").write_text("restored", encoding="utf-8")
            destination = root / "destination"
            destination.mkdir()

            with self.assertRaises(FileExistsError):
                _publish_directory_noreplace(staged, destination)

            self.assertTrue(staged.is_dir())
            self.assertTrue(destination.is_dir())
            self.assertEqual(list(destination.iterdir()), [])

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

    def test_account_scoped_memory_backup_is_bound_to_authenticated_actor(self):
        from companion.secure_memory import EncryptedMemoryStore
        from core.profile_identity import (
            account_memory_filename, account_memory_keyring_account,
            load_or_create_profile_id,
        )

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
            alice_keyring = Keyring()
            alice_path = source / account_memory_filename(profile_id, "alice")
            alice_account = account_memory_keyring_account(profile_id, "alice")
            alice_store = EncryptedMemoryStore(
                alice_path, keyring_module=alice_keyring,
                keyring_account=alice_account,
            )
            alice_store.add("alice private portable memory")
            backup = root / "alice.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
                memory_key_export=alice_store.export_key_for_encrypted_backup(
                    profile_id, actor_id="alice",
                ),
                memory_actor_id="alice",
            )

            bob_keyring = Keyring()
            bob_destination = root / "restored-for-bob"
            with self.assertRaisesRegex(
                BackupError, "account envelope authentication failed",
            ):
                restore_encrypted_backup(
                    backup, bob_destination, "a sufficiently long passphrase",
                    keyring_module=bob_keyring, import_memory_key=True,
                    memory_actor_id="bob",
                )
            self.assertEqual(bob_keyring.values, {})
            self.assertFalse(bob_destination.exists())

            alice_destination = root / "restored-for-alice"
            # Restore into a fresh destination keyring. Reusing the source
            # keyring correctly makes import idempotent and reports no new key.
            alice_restore_keyring = Keyring()
            result = restore_encrypted_backup(
                backup, alice_destination, "a sufficiently long passphrase",
                keyring_module=alice_restore_keyring, import_memory_key=True,
                memory_actor_id="alice",
            )
            self.assertTrue(result["memory_key_imported"])
            restored_id = load_or_create_profile_id(alice_destination / ".yuki")
            restored_path = (
                alice_destination / ".yuki"
                / account_memory_filename(restored_id, "alice")
            )
            restored_alice = EncryptedMemoryStore(
                restored_path, keyring_module=alice_restore_keyring,
                keyring_account=account_memory_keyring_account(restored_id, "alice"),
            )
            self.assertEqual(
                restored_alice.list()[0]["text"],
                "alice private portable memory",
            )
            with self.assertRaises(RuntimeError):
                EncryptedMemoryStore(
                    restored_path, keyring_module=bob_keyring,
                    keyring_account=account_memory_keyring_account(restored_id, "bob"),
                )

    def test_failed_profile_publication_preserves_concurrent_keyring_replacement(self):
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
            account = profile_memory_keyring_account(profile_id)
            source_keyring = Keyring()
            store = EncryptedMemoryStore(
                source / "memory.enc.json", keyring_module=source_keyring,
                keyring_account=account,
            )
            store.add("rollback race test")
            backup = root / "portable.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
                memory_key_export=store.export_key_for_encrypted_backup(profile_id),
            )
            destination_keyring = Keyring()
            destination = root / "restored"
            replacement = base64.b64encode(b"r" * 32).decode("ascii")

            def replace_key_then_fail(_stage, _target):
                # Simulate another legitimate keyring writer after this
                # restore installed its key but before publication failed.
                destination_keyring.set_password("yuki-companion-memory", account, replacement)
                raise OSError("simulated publication failure")

            with patch("ui.desktop.backup._publish_directory_noreplace", side_effect=replace_key_then_fail):
                with self.assertRaisesRegex(BackupError, "keyring entry was retained"):
                    restore_encrypted_backup(
                        backup, destination, "a sufficiently long passphrase",
                        keyring_module=destination_keyring, import_memory_key=True,
                    )
            self.assertEqual(
                destination_keyring.get_password("yuki-companion-memory", account),
                replacement,
            )
            self.assertFalse(destination.exists())

    def test_account_restore_refuses_to_replace_existing_account_key(self):
        from companion.secure_memory import EncryptedMemoryStore
        from core.profile_identity import (
            account_memory_keyring_account, account_memory_filename,
            load_or_create_profile_id,
        )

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
            actor_id = "alice"
            account = account_memory_keyring_account(profile_id, actor_id)
            source_keyring = Keyring()
            store = EncryptedMemoryStore(
                source / account_memory_filename(profile_id, actor_id),
                keyring_module=source_keyring, keyring_account=account,
            )
            store.add("backup must not replace a destination account key")
            backup = root / "account.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
                memory_key_export=store.export_key_for_encrypted_backup(
                    profile_id, actor_id=actor_id,
                ),
                memory_actor_id=actor_id,
            )

            destination_keyring = Keyring()
            existing_key = base64.b64encode(b"x" * 32).decode("ascii")
            destination_keyring.set_password(
                "yuki-companion-memory", account, existing_key,
            )
            destination = root / "restored"
            with self.assertRaisesRegex(
                BackupError, "Portable memory key import could not be confirmed",
            ):
                restore_encrypted_backup(
                    backup, destination, "a sufficiently long passphrase",
                    keyring_module=destination_keyring, import_memory_key=True,
                    memory_actor_id=actor_id,
                )
            self.assertEqual(
                destination_keyring.get_password("yuki-companion-memory", account),
                existing_key,
            )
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
            with self.assertRaisesRegex(BackupError, "Portable memory key import could not be confirmed"):
                restore_encrypted_backup(
                    backup, destination, "a sufficiently long passphrase",
                    keyring_module=destination_keyring, import_memory_key=True,
                )
            self.assertEqual(
                destination_keyring.get_password("yuki-companion-memory", account),
                existing,
            )
            self.assertFalse(destination.exists())

    def test_restore_reports_possible_keyring_write_when_readback_fails(self):
        from companion.secure_memory import EncryptedMemoryStore
        from core.profile_identity import load_or_create_profile_id, profile_memory_keyring_account

        class Keyring:
            def __init__(self):
                self.values = {}
                self.backend = type("Backend", (), {"priority": 1})()
                self.reads = 0
                self.fail_readback = False
            def get_keyring(self):
                return self.backend
            def get_password(self, service, account):
                self.reads += 1
                if self.fail_readback and self.reads >= 2:
                    raise RuntimeError("temporary keyring readback failure")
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
            store.add("portable key recovery")
            backup = root / "portable.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
                memory_key_export=store.export_key_for_encrypted_backup(profile_id),
            )
            destination_keyring = Keyring()
            destination_keyring.fail_readback = True
            destination = root / "restored"
            with self.assertRaisesRegex(BackupError, "may already contain the imported key"):
                restore_encrypted_backup(
                    backup, destination, "a sufficiently long passphrase",
                    keyring_module=destination_keyring, import_memory_key=True,
                )
            account = profile_memory_keyring_account(profile_id)
            self.assertIsNotNone(destination_keyring.values.get(("yuki-companion-memory", account)))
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
            with self.assertRaisesRegex(BackupError, "Portable memory key import could not be confirmed"):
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

    @unittest.skipUnless(os.name == "posix" and hasattr(os, "O_NOFOLLOW"), "O_NOFOLLOW is required")
    def test_backup_rejects_symlink_swap_after_inventory(self):
        from ui.desktop import backup as backup_module

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            source.mkdir()
            original = source / "private.txt"
            original.write_text("private")
            replacement = root / "replacement.txt"
            replacement.write_text("attacker-controlled")
            destination = root / "backup.yukibak"
            inventory = backup_module._inventory

            def inventory_then_swap(path):
                result = inventory(path)
                original.unlink()
                original.symlink_to(replacement)
                return result

            with patch("ui.desktop.backup._inventory", side_effect=inventory_then_swap):
                with self.assertRaisesRegex(BackupError, "changed or became unsafe"):
                    create_encrypted_backup(
                        source, destination, "a sufficiently long passphrase",
                    )
            self.assertFalse(destination.exists())

    @unittest.skipUnless(os.name == "posix" and hasattr(os, "O_NOFOLLOW"), "POSIX no-follow traversal is required")
    def test_backup_rejects_symlinked_parent_after_inventory(self):
        from ui.desktop import backup as backup_module

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data"
            nested = source / "nested"
            nested.mkdir(parents=True)
            original = nested / "private.txt"
            original.write_text("private")
            external = root / "external"
            external.mkdir()
            (external / "private.txt").write_text("attacker-controlled")
            destination = root / "backup.yukibak"
            inventory = backup_module._inventory

            def inventory_then_swap(path):
                result = inventory(path)
                nested.rename(source / "nested-original")
                nested.symlink_to(external, target_is_directory=True)
                return result

            with patch("ui.desktop.backup._inventory", side_effect=inventory_then_swap):
                with self.assertRaisesRegex(BackupError, "changed or became unsafe"):
                    create_encrypted_backup(
                        source, destination, "a sufficiently long passphrase",
                    )
            self.assertFalse(destination.exists())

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


    def test_portable_memory_key_import_rejects_symlinked_ciphertext(self):
        from companion.secure_memory import EncryptedMemoryStore
        from core.profile_identity import (
            account_memory_filename, account_memory_keyring_account,
            load_or_create_profile_id,
        )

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

        actor_id = "authenticated-user-123"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "profile"
            profile.mkdir()
            profile_id = load_or_create_profile_id(profile)
            account = account_memory_keyring_account(profile_id, actor_id)
            source_keyring = Keyring()
            memory_path = profile / account_memory_filename(profile_id, actor_id)
            store = EncryptedMemoryStore(
                memory_path, keyring_module=source_keyring, keyring_account=account,
            )
            store.add("private")
            export = store.export_key_for_encrypted_backup(profile_id, actor_id=actor_id)
            alias = root / "ciphertext-link"
            try:
                alias.symlink_to(memory_path)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symbolic links are unavailable: {exc}")

            destination_keyring = Keyring()
            with self.assertRaisesRegex(RuntimeError, "Could not safely import"):
                EncryptedMemoryStore.import_key_from_encrypted_backup(
                    export, profile_id, keyring_module=destination_keyring,
                    memory_path=alias, actor_id=actor_id,
                )
            self.assertEqual(destination_keyring.values, {})


    def test_account_scoped_memory_key_round_trips_only_for_matching_authenticated_actor(self):
        from companion.secure_memory import EncryptedMemoryStore
        from core.profile_identity import (
            account_memory_filename, account_memory_keyring_account,
            load_or_create_profile_id,
        )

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

        actor_id = "authenticated-user-123"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "desktop"
            source.mkdir()
            profile_id = load_or_create_profile_id(source)
            source_keyring = Keyring()
            source_store = EncryptedMemoryStore(
                source / account_memory_filename(profile_id, actor_id),
                keyring_module=source_keyring,
                keyring_account=account_memory_keyring_account(profile_id, actor_id),
            )
            source_store.add("account-private portable memory")
            export = source_store.export_key_for_encrypted_backup(profile_id, actor_id=actor_id)
            backup = root / "account-memory.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
                memory_key_export=export, memory_actor_id=actor_id,
            )

            wrong_destination = root / "wrong-actor-restore"
            with self.assertRaisesRegex(BackupError, "account"):
                restore_encrypted_backup(
                    backup, wrong_destination, "a sufficiently long passphrase",
                    keyring_module=Keyring(), import_memory_key=True,
                    memory_actor_id="different-authenticated-user",
                )
            self.assertFalse(wrong_destination.exists())

            destination = root / "matching-actor-restore"
            destination_keyring = Keyring()
            result = restore_encrypted_backup(
                backup, destination, "a sufficiently long passphrase",
                keyring_module=destination_keyring, import_memory_key=True,
                memory_actor_id=actor_id,
            )
            self.assertTrue(result["memory_key_imported"])
            restored_profile_id = load_or_create_profile_id(destination / ".yuki")
            restored_store = EncryptedMemoryStore(
                destination / ".yuki" / account_memory_filename(restored_profile_id, actor_id),
                keyring_module=destination_keyring,
                keyring_account=account_memory_keyring_account(restored_profile_id, actor_id),
            )
            self.assertEqual(restored_store.list()[0]["text"], "account-private portable memory")


    def test_restore_reports_existing_matching_memory_key_as_not_newly_imported(self):
        from companion.secure_memory import EncryptedMemoryStore
        from core.profile_identity import account_memory_filename, account_memory_keyring_account, load_or_create_profile_id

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

        actor_id = "authenticated-user-restore-idempotency"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            profile_id = load_or_create_profile_id(source)
            account = account_memory_keyring_account(profile_id, actor_id)
            source_keyring = Keyring()
            store = EncryptedMemoryStore(
                source / account_memory_filename(profile_id, actor_id),
                keyring_module=source_keyring,
                keyring_account=account,
            )
            store.add("account memory")
            export = store.export_key_for_encrypted_backup(profile_id, actor_id=actor_id)
            backup = root / "backup.yukibak"
            create_encrypted_backup(
                source, backup, "a sufficiently long passphrase",
                memory_key_export=export, memory_actor_id=actor_id,
            )

            destination_keyring = Keyring()
            destination_keyring.values[("yuki-companion-memory", account)] = (
                source_keyring.values[("yuki-companion-memory", account)]
            )
            result = restore_encrypted_backup(
                backup, root / "restored", "a sufficiently long passphrase",
                keyring_module=destination_keyring, import_memory_key=True,
                memory_actor_id=actor_id,
            )

            self.assertFalse(result["memory_key_imported"])
            self.assertEqual(
                destination_keyring.get_password("yuki-companion-memory", account),
                source_keyring.get_password("yuki-companion-memory", account),
            )


if __name__ == "__main__":
    unittest.main()
