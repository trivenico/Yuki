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


    def test_concurrent_process_first_run_publishes_one_complete_identity(self):
        # The owner file is shared by independent CLI processes, not only
        # threads. Exercise the atomic hard-link publication race directly.
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as directory:
            script = (
                "from core.local_owner_identity import load_or_create_local_owner_id; "
                "import sys; "
                "print(load_or_create_local_owner_id(sys.argv[1]))"
            )
            processes = []
            try:
                for _ in range(12):
                    processes.append(subprocess.Popen(
                        [sys.executable, "-c", script, directory],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    ))
                results = [process.communicate(timeout=30) for process in processes]
            finally:
                # A timeout or startup failure must not leak child processes
                # into later tests or leave temporary directories in use.
                for process in processes:
                    if process.poll() is None:
                        process.kill()
                for process in processes:
                    process.communicate()
            for process, (stdout, stderr) in zip(processes, results):
                self.assertEqual(process.returncode, 0, msg=stderr)
                self.assertRegex(stdout.strip(), r"^local-[A-Za-z0-9_-]{24,64}$")
            identities = {stdout.strip() for stdout, _stderr in results}
            self.assertEqual(len(identities), 1)
            identity_file = Path(directory) / "local-owner-id"
            self.assertEqual(identity_file.read_text(encoding="ascii").strip(), identities.pop())
            if os.name != "nt":
                self.assertEqual(identity_file.stat().st_mode & 0o777, 0o600)


    def test_rejects_symlinked_owner_identity(self):
        if not hasattr(os, "O_NOFOLLOW"):
            self.skipTest("O_NOFOLLOW is unavailable on this platform")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "identity-target"
            target.write_text("local-" + "a" * 32 + "\n", encoding="ascii")
            identity = root / "local-owner-id"
            try:
                identity.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            with self.assertRaises(OSError):
                load_or_create_local_owner_id(root)

    def test_rejects_owner_identity_with_broad_posix_permissions(self):
        if os.name == "nt":
            self.skipTest("POSIX permission bits are not authoritative on Windows")
        with tempfile.TemporaryDirectory() as directory:
            identity = Path(directory) / "local-owner-id"
            identity.write_text("local-" + "b" * 32 + "\n", encoding="ascii")
            identity.chmod(0o644)
            with self.assertRaisesRegex(RuntimeError, "permissions are too broad"):
                load_or_create_local_owner_id(directory)


    def test_rejects_oversized_owner_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            identity = Path(directory) / "local-owner-id"
            identity.write_text("local-" + "c" * 32 + "\n" + ("x" * 300), encoding="ascii")
            if os.name != "nt":
                identity.chmod(0o600)
            with self.assertRaisesRegex(RuntimeError, "file is oversized"):
                load_or_create_local_owner_id(directory)


    def test_rejects_hard_linked_owner_identity(self):
        if os.name != "posix":
            self.skipTest("POSIX hard-link semantics only")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            identity = root / "local-owner-id"
            identity.write_text("local-" + "d" * 32 + "\\n", encoding="ascii")
            identity.chmod(0o600)
            os.link(identity, root / "identity-alias")
            with self.assertRaisesRegex(RuntimeError, "must not have hard links"):
                load_or_create_local_owner_id(root)

    def test_rejects_group_writable_owner_identity_directory(self):
        if os.name != "posix":
            self.skipTest("POSIX directory permission semantics only")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.chmod(0o770)
            with self.assertRaisesRegex(RuntimeError, "must not be group/world writable"):
                load_or_create_local_owner_id(root)

    def test_rejects_owner_identity_owned_by_another_user(self):
        if os.name != "posix":
            self.skipTest("POSIX ownership semantics only")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("core.local_owner_identity.os.getuid", return_value=root.stat().st_uid + 1):
                with self.assertRaisesRegex(RuntimeError, "parent must be owned"):
                    load_or_create_local_owner_id(root)

    def test_existing_identity_is_stable(self):
        with tempfile.TemporaryDirectory() as directory:
            first = load_or_create_local_owner_id(directory)
            self.assertEqual(load_or_create_local_owner_id(directory), first)

    def test_invalid_existing_identity_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "local-owner-id"
            path.write_text("not-an-owner-id\n", encoding="ascii")
            if os.name != "nt":
                path.chmod(0o600)
            with self.assertRaisesRegex(RuntimeError, "identity file is invalid"):
                load_or_create_local_owner_id(directory)


if __name__ == "__main__":
    unittest.main()
