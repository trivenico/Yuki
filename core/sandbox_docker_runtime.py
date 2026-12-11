"""Read-only Docker CLI adapter with explicit local-daemon trust configuration.

This adapter performs only ps/inspect. Socket metadata preflight and an
explicit --host pin reduce accidental endpoint selection; neither proves
peer identity or closes the socket-check/connect race.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import re
import stat
from typing import Mapping

from core.sandbox_command_collector import (
    BoundedCommandError,
    run_bounded_command,
)
from core.sandbox_docker_observer import (
    DockerContainerIdentity,
    DockerObservationError,
    parse_container_id_listing,
    parse_exact_container_observations,
)


class DockerRuntimeAdapterError(RuntimeError):
    """The configured Docker runtime could not be safely observed."""


@dataclass(frozen=True, slots=True)
class TrustedDockerEndpoint:
    executable: str
    socket_path: str
    config_directory: str
    socket_owner_uid: int
    socket_group_gid: int
    config_owner_uid: int
    max_containers: int = 128
    timeout_seconds: float = 5.0
    max_output_bytes: int = 262_144


def _validate_endpoint(endpoint: TrustedDockerEndpoint) -> None:
    if not isinstance(endpoint, TrustedDockerEndpoint):
        raise DockerRuntimeAdapterError("docker_endpoint_configuration_invalid")
    for path in (endpoint.executable, endpoint.socket_path, endpoint.config_directory):
        if type(path) is not str or not os.path.isabs(path) or os.path.normpath(path) != path:
            raise DockerRuntimeAdapterError("docker_endpoint_path_invalid")
    if (type(endpoint.socket_owner_uid) is not int or endpoint.socket_owner_uid < 0
            or type(endpoint.socket_group_gid) is not int or endpoint.socket_group_gid < 0
            or type(endpoint.config_owner_uid) is not int or endpoint.config_owner_uid < 0):
        raise DockerRuntimeAdapterError("docker_endpoint_owner_invalid")
    if type(endpoint.max_containers) is not int or not 1 <= endpoint.max_containers <= 128:
        raise DockerRuntimeAdapterError("docker_endpoint_container_limit_invalid")
    if (type(endpoint.timeout_seconds) not in (int, float)
            or isinstance(endpoint.timeout_seconds, bool)
            or not 0.1 <= endpoint.timeout_seconds <= 60):
        raise DockerRuntimeAdapterError("docker_endpoint_timeout_invalid")
    if type(endpoint.max_output_bytes) is not int or not 1024 <= endpoint.max_output_bytes <= 262_144:
        raise DockerRuntimeAdapterError("docker_endpoint_output_limit_invalid")


def _assert_trusted_parent_chain(path: str) -> None:
    """Reject symlinked or untrusted parent directories before path use."""
    parent = os.path.dirname(path)
    while parent and parent != "/":
        try:
            info = os.lstat(parent)
        except OSError:
            raise DockerRuntimeAdapterError("docker_endpoint_parent_unavailable") from None
        if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != 0 or info.st_mode & 0o022):
            raise DockerRuntimeAdapterError("docker_endpoint_parent_not_host_trusted")
        next_parent = os.path.dirname(parent)
        if next_parent == parent:
            break
        parent = next_parent


def _preflight_trusted_paths(endpoint: TrustedDockerEndpoint) -> None:
    if not hasattr(os, "geteuid") or os.geteuid() != endpoint.config_owner_uid:
        raise DockerRuntimeAdapterError("docker_config_runtime_owner_mismatch")
    for path in (endpoint.executable, endpoint.socket_path, endpoint.config_directory):
        _assert_trusted_parent_chain(path)
    try:
        executable = os.stat(endpoint.executable, follow_symlinks=False)
        socket_info = os.stat(endpoint.socket_path, follow_symlinks=False)
        config_info = os.stat(endpoint.config_directory, follow_symlinks=False)
    except OSError:
        raise DockerRuntimeAdapterError("docker_endpoint_path_unavailable") from None
    if (not stat.S_ISREG(executable.st_mode) or executable.st_uid != 0
            or executable.st_mode & 0o022 or not os.access(endpoint.executable, os.X_OK)):
        raise DockerRuntimeAdapterError("docker_executable_not_host_trusted")
    if (not stat.S_ISSOCK(socket_info.st_mode)
            or socket_info.st_uid != endpoint.socket_owner_uid
            or socket_info.st_gid != endpoint.socket_group_gid
            or socket_info.st_mode & 0o007):
        raise DockerRuntimeAdapterError("docker_socket_metadata_mismatch")
    if (not stat.S_ISDIR(config_info.st_mode)
            or config_info.st_uid != endpoint.config_owner_uid
            or config_info.st_mode & 0o077):
        raise DockerRuntimeAdapterError("docker_config_directory_not_host_trusted")
    try:
        with os.scandir(endpoint.config_directory) as entries:
            if next(entries, None) is not None:
                raise DockerRuntimeAdapterError("docker_config_directory_not_empty")
    except OSError:
        raise DockerRuntimeAdapterError("docker_config_directory_unavailable") from None


def observe_expected_docker_containers(
    *,
    endpoint: TrustedDockerEndpoint,
    expected_container_ids: tuple[str, ...],
    expected_labels: Mapping[str, str],
    expected_image_reference: str,
    expected_image_id: str,
) -> tuple[DockerContainerIdentity, ...]:
    """List and inspect only the exact host-expected containers, read-only."""
    _validate_endpoint(endpoint)
    if (type(expected_container_ids) is not tuple or not expected_container_ids
            or len(expected_container_ids) > endpoint.max_containers
            or any(type(item) is not str or not re.fullmatch(r"[a-f0-9]{64}", item)
                   for item in expected_container_ids)
            or len(set(expected_container_ids)) != len(expected_container_ids)):
        raise DockerRuntimeAdapterError("docker_expected_container_ids_invalid")
    if (type(expected_image_reference) is not str
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:+-]{0,200}@sha256:[a-f0-9]{64}", expected_image_reference)
            or type(expected_image_id) is not str
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", expected_image_id)):
        raise DockerRuntimeAdapterError("docker_expected_image_identity_invalid")
    if type(expected_labels) is not dict or not 1 <= len(expected_labels) <= 16:
        raise DockerRuntimeAdapterError("docker_expected_labels_invalid")
    for key, value in expected_labels.items():
        if (type(key) is not str or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,127}", key)
                or type(value) is not str
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}", value)):
            raise DockerRuntimeAdapterError("docker_expected_labels_invalid")
    _preflight_trusted_paths(endpoint)

    common = [
        endpoint.executable,
        "--config", endpoint.config_directory,
        "--host", "unix://" + endpoint.socket_path,
    ]
    filters = []
    for key, value in sorted(expected_labels.items()):
        filters.extend(["--filter", "label=" + key + "=" + value])
    environment: dict[str, str] = {}
    try:
        listing = run_bounded_command(
            tuple(common + ["ps", "--all", "--quiet", "--no-trunc"] + filters),
            allowed_executables=(endpoint.executable,),
            environment=environment,
            timeout_seconds=endpoint.timeout_seconds,
            max_output_bytes=endpoint.max_output_bytes,
        )
        observed_ids = parse_container_id_listing(
            listing.stdout, max_containers=endpoint.max_containers,
        )
        if observed_ids != tuple(sorted(expected_container_ids)):
            raise DockerRuntimeAdapterError("docker_container_listing_identity_mismatch")
        inspected = run_bounded_command(
            tuple(common + ["inspect"] + list(observed_ids)),
            allowed_executables=(endpoint.executable,),
            environment=environment,
            timeout_seconds=endpoint.timeout_seconds,
            max_output_bytes=endpoint.max_output_bytes,
        )
        return parse_exact_container_observations(
            inspected.stdout,
            expected_container_ids=tuple(sorted(expected_container_ids)),
            expected_labels=dict(expected_labels),
            expected_image_reference=expected_image_reference,
            expected_image_id=expected_image_id,
            max_containers=endpoint.max_containers,
        )
    except (BoundedCommandError, DockerObservationError):
        raise DockerRuntimeAdapterError("docker_runtime_observation_failed") from None
