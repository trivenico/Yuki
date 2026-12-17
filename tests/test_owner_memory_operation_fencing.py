import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from companion.memory import MemoryConsentStore
from core.owner_memory_service import OwnerMemoryService


class FakeCoordinator:
    def __init__(self):
        self.events = []

    def acquire(self, owner, purpose, *, ttl_seconds):
        lease = (owner, purpose, len(self.events))
        self.events.append(("acquire", owner, purpose))
        return lease

    @contextmanager
    def protect(self, lease):
        self.events.append(("enter", lease[1]))
        try:
            yield
        finally:
            self.events.append(("exit", lease[1]))

    def release(self, lease):
        self.events.append(("release", lease[1]))
        return True

    def acquire_context_use(self, owner, *, ttl_seconds):
        lease = {"owner_id": owner, "lease_id": "ctx-1", "generation": 4}
        self.events.append(("context_acquire", owner))
        return lease

    def renew_context_use(self, lease, *, ttl_seconds):
        self.events.append(("context_renew", lease["lease_id"]))
        return lease

    def release_context_use(self, lease):
        self.events.append(("context_release", lease["lease_id"]))
        return True


class FakeStore:
    def add(self, text, *, category="note"):
        return {"text": text, "category": category}

    def list(self, limit=50):
        return [{"text": "saved"}][:limit]

    def update(self, memory_id, text, **kwargs):
        return {"id": memory_id, "text": text}

    def delete(self, memory_id):
        return True

    def clear(self):
        return 1

    def context_entries(self, *, query, limit=10):
        return [{"id": "m1", "text": "saved"}][:limit]

    def contradiction_candidates(self, *, min_overlap=0.5, limit=100):
        return []


class OwnerMemoryOperationFenceTests(unittest.TestCase):
    def test_owner_crud_is_inside_protected_transaction(self):
        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            coordinator = FakeCoordinator()
            service = OwnerMemoryService(
                Path(directory) / "owners", consent,
                operation_coordinator=coordinator,
            )
            service._store = lambda owner: FakeStore()
            result = service.remember(SimpleNamespace(user_id="owner-1"), "hello")
            self.assertEqual(result["text"], "hello")
            self.assertEqual(
                [event[0] for event in coordinator.events],
                ["acquire", "enter", "exit", "release"],
            )
            self.assertEqual(coordinator.events[0][2], "memory.write")

    def test_context_snapshot_reads_consent_entries_and_conflicts_under_one_lease(self):
        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            consent.set_enabled("owner-1", True)
            coordinator = FakeCoordinator()
            service = OwnerMemoryService(
                Path(directory) / "owners", consent,
                operation_coordinator=coordinator,
            )
            service._store = lambda owner: FakeStore()
            snapshot = service.context_for_owner("owner-1").context_snapshot(query="saved")
            self.assertTrue(snapshot["enabled"])
            self.assertEqual(snapshot["entries"][0]["text"], "saved")
            self.assertEqual(snapshot["conflicts"], [])
            self.assertEqual(
                [event[0] for event in coordinator.events],
                ["acquire", "enter", "exit", "release"],
            )
            self.assertEqual(coordinator.events[0][2], "memory.context.snapshot")

    def test_context_use_scope_holds_and_releases_renewable_lease(self):
        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            coordinator = FakeCoordinator()
            service = OwnerMemoryService(
                Path(directory) / "owners", consent,
                operation_coordinator=coordinator,
            )
            adapter = service.context_for_owner("owner-1")
            with adapter.context_use_scope(ttl_seconds=2, renew_interval_seconds=0.05) as lost:
                self.assertFalse(lost.is_set())
            self.assertIn(("context_acquire", "owner-1"), coordinator.events)
            self.assertIn(("context_release", "ctx-1"), coordinator.events)

    def test_context_adapter_rechecks_consent_inside_each_protected_read(self):
        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            coordinator = FakeCoordinator()
            service = OwnerMemoryService(
                Path(directory) / "owners", consent,
                operation_coordinator=coordinator,
            )
            service._store = lambda owner: FakeStore()
            adapter = service.context_for_owner("owner-1")
            self.assertFalse(adapter.context_enabled)
            self.assertEqual(adapter.context_entries(query="saved"), [])
            consent.set_enabled("owner-1", True)
            self.assertTrue(adapter.context_enabled)
            self.assertEqual(adapter.context_entries(query="saved")[0]["text"], "saved")
            consent.set_enabled("owner-1", False)
            self.assertEqual(adapter.context_entries(query="saved"), [])
            self.assertTrue(any(event[0] == "enter" and event[1] == "memory.context.read"
                                for event in coordinator.events))


if __name__ == "__main__":
    unittest.main()
