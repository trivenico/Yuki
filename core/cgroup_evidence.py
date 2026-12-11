"""Read-only cgroup v2 limit observations; never an execution attestation."""
from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from fractions import Fraction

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
    return quota, period


def inspect_cgroup_v2_limits(
    membership: str,
    *,
    cgroup_root: str = "/sys/fs/cgroup",
) -> CgroupV2Limits:
    """Inspect selected leaf controls without asserting that the kernel enforces them."""
    if os.name != "posix":
        raise SandboxRuntimeError("cgroup v2 inspection requires a POSIX host")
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

    controllers = tuple(sorted(_read_control(root / "cgroup.controllers").split()))
    if any(not _CONTROLLER_RE.fullmatch(item) for item in controllers) or len(set(controllers)) != len(controllers):
        raise SandboxRuntimeError("cgroup controller list is malformed")
    cpu_quota, cpu_period = _parse_cpu_max(_read_control(leaf / "cpu.max"))
    memory_max = _parse_limit(_read_control(leaf / "memory.max"), "memory")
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
        cgroup_path=membership,
        available_controllers=controllers,
        cpu_quota=cpu_quota,
        cpu_period=cpu_period,
        memory_max_bytes=memory_max,
        memory_swap_max_bytes=swap_max,
        pids_max=pids_max,
        unknown_controls=unknown,
        observed_sources=("cgroup2:cgroup.controllers", "cgroup2:cpu.max", "cgroup2:memory.max", "cgroup2:memory.swap.max", "cgroup2:pids.max"),
        attested=False,
    )


@dataclass(frozen=True)
class CgroupV2HierarchyLimits:
    """Leaf and ancestor resource limits; still diagnostic, never attested."""

    cgroup_path: str
    ancestor_paths: tuple[str, ...]
    effective_cpu_quota: int | None
    effective_cpu_period: int
    effective_memory_max_bytes: int | None
    effective_memory_swap_max_bytes: int | None
    effective_pids_max: int | None
    controller_enablement: tuple[tuple[str, tuple[str, ...]], ...]
    unknown_controls: tuple[str, ...]
    observed_sources: tuple[str, ...]
    attested: bool = False


def inspect_cgroup_v2_hierarchy_limits(
    membership: str,
    *,
    cgroup_root: str = "/sys/fs/cgroup",
) -> CgroupV2HierarchyLimits:
    """Calculate conservative effective limits across root-to-leaf ancestors.

    For CPU, the smallest quota/period ratio wins. For memory, swap, and PIDs,
    the smallest finite limit wins. Required controllers must be available at
    the root and enabled for each descendant subtree. All reads remain
    diagnostic observations and do not prove process attachment or enforcement.
    """
    if os.name != "posix":
        raise SandboxRuntimeError("cgroup v2 inspection requires a POSIX host")
    if type(cgroup_root) is not str or not cgroup_root or not os.path.isabs(cgroup_root):
        raise SandboxRuntimeError("cgroup root must be an absolute path")
    if type(membership) is not str or not membership.startswith("/"):
        raise SandboxRuntimeError("cgroup membership must be an absolute v2 path")
    parts = membership.split("/")[1:]
    if any(part in ("", ".", "..") for part in parts):
        raise SandboxRuntimeError("cgroup membership path is not canonical")

    root = Path(cgroup_root)
    try:
        root_info = root.lstat()
    except OSError as exc:
        raise SandboxRuntimeError("cgroup v2 root is unavailable") from exc
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise SandboxRuntimeError("cgroup v2 root must be a non-symlink directory")

    root_controllers = tuple(sorted(_read_control(root / "cgroup.controllers").split()))
    if any(not _CONTROLLER_RE.fullmatch(item) for item in root_controllers) or len(set(root_controllers)) != len(root_controllers):
        raise SandboxRuntimeError("cgroup controller list is malformed")
    required = frozenset({"cpu", "memory", "pids"})
    if not required <= set(root_controllers):
        raise SandboxRuntimeError("required cgroup v2 controllers are unavailable")

    paths = ["/"]
    current = root
    for part in parts:
        current = current / part
        try:
            info = current.lstat()
        except OSError as exc:
            raise SandboxRuntimeError("cgroup hierarchy directory is unavailable") from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise SandboxRuntimeError("cgroup hierarchy contains a symlink or non-directory")
        paths.append(paths[-1].rstrip("/") + "/" + part)

    enabled_records: list[tuple[str, tuple[str, ...]]] = []
    for index, relative in enumerate(paths[:-1]):
        directory = root if relative == "/" else root.joinpath(*relative.strip("/").split("/"))
        enabled_raw = _read_control(directory / "cgroup.subtree_control").split()
        if any(not re.fullmatch(r"\\+?[a-z0-9_]+", item) for item in enabled_raw):\n            raise SandboxRuntimeError("cgroup subtree controller state is malformed")\n        enabled = tuple(sorted(item.lstrip("+") for item in enabled_raw))
        if any(not _CONTROLLER_RE.fullmatch(item) for item in enabled) or len(set(enabled)) != len(enabled):
            raise SandboxRuntimeError("cgroup subtree controller state is malformed")
        if not required <= set(enabled):
            raise SandboxRuntimeError("required controllers are not enabled throughout the cgroup hierarchy")
        enabled_records.append((relative, enabled))

    cpu_limits: list[tuple[int | None, int]] = []
    memory_limits: list[int | None] = []
    swap_limits: list[int | None] = []
    pids_limits: list[int | None] = []
    sources: list[str] = []
    for relative in paths:
        directory = root if relative == "/" else root.joinpath(*relative.strip("/").split("/"))
        quota, period = _parse_cpu_max(_read_control(directory / "cpu.max"))
        cpu_limits.append((quota, period))
        memory_limits.append(_parse_limit(_read_control(directory / "memory.max"), "memory"))
        swap_limits.append(_parse_limit(_read_control(directory / "memory.swap.max"), "memory swap"))
        pids_limits.append(_parse_limit(_read_control(directory / "pids.max"), "pids"))
        prefix = "cgroup2:" + relative
        sources.extend((
            prefix + ":cpu.max", prefix + ":memory.max",
            prefix + ":memory.swap.max", prefix + ":pids.max",
        ))

    finite_cpu = [(quota, period) for quota, period in cpu_limits if quota is not None]
    effective_cpu = min(finite_cpu, key=lambda item: Fraction(item[0], item[1])) if finite_cpu else (None, cpu_limits[-1][1])

    def minimum_finite(values: list[int | None]) -> int | None:
        finite = [value for value in values if value is not None]
        return min(finite) if finite else None

    return CgroupV2HierarchyLimits(
        cgroup_path=membership,
        ancestor_paths=tuple(paths),
        effective_cpu_quota=effective_cpu[0],
        effective_cpu_period=effective_cpu[1],
        effective_memory_max_bytes=minimum_finite(memory_limits),
        effective_memory_swap_max_bytes=minimum_finite(swap_limits),
        effective_pids_max=minimum_finite(pids_limits),
        controller_enablement=tuple(enabled_records),
        unknown_controls=(
            "process membership may change after observation",
            "kernel enforcement and workload process attachment are not independently proven",
            "cgroup delegation and writable control-file exposure",
            "memory and CPU burst/pressure behavior",
            "I/O and disk quotas",
        ),
        observed_sources=tuple(sources),
        attested=False,
    )
