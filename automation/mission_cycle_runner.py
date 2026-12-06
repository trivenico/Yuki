"""Single-invocation host runner for durable gate-first mission cycles.

This adapter records lifecycle metadata around the existing bounded supervisor.
It does not schedule work, retry tasks, or resume interrupted cycles.
"""
from __future__ import annotations

from typing import Any, Callable

from automation.mission_cycle_ledger import MissionCycleLedger
from automation.mission_gate_first_worker_supervisor import MissionGateFirstWorkerSupervisor


class MissionCycleRunner:
    def __init__(
        self, ledger: MissionCycleLedger,
        supervisor: MissionGateFirstWorkerSupervisor,
    ) -> None:
        if not isinstance(ledger, MissionCycleLedger):
            raise TypeError("a concrete MissionCycleLedger is required")
        if not isinstance(supervisor, MissionGateFirstWorkerSupervisor):
            raise TypeError("a concrete MissionGateFirstWorkerSupervisor is required")
        if ledger.database_path != supervisor.missions.database_path:
            raise ValueError("cycle ledger and mission supervisor must share one database")
        self.ledger = ledger
        self.supervisor = supervisor

    def run(
        self, *, owner_id: str, mission_id: str, idempotency_key: str,
        max_tasks: int = 10, should_stop: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        cycle = self.ledger.start(
            owner_id=owner_id, mission_id=mission_id,
            idempotency_key=idempotency_key, max_tasks=max_tasks,
        )
        # A repeated idempotency key may retrieve the same record, but only one
        # host invocation can atomically acquire execution authority.
        claimed = self.ledger.claim_execution(
            owner_id=owner_id, mission_id=mission_id, cycle_id=cycle["cycle_id"],
        )
        try:
            report = self.supervisor.run_cycle(
                owner_id=owner_id, mission_id=mission_id,
                max_tasks=claimed["max_tasks"], should_stop=should_stop,
            )
            status = "stopped" if report.get("stopped") is not None else "completed"
            terminal = self.ledger.finish(
                owner_id=owner_id, mission_id=mission_id,
                cycle_id=claimed["cycle_id"], status=status, report=report,
            )
            return {"cycle": terminal, "execution": report}
        except Exception:
            # Persist a stable error class only; exception text may contain
            # paths, credentials, command output, or tenant-controlled data.
            self.ledger.finish(
                owner_id=owner_id, mission_id=mission_id,
                cycle_id=claimed["cycle_id"], status="failed",
                report={"execution_started": True, "report_available": False},
                error_code="supervisor_execution_failed",
            )
            raise
