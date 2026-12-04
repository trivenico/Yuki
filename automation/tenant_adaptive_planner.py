"""Trusted composition adapter for provider-backed tenant plan proposals."""
from __future__ import annotations

from automation.tenant_agent_coordinator import TenantAgentCoordinator
from automation.tenant_plan_candidate_generator import TenantPlanCandidateGenerator


class TenantAdaptivePlanner:
    """Generate and persist owner-review proposals without approving or dispatching.

    Provider selection is deliberately injected by trusted host composition.
    This class never chooses a cloud provider, reads credentials, or changes
    tenant data-sharing policy.
    """

    def __init__(
        self, coordinator: TenantAgentCoordinator,
        candidate_generator: TenantPlanCandidateGenerator,
    ):
        if type(coordinator) is not TenantAgentCoordinator:
            raise TypeError("a trusted TenantAgentCoordinator is required")
        if type(candidate_generator) is not TenantPlanCandidateGenerator:
            raise TypeError("a trusted TenantPlanCandidateGenerator is required")
        self.coordinator = coordinator
        self.candidate_generator = candidate_generator

    def propose(self, *, plan_id: str):
        """Return a durable proposal; owner approval and application remain separate."""
        return self.coordinator.generate_plan_revision_proposal(
            plan_id=plan_id, candidate_generator=self.candidate_generator,
        )

def build_tenant_adaptive_planner(
    coordinator: TenantAgentCoordinator, provider, *,
    max_candidates: int = 10, max_response_chars: int = 12_000,
) -> TenantAdaptivePlanner:
    """Compose the tenant planner with an explicitly selected provider.

    The caller owns provider selection, credentials, data-residency policy and
    provider lifecycle. No default provider or cloud fallback is selected here.
    """
    return TenantAdaptivePlanner(
        coordinator,
        TenantPlanCandidateGenerator(
            provider, max_candidates=max_candidates,
            max_response_chars=max_response_chars,
        ),
    )