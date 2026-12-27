"""Read-only discovery of effective host and container resource capacity.

The probe never shells out and bounds every pseudo-file read. Host totals and
effective process limits are reported separately so schedulers cannot mistake
the host's capacity for the capacity available to this process.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import os
from pathlib import Path
from typing import Callable


_MAX_COUNTER = 2**63 - 1
_MAX_FILE_BYTES = 4096


@dataclass(frozen=True)
class EffectiveResources:
    host_memory_bytes: int | None
    host_memory_available_bytes: int | None
    memory_limit_bytes: int | None
    memory_current_bytes: int | None
    effective_memory_available_bytes: int | None
    host_cpu_count: int | None
    affinity_cpu_count: int | None
    cpu_quota_millicores: int | None
    effective_cpu_millicores: int | None
    cgroup_version: int | None

    def as_dict(self) -> dict[str, int | None]:
        return asdict(self)


def _positive_int(value: object, *, allow_zero: bool = False) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    minimum = 0 if allow_zero else 1
    if parsed < minimum or parsed > _MAX_COUNTER:
        return None
    return parsed


def _read_text(path: Path) -> str | None:
    try:
        with path.open("r", encoding="ascii", errors="strict") as handle:
            value = handle.read(_MAX_FILE_BYTES + 1)
        if len(value) > _MAX_FILE_BYTES:
            return None
        return value.strip()
    except (OSError, UnicodeError, ValueError):
        return None


def _read_limit(path: Path, *, host_bound: int | None) -> int | None:
    raw = _read_text(path)
    if raw is None or raw == "max":
        return None
    value = _positive_int(raw)
    if value is None or (host_bound is not None and value > host_bound):
        return None
    return value


def _host_memory(sysconf: Callable[[str], int] | None) -> tuple[int | None, int | None]:
    if not callable(sysconf):
        return None, None
    try:
        pages = _positive_int(sysconf("SC_PHYS_PAGES"))
        page_size = _positive_int(sysconf("SC_PAGE_SIZE"))
        available_pages = _positive_int(sysconf("SC_AVPHYS_PAGES"), allow_zero=True)
    except (OSError, ValueError, TypeError, AttributeError):
        return None, None
    if pages is None or page_size is None or pages > _MAX_COUNTER // page_size:
        return None, None
    total = pages * page_size
    available = None
    if available_pages is not None and available_pages <= pages:
        available = available_pages * page_size
    return total, available


def _cpu_quota_v2(root: Path, cpu_bound: int | None) -> int | None:
    raw = _read_text(root / "cpu.max")
    if not raw:
        return None
    fields = raw.split()
    if len(fields) != 2 or fields[0] == "max":
        return None
    quota = _positive_int(fields[0])
    period = _positive_int(fields[1])
    if quota is None or period is None:
        return None
    millicores = max(1, (quota * 1000) // period)
    if cpu_bound is not None:
        millicores = min(millicores, cpu_bound * 1000)
    return millicores


def _cpu_quota_v1(root: Path, cpu_bound: int | None) -> int | None:
    quota_raw = _read_text(root / "cpu" / "cpu.cfs_quota_us")
    period_raw = _read_text(root / "cpu" / "cpu.cfs_period_us")
    quota = _positive_int(quota_raw)
    period = _positive_int(period_raw)
    if quota is None or period is None:
        return None
    millicores = max(1, (quota * 1000) // period)
    if cpu_bound is not None:
        millicores = min(millicores, cpu_bound * 1000)
    return millicores


def discover_effective_resources(
    *,
    cgroup_root: str | os.PathLike[str] = "/sys/fs/cgroup",
    sysconf: Callable[[str], int] | None = None,
    cpu_count: Callable[[], int | None] | None = None,
    cpu_affinity: Callable[[], object] | None = None,
) -> EffectiveResources:
    """Return conservative host and effective limits without executing commands.

    cgroup_root is injectable for deterministic tests. The probe supports the
    common cgroup-v2 unified layout and cgroup-v1 memory/cpu controller layout.
    Missing, inaccessible, unlimited, malformed or implausible values fall
    back to portable host/affinity measurements.
    """
    sysconf_fn = sysconf if sysconf is not None else getattr(os, "sysconf", None)
    cpu_count_fn = cpu_count or os.cpu_count
    affinity_fn = cpu_affinity
    if affinity_fn is None:
        affinity_fn = getattr(os, "sched_getaffinity", None)

    host_memory, host_available = _host_memory(sysconf_fn)
    try:
        host_cpus = _positive_int(cpu_count_fn())
    except (OSError, ValueError, TypeError):
        host_cpus = None

    affinity_cpus = None
    if callable(affinity_fn):
        try:
            affinity = (
                affinity_fn(0)
                if affinity_fn is getattr(os, "sched_getaffinity", None)
                else affinity_fn()
            )
            affinity_cpus = _positive_int(len(affinity))
        except (OSError, ValueError, TypeError):
            affinity_cpus = None
    if host_cpus is not None and affinity_cpus is not None:
        affinity_cpus = min(host_cpus, affinity_cpus)

    cpu_bound = affinity_cpus if affinity_cpus is not None else host_cpus
    root = Path(cgroup_root)
    v2_memory_limit = _read_limit(root / "memory.max", host_bound=host_memory)
    v2_memory_current = _positive_int(_read_text(root / "memory.current"), allow_zero=True)
    if host_memory is not None and v2_memory_current is not None and v2_memory_current > host_memory:
        v2_memory_current = None
    v2_cpu = _cpu_quota_v2(root, cpu_bound)

    cgroup_version = None
    memory_limit = None
    memory_current = None
    cpu_quota = None
    if v2_memory_limit is not None or v2_memory_current is not None or v2_cpu is not None:
        cgroup_version = 2
        memory_limit, memory_current, cpu_quota = (
            v2_memory_limit, v2_memory_current, v2_cpu
        )
    else:
        v1_memory_limit = _read_limit(
            root / "memory" / "memory.limit_in_bytes", host_bound=host_memory
        )
        v1_memory_current = _positive_int(
            _read_text(root / "memory" / "memory.usage_in_bytes"),
            allow_zero=True,
        )
        if host_memory is not None and v1_memory_current is not None and v1_memory_current > host_memory:
            v1_memory_current = None
        v1_cpu = _cpu_quota_v1(root, cpu_bound)
        if v1_memory_limit is not None or v1_memory_current is not None or v1_cpu is not None:
            cgroup_version = 1
            memory_limit, memory_current, cpu_quota = (
                v1_memory_limit, v1_memory_current, v1_cpu
            )

    effective_memory = host_available
    if memory_limit is not None:
        remaining = max(0, memory_limit - (memory_current or 0))
        effective_memory = remaining if effective_memory is None else min(effective_memory, remaining)

    affinity_millicores = affinity_cpus * 1000 if affinity_cpus is not None else (
        host_cpus * 1000 if host_cpus is not None else None
    )
    effective_cpu = affinity_millicores
    if cpu_quota is not None:
        effective_cpu = cpu_quota if effective_cpu is None else min(effective_cpu, cpu_quota)

    return EffectiveResources(
        host_memory_bytes=host_memory,
        host_memory_available_bytes=host_available,
        memory_limit_bytes=memory_limit,
        memory_current_bytes=memory_current,
        effective_memory_available_bytes=effective_memory,
        host_cpu_count=host_cpus,
        affinity_cpu_count=affinity_cpus,
        cpu_quota_millicores=cpu_quota,
        effective_cpu_millicores=effective_cpu,
        cgroup_version=cgroup_version,
    )
