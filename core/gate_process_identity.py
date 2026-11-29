"""Validated value object for independently observed Linux process identity.

This is data validation only. It does not read procfs, inspect cgroups, authenticate
a peer, or prove that any supplied identity came from a trusted observer.
"""
from __future__ import annotations

from dataclasses import dataclass
import re


_CONTAINER_ID = re.compile(r"[0-9a-f]{64}\\Z")


@dataclass(frozen=True, slots=True)
class ObservedGateProcessIdentity:
    """Host-observer identity tuple bound to one exact OCI container process."""

    container_id: str
    pid: int
    pid_start_time_ticks: int
    uid: int
    gid: int
    pid_namespace_inode: int
    cgroup_inode: int

    def __post_init__(self) -> None:
        if type(self.container_id) is not str or not _CONTAINER_ID.fullmatch(self.container_id):
            raise ValueError("container_id must be a full lowercase container ID")
        for name in ("pid", "pid_start_time_ticks", "pid_namespace_inode", "cgroup_inode"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        for name in ("uid", "gid"):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value < 2**32:
                raise ValueError(f"{name} must be an unsigned 32-bit integer")
