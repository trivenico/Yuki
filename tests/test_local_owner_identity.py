"""Concurrency and filesystem tests for the local CLI owner identity."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import tempfile
import unittest

from core.local_owner_identity import load_or_create_local_owner_id


class LocalOwnerIdentityTests(unittest.TestCase):
    def test_concurrent_first_run_publishes_one_complete_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            with ThreadPoolExecutor(max_workers=24) as pool:
                identities = list(pool.map(
                    lambda _index: load_or_create_local_owner_id(directory),
                    range(96),
                ))
            self.assertEqual(len(set(identities)), 1)
            self.assertRegex(identities[0], r"^local-[A-Za-z0-9_-]{24,64}$")
            identity_file = Path(directory) / "local-owner-id"
            self.assertEqual(identity_file.read_text(encoding="ascii").strip(), identities[0])
            if os.name != "nt":
                self.assertEqual(identity_file.stat().st_mode & 0o777, 0o600)

    def test_existing_identity_is_stable(self):
        with tempfile.TemporaryDirectory() as directory:
            first = load_or_create_local_owner_id(directory)
            self.assertEqual(load_or_create_local_owner_id(directory), first)

    def test_invalid_existing_identity_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "local-owner-id"
            path.write_text("not-an-owner-id\\n", encoding="ascii")
            if os.name != "nt":
                path.chmod(0o600)
            with self.assertRaisesRegex(RuntimeError, "identity file is invalid"):
                load_or_create_local_owner_id(directory)


if __name__ == "__main__":
    unittest.main()
