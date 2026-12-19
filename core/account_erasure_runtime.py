"""Trusted host composition for bounded account-erasure supervision.

This factory is separate from HTTP request handling. Callers supply host-owned
stores, adapters and a stable workload identity. The coordinator validates that
every owner-data adapter shares the exact durable ConversationStore fence
before a scheduler can be created.
"""
from __future__ import annotations

from core.account_erasure_coordinator import AccountErasureCoordinator
from core.account_erasure_ledger import AccountErasureLedger
from core.account_erasure_scheduler import AccountErasureScheduler
from core.account_erasure_supervisor import AccountErasureSupervisor
from core.auth import BuiltInAuthService
from core.conversation_store import ConversationStore
from core.device_pairing import DevicePairingService
from core.erasure_artifact_registry import ErasureArtifactRegistry
from core.oauth_erasure_service import OAuthErasureService
from core.owner_memory_service import OwnerMemoryService
from knowledge.erasure import KnowledgeCoreErasureService
from learning.service import OwnerLearningService


def build_account_erasure_scheduler(
    *,
    ledger: AccountErasureLedger,
    auth_service: BuiltInAuthService,
    conversation_store: ConversationStore,
    worker_id: str,
    owner_memory_service: OwnerMemoryService | None = None,
    learning_service: OwnerLearningService | None = None,
    knowledge_service: KnowledgeCoreErasureService | None = None,
    oauth_erasure_service: OAuthErasureService | None = None,
    device_pairing_service: DevicePairingService | None = None,
    artifact_registry: ErasureArtifactRegistry | None = None,
    interval_seconds: float = 30.0,
    request_limit: int = 20,
    retry_failed_requests: bool = False,
) -> AccountErasureScheduler:
    """Compose a service-identity scheduler over one canonical owner fence.

    The scheduler uses the supervisor's service cycle: owners are enumerated
    from the private erasure ledger, never supplied by an HTTP caller. The
    worker ID and all adapters are deployment-owned inputs. Missing adapters
    remain pending or fail closed at dispatch; no unimplemented stage is marked done.
    """
    if not isinstance(ledger, AccountErasureLedger):
        raise TypeError("ledger_must_be_account_erasure_ledger")
    if not isinstance(auth_service, BuiltInAuthService):
        raise TypeError("auth_service_must_be_builtin_auth_service")
    if not isinstance(conversation_store, ConversationStore):
        raise TypeError("conversation_store_must_be_conversation_store")
    if (
        not isinstance(worker_id, str)
        or not worker_id.strip()
        or worker_id != worker_id.strip()
        or len(worker_id) > 200
        or any(ord(char) < 32 or ord(char) == 127 for char in worker_id)
    ):
        raise ValueError("trusted_worker_id_required")
    if type(retry_failed_requests) is not bool:
        raise TypeError("retry_failed_requests_must_be_boolean")

    def coordinator_for_owner(owner_id: str) -> AccountErasureCoordinator:
        if (
            not isinstance(owner_id, str)
            or not owner_id.strip()
            or owner_id != owner_id.strip()
            or len(owner_id) > 200
            or any(ord(char) < 32 or ord(char) == 127 for char in owner_id)
        ):
            raise ValueError("trusted_owner_identity_required")
        return AccountErasureCoordinator(
            ledger,
            auth_service,
            worker_id=worker_id,
            conversation_store=conversation_store,
            owner_memory_service=owner_memory_service,
            learning_service=learning_service,
            knowledge_service=knowledge_service,
            oauth_erasure_service=oauth_erasure_service,
            device_pairing_service=device_pairing_service,
            artifact_registry=artifact_registry,
        )

    # Validate adapter types and exact fence identity during host composition,
    # not on the first background cycle that happens to encounter a request.
    coordinator_for_owner("_composition_validation")
    supervisor = AccountErasureSupervisor(
        ledger,
        coordinator_for_owner,
        # The service cycle reads owner identities from the private ledger.
        # This provider is present only for the supervisor's user-cycle API.
        owner_id_provider=lambda: None,
        request_limit=request_limit,
        retry_failed_requests=retry_failed_requests,
    )
    return AccountErasureScheduler(
        supervisor,
        interval_seconds=interval_seconds,
    )
