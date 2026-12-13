"""Canonical, digest-bound manifests for future isolated worker dispatch.

This module prepares an immutable execution identity. It does not launch a
container, authenticate an approver, or attest that a runtime enforces policy.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from typing import Any

from core.sandbox_policy import SandboxPolicy, SandboxPolicyError

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:+-]{0,200}@sha256:[0-9a-f]{64}$")


class SandboxManifestError(ValueError):
    """An execution manifest is malformed or cannot be canonicalized."""


@dataclass(frozen=True)
class SandboxExecutionManifest:
    """Immutable identity of the exact workload and requested isolation policy."""

    source_digest: str
    image: str
    policy: SandboxPolicy
    command: tuple[str, ...]
    target: str
    policy_version: str = "1"

    def __post_init__(self) -> None:
        if type(self.source_digest) is not str or not _SHA256_RE.fullmatch(self.source_digest):
            raise SandboxManifestError("source_digest must be a lowercase SHA-256 digest")
        if type(self.image) is not str or not _IMAGE_RE.fullmatch(self.image):
            raise SandboxManifestError("image must be pinned by an immutable sha256 digest")
        if not isinstance(self.policy, SandboxPolicy):
            raise SandboxManifestError("policy must be a SandboxPolicy")
        try:
            self.policy.validate()
        except SandboxPolicyError as exc:
            raise SandboxManifestError("sandbox policy is invalid") from exc
        if type(self.command) is not tuple or not 1 <= len(self.command) <= 64:
            raise SandboxManifestError("command must contain 1-64 arguments")
        if any(type(arg) is not str or not arg or len(arg) > 4096 or "\x00" in arg for arg in self.command):
            raise SandboxManifestError("command contains an invalid argument")
        if (type(self.target) is not str or not self.target or len(self.target) > 256
                or "\x00" in self.target or "\\" in self.target
                or self.target.startswith("/") or self.target.endswith("/")
                or "//" in self.target
                or any(part in {"", ".", ".."} for part in self.target.split("/"))
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,255}", self.target)):
            raise SandboxManifestError("target must be a bounded safe relative target")
        if type(self.policy_version) is not str or not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", self.policy_version):
            raise SandboxManifestError("policy_version is invalid")

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-native canonicalizable representation."""
        return {
            "schema_version": 1,
            "source_digest": self.source_digest,
            "image": self.image,
            "policy_version": self.policy_version,
            "target": self.target,
            "command": list(self.command),
            "policy": {
                "network_mode": self.policy.network_mode,
                "capabilities": sorted(self.policy.capabilities),
                "timeout_seconds": self.policy.timeout_seconds,
                "memory_mb": self.policy.memory_mb,
                "cpu_millis": self.policy.cpu_millis,
                "max_output_bytes": self.policy.max_output_bytes,
                "max_processes": self.policy.max_processes,
                "read_only_root": self.policy.read_only_root,
                "run_as_non_root": self.policy.run_as_non_root,
            },
        }

    def canonical_bytes(self) -> bytes:
        try:
            return json.dumps(
                self.to_dict(), ensure_ascii=True, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            ).encode("ascii")
        except (TypeError, ValueError, UnicodeError) as exc:
            raise SandboxManifestError("manifest cannot be canonicalized") from exc

    @property
    def digest(self) -> str:
        """SHA-256 identity to bind to approval and audit records."""
        return hashlib.sha256(self.canonical_bytes()).hexdigest()


@dataclass(frozen=True)
class SandboxApprovalBinding:
    """Minimal digest binding; actor authentication and expiry storage are external."""

    approval_id: str
    manifest_digest: str

    def __post_init__(self) -> None:
        if type(self.approval_id) is not str or not self.approval_id or len(self.approval_id) > 128:
            raise SandboxManifestError("approval_id must be bounded non-empty text")
        if type(self.manifest_digest) is not str or not _SHA256_RE.fullmatch(self.manifest_digest):
            raise SandboxManifestError("manifest_digest must be a lowercase SHA-256 digest")


def require_matching_approval(
    manifest: SandboxExecutionManifest,
    approval: SandboxApprovalBinding,
) -> None:
    """Reject stale/replayed approval bindings when any manifest field changes."""
    if not isinstance(manifest, SandboxExecutionManifest):
        raise TypeError("manifest must be a SandboxExecutionManifest")
    if not isinstance(approval, SandboxApprovalBinding):
        raise TypeError("approval must be a SandboxApprovalBinding")
    if not hmac.compare_digest(manifest.digest, approval.manifest_digest):
        raise SandboxManifestError("approval does not match the exact execution manifest")
