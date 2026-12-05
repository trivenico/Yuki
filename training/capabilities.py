"""Opt-in capability discovery for optional PEFT training backends.

Importing this module never imports PyTorch, Transformers, PEFT, or
bitsandbytes. The default probe reads installed distribution metadata only.
The explicit runtime probe lazily imports backend packages and never installs,
downloads, or starts a training job.
"""
from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module, metadata
import platform


_DISTRIBUTIONS = ("torch", "transformers", "peft", "accelerate", "bitsandbytes", "datasets")
_LORA_REQUIRED = frozenset({"torch", "transformers", "peft", "accelerate"})
_QLORA_REQUIRED = _LORA_REQUIRED | {"bitsandbytes"}


@dataclass(frozen=True, slots=True)
class TrainingCapabilities:
    """Read-only view of installed training dependencies and optional runtime checks."""

    versions: tuple[tuple[str, str | None], ...]
    platform_system: str
    cuda_probe_performed: bool = False
    cuda_available: bool | None = None
    cuda_version: str | None = None
    cuda_device_count: int | None = None
    bitsandbytes_importable: bool | None = None
    runtime_probe_error: str | None = None

    def _installed(self) -> frozenset[str]:
        return frozenset(name for name, version in self.versions if version is not None)

    @property
    def lora_dependencies_present(self) -> bool:
        return _LORA_REQUIRED.issubset(self._installed())

    @property
    def qlora_dependencies_present(self) -> bool:
        return _QLORA_REQUIRED.issubset(self._installed())

    @property
    def qlora_runtime_candidate(self) -> bool:
        """True only after Linux/CUDA and bitsandbytes import checks succeed."""
        return (
            self.qlora_dependencies_present
            and self.platform_system == "Linux"
            and self.cuda_probe_performed
            and self.cuda_available is True
            and self.bitsandbytes_importable is True
            and self.runtime_probe_error is None
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "versions": dict(self.versions),
            "platform_system": self.platform_system,
            "lora_dependencies_present": self.lora_dependencies_present,
            "qlora_dependencies_present": self.qlora_dependencies_present,
            "cuda_probe_performed": self.cuda_probe_performed,
            "cuda_available": self.cuda_available,
            "cuda_version": self.cuda_version,
            "cuda_device_count": self.cuda_device_count,
            "bitsandbytes_importable": self.bitsandbytes_importable,
            "qlora_runtime_candidate": self.qlora_runtime_candidate,
            "runtime_probe_error": self.runtime_probe_error,
            "training_started": False,
            "model_downloaded": False,
        }


def inspect_training_capabilities(*, probe_runtime: bool = False) -> TrainingCapabilities:
    """Inspect optional dependencies without side effects.

    Set probe_runtime=True only when the owner explicitly requests a
    hardware/backend check. This may import PyTorch and bitsandbytes, but it
    still does not allocate a model, download weights, or execute training.
    """
    if type(probe_runtime) is not bool:
        raise TypeError("probe_runtime must be a bool")

    versions: list[tuple[str, str | None]] = []
    for name in _DISTRIBUTIONS:
        try:
            installed_version = metadata.version(name)
        except metadata.PackageNotFoundError:
            installed_version = None
        versions.append((name, installed_version))

    base = TrainingCapabilities(versions=tuple(versions), platform_system=platform.system())
    if not probe_runtime:
        return base

    cuda_available: bool | None = None
    cuda_version: str | None = None
    cuda_device_count: int | None = None
    bitsandbytes_importable: bool | None = None
    runtime_probe_error: str | None = None

    try:
        torch = import_module("torch")
        cuda = torch.cuda
        cuda_available = bool(cuda.is_available())
        cuda_version = getattr(getattr(torch, "version", None), "cuda", None)
        cuda_device_count = int(cuda.device_count()) if cuda_available else 0
        if cuda_available and base.qlora_dependencies_present and base.platform_system == "Linux":
            try:
                import_module("bitsandbytes")
                bitsandbytes_importable = True
            except Exception as exc:
                bitsandbytes_importable = False
                runtime_probe_error = type(exc).__name__
    except Exception as exc:
        runtime_probe_error = type(exc).__name__

    return TrainingCapabilities(
        versions=base.versions,
        platform_system=base.platform_system,
        cuda_probe_performed=True,
        cuda_available=cuda_available,
        cuda_version=cuda_version if isinstance(cuda_version, str) else None,
        cuda_device_count=cuda_device_count,
        bitsandbytes_importable=bitsandbytes_importable,
        runtime_probe_error=runtime_probe_error,
    )
