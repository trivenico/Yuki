"""Concurrency and isolation tests for the durable owner-erasure fence."""

import tempfile
import threading
import unittest
from pathlib import Path

from core.owner_erasure_fence import (
    OwnerErasureFence,
    OwnerErasureFenceError,
    OwnerErasureTombstoned,
)


class OwnerErasureFenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fence = OwnerErasureFence(Path(self.temp.name) / "erasure.sqlite3")

    def test_tombstone_is_owner_scoped_and_idempotent(self):
        self.assertTrue(self.fence.create_tombstone(owner_id="owner-a", request_id="request-a"))
        self.assertFalse(self.fence.create_tombstone(owner_id="owner-a", request_id="request-a"))
        self.assertTrue(self.fence.is_tombstoned(owner_id="owner-a"))
        self.assertFalse(self.fence.is_tombstoned(owner_id="owner-b"))
        with self.assertRaises(OwnerErasureFenceError):
            self.fence.create_tombstone(owner_id="owner-a", request_id="different-request")

    def test_tombstone_blocks_future_guarded_writes(self):
        self.fence.create_tombstone(owner_id="owner-a", request_id="request-a")
        with self.assertRaises(OwnerErasureTombstoned):
            with self.fence.owner_write_guard(owner_id="owner-a"):
                self.fail("guard must reject a tombstoned owner")
        with self.fence.owner_write_guard(owner_id="owner-b"):
            pass

    def test_read_guard_rejects_tombstoned_owner(self):
        self.fence.create_tombstone(owner_id="owner-a", request_id="request-a")
        with self.assertRaisesRegex(OwnerErasureTombstoned, "owner_erasure_tombstone_blocks_read"):
            with self.fence.owner_read_guard(owner_id="owner-a"):
                self.fail("tombstoned owner must not be read")

    def test_read_guard_serializes_tombstone_creation(self):
        entered = threading.Event()
        release = threading.Event()
        created = threading.Event()
        errors = []

        def guarded_read():
            try:
                with self.fence.owner_read_guard(owner_id="owner-a"):
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError("test_release_timeout")
            except Exception as exc:
                errors.append(exc)

        def create_tombstone():
            try:
                if not entered.wait(5):
                    raise TimeoutError("test_guard_timeout")
                self.fence.create_tombstone(owner_id="owner-a", request_id="request-a")
                created.set()
            except Exception as exc:
                errors.append(exc)

        reader = threading.Thread(target=guarded_read)
        tombstoner = threading.Thread(target=create_tombstone)
        reader.start()
        tombstoner.start()
        self.assertTrue(entered.wait(5))
        self.assertFalse(created.wait(0.1))
        release.set()
        reader.join(5)
        tombstoner.join(5)
        self.assertFalse(reader.is_alive())
        self.assertFalse(tombstoner.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(created.is_set())
        with self.assertRaises(OwnerErasureTombstoned):
            with self.fence.owner_read_guard(owner_id="owner-a"):
                pass

    def test_write_guard_serializes_tombstone_creation(self):
        entered = threading.Event()
        release = threading.Event()
        created = threading.Event()
        errors = []

        def guarded_write():
            try:
                with self.fence.owner_write_guard(owner_id="owner-a"):
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError("test_release_timeout")
            except Exception as exc:
                errors.append(exc)

        def create_tombstone():
            try:
                if not entered.wait(5):
                    raise TimeoutError("test_guard_timeout")
                self.fence.create_tombstone(owner_id="owner-a", request_id="request-a")
                created.set()
            except Exception as exc:
                errors.append(exc)

        writer = threading.Thread(target=guarded_write)
        tombstoner = threading.Thread(target=create_tombstone)
        writer.start()
        tombstoner.start()
        self.assertTrue(entered.wait(5))
        self.assertFalse(created.wait(0.1))
        release.set()
        writer.join(5)
        tombstoner.join(5)
        self.assertFalse(writer.is_alive())
        self.assertFalse(tombstoner.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(created.is_set())
        with self.assertRaises(OwnerErasureTombstoned):
            with self.fence.owner_write_guard(owner_id="owner-a"):
                pass


if __name__ == "__main__":
    unittest.main()
