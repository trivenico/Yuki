"""Bounded, owner-scoped recovery cycles for staged gate-first execution output.

This module is callable by an explicitly managed scheduler or operator. It does
not create background threads, schedule itself, or retry coding execution.
"""
from __future__ import annotations

from dataclasses import dataclass

from automation.execution_evidence_stager import ExecutionEvidenceStager


@dataclass(frozen=True, slots=True)
class GateFirstRecoveryCycleReport:
    owner_id: str
    attempted_task_ids: tuple[str, ...]
    recovered_task_ids: tuple[str, ...]
    failed_task_ids: tuple[str, ...]
    cycle_id: str | None = None
    status: str = "completed"

    @property
    def attempted_count(self) -> int:
        return len(self.attempted_task_ids)

    @property
    def recovered_count(self) -> int:
        return len(self.recovered_task_ids)

    @property
    def failed_count(self) -> int:
        return len(self.failed_task_ids)

    @property
    def idle(self) -> bool:
        return self.attempted_count == 0

    @property
    def interrupted(self) -> bool:
        return self.status == "interrupted"


class GateFirstCodingRecoverySupervisor:
    """Run one finite recovery batch for one explicitly supplied task owner."""

    def __init__(self, *, evidence_stager: ExecutionEvidenceStager, recovery, cycle_ledger=None) -> None:
        if not isinstance(evidence_stager, ExecutionEvidenceStager):
            raise TypeError("evidence_stager must be an ExecutionEvidenceStager")
        if getattr(recovery, "evidence_stager", None) is not evidence_stager:
            raise ValueError("recovery and supervisor must share the exact evidence stager")
        if not callable(getattr(recovery, "recover", None)):
            raise TypeError("recovery must provide a callable recover() method")
        if cycle_ledger is not None:
            required = ("start_cycle", "heartbeat", "finish_cycle", "interrupt_cycle")
            if any(not callable(getattr(cycle_ledger, name, None)) for name in required):
                raise TypeError("cycle_ledger must implement the durable lifecycle contract")
        self.evidence_stager = evidence_stager
        self.recovery = recovery
        self.cycle_ledger = cycle_ledger

    def run_cycle(self, *, owner_id: str, max_tasks: int = 20,
                  scan_limit: int = 1000, should_stop=None) -> GateFirstRecoveryCycleReport:
        """Run a bounded batch; stop cooperatively between tasks when requested."""
        if (not isinstance(owner_id, str) or not owner_id
                or owner_id != owner_id.strip() or len(owner_id) > 200
                or any(ord(character) < 32 or ord(character) == 127
                       for character in owner_id)):
            raise ValueError("owner_id must be canonical bounded text")
        owner = owner_id
        if type(max_tasks) is not int or not 1 <= max_tasks <= 100:
            raise ValueError("max_tasks must be an integer from 1 to 100")
        if should_stop is not None and not callable(should_stop):
            raise TypeError("should_stop must be a callable cancellation probe")
        cycle_id = self.cycle_ledger.start_cycle(owner_id=owner) if self.cycle_ledger is not None else None
        recovered: list[str] = []
        failed: list[str] = []
        attempted: list[str] = []
        status = "completed"
        try:
            task_ids = self.evidence_stager.list_recoverable_tasks(
                actor_id=owner, limit=max_tasks, scan_limit=scan_limit,
            )
            for task_id in task_ids:
                if should_stop is not None:
                    stop_requested = should_stop()
                    if type(stop_requested) is not bool:
                        raise TypeError("should_stop must return a boolean")
                    if stop_requested:
                        status = "interrupted"
                        break
                if cycle_id is not None:
                    self.cycle_ledger.heartbeat(owner_id=owner, cycle_id=cycle_id)
                attempted.append(task_id)
                try:
                    result = self.recovery.recover(owner_id=owner, task_id=task_id)
                    if getattr(result, "state", None) != "succeeded":
                        failed.append(task_id)
                    else:
                        recovered.append(task_id)
                except Exception:
                    # Do not leak exception details across the scheduler boundary.
                    # The immutable staged record remains available for a later cycle.
                    failed.append(task_id)
            if cycle_id is not None:
                self.cycle_ledger.finish_cycle(
                    owner_id=owner, cycle_id=cycle_id,
                    attempted_count=len(attempted), recovered_count=len(recovered),
                    failed_count=len(failed), status=status,
                )
        except Exception:
            if cycle_id is not None:
                try:
                    self.cycle_ledger.interrupt_cycle(owner_id=owner, cycle_id=cycle_id)
                except Exception:
                    # Preserve the original failure; an operator can inspect and
                    # explicitly resolve the stale record after its heartbeat expires.
                    pass
            raise
        return GateFirstRecoveryCycleReport(
            owner_id=owner,
            attempted_task_ids=tuple(attempted),
            recovered_task_ids=tuple(recovered),
            failed_task_ids=tuple(failed),
            cycle_id=cycle_id,
            status=status,
        )
