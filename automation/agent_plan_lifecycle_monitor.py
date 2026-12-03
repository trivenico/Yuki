"""Durable polling supervisor for delegated-plan task lifecycle events.

The monitor observes only explicitly supplied plans. It does not enumerate tenants,
dispatch tasks, approve work, or replay side effects. Checkpoints advance only after
verification/replanning succeeds, making duplicate polling safe across restarts.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from typing import Callable

from automation.agent_coordinator import AgentPlan, SpecialistAgentCoordinator
from automation.bounded_agent_replanner import BoundedAgentReplanner, ReplanResult
from automation.task_runtime import TaskRuntime
from core.sqlite_file_security import prepare_private_sqlite_path

_TERMINAL_EVENTS = frozenset({
    "task.completed", "task.failed", "task.cancelled", "task.interrupted",
})


@dataclass(frozen=True)
class LifecyclePollResult:
    plan_id: str
    events_read: int
    terminal_events: int
    replan: ReplanResult | None
    next_round: int


class AgentPlanLifecycleMonitor:
    """Poll one authorized plan and reconcile terminal events with durable receipts."""

    def __init__(
        self,
        coordinator: SpecialistAgentCoordinator,
        replanner: BoundedAgentReplanner,
        database_path: str | Path,
        *,
        authorize: Callable[[str, str, str], bool],
        page_size: int = 100,
        max_events_per_task: int = 500,
    ) -> None:
        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator must be a SpecialistAgentCoordinator")
        if not isinstance(replanner, BoundedAgentReplanner) or replanner.coordinator is not coordinator:
            raise TypeError("replanner must use the same coordinator")
        if not callable(authorize):
            raise TypeError("a trusted checkpoint authorization callback is required")
        if type(page_size) is not int or not 1 <= page_size <= 100:
            raise ValueError("page_size must be between 1 and 100")
        if type(max_events_per_task) is not int or not page_size <= max_events_per_task <= 10_000:
            raise ValueError("max_events_per_task must be between page_size and 10000")
        self.coordinator = coordinator
        self.runtime: TaskRuntime = coordinator.runtime
        self.replanner = replanner
        self.authorize = authorize
        self.page_size = page_size
        self.max_events_per_task = max_events_per_task
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(self._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS agent_lifecycle_plans (
                owner_id TEXT NOT NULL,
                plan_id TEXT NOT NULL,
                next_round INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(owner_id, plan_id)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS agent_lifecycle_cursors (
                owner_id TEXT NOT NULL,
                plan_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                sequence INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(owner_id, plan_id, task_id),
                FOREIGN KEY(owner_id, plan_id)
                    REFERENCES agent_lifecycle_plans(owner_id, plan_id) ON DELETE CASCADE
            )""")

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=30000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def _allowed(self, owner_id: str, plan_id: str) -> bool:
        try:
            return self.authorize(owner_id, "agent:lifecycle:monitor", plan_id) is True
        except Exception:
            return False

    def poll(self, *, owner_id: str, plan_id: str) -> LifecyclePollResult:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200 or "\x00" in owner_id:
            raise ValueError("owner_id must be bounded non-empty text")
        if not isinstance(plan_id, str) or not plan_id.strip() or len(plan_id) > 128 or "\x00" in plan_id:
            raise ValueError("plan_id must be bounded non-empty text")
        owner_id, plan_id = owner_id.strip(), plan_id.strip()
        if not self._allowed(owner_id, plan_id):
            raise PermissionError("lifecycle monitoring is not authorized")

        # Both calls enforce their own owner-scoped read permissions. The plan is
        # the authoritative task-to-plan mapping; event payloads never select owners.
        plan: AgentPlan = self.coordinator.get_plan(actor_id=owner_id, plan_id=plan_id)
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO agent_lifecycle_plans(owner_id, plan_id) VALUES (?, ?)",
                (owner_id, plan_id),
            )
            state = db.execute(
                "SELECT next_round FROM agent_lifecycle_plans WHERE owner_id=? AND plan_id=?",
                (owner_id, plan_id),
            ).fetchone()
            next_round = int(state["next_round"])
            cursors = {
                row["task_id"]: int(row["sequence"])
                for row in db.execute(
                    "SELECT task_id, sequence FROM agent_lifecycle_cursors WHERE owner_id=? AND plan_id=?",
                    (owner_id, plan_id),
                ).fetchall()
            }

        # Hold a SQLite write reservation across observation, reconciliation,
        # and checkpointing. This serializes concurrent pollers for this monitor
        # database, so they cannot both reserve different replan rounds from the
        # same stale cursor. A crash rolls back this transaction; the replanner's
        # separate durable reservation and idempotency key make replay safe.
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    "INSERT OR IGNORE INTO agent_lifecycle_plans(owner_id, plan_id) VALUES (?, ?)",
                    (owner_id, plan_id),
                )
                state = db.execute(
                    "SELECT next_round FROM agent_lifecycle_plans WHERE owner_id=? AND plan_id=?",
                    (owner_id, plan_id),
                ).fetchone()
                next_round = int(state["next_round"])
                cursors = {
                    row["task_id"]: int(row["sequence"])
                    for row in db.execute(
                        "SELECT task_id, sequence FROM agent_lifecycle_cursors WHERE owner_id=? AND plan_id=?",
                        (owner_id, plan_id),
                    ).fetchall()
                }

                observed: dict[str, int] = {}
                terminal_count = 0
                total_events = 0
                for subtask in plan.subtasks:
                    task_id = subtask.task_id
                    if task_id is None:
                        continue
                    cursor = cursors.get(task_id, 0)
                    read_for_task = 0
                    while read_for_task < self.max_events_per_task:
                        limit = min(self.page_size, self.max_events_per_task - read_for_task)
                        events = self.runtime.events(
                            actor_id=owner_id, task_id=task_id,
                            after_sequence=cursor, limit=limit,
                        )
                        if not events:
                            break
                        for event in events:
                            cursor = max(cursor, event.sequence)
                            total_events += 1
                            read_for_task += 1
                            if event.kind in _TERMINAL_EVENTS:
                                terminal_count += 1
                        if len(events) < limit:
                            break
                    observed[task_id] = cursor

                # Replan before committing cursors. If the process crashes here,
                # SQLite releases the lock and the same terminal events are replayed.
                replan_result = None
                if terminal_count:
                    replan_result = self.replanner.replan(
                        actor_id=owner_id, plan_id=plan_id, round_number=next_round,
                    )
                    if replan_result.followup_plan is not None:
                        next_round += 1

                db.execute(
                    "UPDATE agent_lifecycle_plans SET next_round=?, updated_at=CURRENT_TIMESTAMP "
                    "WHERE owner_id=? AND plan_id=?",
                    (next_round, owner_id, plan_id),
                )
                for task_id, sequence in observed.items():
                    db.execute(
                        """INSERT INTO agent_lifecycle_cursors(owner_id, plan_id, task_id, sequence)
                           VALUES (?, ?, ?, ?)
                           ON CONFLICT(owner_id, plan_id, task_id)
                           DO UPDATE SET sequence=MAX(sequence, excluded.sequence)""",
                        (owner_id, plan_id, task_id, sequence),
                    )
                db.commit()
            except Exception:
                db.rollback()
                raise
        return LifecyclePollResult(
            plan_id=plan_id, events_read=total_events,
            terminal_events=terminal_count, replan=replan_result,
            next_round=next_round,
        )
