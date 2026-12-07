"""Owner-consented, service-authorized subscriptions for plan monitoring.

Subscriptions are routing metadata, not execution permission. Owners explicitly
enable/disable monitoring; only an authorized monitor service can enumerate them.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from typing import Callable

from core.sqlite_file_security import prepare_private_sqlite_path

_MAX_OWNER_ID = 200
_MAX_PLAN_ID = 128


@dataclass(frozen=True)
class PlanMonitorSubscription:
    owner_id: str
    plan_id: str
    created_at: str


class AgentPlanMonitorSubscriptionStore:
    """Durable owner-scoped opt-in registry with a separately gated service read."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        authorize_owner: Callable[[str, str, str], bool],
        authorize_service: Callable[[str, str], bool],
    ) -> None:
        if not callable(authorize_owner) or not callable(authorize_service):
            raise TypeError("owner and service authorization callbacks are required")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.authorize_owner = authorize_owner
        self.authorize_service = authorize_service
        with closing(self._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS agent_plan_monitor_subscriptions (
                owner_id TEXT NOT NULL,
                plan_id TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(owner_id, plan_id)
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_agent_plan_monitor_enabled
                ON agent_plan_monitor_subscriptions(enabled, created_at, owner_id, plan_id)""")

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=30000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @staticmethod
    def _validate(owner_id: str, plan_id: str) -> tuple[str, str]:
        if (
            not isinstance(owner_id, str) or not owner_id.strip()
            or len(owner_id) > _MAX_OWNER_ID or "\x00" in owner_id
        ):
            raise ValueError("owner_id must be bounded non-empty text")
        if (
            not isinstance(plan_id, str) or not plan_id.strip()
            or len(plan_id) > _MAX_PLAN_ID or "\x00" in plan_id
        ):
            raise ValueError("plan_id must be bounded non-empty text")
        return owner_id.strip(), plan_id.strip()

    @staticmethod
    def _allowed(callback: Callable[..., bool], *args: str) -> bool:
        try:
            return callback(*args) is True
        except Exception:
            return False

    def subscribe(self, *, owner_id: str, plan_id: str) -> PlanMonitorSubscription:
        owner_id, plan_id = self._validate(owner_id, plan_id)
        if not self._allowed(
            self.authorize_owner, owner_id, "agent:lifecycle:subscribe", plan_id,
        ):
            raise PermissionError("plan-monitor subscription is not authorized")
        with closing(self._connect()) as db, db:
            db.execute(
                """INSERT INTO agent_plan_monitor_subscriptions(owner_id, plan_id, enabled)
                   VALUES (?, ?, 1)
                   ON CONFLICT(owner_id, plan_id) DO UPDATE SET
                     enabled=1, updated_at=CURRENT_TIMESTAMP""",
                (owner_id, plan_id),
            )
            row = db.execute(
                """SELECT owner_id, plan_id, created_at
                   FROM agent_plan_monitor_subscriptions WHERE owner_id=? AND plan_id=?""",
                (owner_id, plan_id),
            ).fetchone()
            return PlanMonitorSubscription(row["owner_id"], row["plan_id"], row["created_at"])

    def unsubscribe(self, *, owner_id: str, plan_id: str) -> bool:
        owner_id, plan_id = self._validate(owner_id, plan_id)
        if not self._allowed(
            self.authorize_owner, owner_id, "agent:lifecycle:unsubscribe", plan_id,
        ):
            raise PermissionError("plan-monitor unsubscription is not authorized")
        with closing(self._connect()) as db, db:
            updated = db.execute(
                """UPDATE agent_plan_monitor_subscriptions
                   SET enabled=0, updated_at=CURRENT_TIMESTAMP
                   WHERE owner_id=? AND plan_id=? AND enabled=1""",
                (owner_id, plan_id),
            )
            return updated.rowcount == 1

    def list_for_monitor(
        self, *, service_actor_id: str, limit: int = 100,
    ) -> tuple[PlanMonitorSubscription, ...]:
        if (
            not isinstance(service_actor_id, str) or not service_actor_id.strip()
            or len(service_actor_id) > _MAX_OWNER_ID or "\x00" in service_actor_id
        ):
            raise ValueError("service_actor_id must be bounded non-empty text")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        actor = service_actor_id.strip()
        if not self._allowed(
            self.authorize_service, actor, "agent:lifecycle:subscriptions:read",
        ):
            raise PermissionError("monitor subscription registry access is not authorized")
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT owner_id, plan_id, created_at
                   FROM agent_plan_monitor_subscriptions
                   WHERE enabled=1
                   ORDER BY created_at, owner_id, plan_id LIMIT ?""",
                (limit + 1,),
            ).fetchall()
        if len(rows) > limit:
            raise ValueError("active monitor subscriptions exceed the configured read limit")
        return tuple(
            PlanMonitorSubscription(row["owner_id"], row["plan_id"], row["created_at"])
            for row in rows
        )
