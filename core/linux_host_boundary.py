"""Linux host-side sandbox boundary measurements.

This module observes cgroup v2 limits and Docker's bind-mounted workspace from
outside task code. It deliberately returns measurements, not an attestation;
the deployment's independent verifier must authenticate the observer and bind
its result to the live Docker container.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
from fractions import Fraction
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Mapping

from automation.agent_execution_spec import AgentExecutionSpec
from core.host_runtime_inventory import RuntimeInventoryError
from core.runtime_environment_readiness import RuntimeEnvironmentEvidence
from core.sandbox_executor import DockerSandboxExecutor, SandboxExecutionProfile

_PID = re.compile(r"^[1-9][0-9]{0,8}$")
_CGROUP_RELATIVE = re.compile(r"^/[A-Za-z0-9_.@/-]{1,1024}$")
_MAX_CGROUP_FILE = 4096


@dataclass(frozen=True, slots=True)
class LinuxHostBoundaryMeasurements:
    container_id: str
    process_id: int
    cgroup_path: str
    cpu_millis: int
    memory_mb: int
    disk_free_mb: int
    workspace_source: str
    workspace_target: str
    workspace_root_id: str
    approved_workspace_root_id: str
    workspace_within_approved_root: bool
    workspace_symlink_free: bool
    workspace_writable: bool


class LinuxHostBoundaryObserver:
    """Measure a container's effective cgroup v2 and workspace boundary.

    approved_workspace_root is an operator-configured host directory. proc_root
    and cgroup_root are injectable only to support isolated tests and alternate
    Linux mount layouts; production defaults are /proc and /sys/fs/cgroup.
    """

    def __init__(
        self,
        *,
        approved_workspace_root: str,
        proc_root: str = "/proc",
        cgroup_root: str = "/sys/fs/cgroup",
    ) -> None:
        for name, value in (
            ("approved_workspace_root", approved_workspace_root),
            ("proc_root", proc_root),
            ("cgroup_root", cgroup_root),
        ):
            if type(value) is not str or not os.path.isabs(value):
                raise ValueError(f"{name} must be an absolute operator-configured path.")
        self.approved_workspace_root = Path(approved_workspace_root)
        self.proc_root = Path(proc_root)
        self.cgroup_root = Path(cgroup_root)

    @staticmethod
    def _reject_symlink_components(path: Path) -> None:
        current = Path(path.anchor)
        for part in path.parts[1:]:
            current = current / part
            try:
                mode = current.lstat().st_mode
            except OSError as exc:
                raise RuntimeInventoryError("host boundary path is missing or unreadable.") from exc
            if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                raise RuntimeInventoryError("host boundary path must contain real directories only.")
            info = current.lstat()
            if info.st_uid not in {0, os.getuid()}:
                raise RuntimeInventoryError("host boundary path contains an untrusted owner.")
            if info.st_mode & 0o022 and not (
                info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
            ):
                raise RuntimeInventoryError("host boundary path contains an unsafe writable ancestor.")

    @staticmethod
    def _read_bounded(path: Path) -> str:
        try:
            with path.open("rb") as stream:
                raw = stream.read(_MAX_CGROUP_FILE + 1)
        except OSError as exc:
            raise RuntimeInventoryError("effective cgroup measurement is unavailable.") from exc
        if len(raw) > _MAX_CGROUP_FILE:
            raise RuntimeInventoryError("cgroup measurement exceeded its byte ceiling.")
        try:
            return raw.decode("ascii").strip()
        except UnicodeDecodeError as exc:
            raise RuntimeInventoryError("cgroup measurement is not ASCII.") from exc

    def _process_start_time_ticks(self, pid: int) -> int:
        """Read Linux proc stat field 22, robust to spaces and ')' in comm."""
        raw = self._read_bounded(self.proc_root / str(pid) / "stat")
        closing = raw.rfind(")")
        if closing < 0:
            raise RuntimeInventoryError("container host process stat record is malformed.")
        fields = raw[closing + 1:].split()
        # The suffix starts at field 3 (state); starttime is field 22.
        if len(fields) <= 19:
            raise RuntimeInventoryError("container host process start-time is unavailable.")
        try:
            start_time = int(fields[19])
        except (TypeError, ValueError) as exc:
            raise RuntimeInventoryError("container host process start-time is malformed.") from exc
        if start_time <= 0:
            raise RuntimeInventoryError("container host process start-time is invalid.")
        return start_time

    def _container_cgroup(self, pid: int) -> tuple[Path, str]:
        proc_file = self.proc_root / str(pid) / "cgroup"
        text = self._read_bounded(proc_file)
        unified = [line[3:] for line in text.splitlines() if line.startswith("0::")]
        if len(unified) != 1 or not _CGROUP_RELATIVE.fullmatch(unified[0]):
            raise RuntimeInventoryError("container does not expose one valid unified cgroup v2 path.")
        relative = unified[0].lstrip("/")
        if any(part in {"", ".", ".."} for part in relative.split("/")):
            raise RuntimeInventoryError("container cgroup path contains unsafe components.")
        root = self.cgroup_root.resolve(strict=True)
        candidate = root.joinpath(*relative.split("/")) if relative else root
        self._reject_symlink_components(candidate)
        resolved = candidate.resolve(strict=True)
        if not resolved.is_relative_to(root) or resolved == root:
            raise RuntimeInventoryError("container cgroup path escapes the configured cgroup root.")
        return resolved, unified[0]

    def observe(
        self,
        *,
        container_inspect: Mapping[str, object],
        expected_container_id: str,
        approved_workspace_root: str | None = None,
    ) -> LinuxHostBoundaryMeasurements:
        if not isinstance(container_inspect, Mapping):
            raise TypeError("container_inspect must be a Docker inspect mapping.")
        container_id = container_inspect.get("Id")
        state = container_inspect.get("State")
        mounts = container_inspect.get("Mounts")
        if (
            type(container_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", container_id)
            or not isinstance(state, Mapping) or state.get("Running") is not True
            or type(state.get("Pid")) is not int or state["Pid"] <= 0
            or not isinstance(mounts, list)
        ):
            raise RuntimeInventoryError("Docker inspect lacks a valid live container identity.")
        if type(expected_container_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", expected_container_id) or container_id != expected_container_id:
            raise RuntimeInventoryError("host observer container ID does not match the inspected container.")
        pid = state["Pid"]
        if not _PID.fullmatch(str(pid)):
            raise RuntimeInventoryError("container host PID is invalid.")
        process_start_time = self._process_start_time_ticks(pid)

        approved = Path(approved_workspace_root) if approved_workspace_root is not None else self.approved_workspace_root
        if not approved.is_absolute():
            raise RuntimeInventoryError("approved workspace root must be absolute.")
        self._reject_symlink_components(approved)
        approved_real = approved.resolve(strict=True)
        if not approved_real.is_dir():
            raise RuntimeInventoryError("approved workspace root is not a directory.")

        workspace_mounts = [
            item for item in mounts
            if isinstance(item, Mapping) and item.get("Destination") == "/workspace"
        ]
        if len(workspace_mounts) != 1:
            raise RuntimeInventoryError("container must have exactly one /workspace bind mount.")
        mount = workspace_mounts[0]
        source = mount.get("Source")
        mount_type = mount.get("Type")
        rw = mount.get("RW")
        if type(source) is not str or not os.path.isabs(source) or mount_type != "bind" or type(rw) is not bool:
            raise RuntimeInventoryError("workspace mount metadata is invalid.")
        source_path = Path(source)
        self._reject_symlink_components(source_path)
        source_real = source_path.resolve(strict=True)
        if not source_real.is_dir() or not source_real.is_relative_to(approved_real):
            raise RuntimeInventoryError("workspace bind source is outside the approved host root.")
        if source_real == approved_real:
            raise RuntimeInventoryError("workspace must not mount the entire approved host root.")
        try:
            source_stat = source_real.stat()
            # /proc/<pid>/root is intentionally followed: it is the kernel's
            # process-root handle into the live container mount namespace.
            # Compare the object visible at /workspace with the host bind
            # source, rather than trusting Docker's reported Source string.
            container_workspace = self.proc_root / str(pid) / "root" / "workspace"
            container_workspace_stat = container_workspace.stat()
            if (
                not stat.S_ISDIR(container_workspace_stat.st_mode)
                or (source_stat.st_dev, source_stat.st_ino)
                != (container_workspace_stat.st_dev, container_workspace_stat.st_ino)
            ):
                raise RuntimeInventoryError(
                    "container /workspace does not resolve to the inspected host bind-source directory."
                )
            mode = source_stat.st_mode
            writable = rw and os.access(source_real, os.W_OK) and bool(mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
            disk_free_mb = os.statvfs(source_real).f_bavail * os.statvfs(source_real).f_frsize // (1024 * 1024)
        except RuntimeInventoryError:
            raise
        except OSError as exc:
            raise RuntimeInventoryError(
                "workspace host or container mount identity measurement is unavailable."
            ) from exc
        if not 1 <= disk_free_mb <= 16_777_216:
            raise RuntimeInventoryError("workspace free disk measurement is outside supported bounds.")

        cgroup, cgroup_relative = self._container_cgroup(pid)
        # Parent cgroups can impose tighter limits than the container leaf.
        # Calculate the strictest finite ancestor limit rather than trusting
        # only the leaf's configured values.
        memory_limits: list[int] = []
        cpu_limits: list[tuple[int, int]] = []
        current = cgroup
        while current == cgroup or current.is_relative_to(self.cgroup_root.resolve(strict=True)):
            memory_text = self._read_bounded(current / "memory.max")
            cpu_text = self._read_bounded(current / "cpu.max")
            if memory_text != "max":
                try:
                    memory_value = int(memory_text)
                    if memory_value <= 0:
                        raise ValueError
                    memory_limits.append(memory_value)
                except ValueError as exc:
                    raise RuntimeInventoryError("cgroup memory limit is malformed.") from exc
            try:
                quota_text, period_text = cpu_text.split()
                if quota_text != "max":
                    quota_value, period_value = int(quota_text), int(period_text)
                    if quota_value <= 0 or period_value <= 0:
                        raise ValueError
                    cpu_limits.append((quota_value, period_value))
                elif int(period_text) <= 0:
                    raise ValueError
            except ValueError as exc:
                raise RuntimeInventoryError("cgroup CPU limit is malformed.") from exc
            if current == self.cgroup_root.resolve(strict=True):
                break
            current = current.parent
        if not memory_limits or not cpu_limits:
            raise RuntimeInventoryError("no finite effective cgroup v2 CPU and memory limits are available.")
        memory_bytes = min(memory_limits)
        cpu_quota, cpu_period = min(cpu_limits, key=lambda pair: Fraction(pair[0], pair[1]))
        memory_mb = memory_bytes // (1024 * 1024)
        cpu_millis = cpu_quota * 1000 // cpu_period
        if not 1 <= memory_mb <= 1_048_576 or not 1 <= cpu_millis <= 1_000_000:
            raise RuntimeInventoryError("effective cgroup limits are outside supported bounds.")

        # Bind evidence to the actual directory object, not merely its path.
        # Device/inode changes when the workspace directory is replaced at the
        # same pathname. This is an observation identity, not a race-free pin.
        approved_stat = approved_real.stat()
        workspace_stat = source_real.stat()
        approved_id = hashlib.sha256(
            f"{approved_real}:{approved_stat.st_dev}:{approved_stat.st_ino}".encode("utf-8")
        ).hexdigest()
        workspace_id = hashlib.sha256(
            f"{source_real}:{workspace_stat.st_dev}:{workspace_stat.st_ino}".encode("utf-8")
        ).hexdigest()
        if self._process_start_time_ticks(pid) != process_start_time:
            raise RuntimeInventoryError(
                "container host process identity changed during boundary observation."
            )
        return LinuxHostBoundaryMeasurements(
            container_id=container_id, process_id=pid, cgroup_path=cgroup_relative,
            cpu_millis=cpu_millis, memory_mb=memory_mb, disk_free_mb=disk_free_mb,
            workspace_source=str(source_real), workspace_target="/workspace",
            workspace_root_id=workspace_id, approved_workspace_root_id=approved_id,
            workspace_within_approved_root=True, workspace_symlink_free=True,
            workspace_writable=writable,
        )



class LinuxHostRuntimeEvidenceBuilder:
    """Compose host boundary measurements with a trusted runtime inventory probe.

    The probe must be an operator-managed host agent or trusted image/SBOM
    inventory source. It must not execute task-provided commands or import
    packages from the task workspace. Authentication remains external.
    """

    def __init__(
        self,
        *,
        observer: LinuxHostBoundaryObserver,
        runtime_inventory_provider: Callable[[str, str, str, Mapping[str, object], AgentExecutionSpec, SandboxExecutionProfile], Mapping[str, Mapping[str, str]]],
        verifier_id: str,
        evidence_ttl_seconds: int = 300,
    ) -> None:
        if not isinstance(observer, LinuxHostBoundaryObserver) or not callable(runtime_inventory_provider):
            raise TypeError("trusted Linux boundary observer and runtime inventory provider are required.")
        if type(verifier_id) is not str or not verifier_id.strip() or len(verifier_id) > 128:
            raise ValueError("verifier_id must be bounded non-empty text.")
        if type(evidence_ttl_seconds) is not int or not 1 <= evidence_ttl_seconds <= 600:
            raise ValueError("evidence_ttl_seconds must be between 1 and 600.")
        self.observer = observer
        self.runtime_inventory_provider = runtime_inventory_provider
        self.verifier_id = verifier_id
        self.evidence_ttl_seconds = evidence_ttl_seconds

    def __call__(
        self,
        task_id: str,
        worker_id: str,
        expected_container_id: str,
        container_inspect: Mapping[str, object],
        spec: AgentExecutionSpec,
        profile: SandboxExecutionProfile,
    ) -> RuntimeEnvironmentEvidence:
        if not isinstance(spec, AgentExecutionSpec) or not isinstance(profile, SandboxExecutionProfile):
            raise TypeError("pinned execution spec and sandbox profile are required.")
        if profile.spec_id != spec.spec_id:
            raise RuntimeInventoryError("sandbox profile does not match the pinned execution specification.")
        if (type(task_id) is not str or not task_id.strip() or len(task_id) > 128
                or type(worker_id) is not str or not worker_id.strip() or len(worker_id) > 200):
            raise RuntimeInventoryError("task and worker execution identities must be bounded non-empty text.")
        config = container_inspect.get("Config")
        image_ref = profile.image
        if (not isinstance(config, Mapping)
                or config.get("Image") != image_ref
                or type(image_ref) is not str
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:+-]{0,255}@sha256:[0-9a-f]{64}", image_ref)):
            raise RuntimeInventoryError("live container image does not match the pinned immutable sandbox image.")
        measurements = self.observer.observe(
            container_inspect=container_inspect,
            expected_container_id=expected_container_id,
        )
        if measurements.cpu_millis < profile.policy.cpu_millis:
            raise RuntimeInventoryError("effective ancestor cgroup CPU limit is below the sandbox policy.")
        if measurements.memory_mb < profile.policy.memory_mb:
            raise RuntimeInventoryError("effective ancestor cgroup memory limit is below the sandbox policy.")
        expected_workspace_writable = "write_workspace" in profile.policy.capabilities
        if measurements.workspace_writable is not expected_workspace_writable:
            raise RuntimeInventoryError(
                "workspace bind-mount write state does not match the configured sandbox capability."
            )
        try:
            inventory = self.runtime_inventory_provider(
                task_id, worker_id, expected_container_id, container_inspect, spec, profile,
            )
        except Exception as exc:
            raise RuntimeInventoryError("trusted runtime inventory probe failed.") from exc
        if not isinstance(inventory, Mapping) or set(inventory) != {"runtime_versions", "installed_dependencies"}:
            raise RuntimeInventoryError("trusted runtime inventory must return only runtime_versions and installed_dependencies.")
        runtime_versions = inventory["runtime_versions"]
        installed_dependencies = inventory["installed_dependencies"]
        if not isinstance(runtime_versions, Mapping) or not isinstance(installed_dependencies, Mapping):
            raise RuntimeInventoryError("trusted runtime inventory maps are invalid.")
        captured_at = datetime.now(timezone.utc)
        return RuntimeEnvironmentEvidence(
            task_id=task_id,
            worker_id=worker_id,
            spec_id=spec.spec_id,
            sandbox_image=profile.image,
            captured_at=captured_at,
            expires_at=captured_at + timedelta(seconds=self.evidence_ttl_seconds),
            verifier_id=self.verifier_id,
            runtime_versions=runtime_versions,
            installed_dependencies=installed_dependencies,
            cpu_millis=measurements.cpu_millis,
            memory_mb=measurements.memory_mb,
            disk_free_mb=measurements.disk_free_mb,
            workspace_root_id=measurements.workspace_root_id,
            approved_workspace_root_id=measurements.approved_workspace_root_id,
            workspace_within_approved_root=measurements.workspace_within_approved_root,
            workspace_symlink_free=measurements.workspace_symlink_free,
            workspace_writable=measurements.workspace_writable,
            sandbox_policy_sha256=DockerSandboxExecutor._policy_digest(profile.policy),
        )
