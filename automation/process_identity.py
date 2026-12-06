"""Linux process identity primitives for trusted host supervisors.

PID values are never sufficient on their own: identities include the host,
boot, process start ticks, process group, and session. This module does not
terminate processes and is not a sandbox.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import signal
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ProcessIdentity:
    host_id: str
    boot_id: str
    pid: int
    start_ticks: int
    process_group_id: int
    session_id: int


def _canonical_host_id(host_id: str) -> str:
    if (not isinstance(host_id, str) or not host_id or host_id != host_id.strip()
            or len(host_id) > 200
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in host_id)):
        raise ValueError("host_id must be canonical bounded text")
    return host_id


def _boot_id() -> str:
    value = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    if not value or len(value) > 64:
        raise RuntimeError("kernel boot identity is unavailable")
    return value


def _process_start_ticks(pid: int) -> int:
    raw = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    # comm is parenthesized but may itself contain spaces or parentheses.
    closing = raw.rfind(")")
    if closing < 0:
        raise RuntimeError("kernel process identity is malformed")
    fields_from_state = raw[closing + 2 :].split()
    # /proc stat field 22 (starttime); state is field 3.
    if len(fields_from_state) <= 19:
        raise RuntimeError("kernel process identity is incomplete")
    return int(fields_from_state[19])


def capture_process_identity(*, host_id: str, pid: int) -> ProcessIdentity:
    """Capture an already-started POSIX process on this Linux host."""
    host = _canonical_host_id(host_id)
    if type(pid) is not int or pid <= 1:
        raise ValueError("pid must be an integer greater than one")
    if not Path("/proc").is_dir() or not Path("/proc/sys/kernel/random/boot_id").exists():
        raise NotImplementedError("process identity capture requires Linux procfs")
    start_ticks = _process_start_ticks(pid)
    pgid = os.getpgid(pid)
    session_id = os.getsid(pid)
    if pgid != pid or session_id != pid:
        raise ValueError("child must own its dedicated process group and session")
    return ProcessIdentity(
        host_id=host,
        boot_id=_boot_id(),
        pid=pid,
        start_ticks=start_ticks,
        process_group_id=pgid,
        session_id=session_id,
    )


def process_group_is_stopped(identity: ProcessIdentity, *, host_id: str) -> bool:
    """Return true only when the captured host/boot/process group is absent.

    An identity mismatch, reused PID, unavailable procfs, or any inspection
    error fails closed. The host_id argument must come from operator config.
    """
    try:
        expected_host = _canonical_host_id(host_id)
        if not isinstance(identity, ProcessIdentity) or identity.host_id != expected_host:
            return False
        if _boot_id() != identity.boot_id:
            return False
        if (type(identity.pid) is not int or identity.pid <= 1
                or type(identity.start_ticks) is not int or identity.start_ticks <= 0
                or type(identity.process_group_id) is not int
                or type(identity.session_id) is not int):
            return False
        if (identity.process_group_id != identity.pid
                or identity.session_id != identity.pid):
            return False
        try:
            current_start = _process_start_ticks(identity.pid)
        except FileNotFoundError:
            current_start = None
        except (OSError, ValueError, RuntimeError):
            return False
        if current_start is not None:
            # A live original leader or a reused PID makes absence unproven.
            return False
        try:
            os.killpg(identity.process_group_id, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        return False
    except Exception:
        return False
