import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from knowledge.posix_source_reader import PosixSecureSourceReader, SecureSourceReadError

AVAILABLE = os.name == "posix" and hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd


@unittest.skipUnless(AVAILABLE, "POSIX descriptor-relative open is unavailable")
class PosixSecureSourceReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "workspace"
        self.root.mkdir()
        (self.root / "docs").mkdir()
        (self.root / "docs" / "guide.md").write_bytes(b"hello knowledge\n")
        self.calls = []

    def reader(self, authorize=None, max_bytes=1024):
        def allow(path, identity, phase):
            self.calls.append((path, identity, phase))
            return True
        return PosixSecureSourceReader(self.root, authorize=authorize or allow,
                                      trusted_mount_topology=True, max_bytes=max_bytes)

    def test_returns_exact_bytes_identity_and_digest(self):
        with self.reader() as reader:
            result = reader.read("docs/guide.md")
        self.assertEqual(result.content, b"hello knowledge\n")
        self.assertEqual(result.byte_count, len(result.content))
        self.assertEqual(result.sha256, hashlib.sha256(result.content).hexdigest())
        self.assertEqual(result.relative_path, "docs/guide.md")
        self.assertEqual([call[2] for call in self.calls], ["before_read", "after_read"])
        self.assertEqual(self.calls[0][1], self.calls[1][1])

    def test_denial_before_read_stops_operation(self):
        with self.reader(lambda *_: False) as reader:
            with self.assertRaises(SecureSourceReadError):
                reader.read("docs/guide.md")

    def test_second_authorization_denial_discards_read(self):
        count = 0
        def authorize(*_):
            nonlocal count
            count += 1
            return count == 1
        with self.reader(authorize) as reader:
            with self.assertRaises(SecureSourceReadError):
                reader.read("docs/guide.md")
        self.assertEqual(count, 2)

    def test_authorization_exception_fails_closed(self):
        def unavailable(*_):
            raise RuntimeError("policy store offline")
        with self.reader(unavailable) as reader:
            with self.assertRaises(SecureSourceReadError):
                reader.read("docs/guide.md")

    def test_rejects_traversal_absolute_and_backslash_paths(self):
        with self.reader() as reader:
            for path in ("../outside", "/etc/passwd", "docs/../guide", "docs/./guide.md",
                         "docs//guide.md", "docs/", "./docs/guide.md", "docs\\\\guide.md"):
                with self.subTest(path=path), self.assertRaises(SecureSourceReadError):
                    reader.read(path)

    def test_rejects_symlinked_file_and_directory(self):
        outside = Path(self.temp.name) / "outside"
        outside.write_text("secret")
        (self.root / "link.md").symlink_to(outside)
        (self.root / "linked-dir").symlink_to(outside.parent, target_is_directory=True)
        with self.reader() as reader:
            with self.assertRaises(SecureSourceReadError):
                reader.read("link.md")
            with self.assertRaises(SecureSourceReadError):
                reader.read("linked-dir/outside")

    def test_rejects_hard_link(self):
        os.link(self.root / "docs" / "guide.md", self.root / "hardlink.md")
        with self.reader() as reader:
            with self.assertRaises(SecureSourceReadError):
                reader.read("hardlink.md")

    def test_enforces_actual_byte_limit(self):
        with self.reader(max_bytes=4) as reader:
            with self.assertRaises(SecureSourceReadError):
                reader.read("docs/guide.md")

    def test_rejects_directory_and_missing_file(self):
        (self.root / "folder").mkdir()
        with self.reader() as reader:
            with self.assertRaises(SecureSourceReadError):
                reader.read("folder")
            with self.assertRaises(SecureSourceReadError):
                reader.read("missing.md")

    def test_rejects_non_directory_workspace_root(self):
        root_file = Path(self.temp.name) / "not-a-directory"
        root_file.write_text("not a directory")
        with self.assertRaises(SecureSourceReadError):
            PosixSecureSourceReader(root_file, authorize=lambda *_: True,
                                    trusted_mount_topology=True)

    def test_requires_explicit_trusted_mount_topology(self):
        with self.assertRaises(SecureSourceReadError):
            PosixSecureSourceReader(self.root, authorize=lambda *_: True,
                                    trusted_mount_topology=False)

    def test_closed_reader_rejects_future_reads(self):
        reader = self.reader()
        reader.close()
        with self.assertRaises(SecureSourceReadError):
            reader.read("docs/guide.md")


if __name__ == "__main__":
    unittest.main()
