"""Concurrency and filesystem security tests for local owner identity."""
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.local_owner_identity import load_or_create_local_owner_id


def _load_owner_identity_in_child(root):
    return load_or_create_local_owner_id(root)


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
            identity = Path(directory) / "local-owner-id"
            self.assertEqual(identity.read_text(encoding="ascii").strip(), identities[0])
            if os.name == "posix":
                self.assertEqual(identity.stat().st_mode & 0o777, 0o600)
                self.assertEqual((Path(directory) / ".local-owner-id.lock").stat().st_mode & 0o777, 0o600)
            self.assertEqual(Path(directory).stat().st_mode & 0o777, 0o700)

    def test_concurrent_process_first_run_publishes_one_complete_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            with ProcessPoolExecutor(max_workers=4) as pool:
                identities = list(pool.map(_load_owner_identity_in_child, [directory] * 12))
            self.assertEqual(len(set(identities)), 1)
            self.assertRegex(identities[0], r"^local-[A-Za-z0-9_-]{24,64}$")
            self.assertEqual(
                (Path(directory) / "local-owner-id").read_text(encoding="ascii").strip(),
                identities[0],
            )
            if os.name == "nt":
                self.assertEqual(
                    (Path(directory) / ".local-owner-id.lock").read_bytes(),
                    bytes([0]),
                )

    def test_existing_identity_is_stable(self):
        with tempfile.TemporaryDirectory() as directory:
            first = load_or_create_local_owner_id(directory)
            self.assertEqual(load_or_create_local_owner_id(directory), first)

    def test_invalid_existing_identity_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "local-owner-id"
            path.write_text("not-an-owner-id\n", encoding="ascii")
            if os.name == "posix":
                path.chmod(0o600)
            with self.assertRaisesRegex(RuntimeError, "identity file is invalid"):
                load_or_create_local_owner_id(directory)

    def test_rejects_oversized_owner_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "local-owner-id"
            path.write_text("local-" + "a" * 32 + "\n" + "x" * 300, encoding="ascii")
            if os.name == "posix":
                path.chmod(0o600)
            with self.assertRaisesRegex(RuntimeError, "file is oversized"):
                load_or_create_local_owner_id(directory)

    def test_rejects_symlinked_owner_identity(self):
        if not hasattr(os, "O_NOFOLLOW"):
            self.skipTest("O_NOFOLLOW is unavailable")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "target"
            target.write_text("local-" + "a" * 32 + "\n", encoding="ascii")
            if os.name == "posix":
                target.chmod(0o600)
            link = root / "local-owner-id"
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            with self.assertRaises(OSError):
                load_or_create_local_owner_id(root)

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_rejects_broad_file_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "local-owner-id"
            path.write_text("local-" + "b" * 32 + "\n", encoding="ascii")
            path.chmod(0o644)
            with self.assertRaisesRegex(RuntimeError, "permissions are too broad"):
                load_or_create_local_owner_id(directory)

    @unittest.skipUnless(os.name == "posix", "POSIX hard-link semantics only")
    def test_rejects_hard_linked_owner_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            identity = root / "local-owner-id"
            identity.write_text("local-" + "c" * 32 + "\n", encoding="ascii")
            identity.chmod(0o600)
            os.link(identity, root / "identity-alias")
            with self.assertRaisesRegex(RuntimeError, "must not have hard links"):
                load_or_create_local_owner_id(root)

    @unittest.skipUnless(os.name == "posix", "POSIX directory permissions only")
    def test_rejects_group_or_world_writable_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.chmod(0o770)
            with self.assertRaisesRegex(RuntimeError, "must not be group/world writable"):
                load_or_create_local_owner_id(root)

    @unittest.skipUnless(os.name == "posix", "POSIX ownership semantics only")
    def test_rejects_parent_owned_by_another_user(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("core.local_owner_identity.os.getuid", return_value=root.stat().st_uid + 1):
                with self.assertRaisesRegex(RuntimeError, "parent must be owned"):
                    load_or_create_local_owner_id(root)


if __name__ == "__main__":
    unittest.main()
