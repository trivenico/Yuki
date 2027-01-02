"""Minimal cross-platform Yuki device heartbeat client.

The client reports bounded hardware metadata only. It does not execute jobs,
accept remote commands, or download models. Credentials are supplied out of
band and must be delivered over HTTPS except for explicit loopback development.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import stat
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse


MAX_RESPONSE_BYTES = 16_384
_DEVICE_TOKEN = re.compile(r"^[A-Za-z0-9_-]{20,256}$")


class _MetadataLineLimitExceeded(ValueError):
    """Proc metadata exceeded a structural byte or line bound."""


def _positive_int(value: Any) -> int | None:
    return value if type(value) is int and 0 < value <= 2**60 else None


def _unescape_mountinfo_path(value: str) -> str:
    """Decode the octal escapes used for path fields in /proc/*/mountinfo."""
    # Decode whitespace before backslashes: a literal path sequence such as
    # "\\040" is encoded as "\\134040" and must remain literal.
    return (
        value.replace("\\040", " ")
        .replace("\\011", "\t")
        .replace("\\012", "\n")
        .replace("\\134", "\\")
    )


def _read_bounded_lines(path: Path, *, max_bytes: int, max_lines: int, encoding: str) -> list[str] | None:
    """Read bounded proc metadata; reject byte or line overflow without truncation."""
    try:
        with path.open("rb") as stream:
            raw = stream.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise _MetadataLineLimitExceeded("proc metadata byte limit exceeded")
        lines = raw.decode(encoding).splitlines()
        if len(lines) > max_lines:
            raise _MetadataLineLimitExceeded("proc metadata line limit exceeded")
        return lines
    except (OSError, UnicodeError):
        return None


def _mountinfo_cgroup_mounts(mountinfo: Path) -> list[tuple[str, str, Path, Path]] | None:
    """Return cgroup mounts; None means structurally oversized metadata."""
    mounts: list[tuple[str, str, Path, Path]] = []
    try:
        lines = _read_bounded_lines(
            mountinfo, max_bytes=1_048_576, max_lines=256, encoding="utf-8"
        )
    except _MetadataLineLimitExceeded:
        return None
    if lines is None:
        return mounts
    for line in lines:
        fields = line.split()
        try:
            separator = fields.index("-")
            if separator < 6 or len(fields) <= separator + 3:
                continue
            filesystem = fields[separator + 1]
            if filesystem not in {"cgroup", "cgroup2"}:
                continue
            root = PurePosixPath(_unescape_mountinfo_path(fields[3]))
            mountpoint = Path(_unescape_mountinfo_path(fields[4]))
            controllers = set(fields[separator + 3].split(","))
            controllers.update(fields[separator + 2].split(","))
            mounts.append((filesystem, ",".join(sorted(controllers)), root, mountpoint))
        except (ValueError, IndexError):
            continue
    return mounts


def _resolve_cgroup_mount(membership: str, hierarchy_root: Path, mountpoint: Path) -> Path | None:
    """Map a hierarchy membership into its mount without escaping the mount."""
    try:
        member = PurePosixPath(membership)
        relative_root = hierarchy_root
        if not member.is_absolute():
            return None
        relative = member.relative_to(relative_root)
        base = mountpoint.resolve()
        candidate = (base.joinpath(*relative.parts)).resolve()
        candidate.relative_to(base)
        return candidate
    except (ValueError, OSError, RuntimeError):
        return None


def _linux_cgroup_paths(
    *, proc_cgroup: Path = Path("/proc/self/cgroup"),
    cgroup_root: Path = Path("/sys/fs/cgroup"),
    mountinfo: Path = Path("/proc/self/mountinfo"),
) -> dict[str, Path]:
    """Resolve process cgroup directories from membership and actual mount metadata."""
    paths: dict[str, Path] = {}
    try:
        lines = _read_bounded_lines(
            proc_cgroup, max_bytes=32_768, max_lines=32, encoding="ascii"
        )
    except _MetadataLineLimitExceeded:
        return paths
    if lines is None:
        return paths
    memberships: dict[str, str] = {}
    for line in lines:
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        controllers, relative = parts[1], parts[2]
        if not relative.startswith("/") or ".." in Path(relative).parts:
            continue
        if not controllers:
            memberships["v2"] = relative
        else:
            for name in ("memory", "cpu", "cpuacct"):
                if name in controllers.split(","):
                    memberships[name] = relative

    mounts = _mountinfo_cgroup_mounts(mountinfo)
    if mounts is None:
        # Do not fall back to guessed hierarchy paths after rejecting a
        # structurally oversized mount table; doing so could report host limits.
        return paths
    for filesystem, controllers, hierarchy_root, mountpoint in mounts:
        if filesystem == "cgroup2" and "v2" in memberships:
            resolved = _resolve_cgroup_mount(memberships["v2"], hierarchy_root, mountpoint)
            if resolved is not None:
                paths["v2"] = resolved
        elif filesystem == "cgroup":
            available = set(controllers.split(","))
            for name in ("memory", "cpu", "cpuacct"):
                if name in memberships and name in available:
                    resolved = _resolve_cgroup_mount(memberships[name], hierarchy_root, mountpoint)
                    if resolved is not None:
                        paths[name] = resolved

    # Compatibility fallback for systems where mountinfo is unavailable.
    if not mounts:
        for name in ("memory", "cpu", "cpuacct"):
            if name in memberships:
                candidate = Path("/sys/fs/cgroup") / name / memberships[name].lstrip("/")
                try:
                    candidate.resolve().relative_to(Path("/sys/fs/cgroup").resolve())
                    paths[name] = candidate
                except (ValueError, OSError, RuntimeError):
                    pass
        if "v2" in memberships:
            candidate = cgroup_root / memberships["v2"].lstrip("/")
            try:
                candidate.resolve().relative_to(cgroup_root.resolve())
                paths["v2"] = candidate
            except (ValueError, OSError, RuntimeError):
                pass
    if not paths.get("v2") and (cgroup_root / "memory.max").exists():
        paths["v2"] = cgroup_root
    return paths


def _read_cgroup_scalar(path: Path) -> str | None:
    """Read a tiny cgroup scalar without allowing unbounded file allocation."""
    try:
        with path.open("r", encoding="ascii") as stream:
            raw = stream.read(129)
        if len(raw) > 128:
            return None
        return raw.strip()
    except (OSError, UnicodeError):
        return None


def _read_cgroup_int(path: Path) -> int | None:
    raw = _read_cgroup_scalar(path)
    if raw is None or raw == "max":
        return None
    try:
        value = int(raw)
        return value if 0 <= value <= 2**60 else None
    except ValueError:
        return None


def _read_cgroup_limit(path: Path, *, unlimited_token: str | None = None) -> tuple[bool, int | None]:
    """Distinguish a known unlimited limit from an unreadable or malformed one."""
    raw = _read_cgroup_scalar(path)
    if raw is None or not raw:
        return False, None
    if unlimited_token is not None and raw == unlimited_token:
        return True, None
    try:
        value = int(raw)
    except ValueError:
        return False, None
    if value < 0:
        return False, None
    # cgroup v1 commonly represents "unlimited" with a very large
    # positive sentinel rather than a textual token.
    if value > 2**60:
        return True, None
    return True, value

def _effective_linux_memory(
    total: int | None, available: int | None, *, paths: dict[str, Path] | None = None,
) -> tuple[int | None, int | None]:
    """Clamp host memory to the process cgroup limit; unknown limits fail closed."""
    paths = paths if paths is not None else _linux_cgroup_paths()
    v2 = paths.get("v2")
    if v2:
        limit_known, limit = _read_cgroup_limit(v2 / "memory.max", unlimited_token="max")
        usage = _read_cgroup_int(v2 / "memory.current")
    else:
        memory = paths.get("memory")
        if memory:
            limit_known, limit = _read_cgroup_limit(memory / "memory.limit_in_bytes")
            usage = _read_cgroup_int(memory / "memory.usage_in_bytes")
        else:
            limit_known, limit, usage = True, None, None

    if not limit_known:
        # A discovered controller with an unreadable or malformed limit is
        # unknown capacity, not evidence that the host budget is available.
        available = 0
    elif limit is not None:
        total = min(total, limit) if total is not None else limit
        # Unknown usage must not be treated as zero: fail closed for
        # schedulers rather than advertising the entire cgroup limit as free.
        remaining = max(0, limit - usage) if usage is not None else 0
        available = min(available, remaining) if available is not None else remaining
    if total is not None and available is not None:
        available = min(available, total)
    return total, available


def _clamp_cpu_quota(affinity: int, *, paths: dict[str, Path]) -> int:
    """Return whole CPUs without rounding fractional capacity upward.

    Kept for compatibility with older capability consumers. New scheduling
    decisions must use millicores so fractional quotas remain representable.
    """
    return _effective_cpu_millicores(affinity=affinity, paths=paths) // 1000


def _effective_cpu_millicores(*, affinity: int | None = None, paths: dict[str, Path] | None = None) -> int:
    """Return conservative CPU capacity in millicores (1000 = one CPU)."""
    if affinity is None:
        try:
            affinity = len(os.sched_getaffinity(0))
        except (AttributeError, OSError):
            detected = os.cpu_count()
            affinity = detected if type(detected) is int and detected > 0 else 0
    # A zero/invalid affinity is not evidence of one available CPU. Keep
    # unknown capacity at zero so schedulers cannot overcommit a constrained
    # process after an unexpected platform/API response.
    if isinstance(affinity, bool) or not isinstance(affinity, int) or affinity <= 0:
        return 0
    if paths is None:
        paths = _linux_cgroup_paths() if sys.platform.startswith("linux") else {}
    capacity = affinity * 1000
    v2 = paths.get("v2")
    if v2:
        # A present cgroup path with an unreadable or malformed quota is
        # unknown capacity, not evidence of an unlimited CPU allocation.
        raw = _read_cgroup_scalar(v2 / "cpu.max")
        if raw is None:
            return 0
        fields = raw.split()
        if len(fields) != 2:
            return 0
        raw_quota, raw_period = fields
        try:
            period = int(raw_period)
            if period <= 0:
                return 0
            if raw_quota == "max":
                return capacity
            if not raw_quota.isdecimal():
                return 0
            quota = int(raw_quota)
            if quota <= 0:
                return 0
            return min(capacity, (quota * 1000) // period)
        except ValueError:
            return 0

    cpu = paths.get("cpu")
    if cpu:
        raw_quota = _read_cgroup_scalar(cpu / "cpu.cfs_quota_us")
        raw_period = _read_cgroup_scalar(cpu / "cpu.cfs_period_us")
        if raw_quota is None or raw_period is None:
            return 0
        try:
            quota = int(raw_quota)
            period = int(raw_period)
        except ValueError:
            return 0
        if period <= 0 or quota < -1 or quota == 0:
            return 0
        # The v1 kernel sentinel -1 means unlimited; all other negative
        # values are malformed and must not silently become unlimited.
        if quota == -1:
            return capacity
        return min(capacity, (quota * 1000) // period)

    return capacity


def _effective_cpu_cores() -> int:
    """Return backward-compatible integer CPU capacity."""
    return _effective_cpu_millicores() // 1000


def _host_memory_bytes() -> tuple[int | None, int | None]:
    """Return physical host RAM, without applying process/container limits."""
    if os.name == "nt":
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            state = MEMORYSTATUSEX()
            state.dwLength = ctypes.sizeof(state)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
                return _positive_int(state.ullTotalPhys), _positive_int(state.ullAvailPhys)
        except (AttributeError, OSError, TypeError):
            pass
    else:
        try:
            page = os.sysconf("SC_PAGE_SIZE")
            total = page * os.sysconf("SC_PHYS_PAGES")
            available = page * os.sysconf("SC_AVPHYS_PAGES")
            total, available = _positive_int(total), _positive_int(available)
            return total, min(available, total) if total is not None and available is not None else available
        except (AttributeError, OSError, ValueError):
            pass
    return None, None


def _memory_bytes() -> tuple[int | None, int | None]:
    """Return effective process RAM limit and remaining available RAM."""
    total, available = _host_memory_bytes()
    if sys.platform.startswith("linux"):
        return _effective_linux_memory(total, available)
    return total, available

def discover_capabilities() -> dict[str, Any]:
    """Return bounded host inventory and explicitly separate effective limits."""
    host_total, host_available = _host_memory_bytes()
    total, available = _memory_bytes()
    cpu_cores = _effective_cpu_cores()
    cpu_millicores = _effective_cpu_millicores()
    host_cpu_cores = _positive_int(os.cpu_count())
    result: dict[str, Any] = {
        "os": platform.system()[:80],
        "architecture": platform.machine()[:80],
        # Legacy names remain aliases of effective capacity for existing schedulers.
        "cpu_cores": cpu_cores,
        "cpu_millicores": cpu_millicores,
        "effective_cpu_cores": cpu_cores,
        "effective_cpu_millicores": cpu_millicores,
    }
    if host_cpu_cores is not None and host_cpu_cores <= 4096:
        result["host_cpu_cores"] = host_cpu_cores
        result["host_cpu_millicores"] = host_cpu_cores * 1000
    if host_total is not None:
        result["host_ram_total_bytes"] = host_total
    if host_available is not None and (host_total is None or host_available <= host_total):
        result["host_ram_available_bytes"] = host_available
    if total is not None:
        result["ram_total_bytes"] = total
        result["effective_ram_limit_bytes"] = total
    if available is not None and (total is None or available <= total):
        result["ram_available_bytes"] = available
        result["effective_ram_available_bytes"] = available
    try:
        free = shutil.disk_usage(Path.home()).free
        if _positive_int(free) is not None:
            result["storage_free_bytes"] = free
    except OSError:
        pass
    # GPU enumeration is deliberately optional and does not invoke shell tools.
    try:
        import pynvml  # type: ignore[import-not-found]
        pynvml.nvmlInit()
        gpus = []
        try:
            for index in range(min(pynvml.nvmlDeviceGetCount(), 8)):
                handle = pynvml.nvmlDeviceGetHandleByIndex(index)
                memory = pynvml.nvmlDeviceGetMemoryInfo(handle)
                raw_name = pynvml.nvmlDeviceGetName(handle)
                name = raw_name.decode("utf-8", "replace") if isinstance(raw_name, bytes) else str(raw_name)
                gpus.append({
                    "name": name[:80],
                    "vendor": "NVIDIA",
                    "memory_total_bytes": int(memory.total),
                    "memory_available_bytes": int(memory.free),
                })
        finally:
            pynvml.nvmlShutdown()
        if gpus:
            result["gpus"] = gpus
    except (ImportError, Exception):
        # Hardware discovery must never prevent CPU-only agent operation.
        pass
    return result


class DeviceAgentClient:
    def __init__(
        self,
        endpoint: str,
        token: str,
        *,
        sequence_path: str | Path,
        timeout_seconds: float = 10.0,
        opener=None,
    ):
        if not isinstance(endpoint, str) or not endpoint or endpoint != endpoint.strip():
            raise ValueError("invalid device endpoint")
        try:
            parsed = urlparse(endpoint)
            hostname = parsed.hostname
            # Never accept credentials in an endpoint URL. Device credentials
            # are sent only in the Authorization header to the validated host.
            if parsed.username is not None or parsed.password is not None:
                raise ValueError("invalid device endpoint")
            _ = parsed.port  # Force validation of malformed/out-of-range ports.
        except ValueError as exc:
            raise ValueError("invalid device endpoint") from exc
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or not hostname
            or parsed.query
            or parsed.fragment
            or any(ord(char) < 0x20 or char.isspace() for char in endpoint)
        ):
            raise ValueError("invalid device endpoint")
        if parsed.scheme != "https" and hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("device endpoint must use HTTPS")
        if not isinstance(token, str) or not _DEVICE_TOKEN.fullmatch(token):
            raise ValueError("invalid device credential")
        if not 1 <= timeout_seconds <= 60:
            raise ValueError("timeout must be between 1 and 60 seconds")
        self.endpoint = endpoint.rstrip("/") + "/v1/devices/heartbeat"
        self.token = token
        self.sequence_path = Path(sequence_path).expanduser()
        self.timeout_seconds = timeout_seconds
        self.opener = opener or urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ssl.create_default_context())
        )

    def _next_sequence(self) -> int:
        """Advance the durable sequence under an OS-level inter-process lock."""
        self.sequence_path.parent.mkdir(parents=True, exist_ok=True)
        # Reject symlink redirection before opening, then use O_NOFOLLOW
        # where the platform provides it to close the check/open race.
        try:
            if self.sequence_path.is_symlink():
                raise RuntimeError("device sequence state is unavailable")
        except OSError as exc:
            raise RuntimeError("device sequence state is unavailable") from exc
        flags = os.O_CREAT | os.O_RDWR
        flags |= getattr(os, "O_NOFOLLOW", 0)
        if os.name == "nt":
            flags |= getattr(os, "O_BINARY", 0)
        try:
            descriptor = os.open(self.sequence_path, flags, 0o600)
        except OSError as exc:
            raise RuntimeError("device sequence state is unavailable") from exc
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise RuntimeError("device sequence state is unavailable")
            try:
                if hasattr(os, "fchmod"):
                    os.fchmod(descriptor, 0o600)
                else:
                    os.chmod(self.sequence_path, 0o600)
            except OSError:
                # Do not continue if private permissions cannot be enforced.
                raise RuntimeError("device sequence state is unavailable")
            if os.name == "nt":
                import msvcrt

                # Serialize first-use initialization before inspecting or
                # seeding an empty file; otherwise concurrent clients race.
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_LOCK, 1)
                if os.fstat(descriptor).st_size == 0:
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    os.write(descriptor, b"0")
                    os.fsync(descriptor)
            else:
                import fcntl

                fcntl.flock(descriptor, fcntl.LOCK_EX)
            with os.fdopen(descriptor, "r+", encoding="ascii", closefd=True) as state:
                descriptor = -1
                raw = state.read().strip()
                try:
                    current = int(raw) if raw else 0
                except ValueError as exc:
                    raise RuntimeError(
                        "device sequence state is unreadable; refusing unsafe reset"
                    ) from exc
                if not 0 <= current < 2**63 - 1:
                    raise RuntimeError("device sequence exhausted or invalid")
                next_value = current + 1
                state.seek(0)
                state.truncate()
                state.write(str(next_value))
                state.flush()
                os.fsync(state.fileno())
                return next_value
        except OSError as exc:
            raise RuntimeError("device sequence state is unavailable") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    def send_heartbeat(self, capabilities: dict[str, Any] | None = None, *, status: str = "idle") -> dict[str, Any]:
        if status not in {"idle", "busy", "degraded"}:
            raise ValueError("invalid status")
        payload = {
            "sequence": self._next_sequence(),
            "status": status,
            "capabilities": capabilities if capabilities is not None else discover_capabilities(),
        }
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        if len(body) > 16_000:
            raise ValueError("heartbeat payload too large")
        request = urllib.request.Request(
            self.endpoint, data=body, method="POST",
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"},
        )
        try:
            response = self.opener.open(request, timeout=self.timeout_seconds)
            try:
                data = response.read(MAX_RESPONSE_BYTES + 1)
                if len(data) > MAX_RESPONSE_BYTES:
                    raise RuntimeError("device API response too large")
                result = json.loads(data.decode("utf-8"))
            finally:
                response.close()
        except urllib.error.HTTPError as exc:
            if exc.code in {400, 401, 403, 404, 413, 429}:
                raise RuntimeError(f"device API rejected heartbeat ({exc.code})") from None
            raise RuntimeError(f"device API unavailable ({exc.code})") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError("device API connection failed") from exc
        heartbeat = result.get("heartbeat") if isinstance(result, dict) else None
        if not isinstance(heartbeat, dict) or heartbeat.get("sequence") != payload["sequence"]:
            raise RuntimeError("device API returned an invalid heartbeat acknowledgement")
        return heartbeat

    def run(self, *, interval_seconds: int = 30, once: bool = False) -> None:
        if not 15 <= interval_seconds <= 300:
            raise ValueError("heartbeat interval must be between 15 and 300 seconds")
        while True:
            self.send_heartbeat()
            if once:
                return
            time.sleep(interval_seconds)


def main(argv: list[str] | None = None) -> int:
    """Run the standalone heartbeat client using the native OS credential vault."""
    parser = argparse.ArgumentParser(description="Yuki paired-device heartbeat client")
    parser.add_argument("--endpoint", default=os.environ.get("YUKI_DEVICE_ENDPOINT"))
    parser.add_argument("--device-id", required=True)
    parser.add_argument("--interval", type=int, default=30)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--sequence-file", default=os.environ.get(
        "YUKI_DEVICE_SEQUENCE_FILE", str(Path.home() / ".yuki" / "device-sequence")
    ))
    args = parser.parse_args(argv)
    if not args.endpoint:
        parser.error("set YUKI_DEVICE_ENDPOINT")
    try:
        from core.config import load_config
        from core.device_credential_store import DeviceCredentialStore
        from core.local_owner_identity import load_or_create_local_owner_id

        config = load_config()
        owner_id = load_or_create_local_owner_id(config.get("workspace"))
        token = DeviceCredentialStore(owner_id).get_token(args.device_id)
        client = DeviceAgentClient(args.endpoint, token, sequence_path=args.sequence_file)
        client.run(interval_seconds=args.interval, once=args.once)
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        # Credential backend details and bearer tokens must never reach stderr.
        print(f"yuki-device-agent: operation failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
