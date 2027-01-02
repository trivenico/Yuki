import importlib.util
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from ui.desktop.memory import create_desktop_memory
from companion.secure_memory import EncryptedMemoryStore
from companion.memory import MemoryStore
from companion.memory_consent import CompanionMemory
from core.profile_identity import load_or_create_profile_id, account_memory_keyring_account, account_memory_filename
from core.owner_erasure_fence import OwnerErasureFence, OwnerErasureTombstoned


class FakeBackend:
    priority = 1


class FakeKeyring:
    def __init__(self):
        self.values = {}

    def get_keyring(self):
        return FakeBackend()

    def get_password(self, service, account):
        return self.values.get((service, account))

    def set_password(self, service, account, value):
        self.values[(service, account)] = value

    def delete_password(self, service, account):
        self.values.pop((service, account), None)


@unittest.skipUnless(importlib.util.find_spec("cryptography"), "cryptography optional extra is not installed")
class DesktopMemoryTests(unittest.TestCase):
    def test_desktop_memory_is_encrypted_and_uses_private_profile_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "profile"
            keyring = FakeKeyring()
            with patch("ui.desktop.memory.desktop_data_root", return_value=root):
                memory = create_desktop_memory(keyring, actor_id="alice")
                memory.enable()
                memory.remember("Use local models by default", category="preference")
                memory.disable()
                memory.enable_context()
                entries = memory.context_entries(query="local models")
            self.assertEqual(len(entries), 1)
            profile_id = load_or_create_profile_id(root)
            encrypted_file = root / account_memory_filename(profile_id, "alice")
            envelope = json.loads(encrypted_file.read_text(encoding="utf-8"))
            self.assertEqual(envelope["version"], 1)
            self.assertNotIn("Use local models by default", encrypted_file.read_text(encoding="utf-8"))
            self.assertTrue(keyring.values)
            self.assertNotEqual(str(encrypted_file), str(Path.cwd() / "yuki_memory.json"))
            if os.name == "posix":
                self.assertEqual(encrypted_file.stat().st_mode & 0o777, 0o600)
                self.assertEqual(root.stat().st_mode & 0o777, 0o700)

    def test_each_desktop_profile_uses_its_own_keyring_account(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keyring = FakeKeyring()
            with patch("ui.desktop.memory.desktop_data_root", return_value=root / "one"):
                create_desktop_memory(keyring, actor_id="alice")
            with patch("ui.desktop.memory.desktop_data_root", return_value=root / "two"):
                create_desktop_memory(keyring, actor_id="alice")
            first_id = load_or_create_profile_id(root / "one")
            second_id = load_or_create_profile_id(root / "two")
            first_account = account_memory_keyring_account(first_id, "alice")
            second_account = account_memory_keyring_account(second_id, "alice")
            self.assertNotEqual(first_account, second_account)
            self.assertIn(("yuki-companion-memory", first_account), keyring.values)
            self.assertIn(("yuki-companion-memory", second_account), keyring.values)
            self.assertNotEqual(
                keyring.values[("yuki-companion-memory", first_account)],
                keyring.values[("yuki-companion-memory", second_account)],
            )


    def test_two_accounts_in_one_profile_get_distinct_files_and_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "profile"
            keyring = FakeKeyring()
            with patch("ui.desktop.memory.desktop_data_root", return_value=root):
                alice = create_desktop_memory(keyring, actor_id="alice")
                bob = create_desktop_memory(keyring, actor_id="bob")
            profile_id = load_or_create_profile_id(root)
            alice_path = root / account_memory_filename(profile_id, "alice")
            bob_path = root / account_memory_filename(profile_id, "bob")
            self.assertNotEqual(alice_path, bob_path)
            alice.enable()
            alice.remember("alice private memory")
            bob.enable()
            bob.remember("bob private memory")
            self.assertTrue(alice_path.exists())
            self.assertTrue(bob_path.exists())
            self.assertNotEqual(
                keyring.values[("yuki-companion-memory", account_memory_keyring_account(profile_id, "alice"))],
                keyring.values[("yuki-companion-memory", account_memory_keyring_account(profile_id, "bob"))],
            )

    def test_encrypted_memory_rejects_symlinked_ciphertext(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "profile"
            keyring = FakeKeyring()
            with patch("ui.desktop.memory.desktop_data_root", return_value=root):
                memory = create_desktop_memory(keyring, actor_id="alice")
                memory.enable()
                memory.remember("private account note")
            profile_id = load_or_create_profile_id(root)
            encrypted_file = root / account_memory_filename(profile_id, "alice")
            outside = Path(directory) / "outside.enc.json"
            outside.write_bytes(encrypted_file.read_bytes())
            encrypted_file.unlink()
            try:
                encrypted_file.symlink_to(outside)
            except OSError:
                self.skipTest("symlinks unavailable")
            with self.assertRaisesRegex(RuntimeError, "symbolic link"):
                memory.list_memories()


    def test_invalidated_memory_facade_cannot_be_reused_after_logout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "profile"
            with patch("ui.desktop.memory.desktop_data_root", return_value=root):
                memory = create_desktop_memory(FakeKeyring(), actor_id="alice")
                memory.enable()
                memory.remember("session-only consent")
                memory.enable_context()
                memory.invalidate()
            self.assertFalse(memory.enabled)
            self.assertFalse(memory.context_enabled)
            with self.assertRaisesRegex(RuntimeError, "invalidated"):
                memory.list_memories()
            with self.assertRaisesRegex(RuntimeError, "invalidated"):
                memory.remember("late write")
            with self.assertRaisesRegex(RuntimeError, "invalidated"):
                memory.enable_context()
            with self.assertRaisesRegex(RuntimeError, "invalidated"):
                memory.context_entries(query="session")

    def test_invalidation_waits_for_inflight_memory_read_then_revokes_all_later_reads(self):
        entered_store = threading.Event()
        release_store = threading.Event()
        invalidated = threading.Event()
        invalidation_contended = threading.Event()
        read_errors = []

        class ObservedRLock:
            def __init__(self):
                self._lock = threading.RLock()

            def __enter__(self):
                if not self._lock.acquire(blocking=False):
                    invalidation_contended.set()
                    self._lock.acquire()
                return self

            def __exit__(self, exc_type, exc, traceback):
                self._lock.release()

        class BlockingMemoryStore(MemoryStore):
            def list(self, limit=50):
                entered_store.set()
                if not release_store.wait(timeout=2):
                    raise TimeoutError("test did not release blocked memory read")
                return []

        with tempfile.TemporaryDirectory() as directory:
            memory = CompanionMemory(BlockingMemoryStore(Path(directory) / "memory.json"))
            memory._lock = ObservedRLock()
            memory.enable_context()

            def read_context():
                try:
                    memory.context_entries(query="account memory")
                except Exception as exc:
                    read_errors.append(exc)

            reader = threading.Thread(target=read_context)
            reader.start()
            self.assertTrue(entered_store.wait(timeout=1), "memory read did not reach store")

            revoker = threading.Thread(target=lambda: (memory.invalidate(), invalidated.set()))
            revoker.start()
            # Invalidation shares the facade lock with reads: it cannot report
            # completion while an earlier read still owns the memory boundary.
            self.assertTrue(
                invalidation_contended.wait(timeout=1),
                "invalidation did not contend on the active memory operation",
            )
            self.assertFalse(invalidated.is_set())
            release_store.set()
            reader.join(timeout=2)
            revoker.join(timeout=2)

            self.assertFalse(reader.is_alive())
            self.assertFalse(revoker.is_alive())
            self.assertEqual(read_errors, [])
            self.assertTrue(invalidated.is_set())
            with self.assertRaisesRegex(RuntimeError, "invalidated"):
                memory.context_entries(query="account memory")
            with self.assertRaisesRegex(RuntimeError, "invalidated"):
                memory.list_memories()

    def test_desktop_memory_requires_authenticated_actor(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "profile"
            with patch("ui.desktop.memory.desktop_data_root", return_value=root):
                with self.assertRaises(ValueError):
                    create_desktop_memory(FakeKeyring(), actor_id="")

    def test_account_memory_keyring_label_does_not_expose_actor_id(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "profile"
            root.mkdir()
            profile_id = load_or_create_profile_id(root)
            account = account_memory_keyring_account(profile_id, "alice@example.invalid")
            filename = account_memory_filename(profile_id, "alice@example.invalid")
            self.assertNotIn("alice", account)
            self.assertNotIn("example", filename)


    def test_account_memory_never_reuses_legacy_default_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "profile"
            keyring = FakeKeyring()
            keyring.set_password(
                "yuki-companion-memory", "default",
                "bGVnYWN5LXNoYXJlZC1rZXktcGxhY2Vob2xkZXI=",
            )
            with patch("ui.desktop.memory.desktop_data_root", return_value=root):
                memory = create_desktop_memory(keyring, actor_id="alice")
            profile_id = load_or_create_profile_id(root)
            account = account_memory_keyring_account(profile_id, "alice")
            self.assertNotEqual(
                keyring.get_password("yuki-companion-memory", account),
                keyring.get_password("yuki-companion-memory", "default"),
            )

    def test_two_accounts_cannot_read_or_delete_each_others_memories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "profile"
            keyring = FakeKeyring()
            with patch("ui.desktop.memory.desktop_data_root", return_value=root):
                alice = create_desktop_memory(keyring, actor_id="alice")
                bob = create_desktop_memory(keyring, actor_id="bob")
            alice.enable()
            bob.enable()
            alice_entry = alice.remember("alice-only private note")
            profile_id = load_or_create_profile_id(root)
            alice_path = root / account_memory_filename(profile_id, "alice")
            alice_ciphertext = alice_path.read_bytes()
            bob_entry = bob.remember("bob-only private note")
            self.assertEqual([x["text"] for x in alice.list_memories()], ["alice-only private note"])
            self.assertEqual([x["text"] for x in bob.list_memories()], ["bob-only private note"])
            self.assertFalse(bob.forget(alice_entry["id"]))
            self.assertEqual([x["text"] for x in alice.list_memories()], ["alice-only private note"])
            self.assertEqual([x["text"] for x in bob.list_memories()], ["bob-only private note"])
            self.assertEqual(alice_path.read_bytes(), alice_ciphertext)

            # Even if Bob points his own key at Alice's ciphertext path, the
            # authenticated encryption tag must reject the foreign account key.
            bob_keyring_account = account_memory_keyring_account(profile_id, "bob")
            foreign_store = EncryptedMemoryStore(
                alice_path, keyring_module=keyring,
                keyring_account=bob_keyring_account,
            )
            with self.assertRaises(RuntimeError):
                foreign_store.list()

    def test_missing_account_key_does_not_fall_back_to_legacy_default_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "profile"
            keyring = FakeKeyring()
            # Keep every factory call on the same profile root. Otherwise the
            # second call silently targets the user's real desktop directory,
            # where no ciphertext exists, and tests first-run key creation.
            with patch("ui.desktop.memory.desktop_data_root", return_value=root):
                memory = create_desktop_memory(keyring, actor_id="alice")
                memory.enable()
                memory.remember("preserve encrypted account history")
                profile_id = load_or_create_profile_id(root)
                account = account_memory_keyring_account(profile_id, "alice")
                path = root / account_memory_filename(profile_id, "alice")
                original = path.read_bytes()
                keyring.values.pop(("yuki-companion-memory", account))
                keyring.set_password(
                    "yuki-companion-memory", "default",
                    "bGVnYWN5LXNoYXJlZC1rZXktcGxhY2Vob2xkZXI=",
                )
                with self.assertRaisesRegex(RuntimeError, "Could not safely access"):
                    create_desktop_memory(keyring, actor_id="alice")
                self.assertEqual(path.read_bytes(), original)
                self.assertNotIn(("yuki-companion-memory", account), keyring.values)

    def test_desktop_memory_uses_shared_owner_erasure_fence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "profile"
            fence = OwnerErasureFence(Path(directory) / "workspace" / "owner-erasure.sqlite3")
            with patch("ui.desktop.memory.desktop_data_root", return_value=root):
                keyring = FakeKeyring()
                memory = create_desktop_memory(
                    keyring, actor_id="alice", erasure_fence=fence,
                )
                memory.enable()
                memory.remember("desktop private note")
                memory.enable_context()
                self.assertEqual(len(memory.context_entries(query="private")), 1)
                fence.create_tombstone(owner_id="alice", request_id="desktop-erasure")
                with self.assertRaises(OwnerErasureTombstoned):
                    memory.list_memories()
                with self.assertRaises(OwnerErasureTombstoned):
                    memory.context_entries(query="private")
                with self.assertRaises(OwnerErasureTombstoned):
                    memory.remember("must not persist")
                with self.assertRaises(OwnerErasureTombstoned):
                    memory.enable()
                self.assertEqual(memory.clear(), 1)
                self.assertTrue(memory.erase_encryption_key())
                profile_id = load_or_create_profile_id(root)
                keyring_account = account_memory_keyring_account(profile_id, "alice")
                self.assertIsNone(keyring.get_password("yuki-companion-memory", keyring_account))

    def test_desktop_memory_requires_a_keyring_module(self):
        with self.assertRaises(TypeError):
            create_desktop_memory(object(), actor_id="alice")


if __name__ == "__main__":
    unittest.main()
