"""Trusted host factory for strict production authorization composition.

Identity resolution, authorization policy and the independent audit anchor are
host-supplied dependencies. This module never derives trust from environment
variables, YAML, prompts, request payloads or model output.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from core.authorization import AuthorizationPolicy, Principal
from core.authorization_audit import AuthorizationAuditAnchor, SQLiteAuthorizationAuditLog
from core.authorization_gateway import AuthorizationGateway
from core.production_security import ProductionSecurityContext


def build_production_security_context(
    *,
    audit_database_path: str | Path,
    policy: AuthorizationPolicy,
    principal_for_actor: Callable[[str], Principal],
    principal_for_worker: Callable[[str], Principal],
    policy_revision: str,
    audit_anchor: AuthorizationAuditAnchor,
    audit_checkpoint_max_age_seconds: float = 300.0,
) -> ProductionSecurityContext:
    """Build strict security from dependencies provisioned by a trusted host.

    The independent anchor must already be provisioned. The factory deliberately
    does not initialize, reset or silently replace a missing anchor.
    """
    if not isinstance(policy, AuthorizationPolicy):
        raise TypeError("trusted_host_authorization_policy_required")
    if not isinstance(audit_anchor, AuthorizationAuditAnchor):
        raise TypeError("independent_authorization_audit_anchor_required")
    if not callable(principal_for_actor) or not callable(principal_for_worker):
        raise TypeError("trusted_host_identity_resolvers_required")
    if not isinstance(audit_database_path, (str, Path)):
        raise TypeError("audit_database_path_must_be_pathlike")
    path = Path(audit_database_path).expanduser()
    if not path.is_absolute():
        raise ValueError("production_audit_database_path_must_be_absolute")

    audit_log = SQLiteAuthorizationAuditLog(str(path))
    gateway = AuthorizationGateway(policy, audit=audit_log)
    return ProductionSecurityContext(
        authorization_gateway=gateway,
        principal_for_actor=principal_for_actor,
        principal_for_worker=principal_for_worker,
        policy_revision=policy_revision,
        audit_anchor=audit_anchor,
        audit_checkpoint_max_age_seconds=audit_checkpoint_max_age_seconds,
    )
