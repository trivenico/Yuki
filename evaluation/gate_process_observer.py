"""Fail-closed Linux gate-process identity observation.

This composes existing pidfd, procfs namespace/credential, and descriptor-pinned
cgroup v2 readers. It returns a point-in-time observation only. The caller must
supply container ID, host PID, and cgroup path obtained from its trusted runtime
lifecycle record; this module does not independently attest Docker metadata or
make the observation atomic with a later exec.
"""
from __future__ import annotations

import os
from core.gate_process_identity import ObservedGateProcessIdentity
from core.execution_gate_docker_lifecycle import (
    CreatedGateContainer,
    DockerGateContainerClient,
)
from evaluation.cgroup_v2_fd import open_pinned_cgroup_directory, pinned_cgroup_contains_pid
from evaluation.cgroup_v2_membership import verify_process_cgroup_membership_pinned
from evaluation.linux_namespace_isolation import inspect_linux_process_isolation
from evaluation.linux_process_identity import PinnedLinuxProcess


def _read_pid_namespace_inode(pid: int) -> int:
    """Read /proc/<pid>/ns/pid inode using descriptor-relative procfs access."""
    flags = os.O_RDONLY
    for name in ("O_CLOEXEC", "O_NOFOLLOW", "O_NONBLOCK", "O_DIRECTORY"):
        flag = getattr(os, name, 0)
        if not flag:
            raise OSError("required Linux open flag is unavailable: " + name)
        flags |= flag
    proc_fd = os.open("/proc", flags)
    process_fd = -1
    namespace_fd = -1
    try:
        process_fd = os.open(str(pid), flags, dir_fd=proc_fd)
        namespace_fd = os.open("ns", flags, dir_fd=process_fd)
        info = os.stat("pid", dir_fd=namespace_fd, follow_symlinks=True)
        if info.st_ino <= 0:
            raise ValueError("PID namespace inode is invalid")
        return info.st_ino
    finally:
        for descriptor in (namespace_fd, process_fd, proc_fd):
            if descriptor >= 0:
                os.close(descriptor)


def observe_gate_process_identity(
    *,
    container_id: str,
    host_pid: int,
    expected_host_pid: int,
    expected_relative_cgroup_path: str,
    trusted_cgroup_mount_root_fd: int,
    expected_uid: int,
    expected_gid: int,
) -> ObservedGateProcessIdentity:
    """Observe and cross-check a gate process against trusted runtime inputs.

    The host PID and cgroup path must come from the same trusted container
    lifecycle record as container_id. The cgroup mount-root FD must already be
    authenticated by the supervisor. No path-based cgroup-root discovery is
    performed here. UID/GID checks require all real/effective/saved/fs IDs to
    equal the expected values. PID start time and pidfd liveness are checked
    around the observations to reject ordinary PID-reuse races.
    """
    if type(host_pid) is not int or host_pid <= 0:
        raise ValueError("host_pid must be a positive integer")
    if type(expected_host_pid) is not int or expected_host_pid <= 0:
        raise ValueError("expected_host_pid must be a positive integer")
    if host_pid != expected_host_pid:
        raise ProcessLookupError("observed host PID differs from runtime lifecycle PID")
    if type(expected_uid) is not int or not 0 <= expected_uid < 2**32:
        raise ValueError("expected_uid is invalid")
    if type(expected_gid) is not int or not 0 <= expected_gid < 2**32:
        raise ValueError("expected_gid is invalid")

    with PinnedLinuxProcess.open(host_pid) as process:
        isolation = inspect_linux_process_isolation(process)
        if isolation.uid != (expected_uid,) * 4:
            raise PermissionError("gate process UID mapping differs from expected UID")
        if isolation.gid != (expected_gid,) * 4:
            raise PermissionError("gate process GID mapping differs from expected GID")

        membership = verify_process_cgroup_membership_pinned(
            host_pid,
            trusted_mount_root_fd=trusted_cgroup_mount_root_fd,
            expected_relative_path=expected_relative_cgroup_path,
        )
        if not membership.verified or membership.process_start_time != process.start_time_ticks:
            raise ProcessLookupError("gate process cgroup membership is not verified")

        with open_pinned_cgroup_directory(
            trusted_cgroup_mount_root_fd, expected_relative_cgroup_path
        ) as cgroup:
            if not pinned_cgroup_contains_pid(cgroup, host_pid):
                raise ProcessLookupError("gate PID is absent from pinned cgroup")
            cgroup_info = os.fstat(cgroup.fileno())

        namespace_inode = _read_pid_namespace_inode(host_pid)
        if not process.verify():
            raise ProcessLookupError("gate process exited during identity observation")
        if _read_pid_namespace_inode(host_pid) != namespace_inode:
            raise ProcessLookupError("gate PID namespace changed during identity observation")

        # Recheck cgroup membership after namespace inspection. This remains a
        # point-in-time observation; only a blocked process and a later
        # independent observer can close the verification-to-exec race.
        with open_pinned_cgroup_directory(
            trusted_cgroup_mount_root_fd, expected_relative_cgroup_path
        ) as cgroup:
            if not pinned_cgroup_contains_pid(cgroup, host_pid):
                raise ProcessLookupError("gate process left its expected cgroup")
            if os.fstat(cgroup.fileno()).st_ino != cgroup_info.st_ino:
                raise ProcessLookupError("pinned cgroup inode changed during observation")

        return ObservedGateProcessIdentity(
            container_id=container_id,
            pid=host_pid,
            pid_start_time_ticks=process.start_time_ticks,
            uid=expected_uid,
            gid=expected_gid,
            pid_namespace_inode=namespace_inode,
            cgroup_inode=cgroup_info.st_ino,
        )



def observe_gate_container_process_identity(
    docker_client: DockerGateContainerClient,
    container: CreatedGateContainer,
    *,
    expected_labels: dict[str, str],
    expected_image: str,
    expected_relative_cgroup_path: str,
    trusted_cgroup_mount_root_fd: int,
    expected_uid: int,
    expected_gid: int,
) -> ObservedGateProcessIdentity:
    """Inspect the exact created container, then bind its PID to kernel checks.

    The Docker client must be constructed by the trusted host supervisor and
    bound to its configured local daemon socket. Do not accept a caller-built
    GateContainerRuntimeIdentity as proof of provenance: it is an ordinary
    Python value and can be fabricated by any code in this process.
    """
    if not isinstance(docker_client, DockerGateContainerClient):
        raise TypeError("trusted Docker lifecycle client is required")
    if not isinstance(container, CreatedGateContainer):
        raise TypeError("created gate container record is required")
    runtime_identity = docker_client.inspect_running_identity(
        container,
        expected_labels=expected_labels,
        expected_image=expected_image,
    )
    return observe_gate_process_identity(
        container_id=runtime_identity.container_id,
        host_pid=runtime_identity.host_pid,
        expected_host_pid=runtime_identity.host_pid,
        expected_relative_cgroup_path=expected_relative_cgroup_path,
        trusted_cgroup_mount_root_fd=trusted_cgroup_mount_root_fd,
        expected_uid=expected_uid,
        expected_gid=expected_gid,
    )
