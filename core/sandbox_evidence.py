"""Nonce- and manifest-bound sandbox evidence envelopes.

The HMAC envelope protects integrity between a trusted host-side collector and
Yuki's control plane. This module is not itself that privileged collector.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any, Mapping

from core.sandbox_manifest import SandboxExecutionManifest, SandboxManifestError

_HEX_256 = re.compile(r"^[0-9a-f]{64}$")
_RUNTIME_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_MAX_EVIDENCE_BYTES = 65_536
_ALLOWED_CONTROLS = frozenset({
    "rootless", "user_namespace", "pid_namespace", "mount_namespace",
    "ipc_namespace", "network_namespace", "seccomp_enforced",
    "mandatory_access_control_enforced", "cgroup_cpu_enforced",
    "cgroup_memory_enforced", "cgroup_pids_enforced",
    "read_only_source_mount", "network_disabled", "host_secrets_excluded",
})


class SandboxEvidenceError(ValueError):
    """Evidence is malformed, stale, replayed, or not bound to the challenge."""


@dataclass(frozen=True)
class SandboxEvidenceChallenge:
    """One-time request for evidence about one exact manifest and execution."""

    nonce: str
    execution_id: str
    manifest_digest: str
    expires_at_unix_ns: int

    def __post_init__(self) -> None:
        if type(self.nonce) is not str or not _HEX_256.fullmatch(self.nonce):
            raise SandboxEvidenceError("challenge nonce must be 256-bit lowercase hex")
        if type(self.execution_id) is not str or not _RUNTIME_ID.fullmatch(self.execution_id):
            raise SandboxEvidenceError("execution_id is invalid")
        if type(self.manifest_digest) is not str or not _HEX_256.fullmatch(self.manifest_digest):
            raise SandboxEvidenceError("manifest digest is invalid")
        if type(self.expires_at_unix_ns) is not int or self.expires_at_unix_ns <= 0:
            raise SandboxEvidenceError("challenge expiry must be a positive integer")


def create_sandbox_evidence_challenge(
    manifest: SandboxExecutionManifest,
    *,
    execution_id: str,
    ttl_seconds: int = 15,
    now_unix_ns: int | None = None,
) -> SandboxEvidenceChallenge:
    """Create an unpredictable, short-lived challenge for one manifest."""
    if not isinstance(manifest, SandboxExecutionManifest):
        raise TypeError("manifest must be SandboxExecutionManifest")
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 60:
        raise SandboxEvidenceError("challenge TTL must be between 1 and 60 seconds")
    now = time.time_ns() if now_unix_ns is None else now_unix_ns
    if type(now) is not int or now <= 0:
        raise SandboxEvidenceError("challenge clock value is invalid")
    return SandboxEvidenceChallenge(
        nonce=secrets.token_hex(32),
        execution_id=execution_id,
        manifest_digest=manifest.digest,
        expires_at_unix_ns=now + ttl_seconds * 1_000_000_000,
    )


@dataclass(frozen=True)
class SignedSandboxEvidence:
    """Canonical signed observations returned by the host-side verifier service."""

    schema_version: int
    issuer_id: str
    nonce: str
    execution_id: str
    manifest_digest: str
    runtime_id: str
    host_boot_id: str
    process_id: int
    process_start_time_ticks: int
    observed_at_unix_ns: int
    controls: tuple[tuple[str, bool], ...]
    unknown_controls: tuple[str, ...]
    signature: str


def _canonical_payload(report: SignedSandboxEvidence) -> bytes:
    value = {
        "schema_version": report.schema_version,
        "issuer_id": report.issuer_id,
        "nonce": report.nonce,
        "execution_id": report.execution_id,
        "manifest_digest": report.manifest_digest,
        "runtime_id": report.runtime_id,
        "host_boot_id": report.host_boot_id,
        "process_id": report.process_id,
        "process_start_time_ticks": report.process_start_time_ticks,
        "observed_at_unix_ns": report.observed_at_unix_ns,
        "controls": [[name, state] for name, state in report.controls],
        "unknown_controls": list(report.unknown_controls),
    }
    try:
        encoded = json.dumps(value, ensure_ascii=True, allow_nan=False,
                             sort_keys=True, separators=(",", ":")).encode("ascii")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise SandboxEvidenceError("evidence cannot be canonicalized") from exc
    if len(encoded) > _MAX_EVIDENCE_BYTES:
        raise SandboxEvidenceError("evidence exceeds 64 KiB")
    return encoded


def sign_host_evidence(
    challenge: SandboxEvidenceChallenge,
    *,
    issuer_id: str,
    runtime_id: str,
    host_boot_id: str,
    process_id: int,
    process_start_time_ticks: int,
    controls: Mapping[str, bool],
    unknown_controls: tuple[str, ...],
    signing_key: bytes,
    observed_at_unix_ns: int | None = None,
) -> SignedSandboxEvidence:
    """Create an envelope; only a separately protected host service may call this."""
    if not isinstance(challenge, SandboxEvidenceChallenge):
        raise TypeError("challenge must be SandboxEvidenceChallenge")
    if type(signing_key) is not bytes or len(signing_key) < 32:
        raise SandboxEvidenceError("host evidence signing key must contain at least 32 bytes")
    if type(issuer_id) is not str or not _RUNTIME_ID.fullmatch(issuer_id):
        raise SandboxEvidenceError("issuer_id is invalid")
    if type(runtime_id) is not str or not _RUNTIME_ID.fullmatch(runtime_id):
        raise SandboxEvidenceError("runtime_id is invalid")
    if type(host_boot_id) is not str or not _HEX_256.fullmatch(host_boot_id):
        raise SandboxEvidenceError("host_boot_id must be a SHA-256 digest")
    if type(process_id) is not int or process_id <= 0:
        raise SandboxEvidenceError("process_id must be positive")
    if type(process_start_time_ticks) is not int or process_start_time_ticks <= 0:
        raise SandboxEvidenceError("process start identity must be positive")
    if not isinstance(controls, Mapping) or set(controls) - _ALLOWED_CONTROLS:
        raise SandboxEvidenceError("controls contain an unsupported field")
    if any(type(value) is not bool for value in controls.values()):
        raise SandboxEvidenceError("control observations must be booleans")
    if type(unknown_controls) is not tuple or len(unknown_controls) > 64:
        raise SandboxEvidenceError("unknown_controls must be a bounded tuple")
    if any(type(item) is not str or not item or len(item) > 256 for item in unknown_controls):
        raise SandboxEvidenceError("unknown control labels are invalid")
    observed = time.time_ns() if observed_at_unix_ns is None else observed_at_unix_ns
    if type(observed) is not int or observed <= 0 or observed > challenge.expires_at_unix_ns:
        raise SandboxEvidenceError("observation is outside challenge lifetime")
    ordered_controls = tuple(sorted(controls.items()))
    provisional = SignedSandboxEvidence(
        1, issuer_id, challenge.nonce, challenge.execution_id,
        challenge.manifest_digest, runtime_id, host_boot_id, process_id,
        process_start_time_ticks, observed, ordered_controls,
        tuple(unknown_controls), "",
    )
    signature = hmac.new(signing_key, _canonical_payload(provisional), hashlib.sha256).hexdigest()
    return SignedSandboxEvidence(**{**provisional.__dict__, "signature": signature})


class SandboxEvidenceVerifier:
    """Verify host evidence using an injected atomic one-time nonce store.

    Production requires a host-owned issuer-key registry and a durable nonce
    store shared by every verifier process for the deployment.
    """

    def __init__(
        self, *, issuer_keys: Mapping[str, bytes], nonce_store,
        required_controls: frozenset[str] = _ALLOWED_CONTROLS,
    ):
        if not isinstance(issuer_keys, Mapping) or not issuer_keys:
            raise SandboxEvidenceError("at least one trusted issuer key is required")
        checked = {}
        for issuer, key in issuer_keys.items():
            if type(issuer) is not str or not _RUNTIME_ID.fullmatch(issuer):
                raise SandboxEvidenceError("trusted issuer id is invalid")
            if type(key) is not bytes or len(key) < 32:
                raise SandboxEvidenceError("trusted issuer key must contain at least 32 bytes")
            checked[issuer] = key
        if type(required_controls) is not frozenset or not required_controls <= _ALLOWED_CONTROLS:
            raise SandboxEvidenceError("required controls contain unsupported fields")
        if not callable(getattr(nonce_store, "consume", None)):
            raise SandboxEvidenceError("a durable atomic nonce store is required")
        self._keys = checked
        self._required = required_controls
        self._nonce_store = nonce_store

    def verify(
        self,
        challenge: SandboxEvidenceChallenge,
        report: SignedSandboxEvidence,
        manifest: SandboxExecutionManifest,
        *,
        now_unix_ns: int | None = None,
    ) -> None:
        """Verify signature, freshness, exact bindings, completeness and one-time use."""
        if not isinstance(challenge, SandboxEvidenceChallenge) or not isinstance(report, SignedSandboxEvidence):
            raise TypeError("challenge and report have invalid types")
        if not isinstance(manifest, SandboxExecutionManifest):
            raise TypeError("manifest must be SandboxExecutionManifest")
        now = time.time_ns() if now_unix_ns is None else now_unix_ns
        if type(now) is not int or now <= 0 or now > challenge.expires_at_unix_ns:
            raise SandboxEvidenceError("challenge has expired")
        if manifest.digest != challenge.manifest_digest:
            raise SandboxEvidenceError("challenge does not match manifest")
        if (report.nonce, report.execution_id, report.manifest_digest) != (
            challenge.nonce, challenge.execution_id, challenge.manifest_digest
        ):
            raise SandboxEvidenceError("evidence does not match challenge")
        if type(report.schema_version) is not int or report.schema_version != 1:
            raise SandboxEvidenceError("evidence schema is not trusted")
        if type(report.issuer_id) is not str or report.issuer_id not in self._keys:
            raise SandboxEvidenceError("evidence issuer is not trusted")
        if type(report.runtime_id) is not str or not _RUNTIME_ID.fullmatch(report.runtime_id):
            raise SandboxEvidenceError("runtime identity is malformed")
        if type(report.host_boot_id) is not str or not _HEX_256.fullmatch(report.host_boot_id):
            raise SandboxEvidenceError("host boot identity is malformed")
        if type(report.process_id) is not int or report.process_id <= 0:
            raise SandboxEvidenceError("process identity is malformed")
        if type(report.process_start_time_ticks) is not int or report.process_start_time_ticks <= 0:
            raise SandboxEvidenceError("process start identity is malformed")
        if type(report.observed_at_unix_ns) is not int or report.observed_at_unix_ns <= 0:
            raise SandboxEvidenceError("observation timestamp is malformed")
        if type(report.unknown_controls) is not tuple or len(report.unknown_controls) > 64:
            raise SandboxEvidenceError("unknown control list is malformed")
        if any(type(item) is not str or not item or len(item) > 256 for item in report.unknown_controls):
            raise SandboxEvidenceError("unknown control labels are malformed")
        if report.observed_at_unix_ns > now or report.observed_at_unix_ns > challenge.expires_at_unix_ns:
            raise SandboxEvidenceError("evidence observation is stale or from the future")
        if now - report.observed_at_unix_ns > 30_000_000_000:
            raise SandboxEvidenceError("evidence observation is older than 30 seconds")
        if type(report.controls) is not tuple or len(report.controls) > len(_ALLOWED_CONTROLS):
            raise SandboxEvidenceError("control observations are malformed")
        if any(
            type(item) is not tuple or len(item) != 2
            or type(item[0]) is not str or type(item[1]) is not bool
            for item in report.controls
        ):
            raise SandboxEvidenceError("control observations contain invalid values")
        names = [item[0] for item in report.controls]
        if len(set(names)) != len(names):
            raise SandboxEvidenceError("control observations are duplicated")
        observed_controls = dict(report.controls)
        if set(observed_controls) - _ALLOWED_CONTROLS:
            raise SandboxEvidenceError("control observations contain unsupported fields")
        if self._required - set(observed_controls):
            raise SandboxEvidenceError("required control observations are incomplete")
        if report.unknown_controls or any(not observed_controls[name] for name in self._required):
            raise SandboxEvidenceError("required isolation control is unknown or not enforced")
        key = self._keys[report.issuer_id]
        expected = hmac.new(key, _canonical_payload(
            SignedSandboxEvidence(**{**report.__dict__, "signature": ""})
        ), hashlib.sha256).hexdigest()
        if type(report.signature) is not str or _HEX_256.fullmatch(report.signature) is None:
            raise SandboxEvidenceError("evidence signature is malformed")
        if not hmac.compare_digest(expected, report.signature):
            raise SandboxEvidenceError("evidence signature is invalid")
        # Consume only after every signature, freshness and manifest check has
        # passed. The store must provide atomic compare-and-insert semantics.
        if self._nonce_store.consume(
            nonce=challenge.nonce,
            expires_at_unix_ns=challenge.expires_at_unix_ns,
            now_unix_ns=now,
        ) is not True:
            raise SandboxEvidenceError("challenge nonce has already been consumed or could not be consumed")
