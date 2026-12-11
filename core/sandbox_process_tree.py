"""Bounded, read-only Linux process-table snapshots for sandbox reconciliation.

A snapshot is diagnostic observation only. Incomplete scans are explicitly
marked and must never be treated as proof that a process tree is absent.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import re

from core.sandbox_host_identity import read_linux_host_boot_id

_MAX_STAT_BYTES = 4096
_PID_NAME = re.compile(r"^[1-9][0-9]{0,9}$")


@dataclass(frozen=True, slots=True)
class LinuxProcessObservation:
    pid: int
    parent_pid: int
    start_time_ticks: int


@dataclass(frozen=True, slots=True)
class LinuxProcessTreeSnapshot:
    host_boot_id: str
    processes: tuple[LinuxProcessObservation, ...]
    # complete means every entry in the bounded procfs enumeration was read
    # and parsed. It does NOT mean the scan was atomic or temporally coherent.
    complete: bool
    unreadable_processes: int
    scanned_processes: int

    def descendants_of(self, pid: int) -> tuple[LinuxProcessObservation, ...]:
        """Return observed descendants; never implies completeness or liveness."""
        if type(pid) is not int or pid <= 0:
            raise ValueError("sandbox_process_tree_pid_invalid")
        by_parent: dict[int, list[LinuxProcessObservation]] = {}
        for process in self.processes:
            by_parent.setdefault(process.parent_pid, []).append(process)
        found: dict[int, LinuxProcessObservation] = {}
        pending = [pid]
        visited = {pid}
        while pending:
            parent = pending.pop()
            for child in by_parent.get(parent, ()):
                if child.pid in visited:
                    continue
                visited.add(child.pid)
                found[child.pid] = child
                pending.append(child.pid)
        return tuple(found[key] for key in sorted(found))


@dataclass(frozen=True, slots=True)
class LinuxProcessTreeCorrelation:
    """Read-only correlation to one expected root identity.

    Descendants are observations from a non-atomic procfs scan, not pinned
    process handles and not authorization to signal or claim termination.
    """

    root: LinuxProcessObservation
    descendants: tuple[LinuxProcessObservation, ...]
    host_boot_id: str


def correlate_complete_linux_process_tree(
    snapshot: LinuxProcessTreeSnapshot, *, root_pid: int,
    expected_start_time_ticks: int, expected_host_boot_id: str,
) -> LinuxProcessTreeCorrelation:
    """Fail closed unless a complete scan contains the exact expected root.

    "Complete" describes scan coverage only. Linux procfs cannot provide an
    atomic process-tree snapshot here; callers must obtain fresh, race-resistant
    identities at the point of any later action.
    """
    if not isinstance(snapshot, LinuxProcessTreeSnapshot):
        raise TypeError("sandbox_process_tree_snapshot_invalid")
    if type(root_pid) is not int or root_pid <= 0:
        raise ValueError("sandbox_process_tree_pid_invalid")
    if type(expected_start_time_ticks) is not int or expected_start_time_ticks < 0:
        raise ValueError("sandbox_process_tree_start_time_invalid")
    if type(expected_host_boot_id) is not str or not expected_host_boot_id:
        raise ValueError("sandbox_process_tree_boot_id_invalid")
    if snapshot.host_boot_id != expected_host_boot_id:
        raise RuntimeError("sandbox_process_tree_host_boot_mismatch")
    if not snapshot.complete:
        raise RuntimeError("sandbox_process_tree_snapshot_incomplete")
    roots = [item for item in snapshot.processes if item.pid == root_pid]
    if len(roots) != 1 or roots[0].start_time_ticks != expected_start_time_ticks:
        raise RuntimeError("sandbox_process_tree_root_identity_mismatch")
    return LinuxProcessTreeCorrelation(
        root=roots[0],
        descendants=snapshot.descendants_of(root_pid),
        host_boot_id=snapshot.host_boot_id,
    )


def _parse_stat(pid: int, raw: bytes) -> LinuxProcessObservation:
    if not raw or len(raw) > _MAX_STAT_BYTES or b"\x00" in raw:
        raise ValueError("sandbox_process_tree_stat_invalid")
    try:
        text = raw.decode("ascii").strip()
        parsed_pid, separator, remainder = text.partition(" (")
        closing = remainder.rfind(")")
        if not separator or closing < 1 or int(parsed_pid) != pid:
            raise ValueError
        # remainder starts at field 3 (state): PPID is offset 1,
        # starttime (field 22) is offset 19.
        fields = remainder[closing + 1:].split()
        if len(fields) < 20:
            raise ValueError
        parent_pid = int(fields[1], 10)
        start_ticks = int(fields[19], 10)
    except (UnicodeError, ValueError, TypeError):
        raise ValueError("sandbox_process_tree_stat_invalid") from None
    if parent_pid < 0 or start_ticks < 0:
        raise ValueError("sandbox_process_tree_identity_invalid")
    return LinuxProcessObservation(pid, parent_pid, start_ticks)


def observe_linux_process_tree(
    *, proc_root: str | Path = "/proc", max_processes: int = 4096,
    max_total_stat_bytes: int = 4 * 1024 * 1024,
) -> LinuxProcessTreeSnapshot:
    """Collect a bounded process scan, marking races and omissions incomplete."""
    if type(max_processes) is not int or not 1 <= max_processes <= 16384:
        raise ValueError("sandbox_process_tree_process_limit_invalid")
    if type(max_total_stat_bytes) is not int or not 4096 <= max_total_stat_bytes <= 16 * 1024 * 1024:
        raise ValueError("sandbox_process_tree_byte_limit_invalid")
    root = Path(proc_root)
    boot_before = read_linux_host_boot_id(proc_root=root)
    processes: list[LinuxProcessObservation] = []
    unreadable = 0
    scanned = 0
    consumed = 0
    complete = True
    try:
        entries = []
        with os.scandir(root) as iterator:
            for entry in iterator:
                if not _PID_NAME.fullmatch(entry.name):
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        complete = False
                        unreadable += 1
                        continue
                except OSError:
                    complete = False
                    unreadable += 1
                    continue
                entries.append((int(entry.name), Path(entry.path)))
                if len(entries) > max_processes:
                    break
        entries.sort(key=lambda item: item[0])
    except OSError:
        raise RuntimeError("sandbox_process_tree_procfs_unavailable") from None
    if len(entries) > max_processes:
        entries = entries[:max_processes]
        complete = False
        unreadable += 1
    for process_pid, entry in entries:
        if scanned >= max_processes:
            complete = False
            unreadable += 1
            break
        scanned += 1
        try:
            remaining = max_total_stat_bytes - consumed
            if remaining <= 0:
                complete = False
                unreadable += 1
                break
            with (entry / "stat").open("rb") as stream:
                raw = stream.read(min(_MAX_STAT_BYTES + 1, remaining + 1))
            consumed += len(raw)
            if consumed > max_total_stat_bytes:
                complete = False
                unreadable += 1
                break
            processes.append(_parse_stat(process_pid, raw))
        except (OSError, ValueError):
            # Processes can exit while /proc is being scanned. Preserve that
            # uncertainty rather than silently claiming a complete process tree.
            complete = False
            unreadable += 1
    boot_after = read_linux_host_boot_id(proc_root=root)
    if boot_after != boot_before:
        raise RuntimeError("sandbox_host_boot_changed_during_tree_observation")
    return LinuxProcessTreeSnapshot(
        host_boot_id=boot_before,
        processes=tuple(sorted(processes, key=lambda item: item.pid)),
        complete=complete,
        unreadable_processes=unreadable,
        scanned_processes=scanned,
    )
