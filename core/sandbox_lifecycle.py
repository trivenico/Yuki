"""Fail-closed lifecycle contracts for future host-owned sandbox supervision.

These values describe lifecycle identity and legal state transitions only.
They do not launch, signal, inspect, or attest a runtime. A host adapter must
independently establish every observation before advancing this state machine.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal

from core.sandbox_executor import SandboxExecutionProfile

_DIGEST = re.compile(r"^[a-f0-9]{64}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_CONTAINER_ID = re.compile(r"^[a-f0-9]{64}$")

SandboxLifecycleState = Literal[
    "requested", "preparing", "started", "running", "cancelling",
    "terminated", "cleanup_verified", "failed", "cleanup_unknown",
]

_ALLOWED_TRANSITIONS = {
    "requested": frozenset({"preparing", "failed"}),
    "preparing": frozenset({"started", "failed", "cleanup_unknown"}),
    "started": frozenset({"running", "cancelling", "failed", "cleanup_unknown"}),
    "running": frozenset({"cancelling", "terminated", "failed", "cleanup_unknown"}),
    "cancelling": frozenset({"terminated", "cleanup_unknown"}),
    "terminated": frozenset({"cleanup_verified", "cleanup_unknown"}),
    "cleanup_verified": frozenset(),
    "failed": frozenset({"cleanup_verified", "cleanup_unknown"}),
    "cleanup_unknown": frozenset(),
}


@dataclass(frozen=True, slots=True)
class SandboxSupervisorIdentity:
    """Host-provisioned identity; never derive authority from workload input."""

    supervisor_id: str
    supervisor_version: str
    host_boot_id: str
    signing_key_id: str

    def __post_init__(self) -> None:
        for name in ("supervisor_id", "supervisor_version", "signing_key_id"):
            value = getattr(self, name)
            if type(value) is not str or not _ID.fullmatch(value):
                raise ValueError(name + "_invalid")
        if type(self.host_boot_id) is not str or not re.fullmatch(r"[A-Fa-f0-9-]{16,64}", self.host_boot_id):
            raise ValueError("host_boot_id_invalid")


@dataclass(frozen=True, slots=True)
class SandboxLifecycleIdentity:
    """Immutable binding between one request and one host-owned runtime attempt."""

    attempt_id: str
    owner_id: str
    spec_id: str
    manifest_digest: str
    image_digest: str
    workspace_digest: str
    supervisor: SandboxSupervisorIdentity

    def __post_init__(self) -> None:
        for name in ("attempt_id", "owner_id", "spec_id"):
            value = getattr(self, name)
            if type(value) is not str or not _ID.fullmatch(value):
                raise ValueError(name + "_invalid")
        for name in ("manifest_digest", "image_digest", "workspace_digest"):
            if type(getattr(self, name)) is not str or not _DIGEST.fullmatch(getattr(self, name)):
                raise ValueError(name + "_invalid")
        if not isinstance(self.supervisor, SandboxSupervisorIdentity):
            raise TypeError("supervisor_identity_invalid")


@dataclass(frozen=True, slots=True)
class SandboxLifecycleRecord:
    """Current lifecycle projection; container identity is bound once assigned."""

    identity: SandboxLifecycleIdentity
    state: SandboxLifecycleState = "requested"
    container_id: str | None = None
    process_pid: int | None = None
    process_start_time_ticks: int | None = None
    failure_code: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.identity, SandboxLifecycleIdentity):
            raise TypeError("lifecycle_identity_invalid")
        if self.state not in _ALLOWED_TRANSITIONS:
            raise ValueError("lifecycle_state_invalid")
        if self.container_id is not None and (
            type(self.container_id) is not str or not _CONTAINER_ID.fullmatch(self.container_id)
        ):
            raise ValueError("container_id_invalid")
        if self.process_pid is not None and (type(self.process_pid) is not int or self.process_pid <= 0):
            raise ValueError("process_pid_invalid")
        if self.process_start_time_ticks is not None and (
            type(self.process_start_time_ticks) is not int or self.process_start_time_ticks < 0
        ):
            raise ValueError("process_start_time_invalid")
        if (self.process_pid is None) != (self.process_start_time_ticks is None):
            raise ValueError("process_identity_incomplete")
        if self.failure_code is not None and (
            type(self.failure_code) is not str or not _ID.fullmatch(self.failure_code)
        ):
            raise ValueError("failure_code_invalid")
        if self.state in {"started", "running", "cancelling", "terminated", "cleanup_verified"} and (
            self.container_id is None or self.process_pid is None
        ):
            raise ValueError("active_lifecycle_requires_bound_runtime_identity")
        if self.state == "cleanup_verified" and self.failure_code == "cleanup_unverified":
            raise ValueError("cleanup_verified_conflicts_with_failure")


def transition_sandbox_lifecycle(
    record: SandboxLifecycleRecord,
    next_state: SandboxLifecycleState,
    *,
    container_id: str | None = None,
    process_pid: int | None = None,
    process_start_time_ticks: int | None = None,
    failure_code: str | None = None,
) -> SandboxLifecycleRecord:
    """Return a new projection only for an explicitly legal transition.

    Container and process identity are write-once: subsequent transitions may
    repeat the same values but may never substitute another runtime.
    """
    if not isinstance(record, SandboxLifecycleRecord):
        raise TypeError("lifecycle_record_invalid")
    if next_state not in _ALLOWED_TRANSITIONS[record.state]:
        raise ValueError("lifecycle_transition_not_allowed")
    chosen_container = record.container_id if container_id is None else container_id
    chosen_pid = record.process_pid if process_pid is None else process_pid
    chosen_start = record.process_start_time_ticks if process_start_time_ticks is None else process_start_time_ticks
    if record.container_id is not None and chosen_container != record.container_id:
        raise ValueError("container_identity_substitution")
    if record.process_pid is not None and (
        chosen_pid != record.process_pid or chosen_start != record.process_start_time_ticks
    ):
        raise ValueError("process_identity_substitution")
    if record.failure_code is not None and failure_code not in (None, record.failure_code):
        raise ValueError("failure_code_substitution")
    if next_state in {"failed", "cleanup_unknown"} and failure_code is None and record.failure_code is None:
        raise ValueError("terminal_failure_requires_reason")
    if next_state not in {"failed", "cleanup_unknown"} and failure_code is not None and record.failure_code is None:
        raise ValueError("failure_reason_only_valid_for_failure_state")
    return SandboxLifecycleRecord(
        identity=record.identity,
        state=next_state,
        container_id=chosen_container,
        process_pid=chosen_pid,
        process_start_time_ticks=chosen_start,
        failure_code=record.failure_code or failure_code,
    )


def create_sandbox_lifecycle(
    identity: SandboxLifecycleIdentity,
    profile: SandboxExecutionProfile,
    *,
    owner_id: str,
) -> SandboxLifecycleRecord:
    """Bind a validated profile to its owner and create a non-executable request."""
    if not isinstance(identity, SandboxLifecycleIdentity):
        raise TypeError("lifecycle_identity_invalid")
    if not isinstance(profile, SandboxExecutionProfile):
        raise TypeError("execution_profile_invalid")
    if identity.owner_id != owner_id or identity.spec_id != profile.spec_id:
        raise ValueError("lifecycle_request_binding_mismatch")
    if identity.image_digest != profile.image.rsplit("@sha256:", 1)[-1]:
        raise ValueError("lifecycle_image_digest_mismatch")
    profile.policy.validate()
    return SandboxLifecycleRecord(identity=identity)
