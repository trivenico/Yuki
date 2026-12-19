import unittest

from companion.memory import MemoryConsentStore


class MemoryConsentErasureTests(unittest.TestCase):
    def test_delete_owner_removes_only_that_consent_record(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            store = MemoryConsentStore(Path(directory) / "memory-consent.json")
            store.set_enabled("owner-a", True)
            store.set_enabled("owner-b", True)
            self.assertTrue(store.delete_owner("owner-a"))
            self.assertFalse(store.is_enabled("owner-a"))
            self.assertTrue(store.is_enabled("owner-b"))
            self.assertFalse(store.delete_owner("owner-a"))


if __name__ == "__main__":
    unittest.main()
