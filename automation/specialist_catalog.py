"""Curated catalog of 100 bounded Yuki specialist definitions.

These are task-routing profiles, not 100 permanently running model processes.
They share a small number of safe execution families and are scheduled by the
durable coordinator under its existing approval and concurrency limits.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Callable, Mapping

from automation.agent_coordinator import SpecialistAgent


@dataclass(frozen=True)
class SpecialistDefinition:
    agent_id: str
    name: str
    capability: str
    family: str
    focus: str


# 25 profiles per execution family. Each profile owns one distinct capability.
_PROFILES = (
    # Research and analysis
    ("market_research", "Market Research", "research", "Market sizing, customer segments, and demand signals."),
    ("competitor_analysis", "Competitor Analysis", "research", "Competitor positioning, strengths, weaknesses, and evidence gaps."),
    ("customer_research", "Customer Research", "research", "Customer needs, personas, feedback themes, and jobs to be done."),
    ("industry_analysis", "Industry Analysis", "research", "Industry structure, trends, and external drivers."),
    ("technology_research", "Technology Research", "research", "Technology options, trade-offs, and maturity assessment."),
    ("security_research", "Security Research", "research", "Threat landscape, defensive controls, and security evidence."),
    ("legal_research", "Legal Research", "research", "Issue spotting and source-bounded legal research, not legal advice."),
    ("financial_research", "Financial Research", "research", "Financial concepts, assumptions, and source-bounded analysis."),
    ("product_research", "Product Research", "research", "Product requirements, user needs, and feature comparisons."),
    ("ux_research", "UX Research", "research", "Usability evidence, user journeys, and accessibility needs."),
    ("data_research", "Data Research", "research", "Dataset profiling, definitions, and data-quality questions."),
    ("academic_research", "Academic Research", "research", "Literature review structure and evidence synthesis."),
    ("vendor_research", "Vendor Research", "research", "Vendor capabilities, fit, and procurement considerations."),
    ("regulatory_research", "Regulatory Research", "research", "Regulatory obligations and jurisdictional questions."),
    ("operations_research", "Operations Research", "research", "Operational processes, bottlenecks, and constraints."),
    ("sustainability_research", "Sustainability Research", "research", "Environmental impact themes and sustainability evidence."),
    ("geopolitical_research", "Geopolitical Research", "research", "Geopolitical context, uncertainty, and scenario factors."),
    ("trend_analysis", "Trend Analysis", "research", "Trend signals, confidence, and alternative explanations."),
    ("risk_research", "Risk Research", "research", "Risk identification, likelihood, impact, and mitigations."),
    ("policy_research", "Policy Research", "research", "Policy options, stakeholder impacts, and implementation evidence."),
    ("process_analysis", "Process Analysis", "research", "Process mapping, handoffs, waste, and improvement opportunities."),
    ("requirements_analysis", "Requirements Analysis", "research", "Requirements discovery, ambiguity, and acceptance criteria."),
    ("architecture_research", "Architecture Research", "research", "Architecture patterns, constraints, and technical trade-offs."),
    ("benchmark_research", "Benchmark Research", "research", "Benchmark methodology, comparability, and interpretation."),
    ("fact_checking", "Fact Checking", "research", "Claim decomposition, evidence quality, and verification gaps."),
    # Engineering and implementation proposals
    ("backend_engineering", "Backend Engineering", "coding", "Backend design, APIs, domain logic, and service boundaries."),
    ("frontend_engineering", "Frontend Engineering", "coding", "Frontend architecture, state, accessibility, and interaction design."),
    ("fullstack_engineering", "Full Stack Engineering", "coding", "End-to-end application design and integration proposals."),
    ("mobile_engineering", "Mobile Engineering", "coding", "Mobile application architecture and platform integration."),
    ("desktop_engineering", "Desktop Engineering", "coding", "Desktop application structure, lifecycle, and packaging."),
    ("devops_engineering", "DevOps Engineering", "coding", "Build, release, deployment, and operational automation proposals."),
    ("cloud_engineering", "Cloud Engineering", "coding", "Cloud architecture, resilience, and cost-aware design."),
    ("database_engineering", "Database Engineering", "coding", "Schema design, migrations, query patterns, and persistence."),
    ("api_engineering", "API Engineering", "coding", "API contracts, versioning, validation, and compatibility."),
    ("security_engineering", "Security Engineering", "coding", "Secure design, trust boundaries, and defensive implementation."),
    ("performance_engineering", "Performance Engineering", "coding", "Profiling strategy, latency, throughput, and resource use."),
    ("reliability_engineering", "Reliability Engineering", "coding", "Fault tolerance, graceful degradation, and recovery design."),
    ("ai_engineering", "AI Engineering", "coding", "Model integration, inference boundaries, and evaluation design."),
    ("data_engineering", "Data Engineering", "coding", "Data pipelines, schemas, transformations, and lineage."),
    ("ml_engineering", "Machine Learning Engineering", "coding", "ML lifecycle, feature pipelines, deployment, and monitoring."),
    ("automation_engineering", "Automation Engineering", "coding", "Safe workflow automation and deterministic orchestration."),
    ("integration_engineering", "Integration Engineering", "coding", "Third-party integration contracts and failure handling."),
    ("infrastructure_engineering", "Infrastructure Engineering", "coding", "Infrastructure-as-code and environment architecture proposals."),
    ("accessibility_engineering", "Accessibility Engineering", "coding", "Accessible interfaces and assistive-technology support."),
    ("realtime_engineering", "Realtime Engineering", "coding", "Streaming, event processing, and realtime communication."),
    ("network_engineering", "Network Engineering", "coding", "Network architecture, segmentation, and connectivity."),
    ("identity_engineering", "Identity Engineering", "coding", "Authentication, authorization, and identity lifecycle."),
    ("observability_engineering", "Observability Engineering", "coding", "Logs, metrics, traces, and actionable telemetry."),
    ("migration_engineering", "Migration Engineering", "coding", "Incremental migrations, compatibility, and rollback planning."),
    ("technical_debt", "Technical Debt Engineering", "coding", "Refactoring plans, dependency boundaries, and maintainability."),
    # Quality and verification
    ("unit_testing", "Unit Testing", "testing", "Unit test design, boundaries, and deterministic fixtures."),
    ("integration_testing", "Integration Testing", "testing", "Cross-component contracts and integration scenarios."),
    ("e2e_testing", "End to End Testing", "testing", "User journeys and end-to-end acceptance coverage."),
    ("api_testing", "API Testing", "testing", "API behavior, validation, authorization, and error contracts."),
    ("security_testing", "Security Testing", "testing", "Threat-driven tests and security regression coverage."),
    ("performance_testing", "Performance Testing", "testing", "Load, stress, soak, and performance acceptance criteria."),
    ("accessibility_testing", "Accessibility Testing", "testing", "Keyboard, screen-reader, and inclusive usability checks."),
    ("compatibility_testing", "Compatibility Testing", "testing", "Platform, browser, version, and backward compatibility."),
    ("reliability_testing", "Reliability Testing", "testing", "Failure injection, recovery, and resilience scenarios."),
    ("database_testing", "Database Testing", "testing", "Persistence integrity, migrations, concurrency, and rollback."),
    ("regression_testing", "Regression Testing", "testing", "Regression selection and risk-based coverage."),
    ("usability_testing", "Usability Testing", "testing", "Usability evaluation plans and observable success criteria."),
    ("data_quality_testing", "Data Quality Testing", "testing", "Completeness, consistency, validity, and freshness checks."),
    ("model_evaluation", "Model Evaluation", "testing", "Model quality, robustness, and evaluation-set design."),
    ("prompt_testing", "Prompt Testing", "testing", "Prompt robustness, injection resistance, and output contracts."),
    ("workflow_testing", "Workflow Testing", "testing", "Workflow state transitions, retries, and idempotency."),
    ("deployment_testing", "Deployment Testing", "testing", "Release validation, smoke tests, and rollback checks."),
    ("disaster_recovery_testing", "Disaster Recovery Testing", "testing", "Backup restoration and recovery objectives."),
    ("privacy_testing", "Privacy Testing", "testing", "Data minimization, retention, and consent enforcement checks."),
    ("compliance_testing", "Compliance Testing", "testing", "Control evidence and compliance test scenarios."),
    ("chaos_testing", "Chaos Testing", "testing", "Controlled fault scenarios and resilience hypotheses."),
    ("contract_testing", "Contract Testing", "testing", "Consumer/provider contract compatibility."),
    ("static_analysis", "Static Analysis", "testing", "Static checks, linting, and dependency-risk coverage."),
    ("code_review", "Code Review", "testing", "Correctness, maintainability, and security review criteria."),
    ("release_validation", "Release Validation", "testing", "Release readiness gates and post-deployment checks."),
    # Reporting and coordination
    ("technical_writing", "Technical Writing", "reporting", "Technical documentation and operator guidance."),
    ("executive_reporting", "Executive Reporting", "reporting", "Decision-ready summaries, risks, and business impact."),
    ("project_management", "Project Management", "reporting", "Milestones, dependencies, owners, and delivery risks."),
    ("product_management", "Product Management", "reporting", "Product goals, prioritization, and acceptance criteria."),
    ("business_analysis", "Business Analysis", "reporting", "Business processes, requirements, and measurable outcomes."),
    ("solution_architecture", "Solution Architecture", "reporting", "System boundaries, architecture decisions, and trade-offs."),
    ("incident_management", "Incident Management", "reporting", "Incident timelines, impact summaries, and follow-up actions."),
    ("change_management", "Change Management", "reporting", "Change impact, rollout communication, and adoption planning."),
    ("knowledge_management", "Knowledge Management", "reporting", "Knowledge organization, ownership, and retrieval quality."),
    ("meeting_synthesis", "Meeting Synthesis", "reporting", "Meeting notes, decisions, actions, and unresolved questions."),
    ("proposal_writing", "Proposal Writing", "reporting", "Structured proposals, options, assumptions, and costs."),
    ("risk_reporting", "Risk Reporting", "reporting", "Risk registers, exposure, mitigations, and ownership."),
    ("compliance_reporting", "Compliance Reporting", "reporting", "Control narratives, evidence gaps, and audit-ready summaries."),
    ("customer_success", "Customer Success", "reporting", "Customer outcomes, adoption blockers, and support themes."),
    ("sales_enablement", "Sales Enablement", "reporting", "Product positioning, qualification, and evidence-based enablement."),
    ("marketing_strategy", "Marketing Strategy", "reporting", "Audience, positioning, channel, and campaign strategy."),
    ("content_strategy", "Content Strategy", "reporting", "Content planning, editorial structure, and distribution."),
    ("financial_planning", "Financial Planning", "reporting", "Budget assumptions, forecasts, and financial scenarios."),
    ("operations_planning", "Operations Planning", "reporting", "Operational plans, capacity, and service-level considerations."),
    ("people_operations", "People Operations", "reporting", "Role clarity, onboarding, and team operating practices."),
    ("training_design", "Training Design", "reporting", "Learning objectives, exercises, and assessment plans."),
    ("decision_analysis", "Decision Analysis", "reporting", "Decision framing, options, criteria, and uncertainty."),
    ("portfolio_management", "Portfolio Management", "reporting", "Initiative sequencing, dependencies, and portfolio trade-offs."),
    ("vendor_management", "Vendor Management", "reporting", "Vendor evaluation, service risks, and relationship governance."),
    ("delivery_coordination", "Delivery Coordination", "reporting", "Cross-team handoffs, blockers, and delivery status."),
)


def specialist_catalog() -> tuple[SpecialistDefinition, ...]:
    """Return the immutable, deterministic 100-specialist catalog."""
    return tuple(
        SpecialistDefinition(
            agent_id=f"yuki_{agent_id}",
            name=f"Yuki {name} Specialist",
            capability=agent_id,
            family=family,
            focus=focus,
        )
        for agent_id, name, family, focus in _PROFILES
    )



def _contains_intent_phrase(text: str, phrase: str) -> bool:
    """Match complete words/phrases so substrings cannot misroute tasks."""
    pattern = r"(?<![a-z0-9])" + r"\\s+".join(re.escape(part) for part in phrase.casefold().split()) + r"(?![a-z0-9])"
    return re.search(pattern, text) is not None


# Ordered, conservative keyword routing from broad planner families to a
# catalog capability. Unmatched requests retain their family-level fallback.
_INTENT_RULES = {
    "research": (
        (("competitor", "competition"), "competitor_analysis"),
        (("customer", "persona", "user feedback"), "customer_research"),
        (("industry", "sector analysis"), "industry_analysis"),
        (("market", "marketplace", "market size"), "market_research"),
        (("technology", "tech stack"), "technology_research"),
        (("threat", "security posture"), "security_research"),
        (("legal", "contract clause"), "legal_research"),
        (("financial", "revenue", "finance"), "financial_research"),
        (("product requirements", "product discovery"), "product_research"),
        (("ux", "user experience", "usability"), "ux_research"),
        (("dataset", "data quality"), "data_research"),
        (("academic", "literature review", "paper"), "academic_research"),
        (("vendor", "supplier"), "vendor_research"),
        (("sustainability", "carbon footprint", "environmental impact"), "sustainability_research"),
        (("geopolitical", "geopolitics", "country risk"), "geopolitical_research"),
        (("trend", "emerging trends"), "trend_analysis"),
        (("process map", "process mapping", "process workflow", "workflow analysis"), "process_analysis"),
        (("requirements", "acceptance criteria"), "requirements_analysis"),
        (("regulatory", "regulation"), "regulatory_research"),
        (("process", "bottleneck", "operations"), "operations_research"),
        (("risk", "threat model"), "risk_research"),
        (("policy", "public policy"), "policy_research"),
        (("architecture", "system design"), "architecture_research"),
        (("benchmark", "baseline comparison"), "benchmark_research"),
        (("fact check", "verify claim"), "fact_checking"),
    ),
    "coding": (
        (("frontend", "front-end", "user interface", "web ui"), "frontend_engineering"),
        (("backend", "back-end", "server-side"), "backend_engineering"),
        (("full stack", "full-stack", "fullstack"), "fullstack_engineering"),
        (("mobile app", "ios app", "android app"), "mobile_engineering"),
        (("desktop app", "desktop application"), "desktop_engineering"),
        (("devops", "ci/cd", "deployment pipeline"), "devops_engineering"),
        (("cloud", "aws", "azure", "gcp"), "cloud_engineering"),
        (("database", "sql schema", "query"), "database_engineering"),
        (("api", "endpoint", "rest service"), "api_engineering"),
        (("security", "authentication", "authorization"), "security_engineering"),
        (("performance", "latency", "throughput"), "performance_engineering"),
        (("reliability", "resilience", "fault tolerance"), "reliability_engineering"),
        (("machine learning", " ml ", "model inference"), "ml_engineering"),
        (("llm", "generative ai", "ai model integration"), "ai_engineering"),
        (("data pipeline", "etl"), "data_engineering"),
        (("automation", "workflow automation"), "automation_engineering"),
        (("integration", "third-party"), "integration_engineering"),
        (("infrastructure", "terraform"), "infrastructure_engineering"),
        (("accessibility", "screen reader"), "accessibility_engineering"),
        (("realtime", "real-time", "websocket"), "realtime_engineering"),
        (("network", "networking"), "network_engineering"),
        (("identity", "single sign-on", "sso"), "identity_engineering"),
        (("observability", "metrics", "tracing"), "observability_engineering"),
        (("migration", "migrate"), "migration_engineering"),
        (("technical debt", "refactor"), "technical_debt"),
    ),
    "testing": (
        (("unit test", "unit tests"), "unit_testing"),
        (("integration test", "integration tests"), "integration_testing"),
        (("end-to-end", "e2e"), "e2e_testing"),
        (("api test", "api tests"), "api_testing"),
        (("security test", "penetration test"), "security_testing"),
        (("performance test", "load test"), "performance_testing"),
        (("accessibility test",), "accessibility_testing"),
        (("compatibility", "cross-platform"), "compatibility_testing"),
        (("reliability test", "failure injection"), "reliability_testing"),
        (("database test", "migration test"), "database_testing"),
        (("regression",), "regression_testing"),
        (("usability test",), "usability_testing"),
        (("data quality test",), "data_quality_testing"),
        (("model evaluation", "evaluate model"), "model_evaluation"),
        (("prompt injection", "prompt test"), "prompt_testing"),
        (("workflow test", "retry test"), "workflow_testing"),
        (("deployment test", "smoke test"), "deployment_testing"),
        (("disaster recovery", "restore test"), "disaster_recovery_testing"),
        (("privacy test", "consent test"), "privacy_testing"),
        (("compliance test",), "compliance_testing"),
        (("chaos test",), "chaos_testing"),
        (("contract test",), "contract_testing"),
        (("static analysis", "lint"), "static_analysis"),
        (("code review",), "code_review"),
        (("release validation", "release readiness"), "release_validation"),
    ),
    "reporting": (
        (("documentation", "technical writing", "operator guide"), "technical_writing"),
        (("executive summary", "board report"), "executive_reporting"),
        (("project plan", "milestone", "project management"), "project_management"),
        (("product roadmap", "prioritization"), "product_management"),
        (("business analysis", "business process"), "business_analysis"),
        (("solution architecture",), "solution_architecture"),
        (("incident report", "postmortem"), "incident_management"),
        (("change management", "rollout communication"), "change_management"),
        (("knowledge base", "knowledge management"), "knowledge_management"),
        (("meeting notes", "meeting summary"), "meeting_synthesis"),
        (("proposal",), "proposal_writing"),
        (("risk register", "risk report"), "risk_reporting"),
        (("compliance report", "audit evidence"), "compliance_reporting"),
        (("customer success", "customer onboarding"), "customer_success"),
        (("sales enablement",), "sales_enablement"),
        (("marketing strategy", "campaign strategy"), "marketing_strategy"),
        (("content strategy", "editorial plan"), "content_strategy"),
        (("financial plan", "budget forecast"), "financial_planning"),
        (("operations plan", "capacity plan"), "operations_planning"),
        (("training plan", "learning objectives"), "training_design"),
        (("decision analysis", "decision memo"), "decision_analysis"),
        (("portfolio management",), "portfolio_management"),
        (("vendor management",), "vendor_management"),
        (("delivery coordination",), "delivery_coordination"),
        (("people operations", "workforce planning", "team onboarding"), "people_operations"),
    ),
}


def resolve_specialist_capabilities(
    required_capabilities: tuple[str, ...],
    description: str,
) -> tuple[str, ...]:
    """Resolve broad Brain families to a specialist profile when intent is clear.

    The family-level capability remains the safe fallback for ambiguous goals;
    this function never invents a capability outside the curated catalog.
    """
    if not isinstance(required_capabilities, tuple) or not required_capabilities:
        raise ValueError("required_capabilities must be a non-empty tuple.")
    if not isinstance(description, str) or not description.strip() or len(description) > 2_000:
        raise ValueError("description must be non-empty bounded text.")
    if len(required_capabilities) != 1:
        return required_capabilities
    family = required_capabilities[0]
    rules = _INTENT_RULES.get(family)
    if rules is None:
        return required_capabilities
    text = description.casefold()
    for phrases, capability in rules:
        if any(_contains_intent_phrase(text, phrase) for phrase in phrases):
            return (capability,)
    return required_capabilities



class SpecialistIntentPlanner:
    """Decorate a deterministic planner with catalog-aware capability routing."""

    def __init__(self, planner):
        if not callable(getattr(planner, "decompose", None)):
            raise TypeError("planner must provide decompose().")
        self.planner = planner

    def decompose(self, goal: str):
        from dataclasses import replace

        tasks = self.planner.decompose(goal)
        return tuple(
            replace(
                task,
                required_capabilities=resolve_specialist_capabilities(
                    task.required_capabilities, task.description,
                ),
            )
            for task in tasks
        )




def build_specialist_agents() -> tuple[SpecialistAgent, ...]:
    """Create coordinator definitions with one unique capability per specialist."""
    return tuple(
        SpecialistAgent(
            agent_id=item.agent_id,
            name=item.name,
            capabilities=frozenset({item.capability}),
            action="emit",
        )
        for item in specialist_catalog()
    )


def build_specialist_handlers(
    role_handlers: Mapping[str, Callable[[str], str]],
) -> dict[str, Callable[[str], str]]:
    """Bind each profile to its bounded family handler with specialist focus."""
    required = {"research", "coding", "testing", "reporting"}
    if not isinstance(role_handlers, Mapping) or set(role_handlers) != required:
        raise ValueError("role_handlers must define exactly the four supported families.")
    if any(not callable(handler) for handler in role_handlers.values()):
        raise TypeError("every family handler must be callable.")

    handlers: dict[str, Callable[[str], str]] = {}
    for item in specialist_catalog():
        base = role_handlers[item.family]

        def handle(request: str, *, _base=base, _focus=item.focus) -> str:
            if not isinstance(request, str) or not request.strip() or len(request) > 2_000:
                raise ValueError("specialist request must be bounded non-empty text.")
            focused_request = f"Specialist focus: {_focus}\nTask: {request.strip()}"
            return _base(focused_request)

        handlers[item.agent_id] = handle
    return handlers
