"""Narrow, fail-closed coordinator for explicitly implemented account-erasure stages.

Registered adapters cover local sign-in/session revocation, conversation
fencing/deletion, owner memory and learning, local Knowledge Core, guarded
OAuth credentials, paired-device credentials, and provider-confirmed
owner-scoped OAuth encryption-key destruction. Unavailable key-provider
capabilities block the encryption_keys stage; shared keys are never destroyed.
The authenticated HTTP intake is implemented separately in api.account_erasure.
It records the request and revokes local sessions; the trusted supervisor
dispatches at most one eligible stage per cycle. It is not an unrestricted
background loop, and unavailable adapters leave stages pending or blocked.
"""
from __future__ import annotations

from core.account_erasure_ledger import AccountErasureLedger, ERASURE_STAGES, ErasureConflict
from core.auth import BuiltInAuthService
from core.conversation_store import ConversationConflict, ConversationStore
from core.owner_memory_service import OwnerMemoryService
from learning.service import OwnerLearningService
from knowledge.erasure import KnowledgeCoreErasureService, KnowledgeErasureError
from core.oauth_erasure_service import OAuthErasureService, OAuthErasureError
from core.oauth_credential_vault import OAuthCredentialError
from core.device_pairing import DevicePairingService, DevicePairingError
from core.erasure_artifact_registry import ErasureArtifactRegistry


SESSION_REVOCATION_ADAPTER_VERSION = "builtin-auth-session-revocation-v1"
ACTIVE_WORK_FENCE_ADAPTER_VERSION = "conversation-store-owner-work-fence-v1"
OAUTH_CREDENTIAL_ERASURE_ADAPTER_VERSION = "oauth-credential-erasure-v1"
DEVICE_CREDENTIAL_ERASURE_ADAPTER_VERSION = "paired-device-erasure-v1"
CONVERSATION_ERASURE_ADAPTER_VERSION = "conversation-store-owner-erasure-v1"
_SESSION_EVIDENCE_PREFIX = "auth-session-revocation:"


class AccountErasureCoordinator:
    """Execute only explicitly requested stages with locally implemented adapters.

    worker_id must be injected by trusted application/supervisor composition,
    never accepted from an HTTP request body or an end-user supplied payload.
    """

    def __init__(self, ledger: AccountErasureLedger,
                 auth_service: BuiltInAuthService, *, worker_id: str,
                 conversation_store: ConversationStore | None = None,
                 owner_memory_service: OwnerMemoryService | None = None,
                 learning_service: OwnerLearningService | None = None,
                 knowledge_service: KnowledgeCoreErasureService | None = None,
                 oauth_erasure_service: OAuthErasureService | None = None,
                 device_pairing_service: DevicePairingService | None = None,
                 artifact_registry: ErasureArtifactRegistry | None = None) -> None:
        if not isinstance(ledger, AccountErasureLedger):
            raise TypeError("ledger_must_be_account_erasure_ledger")
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service_must_be_builtin_auth_service")
        if (not isinstance(worker_id, str) or not worker_id.strip()
                or len(worker_id.strip()) > 200):
            raise ValueError("trusted_worker_id_required")
        if conversation_store is not None and not isinstance(conversation_store, ConversationStore):
            raise TypeError("conversation_store_must_be_conversation_store")
        if owner_memory_service is not None and not isinstance(owner_memory_service, OwnerMemoryService):
            raise TypeError("owner_memory_service_must_be_owner_memory_service")
        if owner_memory_service is not None and (
            conversation_store is None or owner_memory_service.work_fence_store is not conversation_store
        ):
            raise ValueError("memory_erasure_requires_same_trusted_conversation_fence_store")
        if learning_service is not None and not isinstance(learning_service, OwnerLearningService):
            raise TypeError("learning_service_must_be_owner_learning_service")
        if learning_service is not None and (
            conversation_store is None or learning_service.work_fence_store is not conversation_store
        ):
            raise ValueError("learning_erasure_requires_same_trusted_conversation_fence_store")
        if knowledge_service is not None and not isinstance(
            knowledge_service, KnowledgeCoreErasureService
        ):
            raise TypeError("knowledge_service_must_be_knowledge_core_erasure_service")
        if knowledge_service is not None and (
            conversation_store is None or knowledge_service.work_fence_store is not conversation_store
        ):
            raise ValueError("knowledge_erasure_requires_same_trusted_conversation_fence_store")
        if oauth_erasure_service is not None and not isinstance(
            oauth_erasure_service, OAuthErasureService
        ):
            raise TypeError("oauth_erasure_service_must_be_oauth_erasure_service")
        if oauth_erasure_service is not None and (
            conversation_store is None or oauth_erasure_service.work_fence_store is not conversation_store
        ):
            raise ValueError("oauth_erasure_requires_same_trusted_conversation_fence_store")
        if device_pairing_service is not None and not isinstance(device_pairing_service, DevicePairingService):
            raise TypeError("device_pairing_service_must_be_device_pairing_service")
        if artifact_registry is not None and not isinstance(artifact_registry, ErasureArtifactRegistry):
            raise TypeError("artifact_registry_must_be_erasure_artifact_registry")
        if artifact_registry is not None and (
            conversation_store is None
            or artifact_registry.work_fence_store is not conversation_store
        ):
            raise ValueError("artifact_registry_requires_same_trusted_conversation_fence_store")
        self.artifact_registry = artifact_registry
        self.device_pairing_service = device_pairing_service
        self.ledger = ledger
        self.auth_service = auth_service
        self.conversation_store = conversation_store
        self.owner_memory_service = owner_memory_service
        self.learning_service = learning_service
        self.knowledge_service = knowledge_service
        self.oauth_erasure_service = oauth_erasure_service
        self.worker_id = worker_id.strip()

    def run_session_revocation_stage(self, *, owner_id: str,
                                     request_id: str) -> dict:
        """Run only session_revocation; all other stages remain unregistered."""
        request = self.ledger.get_request(owner_id=owner_id, request_id=request_id)
        stage = next(item for item in request["stages"]
                     if item["stage_name"] == ERASURE_STAGES[0])
        if stage["status"] == "completed":
            return {
                "request_id": request_id, "stage_name": ERASURE_STAGES[0],
                "status": "completed", "evidence_ref": stage["evidence_ref"],
                "idempotent_replay": True,
            }
        if stage["status"] == "blocked":
            return {
                "request_id": request_id, "stage_name": ERASURE_STAGES[0],
                "status": "blocked", "reason_code": stage["reason_code"],
            }

        claim = self.ledger.claim_stage(
            owner_id=owner_id, request_id=request_id,
            stage_name=ERASURE_STAGES[0], worker_id=self.worker_id,
        )
        try:
            outcome = self.auth_service.disable_and_revoke_sessions_for_erasure(
                owner_id, request_id,
            )
            if not isinstance(outcome, dict):
                raise TypeError("auth_adapter_invalid_receipt")
        except Exception:
            # Cleanup is best-effort: a ledger outage must not replace the
            # original adapter exception or leak its details into the ledger.
            try:
                self.ledger.fail_stage(
                    owner_id=owner_id, request_id=request_id,
                    stage_name=ERASURE_STAGES[0], worker_id=self.worker_id,
                    lease_token=claim["lease_token"], reason_code="auth_adapter_error",
                )
            except Exception:
                pass
            raise

        if not outcome.get("owner_found"):
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id,
                stage_name=ERASURE_STAGES[0], worker_id=self.worker_id,
                lease_token=claim["lease_token"], reason_code="owner_not_found",
                blocked=True,
            )
            return {
                "request_id": request_id, "stage_name": ERASURE_STAGES[0],
                "status": "blocked", "reason_code": "owner_not_found",
            }

        evidence_ref = outcome.get("evidence_ref")
        verified = (
            outcome.get("disabled") is True
            and outcome.get("verified") is True
            and type(outcome.get("remaining_unrevoked_sessions")) is int
            and outcome.get("remaining_unrevoked_sessions") == 0
            and isinstance(evidence_ref, str)
            and evidence_ref.startswith(_SESSION_EVIDENCE_PREFIX)
            and len(evidence_ref) <= 500
        )
        if not verified:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id,
                stage_name=ERASURE_STAGES[0], worker_id=self.worker_id,
                lease_token=claim["lease_token"],
                reason_code="auth_revocation_unverified", blocked=True,
            )
            return {
                "request_id": request_id, "stage_name": ERASURE_STAGES[0],
                "status": "blocked", "reason_code": "auth_revocation_unverified",
            }

        completed = self.ledger.complete_stage(
            owner_id=owner_id, request_id=request_id,
            stage_name=ERASURE_STAGES[0], worker_id=self.worker_id,
            lease_token=claim["lease_token"],
            adapter_version=SESSION_REVOCATION_ADAPTER_VERSION,
            evidence_ref=evidence_ref,
        )
        return {
            "request_id": request_id, "stage_name": ERASURE_STAGES[0],
            "status": "completed", "request_status": completed["request_status"],
            "evidence_ref": evidence_ref, "idempotent_replay": False,
        }

    def run_active_work_fence_stage(self, *, owner_id: str, request_id: str) -> dict:
        """Fence new generations; complete only after all existing leases drain."""
        if self.conversation_store is None:
            raise RuntimeError("conversation_store_adapter_unavailable")
        stage_name = ERASURE_STAGES[1]
        request = self.ledger.get_request(owner_id=owner_id, request_id=request_id)
        stage = next(item for item in request["stages"] if item["stage_name"] == stage_name)
        if stage["status"] == "completed":
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "completed", "evidence_ref": stage["evidence_ref"],
                "idempotent_replay": True,
            }
        if stage["status"] == "blocked":
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked", "reason_code": stage["reason_code"],
            }

        claim = self.ledger.claim_stage(
            owner_id=owner_id, request_id=request_id,
            stage_name=stage_name, worker_id=self.worker_id,
        )
        try:
            outcome = self.conversation_store.fence_owner_work(
                owner_id=owner_id, request_id=request_id,
            )
        except ConversationConflict:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="conflicting_owner_work_fence", blocked=True,
            )
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked", "reason_code": "conflicting_owner_work_fence",
            }
        except Exception:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="conversation_fence_adapter_error",
            )
            raise

        active_leases = outcome.get("active_generation_leases")
        active_runs = outcome.get("active_generation_runs")
        evidence_ref = outcome.get("evidence_ref")
        if (type(active_leases) is not int or active_leases < 0
                or type(active_runs) is not int or active_runs < 0
                or not isinstance(evidence_ref, str)):
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="conversation_fence_unverified", blocked=True,
            )
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked", "reason_code": "conversation_fence_unverified",
            }
        if active_leases or active_runs:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="active_generation_leases_remaining",
            )
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "draining", "active_generation_leases": active_leases,
                "active_generation_runs": active_runs, "new_work_blocked": True,
            }

        completed = self.ledger.complete_stage(
            owner_id=owner_id, request_id=request_id, stage_name=stage_name,
            worker_id=self.worker_id, lease_token=claim["lease_token"],
            adapter_version=ACTIVE_WORK_FENCE_ADAPTER_VERSION,
            evidence_ref=evidence_ref,
        )
        return {
            "request_id": request_id, "stage_name": stage_name,
            "status": "completed", "request_status": completed["request_status"],
            "evidence_ref": evidence_ref, "new_work_blocked": True,
            "idempotent_replay": False,
        }

    def run_conversations_stage(self, *, owner_id: str, request_id: str) -> dict:
        """Delete all conversation data only after the durable work fence is complete."""
        if self.conversation_store is None:
            raise RuntimeError("conversation_store_adapter_unavailable")
        stage_name = ERASURE_STAGES[2]
        request = self.ledger.get_request(owner_id=owner_id, request_id=request_id)
        stage = next(item for item in request["stages"] if item["stage_name"] == stage_name)
        if stage["status"] == "completed":
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "completed", "evidence_ref": stage["evidence_ref"],
                "idempotent_replay": True,
            }
        if stage["status"] == "blocked":
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked", "reason_code": stage["reason_code"],
            }

        claim = self.ledger.claim_stage(
            owner_id=owner_id, request_id=request_id,
            stage_name=stage_name, worker_id=self.worker_id,
        )
        try:
            outcome = self.conversation_store.delete_all_owner_conversations(
                owner_id=owner_id, request_id=request_id,
            )
        except ConversationConflict as exc:
            message = str(exc)
            blocked = "not_drained" not in message
            reason = (
                "conversation_generation_work_not_drained"
                if not blocked else "conversation_erasure_fence_or_verification_conflict"
            )
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code=reason, blocked=blocked,
            )
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked" if blocked else "draining",
                "reason_code": reason,
            }
        except Exception:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="conversation_erasure_adapter_error",
            )
            raise

        counts = (
            outcome.get("conversations_deleted"),
            outcome.get("messages_deleted"),
            outcome.get("remaining_conversations"),
            outcome.get("remaining_messages"),
            outcome.get("remaining_generation_leases"),
            outcome.get("remaining_generation_runs"),
        )
        evidence_ref = outcome.get("evidence_ref")
        if (
            any(type(value) is not int or value < 0 for value in counts)
            or any(value != 0 for value in counts[2:])
            or not isinstance(evidence_ref, str)
            or not evidence_ref.startswith("conversation-erasure:")
            or len(evidence_ref) > 500
        ):
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="conversation_erasure_unverified", blocked=True,
            )
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked", "reason_code": "conversation_erasure_unverified",
            }

        completed = self.ledger.complete_stage(
            owner_id=owner_id, request_id=request_id, stage_name=stage_name,
            worker_id=self.worker_id, lease_token=claim["lease_token"],
            adapter_version=CONVERSATION_ERASURE_ADAPTER_VERSION,
            evidence_ref=evidence_ref,
        )
        return {
            "request_id": request_id, "stage_name": stage_name,
            "status": "completed", "request_status": completed["request_status"],
            "conversations_deleted": counts[0], "messages_deleted": counts[1],
            "evidence_ref": evidence_ref, "idempotent_replay": False,
        }

    def run_memory_stage(self, *, owner_id: str, request_id: str) -> dict:
        """Erase local owner memory after the matching work fence and conversation stage."""
        if self.owner_memory_service is None or self.conversation_store is None:
            raise RuntimeError("owner_memory_erasure_adapter_unavailable")
        stage_name = ERASURE_STAGES[3]
        request = self.ledger.get_request(owner_id=owner_id, request_id=request_id)
        stage = next(item for item in request["stages"] if item["stage_name"] == stage_name)
        if stage["status"] == "completed":
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "completed", "evidence_ref": stage["evidence_ref"],
                "idempotent_replay": True,
            }
        if stage["status"] == "blocked":
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked", "reason_code": stage["reason_code"],
            }

        if not self.conversation_store.is_owner_work_fenced(
            owner_id=owner_id, request_id=request_id,
        ):
            raise ErasureConflict("matching_owner_work_fence_required")

        claim = self.ledger.claim_stage(
            owner_id=owner_id, request_id=request_id,
            stage_name=stage_name, worker_id=self.worker_id,
        )
        try:
            outcome = self.owner_memory_service.delete_owner(
                owner_id, request_id=request_id,
            )
        except RuntimeError as exc:
            reason = str(exc).split(":", 1)[0].strip()
            blocked = reason in {
                "owner_memory_namespace_contains_unmanaged_files",
                "owner_memory_namespace_unsafe",
                "owner_memory_file_unsafe",
                "owner_memory_namespace_permissions_unsafe",
                "owner_memory_erasure_safe_directory_adapter_unavailable",
                "owner_memory_erasure_request_conflict",
            }
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="owner_memory_operator_review_required" if blocked
                    else "owner_memory_erasure_adapter_error",
                blocked=blocked,
            )
            if blocked:
                return {
                    "request_id": request_id, "stage_name": stage_name,
                    "status": "blocked", "reason_code": "owner_memory_operator_review_required",
                }
            raise
        except Exception:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="owner_memory_erasure_adapter_error",
            )
            raise

        evidence_ref = outcome.get("evidence_ref")
        verified = (
            outcome.get("consent_disabled") is True
            and outcome.get("key_deleted_or_absent") is True
            and outcome.get("namespace_removed") is True
            and outcome.get("tombstone_persisted") is True
            and type(outcome.get("files_unlinked")) is int
            and outcome["files_unlinked"] >= 0
            and isinstance(evidence_ref, str)
            and evidence_ref.startswith("owner-memory-erasure:")
            and len(evidence_ref) <= 500
        )
        if not verified:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="owner_memory_erasure_unverified", blocked=True,
            )
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked", "reason_code": "owner_memory_erasure_unverified",
            }

        completed = self.ledger.complete_stage(
            owner_id=owner_id, request_id=request_id, stage_name=stage_name,
            worker_id=self.worker_id, lease_token=claim["lease_token"],
            adapter_version="owner-memory-erasure-v2",
            evidence_ref=evidence_ref,
        )
        return {
            "request_id": request_id, "stage_name": stage_name,
            "status": "completed", "request_status": completed["request_status"],
            "files_unlinked": outcome["files_unlinked"],
            "evidence_ref": evidence_ref, "idempotent_replay": False,
        }


    def run_learning_stage(self, *, owner_id: str, request_id: str) -> dict:
        """Erase consented experience and preference ledgers after memory erasure."""
        if self.learning_service is None or self.conversation_store is None:
            raise RuntimeError("owner_learning_erasure_adapter_unavailable")
        stage_name = ERASURE_STAGES[4]
        request = self.ledger.get_request(owner_id=owner_id, request_id=request_id)
        stage = next(item for item in request["stages"] if item["stage_name"] == stage_name)
        if stage["status"] == "completed":
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "completed", "evidence_ref": stage["evidence_ref"],
                "idempotent_replay": True,
            }
        if stage["status"] == "blocked":
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked", "reason_code": stage["reason_code"],
            }
        if not self.conversation_store.is_owner_work_fenced(
            owner_id=owner_id, request_id=request_id,
        ):
            raise ErasureConflict("matching_owner_work_fence_required")

        claim = self.ledger.claim_stage(
            owner_id=owner_id, request_id=request_id,
            stage_name=stage_name, worker_id=self.worker_id,
        )
        try:
            outcome = self.learning_service.erase_owner(
                owner_id, request_id=request_id,
            )
        except (RuntimeError, PermissionError) as exc:
            reason = str(exc).split(":", 1)[0].strip()
            blocked = reason in {
                "learning_namespace_contains_unmanaged_files",
                "learning_namespace_file_unsafe",
                "learning_erasure_tombstone_unsafe",
                "learning_owner_already_erased",
                "matching_owner_work_fence_required",
            }
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="owner_learning_operator_review_required" if blocked
                    else "owner_learning_erasure_adapter_error",
                blocked=blocked,
            )
            if blocked:
                return {
                    "request_id": request_id, "stage_name": stage_name,
                    "status": "blocked",
                    "reason_code": "owner_learning_operator_review_required",
                }
            raise
        except Exception:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="owner_learning_erasure_adapter_error",
            )
            raise

        evidence_ref = outcome.get("evidence_ref")
        verified = (
            outcome.get("verified") is True
            and outcome.get("consent_disabled") is True
            and outcome.get("experience_records_deleted") is True
            and outcome.get("preference_records_deleted") is True
            and outcome.get("tombstone_persisted") is True
            and isinstance(evidence_ref, str)
            and evidence_ref.startswith("owner-learning-erasure:")
            and len(evidence_ref) <= 500
        )
        if not verified:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="owner_learning_erasure_unverified", blocked=True,
            )
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked", "reason_code": "owner_learning_erasure_unverified",
            }

        completed = self.ledger.complete_stage(
            owner_id=owner_id, request_id=request_id, stage_name=stage_name,
            worker_id=self.worker_id, lease_token=claim["lease_token"],
            adapter_version="owner-learning-erasure-v1",
            evidence_ref=evidence_ref,
        )
        return {
            "request_id": request_id, "stage_name": stage_name,
            "status": "completed", "request_status": completed["request_status"],
            "evidence_ref": evidence_ref, "idempotent_replay": False,
        }


    def run_knowledge_stage(self, *, owner_id: str, request_id: str) -> dict:
        """Erase indexed Knowledge Core data after the five earlier local stages."""
        if self.knowledge_service is None or self.conversation_store is None:
            raise RuntimeError("knowledge_erasure_adapter_unavailable")
        stage_name = ERASURE_STAGES[5]
        request = self.ledger.get_request(owner_id=owner_id, request_id=request_id)
        stage = next(item for item in request["stages"] if item["stage_name"] == stage_name)
        if stage["status"] == "completed":
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "completed", "evidence_ref": stage["evidence_ref"],
                "idempotent_replay": True,
            }
        if stage["status"] == "blocked":
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked", "reason_code": stage["reason_code"],
            }
        if not self.conversation_store.is_owner_work_fenced(
            owner_id=owner_id, request_id=request_id,
        ):
            raise ErasureConflict("matching_owner_work_fence_required")

        claim = self.ledger.claim_stage(
            owner_id=owner_id, request_id=request_id,
            stage_name=stage_name, worker_id=self.worker_id,
        )
        try:
            outcome = self.knowledge_service.erase_owner(
                owner_id, request_id=request_id,
            )
        except KnowledgeErasureError as exc:
            blocked_codes = {
                "matching_owner_work_fence_required",
                "knowledge_schema_v4_required",
                "knowledge_schema_integrity_failed",
                "knowledge_erasure_tombstone_schema_invalid",
                "knowledge_owner_already_erased",
                "knowledge_records_reappeared_after_erasure",
                "knowledge_owner_record_remains",
                "knowledge_derived_record_remains",
                "knowledge_foreign_key_verification_failed",
                "knowledge_source_tombstone_verification_failed",
                "knowledge_source_tombstone_conflict",
                "knowledge_erasure_evidence_incomplete",
                "knowledge_erasure_owner_tombstone_missing",
            }
            blocked = exc.code in blocked_codes
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="knowledge_operator_review_required" if blocked
                    else "knowledge_erasure_adapter_error",
                blocked=blocked,
            )
            if blocked:
                return {
                    "request_id": request_id, "stage_name": stage_name,
                    "status": "blocked", "reason_code": "knowledge_operator_review_required",
                }
            raise
        except Exception:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="knowledge_erasure_adapter_error",
            )
            raise

        evidence_ref = outcome.get("evidence_ref")
        verified = (
            outcome.get("verified") is True
            and outcome.get("tombstone_persisted") is True
            and outcome.get("scopes_pseudonymized") is True
            and outcome.get("sources_deleted") is True
            and outcome.get("derived_records_deleted") is True
            and outcome.get("access_revoked") is True
            and outcome.get("original_files_preserved") is True
            and isinstance(evidence_ref, str)
            and evidence_ref.startswith("owner-knowledge-erasure:")
            and len(evidence_ref) <= 500
        )
        if not verified:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="knowledge_erasure_unverified", blocked=True,
            )
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked", "reason_code": "knowledge_erasure_unverified",
            }

        completed = self.ledger.complete_stage(
            owner_id=owner_id, request_id=request_id, stage_name=stage_name,
            worker_id=self.worker_id, lease_token=claim["lease_token"],
            adapter_version="knowledge-core-owner-erasure-v1",
            evidence_ref=evidence_ref,
        )
        return {
            "request_id": request_id, "stage_name": stage_name,
            "status": "completed", "request_status": completed["request_status"],
            "scope_count": outcome["scope_count"],
            "source_count": outcome["source_count"],
            "evidence_ref": evidence_ref, "idempotent_replay": False,
        }


    def run_credentials_stage(self, *, owner_id: str, request_id: str) -> dict:
        """Revoke configured remote OAuth grants before deleting local credentials."""
        if self.oauth_erasure_service is None or self.conversation_store is None:
            raise RuntimeError("oauth_erasure_adapter_unavailable")
        stage_name = ERASURE_STAGES[6]
        request = self.ledger.get_request(owner_id=owner_id, request_id=request_id)
        stage = next(item for item in request["stages"] if item["stage_name"] == stage_name)
        if stage["status"] == "completed":
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "completed", "evidence_ref": stage["evidence_ref"],
                "idempotent_replay": True,
            }
        if stage["status"] == "blocked":
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked", "reason_code": stage["reason_code"],
            }
        if not self.conversation_store.is_owner_work_fenced(
            owner_id=owner_id, request_id=request_id,
        ):
            raise ErasureConflict("matching_owner_work_fence_required")

        claim = self.ledger.claim_stage(
            owner_id=owner_id, request_id=request_id,
            stage_name=stage_name, worker_id=self.worker_id,
        )
        try:
            outcome = self.oauth_erasure_service.erase_owner(
                owner_id, request_id=request_id,
            )
        except OAuthErasureError as exc:
            blocked_codes = {
                "matching_owner_work_fence_required",
                "oauth_owner_already_erasing",
                "oauth_erasure_fence_persistence_failed",
                "oauth_account_limit_exceeded",
                "oauth_revocation_journal_conflict",
                "oauth_remote_revocation_requires_operator_review",
                "oauth_remote_revocation_ambiguous",
                "oauth_remote_revocation_not_confirmed",
                "oauth_credential_missing_for_remote_revocation",
                "oauth_records_reappeared_after_erasure",
                "oauth_local_deletion_verification_failed",
                "oauth_owner_tombstone_verification_failed",
            }
            blocked = exc.code in blocked_codes
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="oauth_operator_review_required" if blocked
                    else "oauth_erasure_adapter_error",
                blocked=blocked,
            )
            if blocked:
                return {
                    "request_id": request_id, "stage_name": stage_name,
                    "status": "blocked", "reason_code": "oauth_operator_review_required",
                }
            raise
        except Exception:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="oauth_erasure_adapter_error",
            )
            raise

        evidence_ref = outcome.get("evidence_ref")
        remote_count = outcome.get("remote_revocations_confirmed")
        verified = (
            outcome.get("verified") is True
            and outcome.get("owner_tombstones_persisted") is True
            and outcome.get("local_credentials_deleted") is True
            and outcome.get("connection_metadata_deleted") is True
            and type(remote_count) is int and remote_count >= 0
            and type(outcome.get("credential_rows_deleted")) is int
            and outcome["credential_rows_deleted"] >= 0
            and type(outcome.get("connection_rows_deleted")) is int
            and outcome["connection_rows_deleted"] >= 0
            and isinstance(evidence_ref, str)
            and evidence_ref.startswith("oauth-erasure:")
            and len(evidence_ref) <= 500
        )
        if not verified:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="oauth_erasure_unverified", blocked=True,
            )
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked", "reason_code": "oauth_erasure_unverified",
            }

        completed = self.ledger.complete_stage(
            owner_id=owner_id, request_id=request_id, stage_name=stage_name,
            worker_id=self.worker_id, lease_token=claim["lease_token"],
            adapter_version=OAUTH_CREDENTIAL_ERASURE_ADAPTER_VERSION,
            evidence_ref=evidence_ref,
        )
        return {
            "request_id": request_id, "stage_name": stage_name,
            "status": "completed", "request_status": completed["request_status"],
            "remote_revocations_confirmed": remote_count,
            "credential_rows_deleted": outcome["credential_rows_deleted"],
            "connection_rows_deleted": outcome["connection_rows_deleted"],
            "evidence_ref": evidence_ref, "idempotent_replay": False,
        }

    def run_device_credentials_stage(self, *, owner_id: str, request_id: str) -> dict:
        """Revoke paired devices only after the account work fence and OAuth stage."""
        if self.device_pairing_service is None or self.conversation_store is None:
            raise RuntimeError("device_credential_erasure_adapter_unavailable")
        stage_name = ERASURE_STAGES[7]
        request = self.ledger.get_request(owner_id=owner_id, request_id=request_id)
        stage = next(item for item in request["stages"] if item["stage_name"] == stage_name)
        if stage["status"] == "completed":
            return {"request_id": request_id, "stage_name": stage_name, "status": "completed", "evidence_ref": stage["evidence_ref"], "idempotent_replay": True}
        if stage["status"] == "blocked":
            return {"request_id": request_id, "stage_name": stage_name, "status": "blocked", "reason_code": stage["reason_code"]}
        if not self.conversation_store.is_owner_work_fenced(owner_id=owner_id, request_id=request_id):
            raise ErasureConflict("matching_owner_work_fence_required")
        claim = self.ledger.claim_stage(owner_id=owner_id, request_id=request_id, stage_name=stage_name, worker_id=self.worker_id)
        try:
            outcome = self.device_pairing_service.erase_owner_devices(owner_id, request_id)
        except DevicePairingError:
            self.ledger.fail_stage(owner_id=owner_id, request_id=request_id, stage_name=stage_name, worker_id=self.worker_id, lease_token=claim["lease_token"], reason_code="device_credential_erasure_conflict", blocked=True)
            return {"request_id": request_id, "stage_name": stage_name, "status": "blocked", "reason_code": "device_credential_erasure_conflict"}
        except Exception:
            self.ledger.fail_stage(owner_id=owner_id, request_id=request_id, stage_name=stage_name, worker_id=self.worker_id, lease_token=claim["lease_token"], reason_code="device_credential_erasure_adapter_error")
            raise
        count_fields = (
            "devices_revoked", "inference_jobs_cancelled", "device_tasks_cancelled",
            "device_task_leases_fenced", "capability_grants_revoked",
        )
        remaining_fields = (
            "remaining_active_devices", "remaining_pairing_challenges",
            "remaining_inference_jobs", "remaining_device_tasks",
            "remaining_capability_grants",
        )
        if (outcome.get("verified") is not True
                or outcome.get("pairing_disabled") is not True
                or outcome.get("tombstone_request_id") != request_id
                or any(type(outcome.get(field)) is not int or outcome[field] < 0 for field in count_fields)
                or any(type(outcome.get(field)) is not int or outcome[field] != 0 for field in remaining_fields)):
            self.ledger.fail_stage(owner_id=owner_id, request_id=request_id, stage_name=stage_name, worker_id=self.worker_id, lease_token=claim["lease_token"], reason_code="device_credential_erasure_unverified", blocked=True)
            return {"request_id": request_id, "stage_name": stage_name, "status": "blocked", "reason_code": "device_credential_erasure_unverified"}
        import hashlib
        evidence_ref = "device-erasure:" + hashlib.sha256((owner_id + ":" + request_id).encode("utf-8")).hexdigest()
        completed = self.ledger.complete_stage(owner_id=owner_id, request_id=request_id, stage_name=stage_name, worker_id=self.worker_id, lease_token=claim["lease_token"], adapter_version=DEVICE_CREDENTIAL_ERASURE_ADAPTER_VERSION, evidence_ref=evidence_ref)
        return {
            "request_id": request_id, "stage_name": stage_name,
            "status": "completed", "request_status": completed["request_status"],
            **{field: outcome[field] for field in count_fields},
            "evidence_ref": evidence_ref, "idempotent_replay": False,
        }


    def run_encryption_keys_stage(self, *, owner_id: str, request_id: str) -> dict:
        """Destroy only explicitly owner-scoped OAuth keys and verify each deletion."""
        if self.oauth_erasure_service is None or self.conversation_store is None:
            raise RuntimeError("encryption_key_erasure_adapter_unavailable")
        stage_name = ERASURE_STAGES[8]
        request = self.ledger.get_request(owner_id=owner_id, request_id=request_id)
        stage = next(item for item in request["stages"] if item["stage_name"] == stage_name)
        if stage["status"] == "completed":
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "completed", "evidence_ref": stage["evidence_ref"],
                "idempotent_replay": True,
            }
        if stage["status"] == "blocked":
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked", "reason_code": stage["reason_code"],
            }
        if not self.conversation_store.is_owner_work_fenced(
            owner_id=owner_id, request_id=request_id,
        ):
            raise ErasureConflict("matching_owner_work_fence_required")
        claim = self.ledger.claim_stage(
            owner_id=owner_id, request_id=request_id,
            stage_name=stage_name, worker_id=self.worker_id,
        )
        try:
            outcome = self.oauth_erasure_service.vault.destroy_owner_key_references(
                owner_id=owner_id, request_id=request_id,
            )
        except OAuthCredentialError as exc:
            blocked = exc.args and exc.args[0] in {
                "owner_scoped_key_destruction_unavailable",
                "encryption_key_is_shared_or_scope_unverified",
                "owner_key_destruction_unverified",
                "owner_key_destruction_verification_failed",
                "owner_key_destruction_incomplete",
            }
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="owner_key_provider_review_required" if blocked
                    else "owner_key_erasure_adapter_error",
                blocked=bool(blocked),
            )
            if blocked:
                return {
                    "request_id": request_id, "stage_name": stage_name,
                    "status": "blocked", "reason_code": "owner_key_provider_review_required",
                }
            raise
        except Exception:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="owner_key_erasure_adapter_error",
            )
            raise
        if (outcome.get("verified") is not True
                or type(outcome.get("keys_destroyed")) is not int
                or outcome["keys_destroyed"] < 0
                or outcome.get("keys_remaining") != 0):
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                reason_code="owner_key_erasure_unverified", blocked=True,
            )
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "blocked", "reason_code": "owner_key_erasure_unverified",
            }
        import hashlib
        evidence_ref = "owner-key-erasure:" + hashlib.sha256(
            (owner_id + ":" + request_id).encode("utf-8")
        ).hexdigest()
        completed = self.ledger.complete_stage(
            owner_id=owner_id, request_id=request_id, stage_name=stage_name,
            worker_id=self.worker_id, lease_token=claim["lease_token"],
            adapter_version="owner-scoped-key-destruction-v1",
            evidence_ref=evidence_ref,
        )
        return {
            "request_id": request_id, "stage_name": stage_name,
            "status": "completed", "request_status": completed["request_status"],
            "keys_destroyed": outcome["keys_destroyed"],
            "evidence_ref": evidence_ref, "idempotent_replay": False,
        }


    def _run_artifact_inventory_stage(
        self, *, owner_id: str, request_id: str, stage_index: int,
        categories: set[str], adapter_version: str,
    ) -> dict:
        """Complete a derived-storage stage only after inventory and receipts verify."""
        if self.artifact_registry is None or self.conversation_store is None:
            raise RuntimeError("derived_artifact_registry_unavailable")
        stage_name = ERASURE_STAGES[stage_index]
        if not self.conversation_store.is_owner_work_fenced(
            owner_id=owner_id, request_id=request_id,
        ):
            raise ErasureConflict("matching_owner_work_fence_required")
        request = self.ledger.get_request(owner_id=owner_id, request_id=request_id)
        stage = next(item for item in request["stages"] if item["stage_name"] == stage_name)
        if stage["status"] == "completed":
            replay_summary = self.artifact_registry.summary(
                owner_id=owner_id, request_id=request_id, categories=categories,
            )
            if (
                not replay_summary["verified"]
                or not set(categories).issubset(set(replay_summary["sealed_categories"]))
            ):
                return {
                    "request_id": request_id, "stage_name": stage_name,
                    "status": "blocked",
                    "reason_code": "derived_artifact_fence_or_inventory_invalidated",
                    "inventory_complete": replay_summary["inventory_complete"],
                    "destinations_incomplete": replay_summary["destinations_incomplete"],
                    "missing_categories": replay_summary["missing_categories"],
                }
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "completed", "evidence_ref": stage["evidence_ref"],
                "idempotent_replay": True, "artifact_summary": replay_summary,
            }

        # Claim first: the ledger atomically enforces all prerequisite stages.
        # Never seal a category inventory for a stage that is not yet eligible.
        claim = self.ledger.claim_stage(
            owner_id=owner_id, request_id=request_id,
            stage_name=stage_name, worker_id=self.worker_id,
        )
        try:
            # Freeze this category set only after the ordered stage claim.
            # The registry verifies the inventory and writer fences in its
            # transaction, preventing late artifacts from appearing afterward.
            try:
                self.artifact_registry.seal_categories(
                    owner_id=owner_id, request_id=request_id, categories=categories,
                )
            except Exception:
                summary = self.artifact_registry.summary(
                    owner_id=owner_id, request_id=request_id, categories=categories,
                )
                if not summary["verified"]:
                    self.ledger.fail_stage(
                        owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                        worker_id=self.worker_id, lease_token=claim["lease_token"],
                        reason_code="derived_artifact_inventory_or_deletion_pending",
                    )
                    return {
                        "request_id": request_id, "stage_name": stage_name,
                        "status": "pending",
                        "reason_code": "derived_artifact_inventory_or_deletion_pending",
                        "inventory_complete": summary["inventory_complete"],
                        "destinations_incomplete": summary["destinations_incomplete"],
                        "missing_categories": summary["missing_categories"],
                        "required_pending": summary["required_pending"],
                        "expired_holds": summary["expired_holds"],
                    }
                raise

            summary = self.artifact_registry.summary(
                owner_id=owner_id, request_id=request_id, categories=categories,
            )
            if not summary["verified"]:
                self.ledger.fail_stage(
                    owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                    worker_id=self.worker_id, lease_token=claim["lease_token"],
                    reason_code="derived_artifact_verification_changed",
                    blocked=True,
                )
                return {
                    "request_id": request_id, "stage_name": stage_name,
                    "status": "blocked",
                    "reason_code": "derived_artifact_verification_changed",
                    "inventory_complete": summary["inventory_complete"],
                    "destinations_incomplete": summary["destinations_incomplete"],
                    "required_pending": summary["required_pending"],
                    "expired_holds": summary["expired_holds"],
                }

            import hashlib
            evidence_ref = "derived-erasure:" + hashlib.sha256(
                (owner_id + ":" + request_id + ":" + stage_name).encode("utf-8")
            ).hexdigest()
            completed = self.ledger.complete_stage(
                owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                worker_id=self.worker_id, lease_token=claim["lease_token"],
                adapter_version=adapter_version, evidence_ref=evidence_ref,
            )
            return {
                "request_id": request_id, "stage_name": stage_name,
                "status": "completed", "request_status": completed["request_status"],
                "evidence_ref": evidence_ref, "idempotent_replay": False,
                "artifact_summary": summary,
            }
        except Exception:
            # Release only this worker's current lease. Preserve the original
            # failure if ledger cleanup itself is unavailable.
            try:
                self.ledger.fail_stage(
                    owner_id=owner_id, request_id=request_id, stage_name=stage_name,
                    worker_id=self.worker_id, lease_token=claim["lease_token"],
                    reason_code="derived_artifact_erasure_adapter_error",
                )
            except Exception:
                pass
            raise

    def run_exports_stage(self, *, owner_id: str, request_id: str) -> dict:
        return self._run_artifact_inventory_stage(
            owner_id=owner_id, request_id=request_id, stage_index=9,
            categories={"export"}, adapter_version="derived-export-erasure-v1",
        )

    def run_logs_and_audit_stage(self, *, owner_id: str, request_id: str) -> dict:
        return self._run_artifact_inventory_stage(
            owner_id=owner_id, request_id=request_id, stage_index=10,
            categories={"log"}, adapter_version="derived-log-erasure-v1",
        )

    def run_backups_and_replicas_stage(self, *, owner_id: str, request_id: str) -> dict:
        return self._run_artifact_inventory_stage(
            owner_id=owner_id, request_id=request_id, stage_index=11,
            categories={"backup", "snapshot", "replica", "wal", "journal"},
            adapter_version="derived-backup-replica-erasure-v1",
        )

    def run_final_verification_stage(self, *, owner_id: str, request_id: str) -> dict:
        return self._run_artifact_inventory_stage(
            owner_id=owner_id, request_id=request_id, stage_index=12,
            categories={"export", "log", "backup", "snapshot", "replica", "wal", "journal"},
            adapter_version="account-erasure-final-verification-v1",
        )
