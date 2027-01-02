"""Read-only cgroup v2 limit observations; never an execution attestation."""
from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from core.linux_mount_evidence import collect_linux_mount_snapshot
from core.sandbox_runtime import SandboxRuntimeError

_MAX_CONTROL_FILE = 4096
_CONTROLLER_RE = re.compile(r"^[a-z0-9_]+$")
_LIMIT_RE = re.compile(r"^(max|[0-9]+)$")


@dataclass(frozen=True)
class CgroupV2Limits:
    cgroup_path: str
    available_controllers: tuple[str, ...]
    cpu_quota: int | None
    cpu_period: int
    memory_max_bytes: int | None
    memory_current_bytes: int | None
    memory_swap_max_bytes: int | None
    pids_max: int | None
    unknown_controls: tuple[str, ...]
    observed_sources: tuple[str, ...]
    attested: bool = False


def _read_control(path: Path) -> str:
    descriptor = None
    try:
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(str(path), flags)
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise SandboxRuntimeError("cgroup control is not a regular file")
        raw = os.read(descriptor, _MAX_CONTROL_FILE + 1)
    except SandboxRuntimeError:
        raise
    except OSError as exc:
        raise SandboxRuntimeError("required cgroup control is unavailable") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if len(raw) > _MAX_CONTROL_FILE:
        raise SandboxRuntimeError("cgroup control exceeds its size limit")
    try:
        return raw.decode("ascii", errors="strict").strip()
    except UnicodeError as exc:
        raise SandboxRuntimeError("cgroup control is not valid ASCII") from exc


def _safe_cgroup_directory(root: Path, membership: str) -> Path:
    if type(membership) is not str or not membership.startswith("/"):
        raise SandboxRuntimeError("cgroup membership must be an absolute v2 path")
    parts = membership.split("/")[1:]
    if any(part in ("", ".", "..") for part in parts):
        raise SandboxRuntimeError("cgroup membership path is not canonical")
    current = root
    for part in parts:
        current = current / part
        try:
            metadata = current.lstat()
        except OSError as exc:
            raise SandboxRuntimeError("cgroup membership directory is unavailable") from exc
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise SandboxRuntimeError("cgroup membership contains a symlink or non-directory")
    return current


def _parse_limit(value: str, label: str) -> int | None:
    if not _LIMIT_RE.fullmatch(value):
        raise SandboxRuntimeError("cgroup " + label + " limit is malformed")
    if value == "max":
        return None
    if len(value) > 20:
        raise SandboxRuntimeError("cgroup " + label + " limit is oversized")
    return int(value)


def _parse_cpu_max(value: str) -> tuple[int | None, int]:
    fields = value.split()
    if len(fields) != 2 or not _LIMIT_RE.fullmatch(fields[0]) or not re.fullmatch(r"[0-9]{1,20}", fields[1]):
        raise SandboxRuntimeError("cgroup cpu.max is malformed")
    period = int(fields[1])
    if period <= 0:
        raise SandboxRuntimeError("cgroup cpu.max period must be positive")
    quota = None if fields[0] == "max" else _parse_limit(fields[0], "CPU")
    if quota is not None and quota <= 0:
        raise SandboxRuntimeError("cgroup CPU quota must be positive or unlimited")
    return quota, period


def _resolve_cgroup_v2_mount(
    membership: str,
    *,
    pid: int,
    proc_root: str,
) -> tuple[Path, str]:
    """Resolve membership through the target process mountinfo root/mountpoint."""
    if type(membership) is not str or not membership.startswith("/"):
        raise SandboxRuntimeError("cgroup membership must be an absolute v2 path")
    parts = membership.split("/")[1:]
    if any(part in ("", ".", "..") for part in parts):
        raise SandboxRuntimeError("cgroup membership path is not canonical")
    snapshot = collect_linux_mount_snapshot(pid, proc_root=proc_root)
    candidates = []
    for entry in snapshot.entries:
        if entry.filesystem_type != "cgroup2":
            continue
        mount_root = entry.root.rstrip("/") or "/"
        if mount_root == "/":
            relative = membership.lstrip("/")
        elif membership == mount_root:
            relative = ""
        elif membership.startswith(mount_root + "/"):
            relative = membership[len(mount_root) + 1:]
        else:
            continue
        candidates.append((len(mount_root), Path(entry.mount_point), relative))
    if not candidates:
        raise SandboxRuntimeError("no cgroup v2 mount contains the process membership")
    specificity = max(item[0] for item in candidates)
    best = [item for item in candidates if item[0] == specificity]
    if len(best) != 1:
        raise SandboxRuntimeError("cgroup v2 mount resolution is ambiguous")
    _, root, relative = best[0]
    if not root.is_absolute() or any(part in (".", "..") for part in root.parts):
        raise SandboxRuntimeError("cgroup v2 mount point must be canonical and absolute")
    current = Path(root.anchor)
    for part in root.parts[1:]:
        current = current / part
        try:
            metadata = current.lstat()
        except OSError as exc:
            raise SandboxRuntimeError("cgroup v2 mount point is unavailable") from exc
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise SandboxRuntimeError("cgroup v2 mount point contains a symlink or non-directory")
    return root, "/" + relative if relative else "/"


def inspect_cgroup_v2_limits(
    membership: str,
    *,
    cgroup_root: str = "/sys/fs/cgroup",
    pid: int | None = None,
    proc_root: str = "/proc",
) -> CgroupV2Limits:
    """Inspect leaf controls, optionally resolving nested/bind mounts via mountinfo.

    Without pid, the explicit cgroup_root behavior is retained for compatibility.
    With pid, the process mountinfo determines the actual cgroup2 mount point.
    Observations are not enforcement attestations.
    """
    if os.name != "posix":
        raise SandboxRuntimeError("cgroup v2 inspection requires a POSIX host")
    reported_membership = membership
    used_mountinfo = pid is not None
    if pid is not None:
        if type(pid) is not int or pid <= 0:
            raise SandboxRuntimeError("process ID must be a positive integer")
        if type(proc_root) is not str or not proc_root or not os.path.isabs(proc_root):
            raise SandboxRuntimeError("procfs root must be an absolute path")
        root, resolved_membership = _resolve_cgroup_v2_mount(
            membership, pid=pid, proc_root=proc_root
        )
        membership = resolved_membership
    else:
        if type(cgroup_root) is not str or not cgroup_root or not os.path.isabs(cgroup_root):
            raise SandboxRuntimeError("cgroup root must be an absolute path")
        root = Path(cgroup_root)
    try:
        root_info = root.lstat()
    except OSError as exc:
        raise SandboxRuntimeError("cgroup v2 root is unavailable") from exc
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise SandboxRuntimeError("cgroup v2 root must be a non-symlink directory")
    leaf = _safe_cgroup_directory(root, membership)

    controllers = tuple(sorted(_read_control(leaf / "cgroup.controllers").split()))
    if any(not _CONTROLLER_RE.fullmatch(item) for item in controllers) or len(set(controllers)) != len(controllers):
        raise SandboxRuntimeError("cgroup controller list is malformed")
    cpu_quota, cpu_period = _parse_cpu_max(_read_control(leaf / "cpu.max"))
    memory_max = _parse_limit(_read_control(leaf / "memory.max"), "memory")
    memory_current = _parse_limit(_read_control(leaf / "memory.current"), "memory current")
    swap_max = _parse_limit(_read_control(leaf / "memory.swap.max"), "memory swap")
    pids_max = _parse_limit(_read_control(leaf / "pids.max"), "pids")

    unknown = (
        "whether controllers are enabled for this cgroup subtree",
        "whether limits are enforced against the intended workload process",
        "CPU weight and burst policy",
        "memory pressure, OOM behavior, and descendant aggregation",
        "I/O and disk quotas",
        "cgroup delegation and writable control-file exposure",
        "host-side process identity binding",
    )
    return CgroupV2Limits(
        cgroup_path=reported_membership,
        available_controllers=controllers,
        cpu_quota=cpu_quota,
        cpu_period=cpu_period,
        memory_max_bytes=memory_max,
        memory_current_bytes=memory_current,
        memory_swap_max_bytes=swap_max,
        pids_max=pids_max,
        unknown_controls=unknown,
        observed_sources=(
            *(("procfs:mountinfo",) if used_mountinfo else ()),
            "cgroup2:cgroup.controllers",
            "cgroup2:cpu.max",
            "cgroup2:memory.max",
            "cgroup2:memory.current",
            "cgroup2:memory.swap.max",
            "cgroup2:pids.max",
        ),
        attested=False,
    )
