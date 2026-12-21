"""Conservative hardware profiling for resource-aware Yuki startup.

Profiles are planning hints, not operating-system memory limits. Micro marks
model loading as disallowed; callers must enforce that policy before constructing
a provider. The profile itself only reports hardware and recommended limits.
"""
from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from dataclasses import asdict, dataclass

from core.linux_resource_limits import discover_linux_limits

_GIB = 1024 ** 3


@dataclass(frozen=True)
class ResourceProfile:
    name: str
    total_memory_bytes: int | None
    model_loading_allowed: bool
    recommended_model_memory_bytes: int
    max_context_tokens: int
    max_concurrent_tasks: int
    voice_recommended: bool
    detection: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _detect_cgroup_memory_limit_bytes(paths=None) -> int | None:
    """Return a finite Linux cgroup memory limit when one is exposed."""
    if paths is None and sys.platform.startswith("linux"):
        # Prefer the mount-aware cgroup resolver shared with device capacity
        # discovery. Keep the legacy direct-path probes as a conservative
        # compatibility fallback for restricted proc/mount namespaces.
        discovered = discover_linux_limits().get("memory_limit_bytes")
        if type(discovered) is int and 0 < discovered < (1 << 60):
            return discovered
    candidates = paths if paths is not None else (
        Path("/sys/fs/cgroup/memory.max"),
        Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"),
    )
    limits = []
    for path in candidates:
        try:
            raw = path.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            continue
        if not raw.isdigit():
            continue
        value = int(raw)
        # cgroup v1 commonly reports a huge sentinel when no limit is set.
        if 0 < value < (1 << 60):
            limits.append(value)
    return min(limits) if limits else None


def detect_total_memory_bytes() -> int | None:
    """Return the conservative physical-RAM/container-memory ceiling."""
    if os.name == "nt":
        class _MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(status)
        try:
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                value = int(status.ullTotalPhys)
                return value if value > 0 else None
        except (AttributeError, OSError, TypeError, ValueError):
            return None
        return None

    physical_total = None
    try:
        page_size = int(os.sysconf("SC_PAGE_SIZE"))
        page_count = int(os.sysconf("SC_PHYS_PAGES"))
        candidate = page_size * page_count
        if page_size > 0 and page_count > 0:
            physical_total = candidate
    except (AttributeError, OSError, TypeError, ValueError):
        pass

    cgroup_limit = _detect_cgroup_memory_limit_bytes() if sys.platform.startswith("linux") else None
    known_limits = [value for value in (physical_total, cgroup_limit) if value is not None]
    return min(known_limits) if known_limits else None


def build_resource_profile(total_memory_bytes: int | None = None) -> ResourceProfile:
    """Select a bounded default profile from physical RAM or an injected value."""
    detected = total_memory_bytes is None
    total = detect_total_memory_bytes() if detected else total_memory_bytes
    if total is not None and (type(total) is not int or total <= 0):
        raise ValueError("total_memory_bytes must be a positive integer or None.")
    source = "detected" if detected else "provided"

    if total is None:
        return ResourceProfile(
            "unknown", None, False, 0, 512, 1, False,
            "Physical memory could not be measured; model loading is disabled by default.",
        )
    if total <= _GIB:
        return ResourceProfile(
            "micro", total, False, 0, 512, 1, False,
            f"{source} memory ceiling; deterministic local mode only.",
        )
    if total <= 4 * _GIB:
        return ResourceProfile(
            "lite", total, True, 768 * 1024 ** 2, 1024, 1, False,
            f"{source} memory ceiling; use only a separately verified tiny quantized model.",
        )
    if total <= 16 * _GIB:
        return ResourceProfile(
            "standard", total, True, 4 * _GIB, 4096, 2, False,
            f"{source} memory ceiling; model fit must still be benchmarked.",
        )
    return ResourceProfile(
        "workstation", total, True, 12 * _GIB, 8192, 4, True,
        f"{source} physical memory; model fit must still be benchmarked.",
    )
