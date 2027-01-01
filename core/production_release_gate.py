"""Conservative production release gate inventory.

This is an operator-facing checklist, not an attestation system. It never
infers that a control is satisfied from configuration, source presence, or
partial CI. Every requirement remains unverified until a separate release
process records independently reviewed evidence.
"""
from __future__ import annotations

from copy import deepcopy


_RELEASE_REQUIREMENTS = (
    {"id": "exact_head_ci", "title": "Exact-head CI and supported-platform acceptance", "evidence": "All required checks on the exact release commit, including supported Python and OS matrices."},
    {"id": "security_review", "title": "Independent security review", "evidence": "Reviewed threat model, dependency findings, authorization boundaries, and remediation of critical/high findings."},
    {"id": "identity_and_access", "title": "Authentication, authorization, and session lifecycle", "evidence": "Negative tests for owner isolation, privilege boundaries, session revocation, rate limits, and recovery."},
    {"id": "data_lifecycle", "title": "Data deletion, retention, backup, and restore", "evidence": "Verified owner-wide deletion across stores, exports, snapshots, WAL files, and backup retention; restore drill."},
    {"id": "secrets_and_keys", "title": "Secrets, encryption, and key lifecycle", "evidence": "Production key provisioning, rotation, revocation, backup protection, and recovery evidence."},
    {"id": "workspace_and_knowledge", "title": "Knowledge workspace and source trust", "evidence": "Private migrated storage, trusted workspace roots, mount attestation, pinned parser verification, and per-request authorization."},
    {"id": "tool_and_skill_governance", "title": "Tool and skill governance", "evidence": "Concrete tool schemas and policy, authenticated approvals, revocation, audit, and adversarial authorization tests."},
    {"id": "worker_supervision", "title": "Specialist worker supervision and recovery", "evidence": "Least-privilege process isolation, leases, heartbeats, bounded retries, crash recovery, and operator controls."},
    {"id": "inference_admission", "title": "Authenticated reservation-backed inference admission", "evidence": "Owner-authorized pre-claim admission, durable idempotent reservation intent/outcome, exact fencing-generation binding, crash/cancel/revocation reconciliation, capacity-concurrency tests, and proof that unreserved jobs cannot be claimed."},
    {"id": "intelligence_evaluation", "title": "Reproducible intelligence capability evaluation", "evidence": "Versioned held-out reasoning, learning, memory, decision, problem-solving and creativity evaluations with baselines, provenance, regressions, calibration, resource/latency measurements, and human-reviewed promotion; no AGI/ASI claim inferred from scores."},
    {"id": "sandbox_isolation", "title": "Sandbox isolation acceptance", "evidence": "Independent host-level evidence for filesystem/network limits, quotas, secret exclusion, cleanup, and escape resistance."},
    {"id": "observability_and_incident", "title": "Observability and incident response", "evidence": "Redacted structured logs, metrics, alerting, audit retention, incident runbooks, and tested escalation."},
    {"id": "supply_chain", "title": "Reproducible and trusted release supply chain", "evidence": "Pinned dependencies, SBOM, reproducible build, artifact signing, provenance, and vulnerability response process."},
    {"id": "fresh_install_and_upgrade", "title": "Fresh-install, upgrade, and rollback acceptance", "evidence": "Clean-machine install, schema migration, upgrade, rollback, and backup-restore drills on supported platforms."},
)


def build_production_release_gate() -> dict:
    """Return a read-only release checklist; no requirement is auto-approved."""
    requirements = deepcopy(_RELEASE_REQUIREMENTS)
    for requirement in requirements:
        requirement["status"] = "not_verified"
    return {
        "schema_version": 1,
        "gate": "production_release",
        "status": "blocked",
        "production_ready": False,
        "evidence_accepted": False,
        "requirements": requirements,
        "requirement_count": len(requirements),
        "verified_count": 0,
        "blocking_requirement_ids": [item["id"] for item in requirements],
        "limitations": [
            "This command inventories release requirements; it does not collect or verify evidence.",
            "Configuration presence, source files, partial CI, and benchmark scores do not satisfy release gates.",
            "A separate authorized release process must verify evidence for the exact immutable release commit.",
        ],
    }
