"""Deterministic, fail-closed placement decisions for paired Yuki devices.

This module selects one eligible device for one workload. It never dispatches
work, downloads model weights, executes commands, or pools memory across hosts.
Unknown capacity is treated as unavailable.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re
from itertools import islice
from typing import Any, Iterable

_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$")
_DEVICE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_MAX_RESOURCE = 2**60


@dataclass(frozen=True)
class ModelRequirements:
    model_id: str
    memory_bytes: int
    gpu_memory_bytes: int = 0
    cpu_cores: int = 1
    require_gpu: bool = False
    cpu_millicores: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.model_id, str) or not _MODEL_ID.fullmatch(self.model_id):
            raise ValueError("invalid_model_id")
        for name in ("memory_bytes", "gpu_memory_bytes"):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= _MAX_RESOURCE:
                raise ValueError("invalid_" + name)
        # When an explicit millicore requirement is supplied, cpu_cores is
        # only a compatibility field. Permit zero there so sub-core workloads
        # do not need to invent a whole-core requirement that is ignored.
        minimum_legacy_cores = 0 if self.cpu_millicores is not None else 1
        if type(self.cpu_cores) is not int or not minimum_legacy_cores <= self.cpu_cores <= 4096:
            raise ValueError("invalid_cpu_cores")
        if self.cpu_millicores is not None and (
            type(self.cpu_millicores) is not int or not 1 <= self.cpu_millicores <= 4_096_000
        ):
            raise ValueError("invalid_cpu_millicores")
        if type(self.require_gpu) is not bool:
            raise ValueError("invalid_require_gpu")
        if self.require_gpu and self.gpu_memory_bytes == 0:
            raise ValueError("gpu_memory_required")


@dataclass(frozen=True)
class PlacementDecision:
    model_id: str
    device_id: str | None
    status: str
    reason: str
    eligible_device_ids: tuple[str, ...]
    rejected: tuple[dict[str, str], ...]

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["eligible_device_ids"] = list(self.eligible_device_ids)
        result["rejected"] = list(self.rejected)
        return result


class DistributedModelScheduler:
    """Choose a single device from authenticated, fresh registry snapshots."""

    def __init__(self, *, max_devices: int = 100) -> None:
        if type(max_devices) is not int or not 1 <= max_devices <= 1000:
            raise ValueError("max_devices_must_be_between_1_and_1000")
        self.max_devices = max_devices

    @staticmethod
    def _device(item: Any) -> tuple[str, dict[str, Any], str]:
        if not isinstance(item, dict):
            raise ValueError("invalid_device_record")
        device_id = item.get("device_id")
        if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
            raise ValueError("invalid_device_id")
        status = item.get("status")
        if not isinstance(status, str) or status not in {"idle", "busy", "degraded"}:
            raise ValueError("invalid_device_status")
        if type(item.get("online")) is not bool:
            raise ValueError("invalid_device_online")
        capabilities = item.get("capabilities")
        if not isinstance(capabilities, dict):
            raise ValueError("invalid_device_capabilities")
        return device_id, capabilities, status

    @staticmethod
    def _resource(value: Any) -> int | None:
        if type(value) is int and 0 <= value <= _MAX_RESOURCE:
            return value
        return None

    def plan(
        self,
        requirements: ModelRequirements,
        devices: Iterable[dict[str, Any]],
        *,
        allowed_device_ids: Iterable[str] | None = None,
    ) -> PlacementDecision:
        if not isinstance(requirements, ModelRequirements):
            raise TypeError("requirements_must_be_ModelRequirements")
        if isinstance(devices, (str, bytes, dict)):
            raise TypeError("devices_must_be_an_iterable_of_records")
        try:
            records = list(islice(iter(devices), self.max_devices + 1))
        except TypeError as exc:
            raise TypeError("devices_must_be_an_iterable_of_records") from exc
        if len(records) > self.max_devices:
            raise ValueError("device_limit_exceeded")

        allowlist = None
        if allowed_device_ids is not None:
            if isinstance(allowed_device_ids, (str, bytes)):
                raise TypeError("allowed_device_ids_must_be_an_iterable")
            try:
                allowed_values = list(islice(iter(allowed_device_ids), self.max_devices + 1))
            except TypeError as exc:
                raise TypeError("allowed_device_ids_must_be_an_iterable") from exc
            if len(allowed_values) > self.max_devices:
                raise ValueError("device_allowlist_limit_exceeded")
            allowlist = set()
            for value in allowed_values:
                if not isinstance(value, str) or not _DEVICE_ID.fullmatch(value):
                    raise ValueError("invalid_allowed_device_id")
                allowlist.add(value)

        seen: set[str] = set()
        candidates: list[tuple[tuple[int, int, int, str], str]] = []
        rejected: list[dict[str, str]] = []
        required_cpu = (
            requirements.cpu_millicores
            if requirements.cpu_millicores is not None
            else requirements.cpu_cores * 1000
        )

        for item in records:
            device_id, caps, status = self._device(item)
            if device_id in seen:
                raise ValueError("duplicate_device_id")
            seen.add(device_id)

            reason = None
            if allowlist is not None and device_id not in allowlist:
                reason = "not_in_allowlist"
            elif not item["online"]:
                reason = "offline"
            elif status != "idle":
                reason = "device_not_idle"

            # Effective CPU capacity must come from runtime discovery in
            # millicores. Legacy cpu_cores cannot reveal fractional cgroup or
            # container quotas, so legacy-only snapshots are not schedulable.
            cpu_value = caps.get("cpu_millicores")
            cpu = (
                cpu_value
                if type(cpu_value) is int and 0 <= cpu_value <= 4_096_000
                else None
            )
            ram = self._resource(caps.get("memory_bytes"))
            if ram is None:
                ram = self._resource(caps.get("ram_available_bytes"))

            if reason is None and (cpu is None or cpu < required_cpu):
                reason = "insufficient_or_unknown_cpu"
            if reason is None and (ram is None or ram < requirements.memory_bytes):
                reason = "insufficient_or_unknown_ram"

            gpus = caps.get("gpus", [])
            if not isinstance(gpus, list) or len(gpus) > 8:
                if reason is None:
                    reason = "invalid_gpu_inventory"
                gpus = []
            gpu_memory = 0
            for gpu in gpus:
                if not isinstance(gpu, dict):
                    continue
                free = self._resource(gpu.get("memory_available_bytes"))
                if free is not None:
                    gpu_memory = max(gpu_memory, free)

            if reason is None and requirements.require_gpu and not gpus:
                reason = "gpu_required"
            if reason is None and gpu_memory < requirements.gpu_memory_bytes:
                reason = "insufficient_or_unknown_gpu_memory"

            if reason is not None:
                rejected.append({"device_id": device_id, "reason": reason})
                continue

            # Best-fit minimizes RAM, GPU, and CPU headroom so a small
            # workload does not consume a larger device when a tighter fit exists.
            candidates.append((
                (ram - requirements.memory_bytes,
                 gpu_memory - requirements.gpu_memory_bytes,
                 cpu - required_cpu, device_id),
                device_id,
            ))

        candidates.sort(key=lambda candidate: candidate[0])
        eligible = tuple(device_id for _, device_id in candidates)
        if not eligible:
            return PlacementDecision(
                requirements.model_id, None, "unscheduled",
                "no_device_meets_requirements", (),
                tuple(sorted(rejected, key=lambda item: item["device_id"])),
            )
        return PlacementDecision(
            requirements.model_id, eligible[0], "planned",
            "best_fit_single_device; dispatch_not_performed", eligible,
            tuple(sorted(rejected, key=lambda item: item["device_id"])),
        )
