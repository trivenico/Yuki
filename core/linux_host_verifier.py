"""Linux host-side sandbox observation and policy comparison.

This service is intentionally diagnostic-only until mount, network, LSM,
runtime identity, and trust-root checks are implemented and independently
validated. It never signs evidence or authorizes workload execution.
"""
from __future__ import annotations

from dataclasses import dataclass

from core.cgroup_evidence import CgroupV2Limits, inspect_cgroup_v2_limits
from core.linux_host_evidence import LinuxProcessSnapshot, collect_linux_process_snapshot
from core.sandbox_policy import SandboxPolicy, SandboxPolicyError
from core.sandbox_runtime import SandboxRuntimeError


@dataclass(frozen=True)
class LinuxHostVerificationResult:
    """Policy comparisons and explicit gaps from host-side kernel observations."""

    pid: int
    process_start_time_ticks: int
    process: LinuxProcessSnapshot
    cgroup: CgroupV2Limits
    observed_controls: tuple[tuple[str, bool], ...]
    failed_controls: tuple[str, ...]
    unknown_controls: tuple[str, ...]
    eligible_for_execution: bool = False
    signed_evidence: bool = False


def inspect_linux_sandbox_process(
    pid: int,
    policy: SandboxPolicy,
    *,
    proc_root: str = "/proc",
    cgroup_root: str = "/sys/fs/cgroup",
) -> LinuxHostVerificationResult:
    """Compare available procfs/cgroup observations with requested policy.

    This is not an attestation. The supplied procfs/cgroup roots must be mounted
    and protected by a separately trusted host service. Missing observations
    become unknown; they are never treated as successful controls.
    """
    if not isinstance(policy, SandboxPolicy):
        raise TypeError("policy must be SandboxPolicy")
    try:
        policy.validate()
    except SandboxPolicyError as exc:
        raise SandboxRuntimeError("sandbox policy is invalid") from exc

    process = collect_linux_process_snapshot(pid, proc_root=proc_root)
    if process.cgroup_v2_path is None:
        raise SandboxRuntimeError("process has no cgroup v2 membership")
    cgroup = inspect_cgroup_v2_limits(process.cgroup_v2_path, cgroup_root=cgroup_root)

    observed: dict[str, bool] = {}
    failed: list[str] = []
    unknown = list(process.unknown_controls + cgroup.unknown_controls)

    checks = {
        "run_as_non_root": process.effective_uid != 0 and process.effective_gid != 0,
        "no_new_privileges": process.no_new_privileges == 1,
        "seccomp_filter_mode": process.seccomp_mode == 2,
        "drop_all_capabilities": int(process.effective_capabilities_hex, 16) == 0,
    }
    for name, passed in checks.items():
        observed[name] = passed
        if not passed:
            failed.append(name)

    cpu_limit = policy.cpu_millis
    if cgroup.cpu_quota is None:
        observed["cpu_quota_within_policy"] = False
        failed.append("cpu_quota_within_policy")
    else:
        observed["cpu_quota_within_policy"] = (
            cgroup.cpu_quota * 1000 <= cpu_limit * cgroup.cpu_period
        )
        if not observed["cpu_quota_within_policy"]:
            failed.append("cpu_quota_within_policy")

    expected_memory = policy.memory_mb * 1024 * 1024
    observed["memory_limit_within_policy"] = (
        cgroup.memory_max_bytes is not None
        and cgroup.memory_max_bytes <= expected_memory
    )
    if not observed["memory_limit_within_policy"]:
        failed.append("memory_limit_within_policy")

    observed["swap_disabled"] = cgroup.memory_swap_max_bytes == 0
    if not observed["swap_disabled"]:
        failed.append("swap_disabled")

    observed["process_limit_within_policy"] = (
        cgroup.pids_max is not None and cgroup.pids_max <= policy.max_processes
    )
    if not observed["process_limit_within_policy"]:
        failed.append("process_limit_within_policy")

    # These require independent mount/network/LSM/runtime inspection and cannot
    # be inferred from procfs status or cgroup files.
    unknown.extend((
        "rootless runtime identity and user namespace mapping",
        "namespace isolation relative to trusted host namespaces",
        "read-only root and source mount topology",
        "network namespace policy and host/metadata reachability",
        "seccomp filter contents and syscall coverage",
        "AppArmor/SELinux profile attachment and enforcement",
        "runtime socket, device, and host-secret exposure",
        "cgroup controller enablement, delegation, and descendant coverage",
        "runtime image identity and immutable image digest",
        "process-tree lifecycle and teardown verification",
        "host procfs and cgroup mount authenticity",
    ))

    return LinuxHostVerificationResult(
        pid=process.pid,
        process_start_time_ticks=process.start_time_ticks,
        process=process,
        cgroup=cgroup,
        observed_controls=tuple(sorted(observed.items())),
        failed_controls=tuple(dict.fromkeys(failed)),
        unknown_controls=tuple(dict.fromkeys(unknown)),
        eligible_for_execution=False,
        signed_evidence=False,
    )
