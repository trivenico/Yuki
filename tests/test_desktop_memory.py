import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ui.desktop.memory import create_desktop_memory
from core.profile_identity import load_or_create_profile_id, account_memory_keyring_account, account_memory_filename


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
            alice_entry = alice.remember("alice private memory")
            alice.enable_context()
            bob.enable()
            bob_entry = bob.remember("bob private memory")
            bob.enable_context()
            # Exercise the public facade, not only path/key inequality:
            # neither account can retrieve, delete or clear the other's data.
            self.assertTrue(alice.context_entries(query="alice"))
            self.assertFalse(alice.context_entries(query="bob"))
            self.assertTrue(bob.context_entries(query="bob"))
            self.assertFalse(bob.context_entries(query="alice"))
            self.assertFalse(bob.forget(alice_entry["id"]))
            self.assertFalse(alice.forget(bob_entry["id"]))
            self.assertEqual(bob.clear(), 1)
            self.assertTrue(alice.list_memories())
            self.assertFalse(bob.list_memories())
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

    def test_legacy_profile_memory_is_never_imported_into_first_account(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "profile"
            root.mkdir(parents=True)
            legacy_path = root / "memory.enc.json"
            legacy_ciphertext = b'{"version":1,"nonce":"legacy","ciphertext":"shared"}'
            legacy_path.write_bytes(legacy_ciphertext)
            keyring = FakeKeyring()
            legacy_key = "bGVnYWN5LXNoYXJlZC1rZXktcGxhY2Vob2xkZXI="
            keyring.set_password("yuki-companion-memory", "default", legacy_key)

            with patch("ui.desktop.memory.desktop_data_root", return_value=root):
                memory = create_desktop_memory(keyring, actor_id="first-account")

            # A pre-account-bound profile file/key must never be silently
            # assigned to whichever account happens to sign in first.
            self.assertEqual(memory.list_memories(), [])
            self.assertEqual(legacy_path.read_bytes(), legacy_ciphertext)
            self.assertEqual(
                keyring.get_password("yuki-companion-memory", "default"),
                legacy_key,
            )

    def test_missing_account_key_does_not_fall_back_to_legacy_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "profile"
            keyring = FakeKeyring()
            with patch("ui.desktop.memory.desktop_data_root", return_value=root):
                memory = create_desktop_memory(keyring, actor_id="alice")
                memory.enable()
                memory.remember("account-private memory")
            profile_id = load_or_create_profile_id(root)
            account = account_memory_keyring_account(profile_id, "alice")
            account_key = keyring.get_password("yuki-companion-memory", account)
            encrypted_file = root / account_memory_filename(profile_id, "alice")
            ciphertext = encrypted_file.read_bytes()

            # Simulate a missing account key while an unrelated legacy shared
            # key still exists. Startup must fail closed rather than adopt it.
            del keyring.values[("yuki-companion-memory", account)]
            legacy_key = "bGVnYWN5LXNoYXJlZC1rZXktcGxhY2Vob2xkZXI="
            keyring.set_password("yuki-companion-memory", "default", legacy_key)
            with patch("ui.desktop.memory.desktop_data_root", return_value=root):
                with self.assertRaisesRegex(RuntimeError, "safely access"):
                    create_desktop_memory(keyring, actor_id="alice")

            self.assertEqual(encrypted_file.read_bytes(), ciphertext)
            self.assertEqual(
                keyring.get_password("yuki-companion-memory", "default"),
                legacy_key,
            )
            self.assertNotEqual(account_key, legacy_key)


    def test_desktop_memory_requires_a_keyring_module(self):
        with self.assertRaises(TypeError):
            create_desktop_memory(object(), actor_id="alice")


if __name__ == "__main__":
    unittest.main()
