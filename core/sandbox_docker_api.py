"""Bounded read-only Docker Engine API observation over one authenticated socket.

Only GET /version and exact full-ID container inspect requests are supported.
The transport never reconnects, follows redirects, accepts chunked/compressed
responses, or performs lifecycle mutations.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import socket
from typing import Any

from core.sandbox_docker_observer import (
    DockerContainerIdentity,
    DockerObservationError,
    parse_exact_container_observations,
)
from core.sandbox_docker_peer import (
    DockerPeerIdentity,
    DockerPeerAuthenticationError,
    connect_authenticated_docker_peer,
)

_API_VERSION = "1.41"
_MAX_HEADER_BYTES = 16 * 1024
_MAX_RESPONSE_BYTES = 256 * 1024
_MAX_TOTAL_BYTES = 1024 * 1024
_CONTAINER_ID = re.compile(r"^[a-f0-9]{64}$")


class DockerAPITransportError(RuntimeError):
    """The bounded Docker API exchange failed closed."""


@dataclass(frozen=True, slots=True)
class DockerAPIObservation:
    peer: DockerPeerIdentity
    api_version: str
    containers: tuple[DockerContainerIdentity, ...]
    response_sha256: tuple[tuple[str, str], ...]
    total_response_bytes: int


def _read_exact(connection: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = connection.recv(min(65536, remaining))
        if not chunk:
            raise DockerAPITransportError("docker_api_response_truncated")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _get_json(connection: socket.socket, path: str, *, max_body_bytes: int) -> bytes:
    if path != "/version" and not re.fullmatch(
        rf"/v{re.escape(_API_VERSION)}/containers/[a-f0-9]{{64}}/json", path
    ):
        raise DockerAPITransportError("docker_api_path_not_allowed")
    request = (
        f"GET {path} HTTP/1.1\r\n"
        "Host: docker\r\n"
        "Accept: application/json\r\n"
        "Accept-Encoding: identity\r\n"
        "Connection: keep-alive\r\n"
        "\r\n"
    ).encode("ascii")
    try:
        connection.sendall(request)
        header = bytearray()
        while b"\r\n\r\n" not in header:
            chunk = connection.recv(1)
            if not chunk:
                raise DockerAPITransportError("docker_api_headers_truncated")
            header.extend(chunk)
            if len(header) > _MAX_HEADER_BYTES:
                raise DockerAPITransportError("docker_api_headers_too_large")
        raw_header, _, remainder = bytes(header).partition(b"\r\n\r\n")
        lines = raw_header.decode("iso-8859-1").split("\r\n")
        if not lines or not re.fullmatch(r"HTTP/1\.[01] 200(?: OK)?", lines[0]):
            raise DockerAPITransportError("docker_api_status_not_success")
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" not in line:
                raise DockerAPITransportError("docker_api_header_malformed")
            key, value = line.split(":", 1)
            normalized = key.strip().lower()
            if not normalized or normalized in headers:
                raise DockerAPITransportError("docker_api_duplicate_header")
            headers[normalized] = value.strip()
        if "transfer-encoding" in headers or headers.get("content-encoding", "identity").lower() != "identity":
            raise DockerAPITransportError("docker_api_transfer_encoding_unsupported")
        content_length = headers.get("content-length")
        if content_length is None or not re.fullmatch(r"0|[1-9][0-9]{0,8}", content_length):
            raise DockerAPITransportError("docker_api_content_length_invalid")
        length = int(content_length)
        if length <= 0 or length > max_body_bytes:
            raise DockerAPITransportError("docker_api_body_size_invalid")
        if headers.get("connection", "").lower() == "close":
            raise DockerAPITransportError("docker_api_connection_closed")
        if "application/json" not in headers.get("content-type", "").lower():
            raise DockerAPITransportError("docker_api_content_type_invalid")
        if len(remainder) > length:
            raise DockerAPITransportError("docker_api_unexpected_pipelined_bytes")
        body = remainder + _read_exact(connection, length - len(remainder))
        return body
    except DockerAPITransportError:
        raise
    except (OSError, UnicodeError, ValueError):
        raise DockerAPITransportError("docker_api_exchange_failed") from None


def _json_object(payload: bytes) -> dict[str, Any]:
    def reject(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate")
            result[key] = value
        return result
    try:
        parsed = json.loads(payload.decode("utf-8", errors="strict"), object_pairs_hook=reject)
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise DockerAPITransportError("docker_api_json_invalid") from None
    if type(parsed) is not dict:
        raise DockerAPITransportError("docker_api_json_shape_invalid")
    return parsed


def observe_docker_api_over_authenticated_peer(
    *,
    socket_path: str,
    expected_peer_uid: int,
    expected_peer_gid: int | None,
    expected_executable_path: str,
    expected_container_ids: tuple[str, ...],
    expected_labels: dict[str, str],
    expected_image_reference: str,
    expected_image_id: str,
    timeout_seconds: float = 3.0,
) -> DockerAPIObservation:
    """Authenticate once and inspect exact containers over that same socket."""
    if (type(expected_container_ids) is not tuple or not expected_container_ids
            or len(expected_container_ids) > 128
            or any(type(value) is not str or not _CONTAINER_ID.fullmatch(value)
                   for value in expected_container_ids)
            or len(set(expected_container_ids)) != len(expected_container_ids)):
        raise DockerAPITransportError("docker_api_expected_ids_invalid")
    connection = None
    try:
        connection, peer = connect_authenticated_docker_peer(
            socket_path=socket_path,
            expected_peer_uid=expected_peer_uid,
            expected_peer_gid=expected_peer_gid,
            expected_executable_path=expected_executable_path,
            timeout_seconds=timeout_seconds,
        )
        version_body = _get_json(connection, "/version", max_body_bytes=32 * 1024)
        version = _json_object(version_body)
        api_version = version.get("ApiVersion")
        minimum = version.get("MinAPIVersion")
        if (type(api_version) is not str or not re.fullmatch(r"[0-9]+\.[0-9]+", api_version)
                or type(minimum) is not str or not re.fullmatch(r"[0-9]+\.[0-9]+", minimum)):
            raise DockerAPITransportError("docker_api_version_invalid")
        requested_version = tuple(map(int, _API_VERSION.split(".")))
        if (tuple(map(int, minimum.split("."))) > requested_version
                or tuple(map(int, api_version.split("."))) < requested_version):
            raise DockerAPITransportError("docker_api_version_unsupported")
        hashes = [("/version", hashlib.sha256(version_body).hexdigest())]
        total = len(version_body)
        observations = []
        for container_id in sorted(expected_container_ids):
            path = f"/v{_API_VERSION}/containers/{container_id}/json"
            body = _get_json(connection, path, max_body_bytes=_MAX_RESPONSE_BYTES)
            total += len(body)
            if total > _MAX_TOTAL_BYTES:
                raise DockerAPITransportError("docker_api_total_response_limit_exceeded")
            parsed = _json_object(body)
            canonical = json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
            observations.append(canonical)
            hashes.append((path, hashlib.sha256(body).hexdigest()))
        combined = b"[" + b",".join(observations) + b"]"
        containers = parse_exact_container_observations(
            combined,
            expected_container_ids=tuple(sorted(expected_container_ids)),
            expected_labels=expected_labels,
            expected_image_reference=expected_image_reference,
            expected_image_id=expected_image_id,
            max_containers=128,
        )
        return DockerAPIObservation(
            peer=peer,
            api_version=_API_VERSION,
            containers=containers,
            response_sha256=tuple(hashes),
            total_response_bytes=total,
        )
    except (DockerPeerAuthenticationError, DockerObservationError):
        raise DockerAPITransportError("docker_api_peer_or_observation_rejected") from None
    finally:
        if connection is not None:
            connection.close()
