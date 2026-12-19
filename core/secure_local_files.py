"""Bounded reads of private local data files without following final links.

This helper protects the opened file identity and rejects final-component
symlinks/reparse points. Callers must still provision private parent
directories and protect their directory topology; this is not a general
race-free directory traversal primitive.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path


class UnsafeLocalFileError(OSError):
    """A local data file did not satisfy the regular-file contract."""


class LocalFileTooLargeError(UnsafeLocalFileError):
    """A local data file exceeded its caller-supplied byte limit."""


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _is_invalid_windows_handle(handle, invalid_handle: int) -> bool:
    """Normalize ctypes representations of Win32 INVALID_HANDLE_VALUE."""
    return handle is None or handle == invalid_handle or handle == -1


def _read_descriptor(descriptor: int, path: Path, max_bytes: int) -> bytes:
    before_stat = os.fstat(descriptor)
    if not stat.S_ISREG(before_stat.st_mode) or before_stat.st_nlink != 1:
        raise UnsafeLocalFileError("local_data_file_must_be_regular_single_link")
    if before_stat.st_size > max_bytes:
        raise LocalFileTooLargeError("local_data_file_exceeds_size_limit")

    chunks = []
    remaining = max_bytes + 1
    while remaining:
        chunk = os.read(descriptor, min(65536, remaining))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    payload = b"".join(chunks)
    if len(payload) > max_bytes:
        raise LocalFileTooLargeError("local_data_file_exceeds_size_limit")

    after_stat = os.fstat(descriptor)
    if (
        not stat.S_ISREG(after_stat.st_mode)
        or after_stat.st_nlink != 1
        or _identity(before_stat) != _identity(after_stat)
        or len(payload) != after_stat.st_size
    ):
        raise UnsafeLocalFileError("local_data_file_changed_during_read")
    return payload


def read_bounded_regular_file(
    path: str | Path, *, max_bytes: int, missing_ok: bool = False
) -> bytes | None:
    """Read a regular single-link file through a pinned, no-follow file handle.

    Missing files return None only when missing_ok is true. The final path
    component is opened without following POSIX symlinks or Windows reparse
    points. Unsupported platforms fail closed.
    """
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
        raise ValueError("max_bytes_must_be_positive_integer")
    target = Path(path).expanduser().absolute()

    if os.name == "posix":
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_NONBLOCK", 0)
        try:
            descriptor = os.open(target, flags)
        except FileNotFoundError:
            if missing_ok:
                return None
            raise
        except OSError as exc:
            raise UnsafeLocalFileError("local_data_file_could_not_be_opened_safely") from exc
        try:
            return _read_descriptor(descriptor, target, max_bytes)
        finally:
            os.close(descriptor)

    if os.name == "nt":
        import ctypes
        import msvcrt
        from ctypes import wintypes

        GENERIC_READ = 0x80000000
        # Deny concurrent write/delete opens while this handle is pinned.
        # If another process already holds an incompatible handle, fail closed.
        FILE_SHARE_READ = 0x00000001
        OPEN_EXISTING = 3
        FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
        FILE_FLAG_SEQUENTIAL_SCAN = 0x08000000
        FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
        FILE_ATTRIBUTE_TAG_INFO_CLASS = 9

        class FILE_ATTRIBUTE_TAG_INFO(ctypes.Structure):
            _fields_ = [
                ("FileAttributes", wintypes.DWORD),
                ("ReparseTag", wintypes.DWORD),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        create_file.restype = wintypes.HANDLE
        get_info = kernel32.GetFileInformationByHandleEx
        get_info.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
        ]
        get_info.restype = wintypes.BOOL
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL

        handle = create_file(
            str(target), GENERIC_READ,
            FILE_SHARE_READ,
            None, OPEN_EXISTING,
            FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_SEQUENTIAL_SCAN,
            None,
        )
        invalid_handle = ctypes.c_void_p(-1).value
        # ctypes HANDLE restypes may surface INVALID_HANDLE_VALUE as either
        # the unsigned pointer-width value or signed -1 across Python builds.
        if _is_invalid_windows_handle(handle, invalid_handle):
            error = ctypes.get_last_error()
            # CreateFileW distinguishes a missing leaf (2) from a missing
            # parent component (3). Both represent absence for optional
            # stores; access-denied and all other failures remain unsafe.
            if error in {2, 3}:
                if missing_ok:
                    return None
                raise FileNotFoundError(error, "local_data_file_not_found", str(target))
            raise UnsafeLocalFileError("local_data_file_could_not_be_opened_safely")

        descriptor = None
        try:
            tag_info = FILE_ATTRIBUTE_TAG_INFO()
            if not get_info(
                handle, FILE_ATTRIBUTE_TAG_INFO_CLASS,
                ctypes.byref(tag_info), ctypes.sizeof(tag_info),
            ):
                raise UnsafeLocalFileError("local_data_file_attributes_unavailable")
            if tag_info.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT:
                raise UnsafeLocalFileError("local_data_file_reparse_point_rejected")
            descriptor = msvcrt.open_osfhandle(
                int(handle), os.O_RDONLY | getattr(os, "O_BINARY", 0)
            )
            handle = invalid_handle  # ownership transferred to the CRT descriptor
            return _read_descriptor(descriptor, target, max_bytes)
        finally:
            if descriptor is not None:
                os.close(descriptor)
            if handle != invalid_handle:
                close_handle(handle)

    raise UnsafeLocalFileError("safe_local_file_reads_unsupported_on_this_platform")
