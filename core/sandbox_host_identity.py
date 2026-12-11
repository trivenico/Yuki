"""Read-only Linux host identity observations for sandbox reconciliation.

This module never signals, launches, or authorizes a process. Its observations
are useful only when collected by a trusted host supervisor and bound to a
fresh lifecycle version; they are not an isolation or cleanup attestation.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import uuid

_BOOT_ID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_MAX_PROC_STAT_BYTES = 4096


@dataclass(frozen=True, slots=True)
class LinuxProcessIdentityObservation:
    pid: int
    start_time_ticks: int
    host_boot_id: str


def read_linux_host_boot_id(*, proc_root: str | Path = "/proc") -> str:
    """Read and normalize the kernel boot ID from the trusted procfs mount."""
    path = Path(proc_root) / "sys/kernel/random/boot_id"
    try:
        raw = path.read_text(encoding="ascii")
    except (OSError, UnicodeError):
        raise RuntimeError("sandbox_host_boot_id_unavailable") from None
    value = raw.strip()
    if not _BOOT_ID.fullmatch(value):
        raise RuntimeError("sandbox_host_boot_id_invalid")
    return str(uuid.UUID(value))


def read_linux_process_start_time_ticks(
    pid: int, *, proc_root: str | Path = "/proc",
) -> int:
    """Read Linux /proc/<pid>/stat field 22 without trusting comm delimiters."""
    if type(pid) is not int or not 1 <= pid <= 2_147_483_647:
        raise ValueError("sandbox_process_pid_invalid")
    path = Path(proc_root) / str(pid) / "stat"
    try:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_PROC_STAT_BYTES + 1)
    except OSError:
        raise RuntimeError("sandbox_process_identity_unavailable") from None
    if len(raw) > _MAX_PROC_STAT_BYTES or not raw or b"\\x00" in raw:
        raise RuntimeError("sandbox_process_stat_invalid")
    try:
        text = raw.decode("ascii").strip()
        parsed_pid, separator, remainder = text.partition(" (")
        closing = remainder.rfind(")")
        if not separator or closing < 1 or int(parsed_pid) != pid:
            raise ValueError
        # remainder starts with field 3 (state); field 22 is offset 19.
        fields = remainder[closing + 1:].split()
        if len(fields) < 20:
            raise ValueError
        start_ticks = int(fields[19], 10)
    except (UnicodeError, ValueError, TypeError):
        raise RuntimeError("sandbox_process_stat_invalid") from None
    if start_ticks < 0:
        raise RuntimeError("sandbox_process_start_time_invalid")
    return start_ticks


def observe_linux_process_identity(
    pid: int, *, expected_start_time_ticks: int | None = None,
    proc_root: str | Path = "/proc",
) -> LinuxProcessIdentityObservation:
    """Return current-boot process identity, rejecting PID reuse when pinned."""
    boot_id = read_linux_host_boot_id(proc_root=proc_root)
    start_ticks = read_linux_process_start_time_ticks(pid, proc_root=proc_root)
    # Detect a host reboot racing the two procfs reads. This does not prevent
    # process exit/reuse immediately afterwards; callers still need fresh
    # observations at the point of any later action.
    if read_linux_host_boot_id(proc_root=proc_root) != boot_id:
        raise RuntimeError("sandbox_host_boot_changed_during_observation")
    if expected_start_time_ticks is not None:
        if type(expected_start_time_ticks) is not int or expected_start_time_ticks < 0:
            raise ValueError("sandbox_process_expected_start_time_invalid")
        if start_ticks != expected_start_time_ticks:
            raise RuntimeError("sandbox_process_identity_mismatch")
    return LinuxProcessIdentityObservation(
        pid=pid, start_time_ticks=start_ticks, host_boot_id=boot_id,
    )
