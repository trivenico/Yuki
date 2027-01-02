"""Host-controlled, versioned resource requirements for inference models.

Model manifests and API request bodies are not trusted sources of hardware
requirements. This registry is constructed by the host from reviewed policy
configuration and resolves only exact, pre-approved model identifiers.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from types import MappingProxyType
from typing import Any, Mapping

from core.distributed_model_scheduler import ModelRequirements


_POLICY_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$")
_MAX_RESOURCE = 2**60
_MAX_MODELS = 512
_REQUIRED_FIELDS = frozenset({
    "memory_bytes",
    "cpu_millicores",
    "gpu_memory_bytes",
    "require_gpu",
})


class ModelResourcePolicyError(ValueError):
    """Raised when host resource policy is invalid or a model is unapproved."""


@dataclass(frozen=True)
class ResolvedModelResourcePolicy:
    """Immutable requirements and identity of the host policy used to resolve them."""

    requirements: ModelRequirements
    policy_version: str
    policy_digest: str


class ModelResourcePolicyRegistry:
    """Resolve model requirements exclusively from a bounded host-owned mapping.

    The digest covers the complete canonical policy, not caller input. Any policy
    change therefore produces a different identity that an admission journal can
    persist alongside its reservation intent.
    """

    def __init__(self, *, version: str, policies: Mapping[str, Mapping[str, Any]]):
        if not isinstance(version, str) or not _POLICY_VERSION.fullmatch(version):
            raise ModelResourcePolicyError("invalid_policy_version")
        if not isinstance(policies, Mapping) or not policies or len(policies) > _MAX_MODELS:
            raise ModelResourcePolicyError("invalid_policy_catalog")

        canonical: dict[str, dict[str, int | bool]] = {}
        for model_id, entry in policies.items():
            if not isinstance(model_id, str) or not _MODEL_ID.fullmatch(model_id):
                raise ModelResourcePolicyError("invalid_model_id")
            if not isinstance(entry, Mapping) or set(entry) != _REQUIRED_FIELDS:
                raise ModelResourcePolicyError("invalid_resource_policy_fields")

            memory = entry["memory_bytes"]
            cpu = entry["cpu_millicores"]
            gpu_memory = entry["gpu_memory_bytes"]
            require_gpu = entry["require_gpu"]
            if type(memory) is not int or not 1 <= memory <= _MAX_RESOURCE:
                raise ModelResourcePolicyError("invalid_memory_bytes")
            if type(cpu) is not int or not 1 <= cpu <= 4_096_000:
                raise ModelResourcePolicyError("invalid_cpu_millicores")
            if type(gpu_memory) is not int or not 0 <= gpu_memory <= _MAX_RESOURCE:
                raise ModelResourcePolicyError("invalid_gpu_memory_bytes")
            if type(require_gpu) is not bool:
                raise ModelResourcePolicyError("invalid_require_gpu")
            if require_gpu and gpu_memory == 0:
                raise ModelResourcePolicyError("gpu_memory_required")
            canonical[model_id] = {
                "memory_bytes": memory,
                "cpu_millicores": cpu,
                "gpu_memory_bytes": gpu_memory,
                "require_gpu": require_gpu,
            }

        self._version = version
        # Freeze both mapping levels so the policy used by resolve() cannot
        # drift away from the digest recorded for admission/audit evidence.
        self._policies = MappingProxyType({
            model_id: MappingProxyType(dict(entry))
            for model_id, entry in canonical.items()
        })
        payload = json.dumps(
            {"version": version, "policies": canonical},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("ascii")
        self._digest = hashlib.sha256(payload).hexdigest()

    @property
    def version(self) -> str:
        return self._version

    @property
    def digest(self) -> str:
        return self._digest

    def resolve(self, model_id: str) -> ResolvedModelResourcePolicy:
        """Return trusted requirements; unknown models fail closed."""
        if not isinstance(model_id, str) or not _MODEL_ID.fullmatch(model_id):
            raise ModelResourcePolicyError("invalid_model_id")
        entry = self._policies.get(model_id)
        if entry is None:
            raise ModelResourcePolicyError("model_resource_policy_not_found")
        requirements = ModelRequirements(
            model_id=model_id,
            memory_bytes=entry["memory_bytes"],
            cpu_millicores=entry["cpu_millicores"],
            gpu_memory_bytes=entry["gpu_memory_bytes"],
            require_gpu=entry["require_gpu"],
        )
        return ResolvedModelResourcePolicy(
            requirements=requirements,
            policy_version=self._version,
            policy_digest=self._digest,
        )
