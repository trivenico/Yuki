"""Atomic, private scheduler heartbeat snapshots for external monitoring."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import tempfile
from typing import Any

_MAX_HEALTH_BYTES = 64 * 1024


def write_health_snapshot(path: str | Path, health: Any) -> None:
    """Atomically publish a minimal scheduler health snapshot (mode 0600)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = asdict(health)
    payload["heartbeat_at"] = datetime.now(timezone.utc).isoformat()
    encoded = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(encoded) > _MAX_HEALTH_BYTES:
        raise ValueError("Scheduler health snapshot exceeds the size limit.")
    descriptor, temporary = tempfile.mkstemp(prefix=".yuki-health-", dir=str(target.parent))
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        try:
            directory_fd = os.open(target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            pass
    except Exception:
        try:
            os.close(descriptor)
        except OSError:
            pass
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def read_health_snapshot(path: str | Path, *, stale_after_seconds: float = 30.0,
                         now: datetime | None = None) -> dict[str, Any] | None:
    """Read a bounded regular file; report stale status without trusting file status."""
    if isinstance(stale_after_seconds, bool) or not isinstance(stale_after_seconds, (int, float)) or stale_after_seconds <= 0:
        raise ValueError("stale_after_seconds must be positive.")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _MAX_HEALTH_BYTES:
            raise ValueError("Scheduler health snapshot is not a bounded regular file.")
        with os.fdopen(descriptor, "rb") as stream:
            raw = stream.read(_MAX_HEALTH_BYTES + 1)
        if len(raw) > _MAX_HEALTH_BYTES:
            raise ValueError("Scheduler health snapshot exceeds the size limit.")
    except Exception:
        try:
            os.close(descriptor)
        except OSError:
            pass
        raise
    try:
        payload = json.loads(raw.decode("utf-8"))
        heartbeat = datetime.fromisoformat(payload["heartbeat_at"])
        if heartbeat.tzinfo is None:
            raise ValueError
    except (KeyError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Scheduler health snapshot is malformed.") from exc
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError("now must be timezone-aware.")
    age = max(0.0, (current.astimezone(timezone.utc) - heartbeat.astimezone(timezone.utc)).total_seconds())
    payload["heartbeat_age_seconds"] = age
    if age > stale_after_seconds:
        payload["status"] = "stale"
    return payload
