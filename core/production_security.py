"""Validated security dependencies for production runtime composition.

The context is assembled by trusted host bootstrap code, never from prompts,
task payloads, model output, or user-controlled configuration values.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Callable

from core.authorization import Principal
from core.authorization_gateway import AuthorizationGateway
from core.authorization_audit import AuthorizationAuditAnchor, SQLiteAuthorizationAuditLog
from core.authorization_audit_maintenance import AuthorizationAuditMaintenance


@dataclass(frozen=True)
class ProductionSecurityContext:
    """One shared authorization gateway and trusted identity resolvers."""

    authorization_gateway: AuthorizationGateway
    principal_for_actor: Callable[[str], Principal]
    principal_for_worker: Callable[[str], Principal]
    policy_revision: str
    audit_anchor: AuthorizationAuditAnchor
    audit_checkpoint_max_age_seconds: float = 300.0

    def __post_init__(self) -> None:
        if not isinstance(self.authorization_gateway, AuthorizationGateway):
            raise TypeError("production security requires an AuthorizationGateway")
        if not isinstance(self.authorization_gateway.audit_writer, SQLiteAuthorizationAuditLog):
            raise TypeError("production security requires a durable SQLiteAuthorizationAuditLog")
        if not isinstance(self.audit_anchor, AuthorizationAuditAnchor):
            raise TypeError("production security requires an independent AuthorizationAuditAnchor")
        if (
            isinstance(self.audit_checkpoint_max_age_seconds, bool)
            or not isinstance(self.audit_checkpoint_max_age_seconds, (int, float))
            or not math.isfinite(self.audit_checkpoint_max_age_seconds)
            or self.audit_checkpoint_max_age_seconds <= 0
        ):
            raise ValueError("audit_checkpoint_max_age_seconds must be a positive finite number")
        try:
            audit_verified = self.authorization_gateway.audit_writer.verify_anchor(
                self.audit_anchor, max_age_seconds=self.audit_checkpoint_max_age_seconds,
            )
        except Exception as exc:
            raise RuntimeError("production authorization audit integrity verification failed") from exc
        if audit_verified is not True:
            raise RuntimeError("production authorization audit integrity verification failed")
        for value, label in (
            (self.principal_for_actor, "principal_for_actor"),
            (self.principal_for_worker, "principal_for_worker"),
        ):
            if not callable(value):
                raise TypeError(label + " must be a trusted callable")
        if (
            not isinstance(self.policy_revision, str)
            or not self.policy_revision.strip()
            or len(self.policy_revision) > 128
        ):
            raise ValueError("policy_revision must be bounded non-empty text")

    def verify_audit_integrity(self) -> None:
        """Recheck the local audit chain against the independent production anchor."""
        try:
            verified = self.authorization_gateway.audit_writer.verify_anchor(
                self.audit_anchor, max_age_seconds=self.audit_checkpoint_max_age_seconds,
            )
        except Exception as exc:
            raise RuntimeError("production authorization audit integrity verification failed") from exc
        if verified is not True:
            raise RuntimeError("production authorization audit integrity verification failed")

    def audit_maintenance(self) -> AuthorizationAuditMaintenance:
        """Return a bounded maintenance job bound to this exact audit writer and anchor."""
        return AuthorizationAuditMaintenance(
            self.authorization_gateway.audit_writer,
            self.audit_anchor,
        )

    def require_actor(self, actor_id: str) -> Principal:
        if (
            not isinstance(actor_id, str) or not actor_id.strip()
            or actor_id != actor_id.strip() or len(actor_id) > 256
        ):
            raise PermissionError("trusted actor identity resolution failed")
        principal = self.principal_for_actor(actor_id)
        if not isinstance(principal, Principal) or principal.principal_id != actor_id:
            raise PermissionError("trusted actor identity resolution failed")
        return principal

    def require_worker(self, worker_id: str) -> Principal:
        if (
            not isinstance(worker_id, str) or not worker_id.strip()
            or worker_id != worker_id.strip() or len(worker_id) > 256
        ):
            raise PermissionError("trusted workload identity resolution failed")
        principal = self.principal_for_worker(worker_id)
        if (
            not isinstance(principal, Principal)
            or principal.kind != "workload"
            or principal.principal_id != worker_id
            or not principal.tenant_id
            or not principal.agent_id
        ):
            raise PermissionError("trusted workload identity resolution failed")
        return principal
