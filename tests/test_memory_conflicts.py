import unittest

from core.memory_conflicts import (
    MemoryConflictError,
    MemoryVersion,
    reconcile_memory_versions,
    version_fingerprint,
)


class MemoryConflictTests(unittest.TestCase):
    def setUp(self):
        self.base = MemoryVersion("note-1", "v1", "device-a", 1, "original")

    def test_identical_version_is_idempotent(self):
        result = reconcile_memory_versions(self.base, self.base)
        self.assertEqual(result.status, "identical")
        self.assertEqual(result.versions, (self.base,))
        self.assertIsNone(result.conflict_id)

    def test_direct_child_preserves_parent_and_child(self):
        child = MemoryVersion("note-1", "v2", "device-a", 2, "updated", parent_version_id="v1")
        result = reconcile_memory_versions(self.base, child)
        self.assertEqual(result.status, "incoming_is_child")
        self.assertEqual(result.versions, (self.base, child))

    def test_local_child_is_reported_in_canonical_order(self):
        child = MemoryVersion("note-1", "v2", "device-a", 2, "updated", parent_version_id="v1")
        result = reconcile_memory_versions(child, self.base)
        self.assertEqual(result.status, "local_is_child")
        self.assertEqual(result.versions, (self.base, child))

    def test_concurrent_edits_are_retained_and_conflict_id_is_order_independent(self):
        left = MemoryVersion("note-1", "v2-left", "device-a", 2, "left", parent_version_id="v1")
        right = MemoryVersion("note-1", "v2-right", "device-b", 2, "right", parent_version_id="v1")
        first = reconcile_memory_versions(left, right)
        second = reconcile_memory_versions(right, left)
        self.assertEqual(first.status, "conflict")
        self.assertEqual(first.versions, second.versions)
        self.assertEqual(first.conflict_id, second.conflict_id)
        self.assertEqual(len(first.versions), 2)

    def test_missing_ancestry_is_not_guessed_from_sequence(self):
        remote = MemoryVersion("note-1", "v9", "device-b", 9, "remote edit")
        result = reconcile_memory_versions(self.base, remote)
        self.assertEqual(result.status, "conflict")
        self.assertEqual(len(result.versions), 2)

    def test_different_memory_ids_are_rejected(self):
        other = MemoryVersion("note-2", "v1", "device-b", 1, "other")
        with self.assertRaises(MemoryConflictError):
            reconcile_memory_versions(self.base, other)

    def test_invalid_boolean_sequence_and_category_fail_closed(self):
        for kwargs in ({"sequence": True}, {"category": ["note"]}):
            values = dict(memory_id="note-1", version_id="v2", origin_id="device-b", sequence=2, text="bad")
            values.update(kwargs)
            with self.subTest(kwargs=kwargs), self.assertRaises(MemoryConflictError):
                version_fingerprint(MemoryVersion(**values))

    def test_self_parent_and_oversized_parent_are_rejected(self):
        for parent in ("v1", "x" * 201):
            version_id = "v1" if parent == "v1" else "v2"
            version = MemoryVersion("note-1", version_id, "device-a", 1, "text", parent_version_id=parent)
            with self.assertRaises(MemoryConflictError):
                version.validate()

    def test_fingerprint_changes_when_content_changes(self):
        changed = MemoryVersion("note-1", "v1", "device-a", 1, "changed")
        self.assertNotEqual(version_fingerprint(self.base), version_fingerprint(changed))


if __name__ == "__main__":
    unittest.main()
