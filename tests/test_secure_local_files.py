import os
import struct
import tempfile
import unittest
from pathlib import Path

from core.secure_local_files import (
    UnsafeLocalFileError,
    _is_invalid_windows_handle,
    read_bounded_regular_file,
)


class SecureLocalFilesTests(unittest.TestCase):
    def test_normalizes_ctypes_invalid_handle_sentinels(self):
        pointer_width_invalid = (1 << (8 * struct.calcsize("P"))) - 1
        self.assertTrue(_is_invalid_windows_handle(None, pointer_width_invalid))
        self.assertTrue(_is_invalid_windows_handle(-1, pointer_width_invalid))
        self.assertTrue(_is_invalid_windows_handle(pointer_width_invalid, pointer_width_invalid))
        self.assertFalse(_is_invalid_windows_handle(1234, pointer_width_invalid))

    def test_reads_regular_file_with_exact_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_bytes(b'{"enabled":false}')
            self.assertEqual(
                read_bounded_regular_file(path, max_bytes=64),
                b'{"enabled":false}',
            )

    def test_missing_file_is_only_accepted_when_requested(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.json"
            self.assertIsNone(
                read_bounded_regular_file(path, max_bytes=64, missing_ok=True)
            )
            with self.assertRaises(FileNotFoundError):
                read_bounded_regular_file(path, max_bytes=64)

    def test_rejects_oversized_file_before_unbounded_read(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "large.json"
            path.write_bytes(b"x" * 65)
            with self.assertRaises(UnsafeLocalFileError):
                read_bounded_regular_file(path, max_bytes=64)

    def test_rejects_final_component_symlink_on_posix(self):
        if os.name != "posix":
            self.skipTest("POSIX no-follow contract")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "real.json"
            target.write_bytes(b"{}")
            link = root / "linked.json"
            link.symlink_to(target)
            with self.assertRaises(UnsafeLocalFileError):
                read_bounded_regular_file(link, max_bytes=64)


    def test_rejects_final_component_symlink_or_reparse_point(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "real.json"
            target.write_bytes(b"{}")
            link = root / "linked.json"
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("creating a symlink requires platform support or privilege")
            with self.assertRaises(UnsafeLocalFileError):
                read_bounded_regular_file(link, max_bytes=64)

    def test_rejects_hard_linked_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "real.json"
            target.write_bytes(b"{}")
            alias = root / "alias.json"
            try:
                os.link(target, alias)
            except (OSError, NotImplementedError):
                self.skipTest("hard links unavailable")
            with self.assertRaises(UnsafeLocalFileError):
                read_bounded_regular_file(target, max_bytes=64)

    def test_rejects_non_regular_file_on_posix(self):
        if os.name != "posix" or not hasattr(os, "mkfifo"):
            self.skipTest("FIFO test requires POSIX")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pipe"
            os.mkfifo(path)
            with self.assertRaises(UnsafeLocalFileError):
                read_bounded_regular_file(path, max_bytes=64)


if __name__ == "__main__":
    unittest.main()
