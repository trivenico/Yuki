"""Build the create-only Docker command for the image-owned execution gate.

This module does not start containers or release task authorization. It keeps
the Docker CLI command boundary explicit so the gate is the initial process,
not a post-start callback layered over a task command.
"""
from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Sequence

from core.sandbox_policy import SandboxPolicy
from core.sandbox_runtime import build_docker_argv


GATE_ENTRYPOINT = "/usr/local/bin/yuki-execution-gate"
GATE_SOCKET_DIRECTORY = "/run/yuki-gate"
_CONTAINER_NAME = re.compile(r"^yuki-(?:gate-)?[0-9a-f]{32}$")


def _validate_private_directory_chain(path: Path, *, expected_uid: int) -> Path:
    """Validate every lexical host path component before exposing a bind mount.

    Root-owned sticky ancestors (for example /tmp) are accepted; writable
    ancestors owned by another untrusted principal are rejected. This is a
    point-in-time check and must be paired with an operator-managed parent
    directory that prevents replacement during container creation.
    """
    if not path.is_absolute() or any(part in {".", ".."} for part in path.parts):
        raise ValueError("private gate directory path must be canonical and absolute")
    current = Path(path.anchor)
    chain = [current]
    for part in path.parts[1:]:
        current = current / part
        chain.append(current)
    for component in chain:
        try:
            info = component.lstat()
        except OSError as exc:
            raise ValueError("private gate directory chain is unavailable") from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("private gate directory chain must contain real directories only")
        if info.st_uid not in {0, expected_uid}:
            raise ValueError("private gate directory chain contains an untrusted owner")
        if info.st_mode & 0o022 and not (
            info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
        ):
            raise ValueError("private gate directory chain has an unsafe writable ancestor")
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("private gate directory cannot be resolved") from exc
    if resolved != path:
        raise ValueError("private gate directory path changed during validation")
    leaf = path.lstat()
    if leaf.st_uid != expected_uid or leaf.st_mode & 0o077:
        raise ValueError("private gate directory must be service-owned and mode 0700 or stricter")
    return resolved


def build_gate_container_create_argv(
    *,
    docker_binary: str,
    policy: SandboxPolicy,
    image: str,
    workspace: str,
    gate_arguments: Sequence[str],
    private_gate_directory: str,
    container_name: str,
    apparmor_profile: str,
    container_labels: dict[str, str],
) -> list[str]:
    """Return a Docker create argv whose only initial process is the gate.

    private_gate_directory must be operator-provisioned with permissions
    validated for the actual Docker user-namespace mapping. This builder
    cannot establish that mapping.
    """
    if (
        type(docker_binary) is not str or not os.path.isabs(docker_binary)
        or os.path.islink(docker_binary) or not os.path.isfile(docker_binary)
        or not os.access(docker_binary, os.X_OK)
    ):
        raise ValueError("docker_binary must be an absolute non-symlink executable")
    if type(private_gate_directory) is not str or not os.path.isabs(private_gate_directory):
        raise ValueError("private_gate_directory must be an absolute path")
    directory = Path(private_gate_directory)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("private gate directory must be an existing non-symlink directory")
    if not hasattr(os, "getuid"):
        raise ValueError("private gate directory validation requires a non-root POSIX executor")
    resolved_directory = _validate_private_directory_chain(
        directory, expected_uid=os.getuid(),
    )
    if resolved_directory == Path(resolved_directory.anchor) or any(
        char in str(resolved_directory) for char in (",", "\n", "\r")
    ):
        raise ValueError("private gate directory path is unsafe for Docker mount syntax")
    if type(container_name) is not str or not _CONTAINER_NAME.fullmatch(container_name):
        raise ValueError("container_name must be a generated Yuki container name")
    if type(apparmor_profile) is not str or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", apparmor_profile):
        raise ValueError("apparmor_profile must be a bounded profile identifier")
    if type(gate_arguments) not in (tuple, list) or not gate_arguments or len(gate_arguments) > 32:
        raise ValueError("gate_arguments must be a bounded argument sequence")
    if any(type(arg) is not str or not arg or len(arg) > 4096 or "\x00" in arg for arg in gate_arguments):
        raise ValueError("gate arguments must be bounded NUL-free strings")
    if any(arg == "--entrypoint" for arg in gate_arguments):
        raise ValueError("gate arguments cannot override the fixed entrypoint")
    # build_docker_argv runs the container as the host service UID/GID. The
    # gate's SO_PEERCRED check must expect that same host-visible UID or the
    # handoff will either be unusable or rely on an unsafe UID assumption.
    host_uid_positions = [
        index for index, arg in enumerate(gate_arguments) if arg == "--host-uid"
    ]
    if (
        len(host_uid_positions) != 1
        or host_uid_positions[0] + 1 >= len(gate_arguments)
        or gate_arguments[host_uid_positions[0] + 1] != str(os.getuid())
    ):
        raise ValueError("--host-uid must exactly match the host service UID")
    required_labels = {
        "yuki.managed_by", "yuki.task_id", "yuki.worker_id",
        "yuki.owner_sha256", "yuki.profile_id", "yuki.image_digest",
        "com.yuki.execution-reservation",
    }
    if (
        type(container_labels) is not dict or set(container_labels) != required_labels
        or any(
            type(key) is not str or type(value) is not str or not value
            or len(value) > 200 or "\x00" in value
            for key, value in container_labels.items()
        )
        or container_labels.get("yuki.managed_by") != "yuki"
        or not re.fullmatch(r"[0-9a-f]{64}", container_labels.get("yuki.owner_sha256", ""))
        or not re.fullmatch(r"[0-9a-f]{64}", container_labels.get("yuki.image_digest", ""))
        or not re.fullmatch(r"[0-9a-f]{64}", container_labels.get("com.yuki.execution-reservation", ""))
        or container_labels.get("yuki.image_digest") != image.rsplit("@", 1)[-1]
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", container_labels.get("yuki.profile_id", ""))
    ):
        raise ValueError("container_labels must be the complete validated Yuki ownership label set")

    argv = build_docker_argv(
        policy, image=image, workspace=workspace, command=list(gate_arguments),
    )
    argv[1] = "create"
    # The gate itself must be PID 1 so its exec replaces the gate process.
    # Unlike the generic task runner, the gate receives authorization over its
    # private Unix socket and has no stdin protocol; do not keep an interactive
    # stdin pipe open in the privileged control-plane container.
    argv = [item for item in argv if item not in {"--init", "--interactive"}]
    image_index = argv.index(image)
    argv[image_index:image_index] = [
        "--name", container_name,
        "--security-opt", f"apparmor={apparmor_profile}",
        "--entrypoint", GATE_ENTRYPOINT,
        "--mount",
        f"type=bind,src={resolved_directory},dst={GATE_SOCKET_DIRECTORY},readonly",
    ]
    for key in sorted(container_labels):
        value = container_labels[key]
        if (
            type(key) is not str or type(value) is not str or not key or not value
            or len(key) > 128 or len(value) > 200 or "\x00" in key or "\x00" in value
        ):
            raise ValueError("container labels contain invalid values")
        argv[2:2] = ["--label", f"{key}={value}"]
    argv[0] = docker_binary
    return argv
