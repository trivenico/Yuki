"""Strict Docker inspect parser for sandbox diagnostics; never an attestation.

The parser checks the daemon's returned container configuration against the
launch contract. It does not authenticate the daemon, prove kernel enforcement,
or authorize execution. The caller must obtain inspect data through a separately
trusted host-side channel.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any

from core.sandbox_policy import SandboxPolicy
from core.sandbox_runtime import SandboxRuntimeError

_MAX_INSPECT_BYTES = 256 * 1024
_CONTAINER_ID_RE = re.compile(r"^[a-f0-9]{64}$")
_IMAGE_DIGEST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:+-]{0,200}@sha256:[a-f0-9]{64}$")


@dataclass(frozen=True, slots=True)
class DockerContainerConfigurationEvidence:
    """Observed inspect fields. diagnostic_only is intentionally immutable."""

    container_id: str
    image: str
    running: bool
    user: str
    network_mode: str
    read_only_rootfs: bool
    privileged: bool
    cap_drop_all: bool
    no_new_privileges: bool
    memory_bytes: int
    memory_swap_bytes: int
    nano_cpus: int
    pids_limit: int
    workspace_read_only: bool
    tmpfs_configured: bool
    unknown_controls: tuple[str, ...]
    evidence_class: str = "diagnostic_only"
    attested: bool = False


def _object(value: Any, label: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise SandboxRuntimeError(label + " must be an object")
    return value


def _integer(value: Any, label: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise SandboxRuntimeError(label + " must be a bounded non-negative integer")
    return value


def _duplicate_rejecting_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def inspect_docker_container_configuration(
    payload: str,
    *,
    expected_container_id: str,
    expected_image: str,
    expected_workspace_source: str,
    policy: SandboxPolicy,
    expected_uid: int,
    expected_gid: int,
) -> DockerContainerConfigurationEvidence:
    """Validate one Docker inspect record against the requested sandbox policy.

    A successful result means only that the inspect payload reports matching
    configuration. It is not proof that the Docker daemon or kernel is trusted.
    """
    if type(payload) is not str or not payload:
        raise SandboxRuntimeError("Docker inspect payload must be non-empty text")
    try:
        encoded = payload.encode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise SandboxRuntimeError("Docker inspect payload contains invalid Unicode") from exc
    if len(encoded) > _MAX_INSPECT_BYTES:
        raise SandboxRuntimeError("Docker inspect payload exceeds 256 KiB")
    if type(expected_container_id) is not str or not _CONTAINER_ID_RE.fullmatch(expected_container_id):
        raise SandboxRuntimeError("expected container ID must be a full immutable ID")
    if type(expected_image) is not str or not _IMAGE_DIGEST_RE.fullmatch(expected_image):
        raise SandboxRuntimeError("expected image must be digest-pinned")
    if type(expected_workspace_source) is not str or not expected_workspace_source.startswith("/") or expected_workspace_source.endswith("/") or "/../" in expected_workspace_source or expected_workspace_source.endswith("/.."):
        raise SandboxRuntimeError("expected workspace source must be an absolute canonical path")
    if type(expected_uid) is not int or expected_uid <= 0 or type(expected_gid) is not int or expected_gid <= 0:
        raise SandboxRuntimeError("expected workload UID/GID must be non-root integers")
    if not isinstance(policy, SandboxPolicy):
        raise TypeError("policy must be a SandboxPolicy")
    policy.validate()
    try:
        records = json.loads(encoded.decode("utf-8"), object_pairs_hook=_duplicate_rejecting_object)
    except (ValueError, UnicodeError) as exc:
        raise SandboxRuntimeError("Docker inspect payload is not valid unambiguous JSON") from exc
    if type(records) is not list or len(records) != 1:
        raise SandboxRuntimeError("Docker inspect must contain exactly one container record")
    record = _object(records[0], "container record")
    if record.get("Id") != expected_container_id:
        raise SandboxRuntimeError("Docker inspect container identity does not match supervisor expectation")

    state = _object(record.get("State"), "container state")
    config = _object(record.get("Config"), "container config")
    host = _object(record.get("HostConfig"), "container host config")
    mounts = record.get("Mounts")
    if type(mounts) is not list or len(mounts) > 32:
        raise SandboxRuntimeError("Docker inspect mount list is malformed or oversized")
    if state.get("Running") is not True:
        raise SandboxRuntimeError("Docker container is not running")
    if config.get("Image") != expected_image:
        raise SandboxRuntimeError("Docker container image does not match pinned expectation")

    user = config.get("User")
    if type(user) is not str or user != f"{expected_uid}:{expected_gid}":
        raise SandboxRuntimeError("Docker container user does not match non-root supervisor identity")
    network_mode = host.get("NetworkMode")
    if type(network_mode) is not str or network_mode != "none" or policy.network_mode != "none":
        raise SandboxRuntimeError("Docker container network mode is not disabled")
    readonly = host.get("ReadonlyRootfs")
    privileged = host.get("Privileged")
    if readonly is not policy.read_only_root or privileged is not False:
        raise SandboxRuntimeError("Docker root filesystem or privileged mode violates policy")
    if policy.run_as_non_root is not True:
        raise SandboxRuntimeError("Docker inspect cannot satisfy a root workload policy")
    cap_drop = host.get("CapDrop")
    if type(cap_drop) is not list or "ALL" not in cap_drop:
        raise SandboxRuntimeError("Docker container does not drop all capabilities")
    cap_add = host.get("CapAdd")
    if cap_add not in (None, []):
        raise SandboxRuntimeError("Docker container unexpectedly adds Linux capabilities")
    security_options = host.get("SecurityOpt")
    if type(security_options) is not list or "no-new-privileges:true" not in security_options:
        raise SandboxRuntimeError("Docker container does not report no-new-privileges")
    lowered_security_options = [item.lower() for item in security_options if type(item) is str]
    if any(item in {"seccomp=unconfined", "apparmor=unconfined", "label=disable"} for item in lowered_security_options):
        raise SandboxRuntimeError("Docker container disables a mandatory security profile")
    memory = _integer(host.get("Memory"), "Docker memory limit", minimum=1)
    memory_swap = _integer(host.get("MemorySwap"), "Docker memory-swap limit", minimum=1)
    nano_cpus = _integer(host.get("NanoCpus"), "Docker NanoCpus limit", minimum=1)
    pids = _integer(host.get("PidsLimit"), "Docker PID limit", minimum=1)
    if memory != policy.memory_mb * 1024 * 1024 or memory_swap != memory:
        raise SandboxRuntimeError("Docker memory or swap limit differs from requested policy")
    if nano_cpus != policy.cpu_millis * 1_000_000:
        raise SandboxRuntimeError("Docker CPU quota differs from requested policy")
    if pids != policy.max_processes:
        raise SandboxRuntimeError("Docker PID limit differs from requested policy")

    if any(type(m) is not dict for m in mounts):
        raise SandboxRuntimeError("Docker inspect contains a malformed mount record")
    if any(m.get("Destination") not in ("/workspace", "/tmp") for m in mounts):
        raise SandboxRuntimeError("unexpected host or additional container mount is present")
    workspace = [m for m in mounts if type(m) is dict and m.get("Destination") == "/workspace"]
    if len(workspace) != 1:
        raise SandboxRuntimeError("Docker workspace mount is missing or ambiguous")
    workspace_mount = workspace[0]
    expected_read_only = "write_workspace" not in policy.capabilities
    if workspace_mount.get("Type") != "bind" or workspace_mount.get("RW") is not (not expected_read_only):
        raise SandboxRuntimeError("Docker workspace mount mode differs from requested policy")
    if workspace_mount.get("Source") != expected_workspace_source:
        raise SandboxRuntimeError("Docker workspace mount source differs from supervisor expectation")

    tmpfs = host.get("Tmpfs")
    if type(tmpfs) is not dict or "/tmp" not in tmpfs or type(tmpfs["/tmp"]) is not str:
        raise SandboxRuntimeError("Docker bounded temporary filesystem is missing")
    tmpfs_options = set(tmpfs["/tmp"].split(","))
    if not {"noexec", "nosuid", "nodev"} <= tmpfs_options:
        raise SandboxRuntimeError("Docker temporary filesystem lacks noexec, nosuid, or nodev")
    size_options = [item[5:] for item in tmpfs_options if item.startswith("size=")]
    if len(size_options) != 1 or not re.fullmatch(r"[1-9][0-9]{0,8}[kKmMgG]?", size_options[0]):
        raise SandboxRuntimeError("Docker temporary filesystem size is missing or invalid")
    size_text = size_options[0]
    suffix = size_text[-1].lower() if size_text[-1].isalpha() else ""
    magnitude = int(size_text[:-1] if suffix else size_text)
    size_bytes = magnitude * {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}[suffix]
    if size_bytes > 256 * 1024 * 1024:
        raise SandboxRuntimeError("Docker temporary filesystem exceeds the 256 MiB inspection ceiling")
    tmpfs_mounts = [m for m in mounts if m.get("Destination") == "/tmp"]
    if len(tmpfs_mounts) != 1 or tmpfs_mounts[0].get("Type") != "tmpfs" or tmpfs_mounts[0].get("RW") is not True:
        raise SandboxRuntimeError("Docker /tmp mount does not match the configured writable tmpfs")
    binds = host.get("Binds")
    if binds not in (None, []):
        raise SandboxRuntimeError("unexpected legacy Docker bind mounts are present")
    devices = host.get("Devices")
    if devices not in (None, []):
        raise SandboxRuntimeError("unexpected host devices are exposed")
    if host.get("PidMode") not in (None, "") or host.get("IpcMode") not in (None, "", "private"):
        raise SandboxRuntimeError("host PID or IPC namespace mode is configured")
    if host.get("NetworkMode") == "host":
        raise SandboxRuntimeError("host network namespace is configured")

    return DockerContainerConfigurationEvidence(
        container_id=expected_container_id,
        image=expected_image,
        running=True,
        user=user,
        network_mode=network_mode,
        read_only_rootfs=True,
        privileged=False,
        cap_drop_all=True,
        no_new_privileges=True,
        memory_bytes=memory,
        memory_swap_bytes=memory_swap,
        nano_cpus=nano_cpus,
        pids_limit=pids,
        workspace_read_only=expected_read_only,
        tmpfs_configured=True,
        unknown_controls=(
            "Docker daemon and inspect transport authenticity",
            "effective seccomp profile and syscall coverage",
            "AppArmor/SELinux policy enforcement for this container",
            "effective namespace isolation and user namespace mapping",
            "host secret exclusion and complete mount propagation",
            "kernel enforcement, cgroup delegation, and runtime escape resistance",
            "network policy outside the Docker daemon's reported configuration",
            "container cleanup after cancellation or supervisor crash",
        ),
    )
