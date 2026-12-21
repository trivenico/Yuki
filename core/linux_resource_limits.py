"""Read-only, bounded Linux cgroup resource-limit discovery.

The returned values describe effective process limits, not host capacity.
Malformed or inaccessible controller data is ignored; callers retain safe
platform fallbacks and must not infer unlimited capacity from missing data.
"""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
import re


def _unescape_mount(value: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), value)


def _read(path: Path, limit: int = 4096) -> str | None:
    try:
        with path.open("r", encoding="ascii") as stream:
            value = stream.read(limit + 1)
        return value if len(value) <= limit else None
    except (OSError, UnicodeError):
        return None


def _membership(text: str) -> dict[str, tuple[str, ...]]:
    result = {}
    for line in text.splitlines()[:128]:
        parts = line.split(":", 2)
        if len(parts) != 3 or not parts[2].startswith("/") or ".." in PurePosixPath(parts[2]).parts:
            continue
        controllers = tuple(item for item in parts[1].split(",") if item)
        result["v2" if parts[0] == "0" and not controllers else "v1:" + ",".join(controllers)] = (parts[2], controllers)
    return result


def _mounts(text: str):
    result = []
    for line in text.splitlines()[:256]:
        halves = line.split(" - ", 1)
        if len(halves) != 2:
            continue
        left, right = halves[0].split(), halves[1].split()
        if len(left) < 6 or len(right) < 3:
            continue
        fs_type = right[0]
        if fs_type not in {"cgroup", "cgroup2"}:
            continue
        root, point = _unescape_mount(left[3]), _unescape_mount(left[4])
        options = set(left[5].split(",")) | set(right[2].split(","))
        result.append((fs_type, root, point, options))
    return result


def _controller_path(membership: str, mounts, *, fs_type: str, controller: str | None):
    member = PurePosixPath(membership)
    for kind, root, point, options in mounts:
        if kind != fs_type or (controller and controller not in options):
            continue
        mount_root = PurePosixPath(root)
        try:
            relative = member.relative_to(mount_root)
        except ValueError:
            continue
        candidate = Path(point).joinpath(*relative.parts)
        try:
            resolved_point = Path(point).resolve(strict=False)
            resolved = candidate.resolve(strict=False)
            if os.path.commonpath((str(resolved_point), str(resolved))) != str(resolved_point):
                continue
        except (OSError, ValueError):
            continue
        return resolved
    return None


def _integer(path: Path) -> int | None:
    value = _read(path, 128)
    if value is None:
        return None
    value = value.strip()
    if not value.isascii() or not value.isdecimal():
        return None
    number = int(value)
    return number if 0 <= number <= 2**60 else None


def _cpu_pair(value: str | None) -> tuple[int, int] | None:
    if value is None:
        return None
    parts = value.split()
    if len(parts) != 2 or parts[0] == "max":
        return None
    try:
        quota, period = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if quota <= 0 or period <= 0 or quota > 2**60 or period > 2**60:
        return None
    return quota, period


def discover_linux_limits(
    *, cgroup_file: str | Path = "/proc/self/cgroup",
    mountinfo_file: str | Path = "/proc/self/mountinfo",
) -> dict[str, int]:
    """Return validated memory_limit_bytes, memory_current_bytes and cpu_millicores."""
    cgroup_text = _read(Path(cgroup_file), 16_384)
    mount_text = _read(Path(mountinfo_file), 65_536)
    if cgroup_text is None or mount_text is None:
        return {}
    memberships, mounts = _membership(cgroup_text), _mounts(mount_text)
    result: dict[str, int] = {}

    v2 = memberships.get("v2")
    if v2:
        path = _controller_path(v2[0], mounts, fs_type="cgroup2", controller=None)
        if path:
            maximum = _read(path / "memory.max", 128)
            if maximum and maximum.strip().isdecimal():
                value = int(maximum.strip())
                if 0 < value <= 2**60:
                    result["memory_limit_bytes"] = value
            current = _integer(path / "memory.current")
            if current is not None:
                result["memory_current_bytes"] = current
            pair = _cpu_pair(_read(path / "cpu.max", 128))
            if pair:
                quota, period = pair
                result["cpu_millicores"] = quota * 1000 // period
    else:
        memory_entry = next((v for k, v in memberships.items() if k.startswith("v1:") and "memory" in v[1]), None)
        cpu_entry = next((v for k, v in memberships.items() if k.startswith("v1:") and "cpu" in v[1]), None)
        if memory_entry:
            path = _controller_path(memory_entry[0], mounts, fs_type="cgroup", controller="memory")
            if path:
                value = _integer(path / "memory.limit_in_bytes")
                if value is not None and value < 2**60:
                    result["memory_limit_bytes"] = value
                current = _integer(path / "memory.usage_in_bytes")
                if current is not None:
                    result["memory_current_bytes"] = current
        if cpu_entry:
            path = _controller_path(cpu_entry[0], mounts, fs_type="cgroup", controller="cpu")
            if path:
                quota = _integer(path / "cpu.cfs_quota_us")
                period = _integer(path / "cpu.cfs_period_us")
                if quota and period and quota > 0 and period > 0:
                    result["cpu_millicores"] = quota * 1000 // period
    return {key: value for key, value in result.items() if 0 <= value <= 2**60}
