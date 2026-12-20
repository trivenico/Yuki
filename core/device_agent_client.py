"""Cross-platform, redirect-safe paired-device heartbeat client.

The client reports bounded hardware metadata only. It never accepts remote
commands or downloads models. Sequence allocation is serialized across
processes; bearer credentials are sent only to the configured HTTPS origin
(or explicit loopback HTTP for development).
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import socket
import ssl
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from core.linux_resource_limits import discover_linux_limits

MAX_RESPONSE_BYTES = 16_384
MAX_REQUEST_BYTES = 16_000
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


def _positive_int(value: Any) -> int | None:
    return value if type(value) is int and 0 < value <= 2**60 else None


def _memory_bytes() -> tuple[int | None, int | None]:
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
            return _positive_int(total), _positive_int(available)
        except (AttributeError, OSError, ValueError):
            pass
    return None, None


def discover_capabilities() -> dict[str, Any]:
    """Return conservative, privacy-minimal host capabilities."""
    total, available = _memory_bytes()
    cpu_count = os.cpu_count() or 1
    cpu_millicores = cpu_count * 1000
    limits: dict[str, int] = {}
    if sys.platform.startswith("linux"):
        try:
            affinity = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else cpu_count
            cpu_millicores = max(0, min(cpu_count, affinity, 4096)) * 1000
            limits = discover_linux_limits()
            if "cpu_millicores" in limits:
                cpu_millicores = min(cpu_millicores, limits["cpu_millicores"])
        except (OSError, ValueError):
            limits = {}
    result: dict[str, Any] = {
        "os": platform.system()[:80],
        "architecture": platform.machine()[:80],
        "cpu_cores": cpu_millicores // 1000,
        "cpu_millicores": cpu_millicores,
    }
    cgroup_total = limits.get("memory_limit_bytes")
    cgroup_current = limits.get("memory_current_bytes")
    if cgroup_total is not None:
        total = min(total, cgroup_total) if total is not None else cgroup_total
        if cgroup_current is not None:
            remaining = max(0, cgroup_total - cgroup_current)
            available = min(available, remaining) if available is not None else remaining
        else:
            # An enforced limit with unknown usage is not safe free capacity.
            available = 0
    if total is not None:
        result["ram_total_bytes"] = total
    if available is not None and (total is None or available <= total):
        result["ram_available_bytes"] = available
    try:
        free = shutil.disk_usage(Path.home()).free
        if _positive_int(free) is not None:
            result["storage_free_bytes"] = free
    except OSError:
        pass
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
                    "name": name[:80], "vendor": "NVIDIA",
                    "memory_total_bytes": int(memory.total),
                    "memory_available_bytes": int(memory.free),
                })
        finally:
            pynvml.nvmlShutdown()
        if gpus:
            result["gpus"] = gpus
    except Exception:
        # Optional hardware discovery must never prevent CPU-only operation.
        pass
    return result


def _validate_endpoint(endpoint: str) -> str:
    if (
        not isinstance(endpoint, str) or not endpoint
        or endpoint != endpoint.strip()
        or any(ord(char) < 32 or char.isspace() for char in endpoint)
        or len(endpoint) > 2048
    ):
        raise ValueError("invalid device endpoint")
    try:
        parsed = urlsplit(endpoint)
        hostname = parsed.hostname
        # Accessing .port also validates malformed/out-of-range port syntax.
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("invalid device endpoint") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc or not hostname
        or parsed.username is not None or parsed.password is not None
        or parsed.query or parsed.fragment
    ):
        raise ValueError("invalid device endpoint")
    if parsed.scheme != "https" and hostname.lower() not in _LOOPBACK:
        raise ValueError("device endpoint must use HTTPS")
    return endpoint.rstrip("/") + "/v1/devices/heartbeat"


@contextmanager
def _sequence_lock(lock_path: Path):
    """Exclusive advisory lock shared by processes on Windows, macOS and Linux."""
    lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    created = False
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(
            str(lock_path), os.O_CREAT | os.O_EXCL | flags,
            0o600,
        )
        created = True
    except FileExistsError:
        try:
            descriptor = os.open(str(lock_path), flags)
        except OSError as exc:
            raise RuntimeError("device sequence lock is unavailable") from exc
    handle = os.fdopen(descriptor, "r+b", buffering=0)
    try:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise RuntimeError("device sequence lock is not a regular file")
        if os.name == "posix":
            try:
                os.chmod(lock_path, 0o600)
            except OSError as exc:
                raise RuntimeError("device sequence lock permissions are unsafe") from exc
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            if os.fstat(handle.fileno()).st_size == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield created
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield created
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Reject every redirect, including same-origin redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class DeviceAgentClient:
    def __init__(
        self,
        endpoint: str,
        token: str,
        *,
        sequence_path: str | Path,
        timeout_seconds: float = 10.0,
    ):
        self.endpoint = _validate_endpoint(endpoint)
        if (
            not isinstance(token, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{20,256}", token)
        ):
            raise ValueError("invalid device credential")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not 1 <= timeout_seconds <= 60
        ):
            raise ValueError("timeout must be between 1 and 60 seconds")
        self.token = token
        self.sequence_path = Path(sequence_path).expanduser()
        self.timeout_seconds = float(timeout_seconds)
        # No caller-supplied opener is accepted: authenticated requests must
        # always use the redirect-denying handler below.
        self.opener = urllib.request.build_opener(
            _NoRedirect(),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        )

    def _next_sequence(self) -> int:
        path = self.sequence_path
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock_path = path.with_name(path.name + ".lock")
        with _sequence_lock(lock_path) as first_lock_creation:
            try:
                state_info = path.lstat()
                if not stat.S_ISREG(state_info.st_mode):
                    raise RuntimeError("device sequence state is not a regular file")
                if os.name == "posix":
                    try:
                        os.chmod(path, 0o600)
                    except OSError as exc:
                        raise RuntimeError("device sequence state permissions are unsafe") from exc
                raw = path.read_text(encoding="ascii")
            except FileNotFoundError:
                # A missing state file is valid only on the first-ever use of
                # this lock path. If state disappears later, fail closed rather
                # than silently rolling the server's high-water mark backwards.
                if not first_lock_creation:
                    raise RuntimeError(
                        "device sequence state is missing; refusing unsafe reset"
                    ) from None
                current = 0
            except (UnicodeError, OSError) as exc:
                raise RuntimeError(
                    "device sequence state is unreadable; refusing unsafe reset"
                ) from exc
            else:
                try:
                    if not raw or raw.strip() != raw or not raw.isascii():
                        raise ValueError("invalid sequence encoding")
                    current = int(raw)
                except ValueError as exc:
                    raise RuntimeError(
                        "device sequence state is unreadable; refusing unsafe reset"
                    ) from exc
            if type(current) is not int or not 0 <= current < 2**63 - 1:
                raise RuntimeError("device sequence exhausted or invalid")
            next_value = current + 1
            temporary_name = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="ascii", newline="",
                    prefix=path.name + ".", suffix=".tmp",
                    dir=str(path.parent), delete=False,
                ) as temporary:
                    temporary_name = temporary.name
                    try:
                        os.chmod(temporary_name, 0o600)
                    except OSError:
                        pass
                    temporary.write(str(next_value))
                    temporary.flush()
                    os.fsync(temporary.fileno())
                os.replace(temporary_name, path)
                temporary_name = None
                if os.name != "nt":
                    directory_fd = os.open(str(path.parent), os.O_RDONLY)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
            except OSError as exc:
                raise RuntimeError("device sequence state could not be committed") from exc
            finally:
                if temporary_name is not None:
                    try:
                        os.unlink(temporary_name)
                    except OSError:
                        pass
            return next_value

    def send_heartbeat(
        self, capabilities: dict[str, Any] | None = None, *, status: str = "idle",
    ) -> dict[str, Any]:
        if status not in {"idle", "busy", "degraded"}:
            raise ValueError("invalid status")
        if capabilities is not None and not isinstance(capabilities, dict):
            raise ValueError("capabilities must be an object")
        payload = {
            "sequence": self._next_sequence(),
            "status": status,
            "capabilities": capabilities if capabilities is not None else discover_capabilities(),
        }
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        if len(body) > MAX_REQUEST_BYTES:
            raise ValueError("heartbeat payload too large")
        request = urllib.request.Request(
            self.endpoint, data=body, method="POST",
            headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
            },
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
            # Redirects are rejected just like every other unsuccessful status.
            if exc.code in {301, 302, 303, 307, 308}:
                raise RuntimeError("device API redirect rejected") from None
            if exc.code in {400, 401, 403, 404, 413, 429}:
                raise RuntimeError(f"device API rejected heartbeat ({exc.code})") from None
            raise RuntimeError(f"device API unavailable ({exc.code})") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError("device API connection failed") from exc
        if not isinstance(result, dict) or result.get("sequence") != payload["sequence"]:
            raise RuntimeError("device API returned an invalid heartbeat acknowledgement")
        return result

    def run(self, *, interval_seconds: int = 30, once: bool = False) -> None:
        if type(interval_seconds) is not int or not 15 <= interval_seconds <= 300:
            raise ValueError("heartbeat interval must be between 15 and 300 seconds")
        if type(once) is not bool:
            raise ValueError("once must be a boolean")
        while True:
            self.send_heartbeat()
            if once:
                return
            time.sleep(interval_seconds)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Yuki paired-device heartbeat client")
    parser.add_argument("--endpoint", default=os.environ.get("YUKI_DEVICE_ENDPOINT"))
    parser.add_argument("--interval", type=int, default=30)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--sequence-file", default=os.environ.get(
        "YUKI_DEVICE_SEQUENCE_FILE", str(Path.home() / ".yuki" / "device-sequence")
    ))
    args = parser.parse_args(argv)
    token = os.environ.get("YUKI_DEVICE_TOKEN")
    if not args.endpoint or not token:
        parser.error("set YUKI_DEVICE_ENDPOINT and YUKI_DEVICE_TOKEN")
    try:
        client = DeviceAgentClient(
            args.endpoint, token, sequence_path=args.sequence_file,
        )
        client.run(interval_seconds=args.interval, once=args.once)
    except (ValueError, RuntimeError) as exc:
        print(f"yuki-device-agent: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
