"""Reader-side Unix-socket service for isolated host inventory collection.

The service has no signing-key interface. It accepts one fixed identity request
from the configured agent UID and returns only bounded inventory data.
"""
from __future__ import annotations

import errno
import os
import socket
import stat
import struct
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from core.host_runtime_inventory import RuntimeInventoryError
from core.host_runtime_inventory_worker_protocol import (
    MAX_FRAME_BYTES, decode_frame, encode_request, encode_response,
)

_HEADER = struct.Struct("!I")


def _read_exact(connection: socket.socket, length: int, deadline: float) -> bytes:
    data = bytearray()
    while len(data) < length:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("inventory agent request deadline expired.")
        connection.settimeout(remaining)
        part = connection.recv(length - len(data))
        if not part:
            raise RuntimeInventoryError("inventory agent closed an incomplete request.")
        data.extend(part)
    return bytes(data)


def _peer_uid(connection: socket.socket) -> int:
    if not hasattr(socket, "SO_PEERCRED"):
        raise RuntimeInventoryError("Linux Unix-socket peer credentials are unavailable.")
    raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    _pid, uid, _gid = struct.unpack("3i", raw)
    return uid


class InventoryReaderUnixService:
    """Single-request-at-a-time reader endpoint with strict peer authorization."""

    def __init__(
        self, *, collector: Callable[[str, str, str, str, str], Mapping[str, Mapping[str, str]]],
        socket_path: str, service_uid: int, socket_gid: int,
        expected_agent_uid: int, socket_mode: int = 0o660,
        timeout_seconds: float = 5.0, backlog: int = 8,
    ) -> None:
        if not callable(collector):
            raise TypeError("trusted inventory reader collector must be callable.")
        if type(socket_path) is not str or not os.path.isabs(socket_path):
            raise ValueError("reader socket path must be absolute.")
        for name, value in (("service_uid", service_uid), ("socket_gid", socket_gid),
                            ("expected_agent_uid", expected_agent_uid)):
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer.")
        if type(socket_mode) is not int or socket_mode not in (0o600, 0o660):
            raise ValueError("reader socket mode must be 0600 or 0660.")
        if (type(timeout_seconds) not in (int, float) or isinstance(timeout_seconds, bool)
                or not 0.1 <= timeout_seconds <= 30):
            raise ValueError("reader request timeout must be between 0.1 and 30 seconds.")
        if type(backlog) is not int or not 1 <= backlog <= 32:
            raise ValueError("reader socket backlog must be between 1 and 32.")
        self.collector = collector
        self.socket_path = socket_path
        self.service_uid = service_uid
        self.socket_gid = socket_gid
        self.expected_agent_uid = expected_agent_uid
        self.socket_mode = socket_mode
        self.timeout_seconds = float(timeout_seconds)
        self.backlog = backlog
        self._listener: socket.socket | None = None
        self._socket_identity: tuple[int, int] | None = None
        self._stop = threading.Event()
        self._active_lock = threading.Lock()
        self._active: socket.socket | None = None

    def _validate_parent(self) -> None:
        parent = Path(self.socket_path).parent
        for component in reversed((parent, *parent.parents)):
            info = component.lstat()
            sticky_root = info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in {0, self.service_uid}
                    or (info.st_mode & 0o022 and not sticky_root)):
                raise RuntimeInventoryError("reader socket ancestry contains an untrusted directory.")
        info = parent.lstat()
        if info.st_uid != self.service_uid or info.st_mode & 0o027:
            raise RuntimeInventoryError("reader socket directory must be service-owned and private.")

    def start(self) -> None:
        if self._listener is not None:
            raise RuntimeError("inventory reader service is already started.")
        if os.geteuid() != self.service_uid:
            raise RuntimeInventoryError("inventory reader process UID does not match configured service UID.")
        self._validate_parent()
        try:
            existing = os.stat(self.socket_path, follow_symlinks=False)
        except FileNotFoundError:
            existing = None
        if existing is not None:
            if not stat.S_ISSOCK(existing.st_mode) or existing.st_uid != self.service_uid:
                raise RuntimeInventoryError("refusing to replace an unowned reader socket endpoint.")
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            probe.settimeout(0.2)
            try:
                probe.connect(self.socket_path)
            except OSError as exc:
                if exc.errno != errno.ECONNREFUSED:
                    raise RuntimeInventoryError("existing reader socket may still be active.") from exc
            else:
                raise RuntimeInventoryError("reader socket is already accepting connections.")
            finally:
                probe.close()
            current = os.stat(self.socket_path, follow_symlinks=False)
            if (current.st_dev, current.st_ino) != (existing.st_dev, existing.st_ino):
                raise RuntimeInventoryError("reader socket changed during stale cleanup.")
            os.unlink(self.socket_path)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(self.socket_path)
            # A service already running under the configured UID/GID must not
            # need CAP_CHOWN merely to restate ownership it already has.
            endpoint = os.stat(self.socket_path, follow_symlinks=False)
            if endpoint.st_uid != self.service_uid or endpoint.st_gid != self.socket_gid:
                os.chown(self.socket_path, self.service_uid, self.socket_gid, follow_symlinks=False)
            os.chmod(self.socket_path, self.socket_mode, follow_symlinks=False)
            endpoint = os.stat(self.socket_path, follow_symlinks=False)
            if (not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_uid != self.service_uid
                    or endpoint.st_gid != self.socket_gid
                    or stat.S_IMODE(endpoint.st_mode) != self.socket_mode):
                raise RuntimeInventoryError("reader socket ownership or mode could not be established.")
            self._socket_identity = (endpoint.st_dev, endpoint.st_ino)
            listener.listen(self.backlog)
            listener.settimeout(0.5)
            self._listener = listener
            self._stop.clear()
        except Exception:
            listener.close()
            self._unlink_owned_socket()
            raise

    def _handle(self, connection: socket.socket) -> None:
        deadline = time.monotonic() + self.timeout_seconds
        if _peer_uid(connection) != self.expected_agent_uid:
            raise RuntimeInventoryError("inventory agent peer UID is not authorized.")
        header = _read_exact(connection, _HEADER.size, deadline)
        length = _HEADER.unpack(header)[0]
        if not 2 <= length <= MAX_FRAME_BYTES:
            raise RuntimeInventoryError("inventory agent request frame length is invalid.")
        frame = header + _read_exact(connection, length, deadline)
        request = decode_frame(frame)
        if set(request) != {"operation", "request_id", "task_id", "worker_id",
                            "container_id", "image_ref", "spec_id"}:
            raise RuntimeInventoryError("inventory agent request schema is invalid.")
        canonical = encode_request(
            request_id=request["request_id"], task_id=request["task_id"],
            worker_id=request["worker_id"], container_id=request["container_id"],
            image_ref=request["image_ref"], spec_id=request["spec_id"],
        )
        if canonical != frame:
            raise RuntimeInventoryError("inventory agent request is not canonical.")
        result = self.collector(
            request["task_id"], request["worker_id"], request["container_id"],
            request["image_ref"], request["spec_id"],
        )
        if not isinstance(result, Mapping) or set(result) != {
            "runtime_versions", "installed_dependencies",
        }:
            raise RuntimeInventoryError("trusted reader collector returned an invalid inventory.")
        response = encode_response(
            request_id=request["request_id"],
            runtime_versions=result["runtime_versions"],
            installed_dependencies=result["installed_dependencies"],
        )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("inventory reader response deadline expired.")
        connection.settimeout(remaining)
        connection.sendall(response)

    def serve_forever(self) -> None:
        if self._listener is None:
            raise RuntimeError("inventory reader service must be started before serving.")
        while not self._stop.is_set():
            try:
                connection, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    break
                raise
            connection.settimeout(self.timeout_seconds)
            with self._active_lock:
                if self._stop.is_set():
                    connection.close()
                    break
                self._active = connection
            try:
                self._handle(connection)
            except Exception:
                # Malformed, unauthorized, timed-out or failed requests close
                # without disclosing collector internals or partial inventory.
                pass
            finally:
                with self._active_lock:
                    if self._active is connection:
                        self._active = None
                connection.close()

    def _unlink_owned_socket(self) -> None:
        identity = self._socket_identity
        if identity is None:
            return
        try:
            current = os.stat(self.socket_path, follow_symlinks=False)
            if (stat.S_ISSOCK(current.st_mode)
                    and (current.st_dev, current.st_ino) == identity
                    and current.st_uid == self.service_uid):
                os.unlink(self.socket_path)
        except FileNotFoundError:
            pass
        finally:
            self._socket_identity = None

    def close(self) -> None:
        self._stop.set()
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.close()
        with self._active_lock:
            active, self._active = self._active, None
        if active is not None:
            try:
                active.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            active.close()
        self._unlink_owned_socket()
