"""Agent-side bounded Unix-socket client for the isolated inventory reader."""
from __future__ import annotations

import os
import secrets
import socket
import stat
import struct
import time
from pathlib import Path
from typing import Any

from core.host_runtime_inventory import RuntimeInventoryError
from core.host_runtime_inventory_worker_protocol import (
    MAX_FRAME_BYTES,
    decode_response,
    encode_request,
)

_HEADER = struct.Struct("!I")


def _read_exact(connection: socket.socket, length: int, deadline: float) -> bytes:
    chunks = bytearray()
    while len(chunks) < length:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("inventory reader request deadline expired.")
        connection.settimeout(remaining)
        chunk = connection.recv(length - len(chunks))
        if not chunk:
            raise RuntimeInventoryError("inventory reader closed an incomplete response.")
        chunks.extend(chunk)
    return bytes(chunks)


def _peer_uid(connection: socket.socket) -> int:
    if not hasattr(socket, "SO_PEERCRED"):
        raise RuntimeInventoryError("Linux Unix-socket peer credentials are unavailable.")
    raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    _pid, uid, _gid = struct.unpack("3i", raw)
    return uid


class UnixSocketInventoryWorkerClient:
    """Callable collector adapter; accepts only a configured reader UID."""

    def __init__(
        self, *, socket_path: str, expected_worker_uid: int,
        timeout_seconds: float = 5.0,
    ) -> None:
        if type(socket_path) is not str or not os.path.isabs(socket_path):
            raise ValueError("inventory reader socket path must be absolute.")
        if type(expected_worker_uid) is not int or expected_worker_uid < 0:
            raise ValueError("expected worker UID must be non-negative.")
        if (type(timeout_seconds) not in (int, float) or isinstance(timeout_seconds, bool)
                or not 0.1 <= timeout_seconds <= 30):
            raise ValueError("worker timeout must be between 0.1 and 30 seconds.")
        candidate = Path(socket_path)
        current = Path(candidate.anchor)
        for part in candidate.parts[1:-1]:
            current = current / part
            info = current.lstat()
            sticky_root = info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in {0, os.getuid(), expected_worker_uid}
                    or (info.st_mode & 0o022 and not sticky_root)):
                raise ValueError("inventory reader socket ancestry is untrusted.")
        endpoint = candidate.lstat()
        if (not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_uid != expected_worker_uid
                or endpoint.st_mode & 0o007 or candidate.is_symlink()):
            raise ValueError("inventory reader socket must be worker-owned and not world-accessible.")
        self.socket_path = socket_path
        self.expected_worker_uid = expected_worker_uid
        self.timeout_seconds = float(timeout_seconds)

    def __call__(
        self, task_id: str, worker_id: str, container_id: str,
        image_ref: str, spec_id: str,
    ) -> dict[str, dict[str, str]]:
        request_id = secrets.token_urlsafe(24)
        frame = encode_request(
            request_id=request_id, task_id=task_id, worker_id=worker_id,
            container_id=container_id, image_ref=image_ref, spec_id=spec_id,
        )
        deadline = time.monotonic() + self.timeout_seconds
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(self.timeout_seconds)
        try:
            connection.connect(self.socket_path)
            if _peer_uid(connection) != self.expected_worker_uid:
                raise RuntimeInventoryError("inventory reader peer UID is not authorized.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("inventory reader request deadline expired.")
            connection.settimeout(remaining)
            connection.sendall(frame)
            header = _read_exact(connection, _HEADER.size, deadline)
            length = _HEADER.unpack(header)[0]
            if not 2 <= length <= MAX_FRAME_BYTES:
                raise RuntimeInventoryError("inventory reader response frame length is invalid.")
            body = _read_exact(connection, length, deadline)
            return decode_response(header + body, expected_request_id=request_id)
        except RuntimeInventoryError:
            raise
        except (OSError, TimeoutError) as exc:
            raise RuntimeInventoryError("inventory reader request failed or exceeded its deadline.") from exc
        finally:
            connection.close()
