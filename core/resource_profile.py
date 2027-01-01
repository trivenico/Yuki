"""Conservative hardware profiling for resource-aware Yuki startup.

Profiles are planning hints, not operating-system memory limits. A profile may
recommend against model loading, but callers must still enforce runtime memory
budgets before constructing a provider or loading model weights.
"""
from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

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


def _cgroup_memory_limit_paths(cgroup_text: str, mountinfo_text: str) -> tuple[Path, ...]:
    """Resolve this process's memory controller files from procfs mount metadata."""
    groups: dict[str, str] = {}
    for line in cgroup_text.splitlines()[:128]:
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        hierarchy, controllers, member_path = parts
        pure_path = Path(member_path)
        if not member_path.startswith("/") or ".." in pure_path.parts:
            continue
        if hierarchy == "0" and not controllers:
            groups["cgroup2"] = member_path
        elif "memory" in controllers.split(","):
            groups["cgroup"] = member_path

    def unescape_mount_field(value: str) -> str:
        return value.replace("\\040", " ").replace("\\011", "\t").replace("\\134", "\\")

    candidates: list[Path] = []
    for line in mountinfo_text.splitlines()[:256]:
        fields = line.split()
        try:
            separator = fields.index("-")
            if separator < 6 or len(fields) <= separator + 3:
                continue
            filesystem = fields[separator + 1]
            root = unescape_mount_field(fields[3])
            mountpoint = Path(unescape_mount_field(fields[4]))
            super_options = fields[separator + 3].split(",")
            mount_options = fields[5].split(",")
        except (IndexError, ValueError):
            continue

        if filesystem == "cgroup2":
            member_path = groups.get("cgroup2")
            filename = "memory.max"
        elif filesystem == "cgroup" and "memory" in set(super_options + mount_options):
            member_path = groups.get("cgroup")
            filename = "memory.limit_in_bytes"
        else:
            continue
        if member_path is None:
            continue

        root = root.rstrip("/") or "/"
        if member_path == "/":
            # In a cgroup namespace, procfs reports the namespace root even
            # when mountinfo exposes a non-root host cgroup mount root.
            relative = ""
        elif root == "/":
            relative = member_path.lstrip("/")
        elif member_path == root:
            relative = ""
        elif member_path.startswith(root + "/"):
            relative = member_path[len(root) + 1:]
        else:
            continue
        relative_parts = Path(relative).parts
        if ".." in relative_parts:
            continue
        candidates.append(mountpoint.joinpath(*relative_parts, filename))

    return tuple(dict.fromkeys(candidates))


def _detect_cgroup_memory_limit_bytes(paths=None) -> int | None:
    """Return the smallest finite memory limit for this process's cgroup."""
    if paths is None:
        candidates = []
        try:
            cgroup_text = Path("/proc/self/cgroup").read_text(encoding="ascii")
            mountinfo_text = Path("/proc/self/mountinfo").read_text(encoding="ascii")
            candidates.extend(_cgroup_memory_limit_paths(cgroup_text, mountinfo_text))
        except (OSError, UnicodeError):
            pass
        candidates.extend((
            Path("/sys/fs/cgroup/memory.max"),
            Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"),
        ))
    else:
        candidates = paths
    limits = []
    for path in candidates:
        try:
            raw = path.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            continue
        if not raw.isdigit():
            continue
        value = int(raw)
        if 0 < value < (1 << 60):
            limits.append(value)
    return min(limits) if limits else None


def detect_total_memory_bytes() -> int | None:
    """Return a conservative physical-RAM/container-memory ceiling."""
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

    cgroup_limit = (
        _detect_cgroup_memory_limit_bytes()
        if sys.platform.startswith("linux") else None
    )
    known_limits = [
        value for value in (physical_total, cgroup_limit)
        if value is not None
    ]
    return min(known_limits) if known_limits else None


def build_resource_profile(total_memory_bytes: int | None = None) -> ResourceProfile:
    """Select a bounded planning profile from RAM or an injected test value."""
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
