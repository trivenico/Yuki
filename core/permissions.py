"""Human-in-the-loop approval. Fail closed: no callback means no approval."""
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass(frozen=True)
class ApprovalRequest:
    action: str
    reason: str
    risk: str = "low"
    task_id: str | None = None
    agent: str | None = None


class PermissionGate:
    def __init__(
        self,
        approver: Optional[Callable[[ApprovalRequest], bool]] = None,
        *,
        audit_sink: Optional[Callable[[dict[str, object]], None]] = None,
    ):
        self._approver = approver
        self._audit_sink = audit_sink

    def _record(self, event: dict[str, object]) -> bool:
        if self._audit_sink is None:
            return True
        try:
            self._audit_sink(dict(event))
            return True
        except Exception:
            # An approval that cannot be durably recorded must not authorize work.
            return False

    def request(
        self,
        action: str,
        reason: str,
        risk: str = "low",
        *,
        task_id: str | None = None,
        agent: str | None = None,
    ) -> bool:
        if not isinstance(action, str) or not action.strip():
            return False
        if not isinstance(reason, str) or not reason.strip():
            return False
        if not isinstance(risk, str) or risk not in {"low", "medium", "high"}:
            return False
        if task_id is not None and (
            not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 128
        ):
            return False
        if agent is not None and (
            not isinstance(agent, str) or not agent.strip() or len(agent) > 80
        ):
            return False

        request = ApprovalRequest(
            action=action, reason=reason, risk=risk, task_id=task_id, agent=agent
        )
        if self._approver is None:
            self._record({
                "event": "approval_unavailable", "action": action, "risk": risk,
                "task_id": task_id, "agent": agent, "approved": False,
            })
            return False
        try:
            approved = self._approver(request) is True
        except Exception:
            approved = False

        recorded = self._record({
            "event": "approval_decided", "action": action, "risk": risk,
            "task_id": task_id, "agent": agent, "approved": approved,
        })
        return approved and recorded
