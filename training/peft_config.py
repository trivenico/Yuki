"""Validated, dependency-free PEFT training job manifests.

This module plans jobs only. It never imports ML frameworks, downloads models,
executes training code, or promotes artifacts.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import re
from typing import Literal

_METHODS = frozenset({"lora", "qlora"})
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
_OWNER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$")
_REVISION = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")


class TrainingConfigError(ValueError):
    """A proposed fine-tuning job violates the bounded manifest contract."""


@dataclass(frozen=True, slots=True)
class PEFTTrainingSpec:
    owner_id: str
    idempotency_key: str
    base_model_id: str
    base_model_revision: str
    dataset_manifest_sha256: str
    evaluation_suite_sha256: str
    method: Literal["lora", "qlora"]
    target_modules: tuple[str, ...]
    rank: int = 8
    alpha: int = 16
    dropout: float = 0.05
    learning_rate: float = 0.0002
    batch_size: int = 1
    gradient_accumulation_steps: int = 4
    max_sequence_length: int = 2048
    max_steps: int = 500
    max_runtime_seconds: int = 3600
    max_gpu_memory_mb: int = 16000
    quantization_bits: int | None = None
    quantization_type: str | None = None
    compute_dtype: str | None = None
    double_quantization: bool = True


def _bounded_int(value: object, field: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise TrainingConfigError(f"{field} must be an integer between {minimum} and {maximum}")
    return value


def create_training_manifest(spec: PEFTTrainingSpec) -> dict[str, object]:
    """Validate an immutable job proposal and return its canonical SHA-256 manifest."""
    if not isinstance(spec, PEFTTrainingSpec):
        raise TrainingConfigError("spec must be a PEFTTrainingSpec")
    if not isinstance(spec.owner_id, str) or not _OWNER_ID.fullmatch(spec.owner_id):
        raise TrainingConfigError("invalid owner_id")
    if not isinstance(spec.idempotency_key, str) or not 1 <= len(spec.idempotency_key) <= 200 or "\x00" in spec.idempotency_key:
        raise TrainingConfigError("invalid idempotency_key")
    if not isinstance(spec.base_model_id, str) or not _MODEL_ID.fullmatch(spec.base_model_id):
        raise TrainingConfigError("base_model_id must be a namespaced model identifier")
    if not isinstance(spec.base_model_revision, str) or not _REVISION.fullmatch(spec.base_model_revision):
        raise TrainingConfigError("base_model_revision must be an immutable commit hash")
    for name, value in (
        ("dataset_manifest_sha256", spec.dataset_manifest_sha256),
        ("evaluation_suite_sha256", spec.evaluation_suite_sha256),
    ):
        if not isinstance(value, str) or not _SHA256.fullmatch(value):
            raise TrainingConfigError(f"{name} must be a SHA-256 digest")
    if not isinstance(spec.method, str) or spec.method not in _METHODS:
        raise TrainingConfigError("unsupported training method")
    if not isinstance(spec.target_modules, tuple) or not 1 <= len(spec.target_modules) <= 32:
        raise TrainingConfigError("target_modules must contain between 1 and 32 module names")
    if any(not isinstance(item, str) or not _IDENTIFIER.fullmatch(item) for item in spec.target_modules):
        raise TrainingConfigError("invalid target module name")
    if len(set(spec.target_modules)) != len(spec.target_modules):
        raise TrainingConfigError("target_modules must be unique")
    _bounded_int(spec.rank, "rank", 1, 256)
    _bounded_int(spec.alpha, "alpha", 1, 1024)
    _bounded_int(spec.batch_size, "batch_size", 1, 64)
    _bounded_int(spec.gradient_accumulation_steps, "gradient_accumulation_steps", 1, 256)
    _bounded_int(spec.max_sequence_length, "max_sequence_length", 128, 32768)
    _bounded_int(spec.max_steps, "max_steps", 1, 100000)
    _bounded_int(spec.max_runtime_seconds, "max_runtime_seconds", 60, 86400)
    _bounded_int(spec.max_gpu_memory_mb, "max_gpu_memory_mb", 1024, 1048576)
    if isinstance(spec.dropout, bool) or not isinstance(spec.dropout, (int, float)) or not 0 <= spec.dropout < 1:
        raise TrainingConfigError("dropout must be a finite number in [0, 1)")
    if isinstance(spec.learning_rate, bool) or not isinstance(spec.learning_rate, (int, float)) or not 0 < spec.learning_rate <= 1:
        raise TrainingConfigError("learning_rate must be in (0, 1]")
    if spec.method == "qlora":
        if spec.quantization_bits != 4:
            raise TrainingConfigError("QLoRA currently requires 4-bit quantization")
        if spec.quantization_type not in {"nf4", "fp4"}:
            raise TrainingConfigError("QLoRA quantization_type must be nf4 or fp4")
        if spec.compute_dtype not in {"float16", "bfloat16"}:
            raise TrainingConfigError("QLoRA compute_dtype must be float16 or bfloat16")
        if type(spec.double_quantization) is not bool:
            raise TrainingConfigError("double_quantization must be a bool")
    elif any(value is not None for value in (spec.quantization_bits, spec.quantization_type, spec.compute_dtype)):
        raise TrainingConfigError("LoRA jobs cannot specify QLoRA quantization settings")

    payload = asdict(spec)
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return {
        "schema_version": 1,
        "manifest": payload,
        "canonical_json": canonical,
        "manifest_sha256": digest,
        "state": "proposed",
        "requires_owner_approval": True,
        "training_started": False,
        "artifact_promoted": False,
    }
