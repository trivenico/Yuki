"""Linux Unix-socket peer authentication for a trusted Docker observer.

The returned socket is the same connection whose kernel peer credentials were
checked. Callers must perform any bounded Docker API exchange on this socket;
reconnecting through a CLI would break the identity binding. This primitive
does not attest isolation or authorize workload execution.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
import socket
import stat
import struct
from typing import BinaryIO

from core.sandbox_host_identity import observe_linux_process_identity


class DockerPeerAuthenticationError(RuntimeError):
    """The connected Unix-socket peer could not be authenticated."""


@dataclass(frozen=True, slots=True)
class DockerPeerIdentity:
    pid: int
    uid: int
    gid: int
    process_start_time_ticks: int
    host_boot_id: str
    executable_path: str
    executable_sha256: str
    socket_device: int
    socket_inode: int


def _hash_open_executable(pid: int, *, max_bytes: int) -> str:
    path = f"/proc/{pid}/exe"
    try:
        with open(path, "rb", buffering=0) as stream:
            info_before = os.fstat(stream.fileno())
            if not stat.S_ISREG(info_before.st_mode) or info_before.st_size <= 0:
                raise DockerPeerAuthenticationError("docker_peer_executable_not_regular")
            if info_before.st_size > max_bytes:
                raise DockerPeerAuthenticationError("docker_peer_executable_too_large")
            digest = hashlib.sha256()
            total = 0
            while True:
                chunk = stream.read(min(1024 * 1024, max_bytes - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise DockerPeerAuthenticationError("docker_peer_executable_too_large")
                digest.update(chunk)
            info_after = os.fstat(stream.fileno())
    except DockerPeerAuthenticationError:
        raise
    except OSError:
        raise DockerPeerAuthenticationError("docker_peer_executable_unavailable") from None
    identity_before = (info_before.st_dev, info_before.st_ino, info_before.st_size, info_before.st_mtime_ns)
    identity_after = (info_after.st_dev, info_after.st_ino, info_after.st_size, info_after.st_mtime_ns)
    if identity_before != identity_after or total != info_after.st_size:
        raise DockerPeerAuthenticationError("docker_peer_executable_changed_during_hash")
    return digest.hexdigest()


def connect_authenticated_docker_peer(
    *,
    socket_path: str,
    expected_peer_uid: int,
    expected_peer_gid: int | None,
    expected_executable_path: str,
    timeout_seconds: float = 3.0,
    max_executable_bytes: int = 256 * 1024 * 1024,
) -> tuple[socket.socket, DockerPeerIdentity]:
    """Connect once and authenticate the actual AF_UNIX peer via SO_PEERCRED.

    Linux-specific. The caller owns the returned connected socket and must
    close it. The expected executable path and UID/GID must come from trusted
    host provisioning, not from Docker API responses or model-generated data.
    """
    if not hasattr(socket, "SO_PEERCRED") or not hasattr(socket, "AF_UNIX"):
        raise DockerPeerAuthenticationError("docker_peer_credentials_unsupported")
    if (type(socket_path) is not str or not os.path.isabs(socket_path)
            or os.path.normpath(socket_path) != socket_path):
        raise DockerPeerAuthenticationError("docker_peer_socket_path_invalid")
    if type(expected_peer_uid) is not int or expected_peer_uid < 0:
        raise DockerPeerAuthenticationError("docker_peer_expected_uid_invalid")
    if (expected_peer_gid is not None
            and (type(expected_peer_gid) is not int or expected_peer_gid < 0)):
        raise DockerPeerAuthenticationError("docker_peer_expected_gid_invalid")
    if (type(expected_executable_path) is not str
            or not os.path.isabs(expected_executable_path)
            or os.path.normpath(expected_executable_path) != expected_executable_path):
        raise DockerPeerAuthenticationError("docker_peer_expected_executable_invalid")
    if (type(timeout_seconds) not in (int, float) or isinstance(timeout_seconds, bool)
            or not 0.1 <= timeout_seconds <= 15):
        raise DockerPeerAuthenticationError("docker_peer_timeout_invalid")
    if type(max_executable_bytes) is not int or not 1024 <= max_executable_bytes <= 512 * 1024 * 1024:
        raise DockerPeerAuthenticationError("docker_peer_executable_limit_invalid")

    try:
        socket_info = os.lstat(socket_path)
    except OSError:
        raise DockerPeerAuthenticationError("docker_peer_socket_unavailable") from None
    if not stat.S_ISSOCK(socket_info.st_mode):
        raise DockerPeerAuthenticationError("docker_peer_path_not_socket")

    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.settimeout(float(timeout_seconds))
        connection.connect(socket_path)
        raw_credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        peer_pid, peer_uid, peer_gid = struct.unpack("3i", raw_credentials)
        if peer_pid <= 0 or peer_uid != expected_peer_uid:
            raise DockerPeerAuthenticationError("docker_peer_credentials_mismatch")
        if expected_peer_gid is not None and peer_gid != expected_peer_gid:
            raise DockerPeerAuthenticationError("docker_peer_credentials_mismatch")

        process = observe_linux_process_identity(peer_pid)
        try:
            executable_path = os.readlink(f"/proc/{peer_pid}/exe")
        except OSError:
            raise DockerPeerAuthenticationError("docker_peer_executable_unavailable") from None
        if executable_path.endswith(" (deleted)") or executable_path != expected_executable_path:
            raise DockerPeerAuthenticationError("docker_peer_executable_path_mismatch")
        executable_digest = _hash_open_executable(peer_pid, max_bytes=max_executable_bytes)
        # Recheck start identity after reading /proc to reject PID reuse/races.
        process_after = observe_linux_process_identity(
            peer_pid, expected_start_time_ticks=process.start_time_ticks,
        )
        if process_after.host_boot_id != process.host_boot_id:
            raise DockerPeerAuthenticationError("docker_peer_host_identity_changed")
        identity = DockerPeerIdentity(
            pid=peer_pid, uid=peer_uid, gid=peer_gid,
            process_start_time_ticks=process.start_time_ticks,
            host_boot_id=process.host_boot_id,
            executable_path=executable_path,
            executable_sha256=executable_digest,
            socket_device=socket_info.st_dev,
            socket_inode=socket_info.st_ino,
        )
        return connection, identity
    except DockerPeerAuthenticationError:
        connection.close()
        raise
    except (OSError, ValueError, struct.error, RuntimeError):
        connection.close()
        raise DockerPeerAuthenticationError("docker_peer_authentication_failed") from None
