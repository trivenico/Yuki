"""Nonce- and manifest-bound diagnostic evidence envelopes; never attest isolation.

This is a transport/integrity contract for observations. It does not collect
host evidence, authenticate the collector, verify a runtime, or authorize work.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
from typing import Any

from core.cgroup_evidence import CgroupV2Limits
from core.linux_host_evidence import LinuxProcessSnapshot
from core.sandbox_runtime import SandboxRuntimeError

_DIGEST_RE = re.compile(r"^[a-f0-9]{64}$")
_NONCE_RE = re.compile(r"^[a-f0-9]{64,128}$")
_RUNTIME_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_MAX_ENVELOPE_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class SandboxEvidenceEnvelope:
    """Bounded diagnostic observations with an explicit non-attestation status."""

    schema_version: int
    nonce: str
    manifest_digest: str
    runtime_instance_id: str
    process_pid: int
    process_start_time_ticks: int
    host_boot_id: str | None
    observed_at: str
    process_snapshot: LinuxProcessSnapshot
    cgroup_limits: CgroupV2Limits
    evidence_digest: str
    attested: bool = False
    verification_status: str = "diagnostic_only"


def _canonical(value: Any) -> bytes:
    try:
        encoded = json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True, allow_nan=False,
        ).encode("ascii")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise SandboxRuntimeError("evidence envelope is not canonical JSON data") from exc
    if len(encoded) > _MAX_ENVELOPE_BYTES:
        raise SandboxRuntimeError("evidence envelope exceeds its size limit")
    return encoded


def _process_payload(snapshot: LinuxProcessSnapshot) -> dict[str, Any]:
    return {
        "pid": snapshot.pid,
        "start_time_ticks": snapshot.start_time_ticks,
        "namespace_links": list(snapshot.namespace_links),
        "real_uid": snapshot.real_uid,
        "effective_uid": snapshot.effective_uid,
        "real_gid": snapshot.real_gid,
        "effective_gid": snapshot.effective_gid,
        "no_new_privileges": snapshot.no_new_privileges,
        "seccomp_mode": snapshot.seccomp_mode,
        "effective_capabilities_hex": snapshot.effective_capabilities_hex,
        "cgroup_v2_path": snapshot.cgroup_v2_path,
        "observed_sources": list(snapshot.observed_sources),
        "unknown_controls": list(snapshot.unknown_controls),
        "attested": False,
    }


def _cgroup_payload(limits: CgroupV2Limits) -> dict[str, Any]:
    return {
        "cgroup_path": limits.cgroup_path,
        "available_controllers": list(limits.available_controllers),
        "cpu_quota": limits.cpu_quota,
        "cpu_period": limits.cpu_period,
        "memory_max_bytes": limits.memory_max_bytes,
        "memory_swap_max_bytes": limits.memory_swap_max_bytes,
        "pids_max": limits.pids_max,
        "unknown_controls": list(limits.unknown_controls),
        "observed_sources": list(limits.observed_sources),
        "attested": False,
    }


def create_diagnostic_evidence_envelope(
    *,
    nonce: str,
    manifest_digest: str,
    runtime_instance_id: str,
    process_snapshot: LinuxProcessSnapshot,
    cgroup_limits: CgroupV2Limits,
    host_boot_id: str | None = None,
    observed_at: datetime | None = None,
) -> SandboxEvidenceEnvelope:
    """Bind observations to a request nonce and manifest without granting trust."""
    if type(nonce) is not str or not _NONCE_RE.fullmatch(nonce):
        raise SandboxRuntimeError("nonce must be 32–64 bytes of lowercase hex")
    if type(manifest_digest) is not str or not _DIGEST_RE.fullmatch(manifest_digest):
        raise SandboxRuntimeError("manifest_digest must be a lowercase SHA-256 digest")
    if type(runtime_instance_id) is not str or not _RUNTIME_ID_RE.fullmatch(runtime_instance_id):
        raise SandboxRuntimeError("runtime_instance_id is invalid")
    if not isinstance(process_snapshot, LinuxProcessSnapshot):
        raise TypeError("process_snapshot must be LinuxProcessSnapshot")
    if not isinstance(cgroup_limits, CgroupV2Limits):
        raise TypeError("cgroup_limits must be CgroupV2Limits")
    if process_snapshot.attested is not False or cgroup_limits.attested is not False:
        raise SandboxRuntimeError("diagnostic inputs cannot carry attestation")
    if process_snapshot.pid <= 0 or process_snapshot.start_time_ticks < 0:
        raise SandboxRuntimeError("process identity observations are invalid")
    if process_snapshot.cgroup_v2_path != cgroup_limits.cgroup_path:
        raise SandboxRuntimeError("process and cgroup observations do not refer to the same membership")
    if host_boot_id is not None and (
        type(host_boot_id) is not str or not re.fullmatch(r"[A-Fa-f0-9-]{16,64}", host_boot_id)
    ):
        raise SandboxRuntimeError("host_boot_id has an invalid diagnostic format")
    timestamp = observed_at or datetime.now(timezone.utc)
    if not isinstance(timestamp, datetime) or timestamp.tzinfo is None:
        raise SandboxRuntimeError("observed_at must be timezone-aware")
    timestamp_text = timestamp.astimezone(timezone.utc).isoformat()

    payload = {
        "schema_version": 1,
        "nonce": nonce,
        "manifest_digest": manifest_digest,
        "runtime_instance_id": runtime_instance_id,
        "process_pid": process_snapshot.pid,
        "process_start_time_ticks": process_snapshot.start_time_ticks,
        "host_boot_id": host_boot_id,
        "observed_at": timestamp_text,
        "process_snapshot": _process_payload(process_snapshot),
        "cgroup_limits": _cgroup_payload(cgroup_limits),
        "attested": False,
        "verification_status": "diagnostic_only",
    }
    digest = hashlib.sha256(_canonical(payload)).hexdigest()
    return SandboxEvidenceEnvelope(
        schema_version=1,
        nonce=nonce,
        manifest_digest=manifest_digest,
        runtime_instance_id=runtime_instance_id,
        process_pid=process_snapshot.pid,
        process_start_time_ticks=process_snapshot.start_time_ticks,
        host_boot_id=host_boot_id,
        observed_at=timestamp_text,
        process_snapshot=process_snapshot,
        cgroup_limits=cgroup_limits,
        evidence_digest=digest,
    )


def verify_diagnostic_envelope_integrity(envelope: SandboxEvidenceEnvelope) -> bool:
    """Verify envelope consistency only; never verify collector authenticity."""
    if not isinstance(envelope, SandboxEvidenceEnvelope):
        return False
    if envelope.attested is not False or envelope.verification_status != "diagnostic_only":
        return False
    if envelope.schema_version != 1:
        return False
    if type(envelope.evidence_digest) is not str or not _DIGEST_RE.fullmatch(envelope.evidence_digest):
        return False
    try:
        rebuilt = create_diagnostic_evidence_envelope(
            nonce=envelope.nonce,
            manifest_digest=envelope.manifest_digest,
            runtime_instance_id=envelope.runtime_instance_id,
            process_snapshot=envelope.process_snapshot,
            cgroup_limits=envelope.cgroup_limits,
            host_boot_id=envelope.host_boot_id,
            observed_at=datetime.fromisoformat(envelope.observed_at),
        )
    except (TypeError, ValueError, SandboxRuntimeError):
        return False
    return (
        rebuilt.process_pid == envelope.process_pid
        and rebuilt.process_start_time_ticks == envelope.process_start_time_ticks
        and hmac.compare_digest(rebuilt.evidence_digest, envelope.evidence_digest)
    )
