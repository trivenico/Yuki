"""Authenticated Unix-domain IPC for host runtime inventory.

The client is callable by AuthenticatedRuntimeInventoryProvider. The agent
handler is intended to be hosted by an operator-managed service bound to one
Unix socket. Neither side accepts commands, paths, URLs, or task-controlled
code. HMAC response verification remains in the inventory provider.
"""
from __future__ import annotations

import json
import os
import queue
import signal
import secrets
import socket
import stat
import struct
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from core.host_runtime_inventory import RuntimeInventoryError
from core.authenticated_runtime_inventory import sign_runtime_inventory_envelope

_MAX_MESSAGE_BYTES = 32_768
_HEADER = struct.Struct("!I")
_REQUEST_FIELDS = {"operation", "task_id", "worker_id", "container_id", "image_ref", "spec_id"}
_RESPONSE_FIELDS = {
    "source_id", "task_id", "worker_id", "container_id", "image_ref", "spec_id",
    "issued_at", "expires_at", "nonce", "runtime_versions",
    "installed_dependencies", "signature",
}


def load_private_hmac_key(path: str, *, expected_uid: int | None = None) -> bytes:
    """Load a private key through a validated directory chain and pinned FD."""
    if type(path) is not str or not os.path.isabs(path):
        raise ValueError("HMAC key path must be an absolute operator-configured path.")
    if expected_uid is not None and (type(expected_uid) is not int or expected_uid < 0):
        raise ValueError("expected_uid must be a non-negative integer.")
    candidate = Path(path)
    if any(part in {".", ".."} for part in candidate.parts):
        raise ValueError("HMAC key path must not contain dot components.")
    current = Path(candidate.anchor)
    for part in candidate.parts[1:-1]:
        current = current / part
        try:
            info = current.lstat()
        except OSError as exc:
            raise ValueError("HMAC key parent directory is missing or unreadable.") from exc
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in {0, expected_uid if expected_uid is not None else os.getuid()}:
            raise ValueError("HMAC key parent chain contains an untrusted directory.")
        if info.st_mode & 0o022 and not (info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)):
            raise ValueError("HMAC key parent chain contains a writable directory.")
    try:
        before = candidate.lstat()
    except OSError as exc:
        raise ValueError("HMAC key file is missing or unreadable.") from exc
    if not stat.S_ISREG(before.st_mode) or before.st_mode & 0o077 or before.st_nlink != 1:
        raise ValueError("HMAC key must be a private, single-link regular file.")
    if expected_uid is not None and before.st_uid != expected_uid:
        raise ValueError("HMAC key file owner does not match the configured service UID.")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                or opened.st_mode & 0o077 or opened.st_size < 32 or opened.st_size > 4096):
            raise ValueError("HMAC key file changed or has unsafe metadata while opening.")
        if expected_uid is not None and opened.st_uid != expected_uid:
            raise ValueError("opened HMAC key owner does not match the configured service UID.")
        chunks = bytearray()
        while len(chunks) <= 4096:
            chunk = os.read(fd, min(1024, 4097 - len(chunks)))
            if not chunk:
                break
            chunks.extend(chunk)
        key = bytes(chunks).rstrip(bytes((13, 10)))
    finally:
        os.close(fd)
    if len(key) < 32 or len(key) > 4096:
        raise ValueError("HMAC key must contain between 32 and 4096 bytes.")
    return key

def _encode_message(value: Mapping[str, Any]) -> bytes:
    try:
        body = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise RuntimeInventoryError("host-agent IPC message is not canonical JSON.") from exc
    if not body or len(body) > _MAX_MESSAGE_BYTES:
        raise RuntimeInventoryError("host-agent IPC message exceeds its byte ceiling.")
    return _HEADER.pack(len(body)) + body


def _read_exact(sock: socket.socket, length: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < length:
        chunk = sock.recv(length - len(chunks))
        if not chunk:
            raise RuntimeInventoryError("host-agent IPC peer closed an incomplete message.")
        chunks.extend(chunk)
    return bytes(chunks)


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON object key")
        value[key] = item
    return value


def _receive_message(sock: socket.socket) -> dict[str, Any]:
    length = _HEADER.unpack(_read_exact(sock, _HEADER.size))[0]
    if length < 2 or length > _MAX_MESSAGE_BYTES:
        raise RuntimeInventoryError("host-agent IPC frame length is invalid.")
    try:
        value = json.loads(
            _read_exact(sock, length).decode("ascii"),
            object_pairs_hook=_reject_duplicate_json_keys,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise RuntimeInventoryError("host-agent IPC frame is invalid JSON.") from exc
    if not isinstance(value, dict):
        raise RuntimeInventoryError("host-agent IPC message must be an object.")
    return value


def _peer_uid(sock: socket.socket) -> int:
    if not hasattr(socket, "SO_PEERCRED"):
        raise RuntimeInventoryError("Unix peer credentials are unavailable on this platform.")
    credentials = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    _pid, uid, _gid = struct.unpack("3i", credentials)
    return uid


class UnixSocketRuntimeInventoryProbe:
    """Fixed-endpoint callable that authenticates the local agent's peer UID."""

    def __init__(
        self, *, socket_path: str, expected_agent_uid: int,
        timeout_seconds: float = 2.0,
    ) -> None:
        if type(socket_path) is not str or not os.path.isabs(socket_path):
            raise ValueError("host-agent socket path must be absolute.")
        if type(expected_agent_uid) is not int or expected_agent_uid < 0:
            raise ValueError("expected_agent_uid must be a non-negative integer.")
        if type(timeout_seconds) not in (int, float) or isinstance(timeout_seconds, bool) or not 0.1 <= timeout_seconds <= 10:
            raise ValueError("timeout_seconds must be between 0.1 and 10.")
        try:
            endpoint = os.stat(socket_path, follow_symlinks=False)
        except OSError as exc:
            raise ValueError("host-agent socket must exist.") from exc
        allowed_gids = set(os.getgroups()) | {os.getegid()}
        group_writable = bool(endpoint.st_mode & 0o020)
        if (not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_uid != expected_agent_uid
                or endpoint.st_mode & 0o002 or (group_writable and endpoint.st_gid not in allowed_gids)
                or os.path.islink(socket_path)):
            raise ValueError("host-agent socket must be owned by the configured agent UID and writable only by an authorized local group.")
        self.socket_path = socket_path
        self.expected_agent_uid = expected_agent_uid
        self.timeout_seconds = float(timeout_seconds)

    def __call__(self, task_id: str, worker_id: str, container_id: str, image_ref: str, spec_id: str) -> Mapping[str, Any]:
        values = (task_id, worker_id, container_id, image_ref, spec_id)
        if any(type(value) is not str or not value or len(value) > 512 for value in values):
            raise RuntimeInventoryError("host-agent IPC execution identity is invalid.")
        request = {
            "operation": "runtime_inventory.v1",
            "task_id": task_id, "worker_id": worker_id,
            "container_id": container_id, "image_ref": image_ref, "spec_id": spec_id,
        }
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(self.timeout_seconds)
        try:
            client.connect(self.socket_path)
            if _peer_uid(client) != self.expected_agent_uid:
                raise RuntimeInventoryError("host-agent IPC peer UID does not match the configured agent.")
            client.sendall(_encode_message(request))
            response = _receive_message(client)
        except (OSError, TimeoutError) as exc:
            raise RuntimeInventoryError("authenticated host-agent IPC request failed.") from exc
        finally:
            client.close()
        if set(response) != _RESPONSE_FIELDS:
            raise RuntimeInventoryError("host-agent IPC response has an invalid schema.")
        return response


class HostRuntimeInventoryAgent:
    """Validate fixed inventory requests and return a signed bounded envelope.

    inventory_collector must query trusted host/image metadata only. It receives
    identity fields, never a command or filesystem path from the task.
    """

    def __init__(
        self, *, source_id: str, hmac_key: bytes,
        inventory_collector: Callable[[str, str, str, str, str], Mapping[str, Mapping[str, str]]],
        expected_client_uid: int, clock: Callable[[], float] = time.time,
        validity_seconds: int = 30,
        collector_timeout_seconds: float = 5.0,
        max_concurrent_collectors: int = 1,
    ) -> None:
        if type(hmac_key) is not bytes or len(hmac_key) < 32:
            raise ValueError("host-agent HMAC key must contain at least 256 bits.")
        if type(source_id) is not str or not source_id or len(source_id) > 128:
            raise ValueError("host-agent source ID is invalid.")
        if not callable(inventory_collector) or not callable(clock):
            raise TypeError("trusted inventory collector and clock are required.")
        if type(expected_client_uid) is not int or expected_client_uid < 0:
            raise ValueError("expected_client_uid must be a non-negative integer.")
        if type(validity_seconds) is not int or not 1 <= validity_seconds <= 60:
            raise ValueError("validity_seconds must be between 1 and 60.")
        if (type(collector_timeout_seconds) not in (int, float)
                or isinstance(collector_timeout_seconds, bool)
                or not 0.1 <= collector_timeout_seconds <= 30):
            raise ValueError("collector_timeout_seconds must be between 0.1 and 30.")
        if type(max_concurrent_collectors) is not int or not 1 <= max_concurrent_collectors <= 8:
            raise ValueError("max_concurrent_collectors must be between 1 and 8.")
        self.source_id = source_id
        self._key = bytes(hmac_key)
        self._collector = inventory_collector
        self.expected_client_uid = expected_client_uid
        self._clock = clock
        self.validity_seconds = validity_seconds
        self.collector_timeout_seconds = float(collector_timeout_seconds)
        self._collector_slots = threading.BoundedSemaphore(max_concurrent_collectors)
        self._lifecycle_lock = threading.Lock()
        self._closed = False

    def resume(self) -> None:
        """Allow requests after the owning service has successfully started."""
        with self._lifecycle_lock:
            self._closed = False

    def stop(self) -> None:
        """Fence outstanding requests before the service closes client sockets."""
        with self._lifecycle_lock:
            self._closed = True

    def _collect_inventory(self, task_id: str, worker_id: str, container_id: str,
                           image_ref: str, spec_id: str) -> Mapping[str, Any]:
        """Run trusted collection in a bounded daemon thread with a hard response deadline.

        Python cannot safely kill a stuck thread. A timed-out collector therefore
        retains its slot until it exits; repeated hangs exhaust the fixed capacity
        and subsequent requests fail closed instead of spawning unbounded work.
        A late result is discarded and can never be signed or sent to the client.
        """
        if not self._collector_slots.acquire(blocking=False):
            raise RuntimeInventoryError("host inventory collector capacity is exhausted.")
        result_queue: queue.Queue[tuple[bool, object]] = queue.Queue(maxsize=1)
        def run_collector() -> None:
            try:
                result_queue.put((True, self._collector(task_id, worker_id, container_id, image_ref, spec_id)))
            except Exception as exc:
                result_queue.put((False, exc))
            finally:
                self._collector_slots.release()
        thread = threading.Thread(target=run_collector, name="yuki-host-inventory-collector", daemon=True)
        try:
            thread.start()
        except Exception:
            self._collector_slots.release()
            raise
        try:
            succeeded, value = result_queue.get(timeout=self.collector_timeout_seconds)
        except queue.Empty as exc:
            raise RuntimeInventoryError("host inventory collector exceeded its execution deadline.") from exc
        if not succeeded:
            raise RuntimeInventoryError("trusted host inventory collection failed.") from value
        return value

    def handle_connection(self, connection: socket.socket) -> None:
        """Handle one accepted connection; the service owns bind/listen lifecycle."""
        connection.settimeout(2.0)
        if _peer_uid(connection) != self.expected_client_uid:
            raise RuntimeInventoryError("host-agent IPC client UID is not authorized.")
        request = _receive_message(connection)
        if set(request) != _REQUEST_FIELDS or request.get("operation") != "runtime_inventory.v1":
            raise RuntimeInventoryError("host-agent IPC request schema or operation is invalid.")
        task_id, worker_id, container_id, image_ref, spec_id = (
            request[key] for key in ("task_id", "worker_id", "container_id", "image_ref", "spec_id")
        )
        if any(type(value) is not str or not value or len(value) > 512 for value in (task_id, worker_id, container_id, image_ref, spec_id)):
            raise RuntimeInventoryError("host-agent IPC request identity is invalid.")
        inventory = self._collect_inventory(task_id, worker_id, container_id, image_ref, spec_id)
        if not isinstance(inventory, Mapping) or set(inventory) != {"runtime_versions", "installed_dependencies"}:
            raise RuntimeInventoryError("host inventory collector returned an invalid schema.")
        # Serialize the final lifecycle check and signing operation with stop().
        # If shutdown wins this lock, no result is signed after the shutdown fence.
        with self._lifecycle_lock:
            if self._closed:
                raise RuntimeInventoryError("host-agent is shutting down; inventory result discarded.")
            issued_at = self._clock()
            if type(issued_at) not in (int, float) or isinstance(issued_at, bool) or issued_at <= 0:
                raise RuntimeInventoryError("host-agent clock is invalid.")
            unsigned = {
                "source_id": self.source_id, "task_id": task_id, "worker_id": worker_id,
                "container_id": container_id, "image_ref": image_ref, "spec_id": spec_id,
                "issued_at": int(issued_at), "expires_at": int(issued_at) + self.validity_seconds,
                "nonce": secrets.token_urlsafe(24),
                "runtime_versions": inventory["runtime_versions"],
                "installed_dependencies": inventory["installed_dependencies"],
            }
            response = {**unsigned, "signature": sign_runtime_inventory_envelope(unsigned, self._key)}
        connection.sendall(_encode_message(response))

class SpawnedRuntimeInventoryCollector:
    """Run a trusted, spawn-picklable collector in a fresh child process.

    The child receives the collector and five identity strings, never the
    host-agent HMAC key. Results cross the boundary as bounded JSON bytes.
    """
    def __init__(self, collector: Callable[..., Mapping[str, Any]], *, timeout_seconds: float = 5.0,
                 max_result_bytes: int = 24_576) -> None:
        if not callable(collector):
            raise TypeError("a trusted collector callable is required.")
        if (type(timeout_seconds) not in (int, float) or isinstance(timeout_seconds, bool)
                or not 0.1 <= timeout_seconds <= 30):
            raise ValueError("timeout_seconds must be between 0.1 and 30.")
        if type(max_result_bytes) is not int or not 256 <= max_result_bytes <= 24_576:
            raise ValueError("max_result_bytes must be between 256 and 24576.")
        # Reject closures, lambdas and live service objects that cannot cross
        # the spawn boundary before any request is accepted.
        import pickle
        try:
            pickle.dumps(collector, protocol=pickle.HIGHEST_PROTOCOL)
        except Exception as exc:
            raise TypeError("collector must be spawn-picklable trusted configuration.") from exc
        self._collector = collector
        self.timeout_seconds = float(timeout_seconds)
        self.max_result_bytes = max_result_bytes

    def __call__(self, task_id: str, worker_id: str, container_id: str,
                 image_ref: str, spec_id: str) -> Mapping[str, Any]:
        import multiprocessing
        args = (task_id, worker_id, container_id, image_ref, spec_id)
        if any(type(value) is not str or not value or len(value) > 512 for value in args):
            raise RuntimeInventoryError("collector process identity is invalid.")
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(
            target=_run_inventory_collector_child,
            args=(sender, self._collector, args, self.max_result_bytes),
            name="yuki-host-inventory-worker", daemon=True,
        )
        started = False
        try:
            process.start()
            started = True
            sender.close()
            if not receiver.poll(self.timeout_seconds):
                raise RuntimeInventoryError("isolated host inventory collector exceeded its deadline.")
            try:
                payload = receiver.recv_bytes(self.max_result_bytes)
            except (EOFError, OSError) as exc:
                raise RuntimeInventoryError("isolated host inventory worker exited without a result.") from exc
            # A successful send closes the child pipe before interpreter exit;
            # allow normal process teardown rather than racing a 50 ms join.
            process.join(timeout=1.0)
            if process.is_alive() or process.exitcode != 0:
                raise RuntimeInventoryError("isolated host inventory worker did not exit cleanly.")
            try:
                result = json.loads(payload.decode("ascii"), object_pairs_hook=_reject_duplicate_json_keys)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                raise RuntimeInventoryError("isolated host inventory worker returned invalid JSON.") from exc
            if (not isinstance(result, dict)
                    or set(result) != {"runtime_versions", "installed_dependencies"}
                    or any(not isinstance(result[name], dict) for name in result)):
                raise RuntimeInventoryError("isolated host inventory worker returned an invalid schema.")
            for section in result.values():
                if any(type(k) is not str or type(v) is not str or not k or not v
                       or len(k) > 256 or len(v) > 512 for k, v in section.items()):
                    raise RuntimeInventoryError("isolated host inventory worker returned invalid entries.")
            return result
        except RuntimeInventoryError:
            raise
        except Exception as exc:
            raise RuntimeInventoryError("isolated host inventory worker could not be started or read.") from exc
        finally:
            receiver.close()
            sender.close()
            if started:
                # The child creates a private POSIX session before invoking
                # trusted collector code. Kill the whole process group even
                # after a successful response: a collector may have launched
                # a helper and then returned normally.
                if os.name == "posix":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        if process.is_alive():
                            process.kill()
                    except PermissionError:
                        if process.is_alive():
                            process.kill()
                elif process.is_alive():
                    process.kill()
                process.join(timeout=1.0)
            if started and process.is_alive():
                raise RuntimeInventoryError("isolated host inventory worker could not be reaped.")


def _run_inventory_collector_child(connection, collector, args, max_result_bytes: int) -> None:
    """Spawn target returning only bounded canonical JSON, never exception data."""
    try:
        if os.name == "posix":
            os.setsid()
        result = collector(*args)
        if (not isinstance(result, Mapping)
                or set(result) != {"runtime_versions", "installed_dependencies"}
                or any(not isinstance(result[name], Mapping) for name in result)):
            raise ValueError("collector schema invalid")
        payload = json.dumps(result, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=True, allow_nan=False).encode("ascii")
        if not payload or len(payload) > max_result_bytes:
            raise ValueError("collector result too large")
        connection.send_bytes(payload)
    except BaseException:
        pass
    finally:
        connection.close()


def build_authenticated_runtime_inventory_provider(
    *,
    socket_path: str,
    expected_agent_uid: int,
    hmac_key: bytes,
    source_id: str,
    nonce_database_path: str,
    timeout_seconds: float = 2.0,
):
    """Compose IPC transport, signed-envelope verifier and durable replay store.

    Pass the returned callable directly as LinuxHostRuntimeEvidenceBuilder's
    runtime_inventory_provider. The nonce database must be on protected,
    durable storage shared by every Yuki process consuming this source.
    """
    from core.authenticated_runtime_inventory import (
        AuthenticatedRuntimeInventoryProvider,
        SQLiteRuntimeInventoryNonceStore,
    )

    probe = UnixSocketRuntimeInventoryProbe(
        socket_path=socket_path,
        expected_agent_uid=expected_agent_uid,
        timeout_seconds=timeout_seconds,
    )
    nonce_store = SQLiteRuntimeInventoryNonceStore(nonce_database_path)
    return AuthenticatedRuntimeInventoryProvider(
        probe=probe,
        consume_nonce=nonce_store,
        hmac_key=hmac_key,
        source_id=source_id,
    )

