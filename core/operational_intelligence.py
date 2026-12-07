"""Read-only operational intelligence that correlates health with recovery options.

This coordinator observes registered health checks and recovery audit metadata.
It never executes recovery callbacks; execution remains behind SelfHealingEngine's
separate approval boundary.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from core.resilience import HealthReport, ResilienceMonitor
from core.recovery_decision_intelligence import RecoveryDecisionIntelligence
from core.predictive_operational_intelligence import PredictiveOperationalIntelligence
from core.root_cause_intelligence import RootCauseIntelligence
from core.self_healing import RecoveryProposal, RecoveryResult, SelfHealingEngine


@dataclass(frozen=True)
class OperationalAssessment:
    health: HealthReport
    recommendations: tuple[RecoveryProposal, ...]
    unmapped_failures: tuple[str, ...]
    recent_recovery_events: tuple[dict[str, str], ...]
    audit_status: str
    recent_incidents: tuple[dict[str, object], ...]
    incident_status: str
    recovery_insights: tuple[dict[str, object], ...]
    operational_risks: tuple[dict[str, object], ...]
    root_cause_candidates: tuple[dict[str, object], ...] = ()

    def to_dict(self) -> dict:
        return {
            "health": self.health.to_dict(),
            "recommendations": [
                {"action": item.action, "reason": item.reason, "risk": item.risk}
                for item in self.recommendations
            ],
            "unmapped_failures": list(self.unmapped_failures),
            "recent_recovery_events": [
                {"occurred_at": item["occurred_at"], "action": item["action"], "status": item["status"]}
                for item in self.recent_recovery_events
            ],
            "audit_status": self.audit_status,
            "recent_incidents": [dict(item) for item in self.recent_incidents],
            "incident_status": self.incident_status,
            "recovery_insights": [dict(item) for item in self.recovery_insights],
            "operational_risks": [dict(item) for item in self.operational_risks],
            "root_cause_candidates": [dict(item) for item in self.root_cause_candidates],
        }


@dataclass(frozen=True)
class RecoveryVerification:
    recovery: RecoveryResult
    verification_status: str
    health: HealthReport | None

    @property
    def verified(self) -> bool:
        return self.verification_status == "verified"

    def to_dict(self) -> dict:
        return {
            "recovery": {"ok": self.recovery.ok, "status": self.recovery.status,
                         "message": self.recovery.message, "action": self.recovery.action},
            "verification_status": self.verification_status,
            "verified": self.verified,
            "health": self.health.to_dict() if self.health is not None else None,
        }


class OperationalIntelligence:
    """Correlate failed checks with explicitly configured recovery actions."""

    def __init__(
        self,
        monitor: ResilienceMonitor,
        recovery: SelfHealingEngine,
        recovery_rules: Mapping[str, str],
        *,
        audit_log=None,
        history_limit: int = 20,
        incident_store=None,
        dependency_graph: Mapping[str, tuple[str, ...] | list[str]] | None = None,
    ) -> None:
        if not isinstance(monitor, ResilienceMonitor):
            raise TypeError("monitor must be a ResilienceMonitor.")
        if not isinstance(recovery, SelfHealingEngine):
            raise TypeError("recovery must be a SelfHealingEngine.")
        if not isinstance(recovery_rules, Mapping):
            raise TypeError("recovery_rules must be a mapping.")
        if isinstance(history_limit, bool) or not isinstance(history_limit, int) or not 1 <= history_limit <= 200:
            raise ValueError("history_limit must be between 1 and 200.")
        rules = {}
        for check_name, action_name in recovery_rules.items():
            if (
                not isinstance(check_name, str) or not check_name.strip() or len(check_name) > 80
                or not isinstance(action_name, str) or not action_name.strip() or len(action_name) > 80
            ):
                raise ValueError("Recovery rules must contain bounded non-empty names.")
            rules[check_name] = action_name
        if audit_log is not None and not callable(getattr(audit_log, "recent", None)):
            raise TypeError("audit_log must provide recent(limit).")
        if incident_store is not None and not all(
            callable(getattr(incident_store, method, None))
            for method in ("observe", "recent")
        ):
            raise TypeError("incident_store must provide observe(report) and recent(limit).")
        if dependency_graph is None:
            dependency_graph = {}
        if not isinstance(dependency_graph, Mapping):
            raise TypeError("dependency_graph must be a mapping.")
        graph = {}
        for dependency, dependents in dependency_graph.items():
            if (
                not isinstance(dependency, str) or not dependency.strip() or len(dependency) > 80
                or not isinstance(dependents, (tuple, list)) or len(dependents) > 100
                or any(not isinstance(name, str) or not name.strip() or len(name) > 80 for name in dependents)
            ):
                raise ValueError("Dependency graph entries must contain bounded names.")
            graph[dependency] = tuple(dict.fromkeys(dependents))
        self._dependency_graph = graph
        self._monitor = monitor
        self._recovery = recovery
        self._rules = rules
        self._audit_log = audit_log
        self._history_limit = history_limit
        self._incident_store = incident_store

    def assess(self) -> OperationalAssessment:
        health = self._monitor.run()
        recommendations = []
        unmapped = []
        for check in health.checks:
            if check.status == "healthy":
                continue
            action = self._rules.get(check.name)
            if action is None:
                unmapped.append(check.name)
                continue
            try:
                recommendations.append(
                    self._recovery.propose(
                        action,
                        f"Health check '{check.name}' reported {check.status}.",
                    )
                )
            except KeyError:
                unmapped.append(check.name)

        events = ()
        audit_status = "not_configured"
        if self._audit_log is not None:
            try:
                events = tuple(self._audit_log.recent(self._history_limit))
                audit_status = "available"
            except Exception:
                # Keep the assessment useful without leaking storage details.
                audit_status = "unavailable"
        incidents = ()
        incident_status = "not_configured"
        if self._incident_store is not None:
            try:
                self._incident_store.observe(health)
                incidents = tuple(self._incident_store.recent(self._history_limit))
                incident_status = "available"
            except Exception:
                incident_status = "unavailable"
        risks = ()
        if self._incident_store is not None:
            try:
                trends = self._incident_store.trend(window_seconds=3600, limit=self._history_limit)
                risks = tuple(item.to_dict() for item in PredictiveOperationalIntelligence.analyze(trends))
            except Exception:
                risks = ()
        insights = ()
        if self._audit_log is not None:
            try:
                insight_events = self._audit_log.recent(200)
                insights = tuple(item.to_dict() for item in RecoveryDecisionIntelligence.analyze(insight_events))
            except Exception:
                insights = ()
        return OperationalAssessment(
            health=health,
            recommendations=tuple(recommendations),
            unmapped_failures=tuple(unmapped),
            recent_recovery_events=events,
            audit_status=audit_status,
            recent_incidents=incidents,
            incident_status=incident_status,
            recovery_insights=insights,
            operational_risks=risks,
            root_cause_candidates=tuple(
                item.to_dict() for item in RootCauseIntelligence.analyze(health, self._dependency_graph)
            ),
        )

    def execute_and_verify(self, proposal: RecoveryProposal) -> RecoveryVerification:
        """Execute through the approval gate, then re-check its mapped health signal."""
        if not isinstance(proposal, RecoveryProposal):
            blocked = RecoveryResult(False, "blocked", "Invalid recovery proposal.", "")
            return RecoveryVerification(blocked, "not_run", None)
        matching_checks = [name for name, action in self._rules.items() if action == proposal.action]
        if len(matching_checks) != 1:
            blocked = RecoveryResult(
                False, "blocked", "Recovery action must map to exactly one health check.",
                proposal.action[:80],
            )
            return RecoveryVerification(blocked, "not_run", None)

        recovery_result = self._recovery.execute_approved(proposal)
        if not recovery_result.ok:
            return RecoveryVerification(recovery_result, "not_run", None)

        health = self._monitor.run()
        target = next((item for item in health.checks if item.name == matching_checks[0]), None)
        status = "verified" if target is not None and target.status == "healthy" else "verification_failed"
        if self._audit_log is not None:
            try:
                self._audit_log.record(proposal.action, status)
            except Exception:
                status = "audit_error"
        return RecoveryVerification(recovery_result, status, health)
