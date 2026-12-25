"""Regression tests for persistent owner memory consent and service imports."""
from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from companion.memory import MemoryConsentStore
from core.owner_memory_service import OwnerMemoryService


class MemoryConsentStoreTests(unittest.TestCase):
    def test_missing_owner_is_disabled_and_updates_persist(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryConsentStore(Path(directory) / "consent.json")
            self.assertFalse(store.is_enabled("owner-a"))
            store.set_enabled("owner-a", True)
            self.assertTrue(store.is_enabled("owner-a"))
            self.assertFalse(store.is_enabled("owner-b"))
            reopened = MemoryConsentStore(Path(directory) / "consent.json")
            self.assertTrue(reopened.is_enabled("owner-a"))

    def test_owner_identifiers_are_not_written_to_consent_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "consent.json"
            store = MemoryConsentStore(path)
            store.set_enabled("private-owner-id", True)
            raw = path.read_text(encoding="utf-8")
            self.assertNotIn("private-owner-id", raw)
            self.assertEqual(len(json.loads(raw)), 1)

    def test_invalid_consent_values_and_owner_ids_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryConsentStore(Path(directory) / "consent.json")
            with self.assertRaises(ValueError):
                store.set_enabled("owner-a", 1)
            with self.assertRaises(ValueError):
                store.is_enabled("")

    def test_owner_ids_with_surrounding_whitespace_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryConsentStore(Path(directory) / "consent.json")
            with self.assertRaisesRegex(ValueError, "memory_consent_owner_invalid"):
                store.is_enabled(" owner-a ")
            with self.assertRaisesRegex(ValueError, "memory_consent_owner_invalid"):
                store.set_enabled("owner-a ", True)

    def test_corrupt_consent_file_fails_closed_without_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "consent.json"
            path.write_text('{"not-a-digest": true}', encoding="utf-8")
            store = MemoryConsentStore(path)
            with self.assertRaises(RuntimeError):
                store.is_enabled("owner-a")
            self.assertEqual(path.read_text(encoding="utf-8"), '{"not-a-digest": true}')


class OwnerMemoryServiceTests(unittest.TestCase):
    def test_owner_memory_service_imports_and_requires_explicit_consent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            service = OwnerMemoryService(root / "memory", MemoryConsentStore(root / "consent.json"))
            owner = SimpleNamespace(user_id="owner-a")
            self.assertEqual(service.status(owner), {"enabled": False})
            with self.assertRaises(PermissionError):
                service.remember(owner, "do not save without consent")
            service.set_enabled(owner, True)
            saved = service.remember(owner, "explicitly saved preference", category="preference")
            self.assertEqual(service.list(owner), [saved])
            service.set_enabled(owner, False)
            self.assertEqual(service.list(owner), [])
            with self.assertRaises(PermissionError):
                service.remember(owner, "revoked write")

    def test_existing_shared_directory_is_rejected_without_chmod(self):
        if os.name != "posix":
            self.skipTest("POSIX mode-bit assertion")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shared = root / "shared"
            shared.mkdir(mode=0o755)
            shared.chmod(0o755)
            consent = MemoryConsentStore(root / "consent.json")
            with self.assertRaises(RuntimeError):
                OwnerMemoryService(shared, consent)
            self.assertEqual(stat.S_IMODE(shared.stat().st_mode), 0o755)

    def test_context_adapter_rechecks_consent_after_construction(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            service = OwnerMemoryService(root / "memory", MemoryConsentStore(root / "consent.json"))
            owner = SimpleNamespace(user_id="owner-a")
            service.set_enabled(owner, True)
            service.remember(owner, "the preferred editor is vim", category="preference")
            adapter = service.context_for_owner("owner-a")
            self.assertEqual(len(adapter.context_entries(query="preferred editor")), 1)
            service.set_enabled(owner, False)
            self.assertEqual(adapter.context_entries(query="preferred editor"), [])


if __name__ == "__main__":
    unittest.main()
