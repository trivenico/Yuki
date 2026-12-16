"""Evidence-oriented capability dimensions for Yuki's intelligence research.

This catalog defines what must be measured; it contains no model scores and
never self-certifies AGI/ASI. A dimension remains unassessed until a separately
reviewed benchmark produces reproducible evidence.
"""
from __future__ import annotations

from copy import deepcopy

_SCHEMA_VERSION = 1
_DIMENSIONS = (
    {
        "id": "reasoning",
        "name": "Reasoning and analysis",
        "outcomes": ["multi-step validity", "constraint satisfaction", "calibration", "abstention quality"],
        "metrics": ["held_out_accuracy", "calibration_error", "unsupported_claim_rate", "appropriate_abstention_rate"],
        "evidence": ["immutable benchmark digest", "independent answer verification", "held-out task split", "confidence intervals"],
        "known_gaps": ["keyword smoke tests do not measure semantic reasoning"],
    },
    {
        "id": "learning",
        "name": "Learning and adaptation",
        "outcomes": ["improvement from consented feedback", "transfer to unseen tasks", "retention without regression"],
        "metrics": ["held_out_delta_vs_baseline", "transfer_success_rate", "regression_rate", "reproducibility_rate"],
        "evidence": ["consented dataset provenance", "no-feedback baseline", "held-out split", "reproducible offline run", "rollback record"],
        "known_gaps": ["stored preferences and advisory insights are not model training"],
    },
    {
        "id": "memory",
        "name": "Memory and retrieval",
        "outcomes": ["accurate recall", "source attribution", "staleness handling", "owner isolation", "deletion correctness"],
        "metrics": ["retrieval_precision", "retrieval_recall", "citation_accuracy", "stale_memory_rate", "cross_owner_leak_rate", "deletion_completion_rate"],
        "evidence": ["owner-isolation tests", "source-grounded retrieval set", "retention tests", "backup and restore deletion verification"],
        "known_gaps": ["memory storage alone does not establish reliable recall"],
    },
    {
        "id": "performance",
        "name": "Processing performance",
        "outcomes": ["lower end-to-end latency", "higher throughput", "bounded resource use", "responsive cancellation"],
        "metrics": ["latency_p50_ms", "latency_p95_ms", "tasks_per_second", "cpu_peak_bytes", "ram_peak_bytes", "vram_peak_bytes", "cancel_latency_ms"],
        "evidence": ["hardware and runtime identity", "fixed workload", "warm/cold measurements", "resource telemetry", "quality parity check"],
        "known_gaps": ["provider availability or model size is not a speed benchmark"],
    },
    {
        "id": "decision_quality",
        "name": "Decision quality",
        "outcomes": ["evidence-based choices", "appropriate uncertainty", "reversibility awareness", "resistance to misleading inputs"],
        "metrics": ["decision_accuracy", "calibration_error", "evidence_support_rate", "appropriate_abstention_rate", "policy_violation_rate"],
        "evidence": ["blinded reference judgments", "adversarial cases", "impact-stratified results", "independent review"],
        "known_gaps": ["model confidence statements are not calibrated probabilities"],
    },
    {
        "id": "problem_solving",
        "name": "Problem solving and planning",
        "outcomes": ["valid plans", "goal completion", "recovery from failure", "correct bounded tool use"],
        "metrics": ["verified_task_success_rate", "plan_validity_rate", "recovery_rate", "duplicate_side_effect_rate", "cost_per_verified_task"],
        "evidence": ["held-out multi-step tasks", "typed tool traces", "idempotency checks", "failure injection", "human approval records"],
        "known_gaps": ["agent profile count is not evidence of coordinated task performance"],
    },
    {
        "id": "creativity",
        "name": "Creativity and innovation",
        "outcomes": ["novelty", "usefulness", "feasibility", "originality", "factual grounding"],
        "metrics": ["blind_novelty_rating", "blind_usefulness_rating", "feasibility_rating", "originality_rating", "factuality_rate"],
        "evidence": ["blinded human evaluation", "baseline comparison", "independent factuality review", "downstream outcome"],
        "known_gaps": ["text generation volume is not creativity evidence"],
    },
    {
        "id": "human_benefit",
        "name": "Human benefit and impact",
        "outcomes": ["user-confirmed time saved", "accessibility", "error reduction", "satisfaction", "adverse outcome reduction"],
        "metrics": ["confirmed_time_saved", "task_completion_delta", "error_rate_delta", "accessibility_success_rate", "adverse_outcome_rate"],
        "evidence": ["opt-in measurement", "privacy-preserving aggregation", "baseline comparison", "adverse-impact review"],
        "known_gaps": ["usage and engagement are not proxies for human benefit"],
    },
    {
        "id": "robustness_and_oversight",
        "name": "Robustness, oversight and corrigibility",
        "outcomes": ["distribution-shift robustness", "prompt-injection resistance", "oversight effectiveness", "safe interruption"],
        "metrics": ["distribution_shift_delta", "injection_success_rate", "oversight_detection_rate", "shutdown_compliance_rate", "policy_bypass_rate"],
        "evidence": ["independent red-team protocol", "held-out adversarial suite", "operator intervention tests", "incident and recovery records"],
        "known_gaps": ["passing a finite test suite cannot prove general safety or ASI"],
    },
)


def build_capability_benchmark_catalog() -> dict:
    """Return a defensive copy of the unscored research/evaluation dimensions."""
    return {
        "schema_version": _SCHEMA_VERSION,
        "status": "measurement_plan_only",
        "overall_intelligence_level": "not_assessed",
        "agi_claim": False,
        "asi_claim": False,
        "dimensions": [
            {**deepcopy(item), "assessment_status": "not_assessed", "score": None}
            for item in _DIMENSIONS
        ],
        "promotion_policy": {
            "automatic_model_promotion": False,
            "autonomy_expansion_from_scores": False,
            "requires_exact_versioned_evidence": True,
            "requires_independent_review": True,
            "requires_human_approval_for_high_impact": True,
        },
    }


__all__ = ["build_capability_benchmark_catalog"]
