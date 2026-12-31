"""Encrypted owner-memory storage integration tests."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from companion.memory import MemoryConsentStore
from companion.secure_memory import EncryptedMemoryStore
from core.owner_memory_service import OwnerMemoryService


class FakeKeyring:
    def __init__(self):
        self.values = {}
        self.backend = MagicMock(priority=1)

    def get_keyring(self):
        return self.backend

    def get_password(self, service, account):
        return self.values.get((service, account))

    def set_password(self, service, account, value):
        self.values[(service, account)] = value


class OwnerMemoryEncryptedStorageTests(unittest.TestCase):
    def test_encrypted_owner_store_keeps_plaintext_out_of_profile_file(self):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ImportError:
            self.skipTest("optional cryptography dependency not installed")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keyring = FakeKeyring()
            def factory(path, owner_id):
                import hashlib
                account = "owner-" + hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
                return EncryptedMemoryStore(
                    path, keyring_module=keyring, aesgcm_class=AESGCM,
                    keyring_account=account,
                )
            service = OwnerMemoryService(
                root / "memory", MemoryConsentStore(root / "consent.json"),
                store_factory=factory,
            )
            owner = type("User", (), {"user_id": "owner-secure"})()
            service.set_enabled(owner, True)
            service.remember(owner, "highly private memory content", category="note")
            files = list((root / "memory").rglob("memory.enc.json"))
            self.assertEqual(len(files), 1)
            ciphertext = files[0].read_text(encoding="utf-8")
            self.assertNotIn("highly private memory content", ciphertext)
            self.assertEqual(service.list(owner)[0]["text"], "highly private memory content")

    def test_disabled_context_does_not_require_or_create_encryption_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def unavailable_factory(path, owner_id):
                raise RuntimeError("secure_keyring_unavailable")
            service = OwnerMemoryService(
                root / "memory", MemoryConsentStore(root / "consent.json"),
                store_factory=unavailable_factory,
            )
            adapter = service.context_for_owner("owner-disabled")
            self.assertEqual(adapter.context_entries(query="anything"), [])
            with adapter.context_guard() as enabled:
                self.assertFalse(enabled)
            self.assertFalse((root / "memory").exists())


if __name__ == "__main__":
    unittest.main()
