"""Regression tests for consent and erasure fencing during model context use."""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from companion.memory import MemoryStore
from companion.memory_consent import CompanionMemory
from core.owner_erasure_fence import OwnerErasureFence, OwnerErasureTombstoned


class CompanionMemoryContextGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.fence = OwnerErasureFence(root / "erasure.sqlite3")
        self.memory = CompanionMemory(
            MemoryStore(root / "memory.json"),
            owner_id="owner-a",
            erasure_fence=self.fence,
        )

    def test_context_guard_denies_when_context_consent_is_off(self):
        with self.memory.context_guard() as allowed:
            self.assertFalse(allowed)

    def test_context_guard_allows_explicit_context_consent(self):
        self.memory.enable_context()
        with self.memory.context_guard() as allowed:
            self.assertTrue(allowed)

    def test_context_revocation_waits_for_in_flight_context_guard(self):
        self.memory.enable_context()
        entered = threading.Event()
        revoke_started = threading.Event()
        revoked = threading.Event()

        def revoke():
            revoke_started.set()
            self.memory.disable_context()
            revoked.set()

        with self.memory.context_guard() as allowed:
            self.assertTrue(allowed)
            worker = threading.Thread(target=revoke)
            worker.start()
            self.assertTrue(revoke_started.wait(2))
            self.assertFalse(revoked.wait(0.1))
            entered.set()

        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertTrue(revoked.is_set())
        with self.memory.context_guard() as allowed:
            self.assertFalse(allowed)

    def test_erasure_tombstone_blocks_new_context_guard(self):
        self.memory.enable_context()
        self.fence.create_tombstone(owner_id="owner-a", request_id="erase-a")
        with self.assertRaises(OwnerErasureTombstoned):
            with self.memory.context_guard():
                self.fail("tombstoned owner must not receive memory context")

    def test_database_erasure_lock_is_not_held_across_context_use(self):
        self.memory.enable_context()
        created = threading.Event()
        errors = []

        def tombstone():
            try:
                self.fence.create_tombstone(owner_id="owner-a", request_id="erase-during-turn")
                created.set()
            except Exception as exc:
                errors.append(exc)

        with self.memory.context_guard() as allowed:
            self.assertTrue(allowed)
            worker = threading.Thread(target=tombstone)
            worker.start()
            self.assertTrue(created.wait(2), "context guard held the durable database lock")
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        with self.assertRaises(OwnerErasureTombstoned):
            with self.memory.context_guard():
                pass


if __name__ == "__main__":
    unittest.main()
