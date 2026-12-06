"""Immutable, owner-scoped snapshots of independently produced mission evidence.

Only completed, linked specialist tasks with valid text-only result envelopes are
included. The store never promotes generated text to externally verified evidence.
"""
from __future__ import annotations

import hashlib
from contextlib import contextmanager
import json
import re
import sqlite3
from typing import Any
from uuid import uuid4

from automation.mission_store import MissionStore
from automation.specialist_result import SpecialistResult, validate_specialist_result
from automation.task_runtime import TaskRuntime

_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
_MAX_SNAPSHOT_BYTES = 512 * 1024


class MissionEvidenceConflict(RuntimeError):
    """An idempotency key was reused for a different evidence snapshot."""


class MissionEvidenceStore:
    def __init__(self, mission_store: MissionStore, task_runtime: TaskRuntime):
        if not isinstance(mission_store, MissionStore):
            raise TypeError("mission_store must be a MissionStore")
        if not isinstance(task_runtime, TaskRuntime):
            raise TypeError("task_runtime must be a TaskRuntime")
        if mission_store.database_path != task_runtime.store.database_path:
            raise ValueError("mission and task stores must share the same database")
        self.missions = mission_store
        self.runtime = task_runtime
        self.database_path = mission_store.database_path
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_evidence_snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    snapshot_sha256 TEXT NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(mission_id, idempotency_key)
                )
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS mission_evidence_snapshots_no_update
                BEFORE UPDATE ON mission_evidence_snapshots BEGIN
                    SELECT RAISE(ABORT, 'mission evidence snapshots are append-only');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS mission_evidence_snapshots_no_delete
                BEFORE DELETE ON mission_evidence_snapshots BEGIN
                    SELECT RAISE(ABORT, 'mission evidence snapshots are append-only');
                END
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def capture(self, *, actor_id: str, mission_id: str, idempotency_key: str) -> dict[str, Any]:
        if not isinstance(idempotency_key, str) or not _KEY.fullmatch(idempotency_key):
            raise ValueError("idempotency_key must be a bounded identifier")
        mission = self.missions.get(mission_id=mission_id, owner_id=actor_id)
        links = self.missions.list_task_links(mission_id=mission_id, owner_id=actor_id)
        assignments = {
            item["subtask_id"]: item["executor_agent_id"]
            for item in mission.plan["subtasks"]
        }
        findings = []
        incomplete = []
        failed = []
        linked_subtasks = {link["subtask_id"] for link in links}
        for subtask_id in assignments:
            if subtask_id not in linked_subtasks:
                incomplete.append(subtask_id)
        for link in links:
            task = self.runtime.get(actor_id=actor_id, task_id=link["task_id"])
            if task.owner_id != actor_id:
                raise PermissionError("mission task is not owned by mission principal")
            if task.state != "succeeded":
                if task.state in {"failed", "cancelled", "interrupted"}:
                    failed.append(link["subtask_id"])
                else:
                    incomplete.append(link["subtask_id"])
                continue
            payload = task.result
            if not isinstance(payload, dict) or not isinstance(payload.get("provenance"), dict):
                raise ValueError("completed task has no supported specialist result envelope")
            provenance = payload["provenance"]
            result = SpecialistResult(
                specialist=payload.get("specialist"),
                output=payload.get("output"),
                schema_version=payload.get("schema_version"),
                output_kind=payload.get("output_kind"),
                evidence_basis=provenance.get("evidence_basis"),
                verified_externally=provenance.get("verified_externally"),
                limitations=tuple(payload.get("limitations", ())),
            )
            validate_specialist_result(result)
            expected = assignments.get(link["subtask_id"])
            if result.specialist != expected or result.specialist != link["executor_agent_id"]:
                raise ValueError("specialist result does not match trusted mission assignment")
            findings.append({
                "subtask_id": link["subtask_id"],
                "task_id": link["task_id"],
                "specialist": result.specialist,
                "output": result.output,
                "evidence_basis": result.evidence_basis,
                "verified_externally": False,
                "limitations": list(result.limitations),
            })
        latest_mission = self.missions.get(mission_id=mission_id, owner_id=actor_id)
        latest_links = self.missions.list_task_links(mission_id=mission_id, owner_id=actor_id)
        if latest_mission.version != mission.version or latest_links != links:
            raise MissionEvidenceConflict("mission changed during evidence capture")
        snapshot = {
            "schema_version": 1,
            "mission_id": mission_id,
            "plan_id": mission.plan_id,
            "mission_version": mission.version,
            "findings": findings,
            "incomplete_subtasks": incomplete,
            "failed_subtasks": failed,
            "status": "complete" if not incomplete and not failed else "incomplete",
            "requires_human_review": True,
            "conflict_review": "not_performed",
            "execution": "read_only_evidence_capture",
        }
        encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        if len(encoded.encode("utf-8")) > _MAX_SNAPSHOT_BYTES:
            raise ValueError("mission evidence snapshot exceeds 512 KiB")
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""
                SELECT snapshot_id,snapshot_sha256,snapshot_json
                FROM mission_evidence_snapshots WHERE mission_id=? AND idempotency_key=?
            """, (mission_id, idempotency_key)).fetchone()
            if existing is not None:
                if existing["snapshot_sha256"] != digest:
                    raise MissionEvidenceConflict("idempotency key reused for different evidence")
                return {
                    "snapshot_id": existing["snapshot_id"],
                    "snapshot_sha256": existing["snapshot_sha256"],
                    "snapshot": json.loads(existing["snapshot_json"]),
                    "replayed": True,
                }
            snapshot_id = uuid4().hex
            db.execute("""
                INSERT INTO mission_evidence_snapshots
                (snapshot_id,mission_id,owner_id,idempotency_key,snapshot_sha256,snapshot_json)
                VALUES(?,?,?,?,?,?)
            """, (snapshot_id, mission_id, actor_id, idempotency_key, digest, encoded))
            return {
                "snapshot_id": snapshot_id, "snapshot_sha256": digest,
                "snapshot": snapshot, "replayed": False,
            }

    def get(self, *, actor_id: str, snapshot_id: str) -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute("""
                SELECT mission_id FROM mission_evidence_snapshots
                WHERE snapshot_id=? AND owner_id=?
            """, (snapshot_id, actor_id)).fetchone()
        if row is None:
            raise KeyError("evidence snapshot not found")
        self.missions.get(mission_id=row["mission_id"], owner_id=actor_id)
        with self._connect() as db:
            stored = db.execute("""
                SELECT snapshot_id,snapshot_sha256,snapshot_json,created_at
                FROM mission_evidence_snapshots
                WHERE snapshot_id=? AND owner_id=?
            """, (snapshot_id, actor_id)).fetchone()
            if stored is None:
                raise KeyError("evidence snapshot not found")
            encoded = stored["snapshot_json"]
            if hashlib.sha256(encoded.encode("utf-8")).hexdigest() != stored["snapshot_sha256"]:
                raise ValueError("mission evidence snapshot integrity check failed")
            return {
                "snapshot_id": stored["snapshot_id"],
                "snapshot_sha256": stored["snapshot_sha256"],
                "created_at": stored["created_at"],
                "snapshot": json.loads(encoded),
            }
