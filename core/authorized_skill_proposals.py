"""Session-authenticated facade for skill proposal lifecycle operations.

The raw proposal ledger intentionally has no authentication. Production callers
must use this facade and pass a live BuiltInAuthService session token.
"""
from __future__ import annotations

from typing import Any

from core.auth import BuiltInAuthService
from core.skill_improvement_proposals import SkillImprovementProposalStore
from core.skill_proposal_promotion_gate import SkillProposalPromotionGate


class SkillProposalAuthorizationError(PermissionError):
    """A session is missing or lacks the required permission."""


class AuthorizedSkillProposalService:
    """Bind proposal actor identities to authenticated sessions and roles."""

    def __init__(
        self, auth_service: BuiltInAuthService,
        store: SkillImprovementProposalStore,
        promotion_gate: SkillProposalPromotionGate | None = None,
    ):
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("trusted_auth_service_required")
        if not isinstance(store, SkillImprovementProposalStore):
            raise TypeError("trusted_skill_proposal_store_required")
        if promotion_gate is not None and not isinstance(promotion_gate, SkillProposalPromotionGate):
            raise TypeError("trusted_skill_proposal_promotion_gate_required")
        self.auth = auth_service
        self.store = store
        self.promotion_gate = promotion_gate

    def _session_user(self, token: str):
        if not isinstance(token, str) or not token or len(token) > 256 or any(ch.isspace() for ch in token):
            raise SkillProposalAuthorizationError("authentication_required")
        user = self.auth.resolve_session(token)
        if user is None:
            raise SkillProposalAuthorizationError("authentication_required")
        return user

    @staticmethod
    def _require_permission(user: Any, permission: str) -> None:
        if permission not in user.permissions:
            raise SkillProposalAuthorizationError("required_permission_missing")

    def submit(self, session_token: str, **proposal_fields) -> dict[str, Any]:
        user = self._session_user(session_token)
        # Caller cannot choose the owner or author identities.
        forbidden = {"owner_id", "author_id"} & set(proposal_fields)
        if forbidden:
            raise ValueError("actor_identity_fields_are_server_derived")
        return self.store.submit(
            owner_id=user.user_id, author_id=user.user_id, **proposal_fields,
        )

    def list_mine(self, session_token: str, *, limit: int = 50):
        user = self._session_user(session_token)
        return self.store.list_owner(owner_id=user.user_id, limit=limit)

    def get_mine(self, session_token: str, *, proposal_id: str):
        user = self._session_user(session_token)
        return self.store.get(owner_id=user.user_id, proposal_id=proposal_id)

    def events_mine(self, session_token: str, *, proposal_id: str):
        user = self._session_user(session_token)
        proposal = self.store.get(owner_id=user.user_id, proposal_id=proposal_id)
        if proposal is None:
            raise KeyError("proposal_not_found")
        return self.store.list_events(owner_id=user.user_id, proposal_id=proposal_id)

    def review(
        self, session_token: str, *, owner_id: str, proposal_id: str,
        decision: str, review_evidence_sha256: str,
    ) -> dict[str, Any]:
        reviewer = self._session_user(session_token)
        self._require_permission(reviewer, "workflow:approve")
        proposal = self.store.get(owner_id=owner_id, proposal_id=proposal_id)
        if proposal is None:
            raise KeyError("proposal_not_found")
        if proposal["author_id"] == reviewer.user_id:
            raise SkillProposalAuthorizationError("independent_reviewer_required")
        return self.store.review(
            owner_id=owner_id, proposal_id=proposal_id,
            reviewer_id=reviewer.user_id, decision=decision,
            review_evidence_sha256=review_evidence_sha256,
        )

    def rollback(
        self, session_token: str, *, owner_id: str, proposal_id: str,
        rollback_evidence_sha256: str,
    ) -> dict[str, Any]:
        actor = self._session_user(session_token)
        self._require_permission(actor, "workflow:approve")
        return self.store.mark_rolled_back(
            owner_id=owner_id, proposal_id=proposal_id,
            actor_id=actor.user_id,
            rollback_evidence_sha256=rollback_evidence_sha256,
        )

    def verify_for_operator(
        self, session_token: str, *, owner_id: str, proposal_id: str,
        current_base_manifest_sha256: str, artifact_relative_path: str,
        evidence_relative_paths: list[str],
    ) -> dict[str, Any]:
        operator = self._session_user(session_token)
        self._require_permission(operator, "workflow:approve")
        if self.promotion_gate is None:
            raise RuntimeError("promotion_gate_not_configured")
        return self.promotion_gate.verify(
            owner_id=owner_id, proposal_id=proposal_id,
            current_base_manifest_sha256=current_base_manifest_sha256,
            artifact_relative_path=artifact_relative_path,
            evidence_relative_paths=evidence_relative_paths,
        )
