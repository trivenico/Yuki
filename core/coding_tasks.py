"""Durable, approval-gated coding task plans inspired by coding-agent workflows.

This module stores reviewable plans and patch metadata. It deliberately does not
run shell commands, apply patches, commit, push, or merge changes.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
from contextlib import contextmanager
from typing import Any


class CodingTaskError(RuntimeError):
    """Base exception for invalid or conflicting coding-task operations."""


class CodingTaskConflict(CodingTaskError):
    """Raised when an idempotency key or state version conflicts."""


class CodingTaskTransitionError(CodingTaskError):
    """Raised when a task transition is not permitted."""


_STATES = frozenset({"draft", "ready_for_review", "approved", "completed", "rejected", "cancelled"})
_TRANSITIONS = {
    "draft": frozenset({"ready_for_review", "cancelled"}),
    "ready_for_review": frozenset({"approved", "rejected", "cancelled"}),
    "approved": frozenset({"completed", "cancelled"}),
    "completed": frozenset(),
    "rejected": frozenset(),
    "cancelled": frozenset(),
}
_MAX_TEXT = 20_000
_MAX_PATCH = 256 * 1024


@dataclass(frozen=True)
class CodingTask:
    task_id: str
    idempotency_key: str
    goal: str
    workspace: str
    state: str
    plan: list[dict[str, str]]
    patch: str | None
    patch_sha256: str | None
    review: str | None
    created_at: str
    updated_at: str
    version: int
    owner_hash: str | None = None


class CodingTaskStore:
    """SQLite store for task plans and human-reviewed patch proposals."""

    def __init__(self, database_path: str):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path.")
        self.database_path = str(Path(database_path).expanduser())
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS coding_tasks (
                    task_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    goal TEXT NOT NULL,
                    workspace TEXT NOT NULL,
                    state TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    patch TEXT,
                    patch_sha256 TEXT,
                    review TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    owner_hash TEXT
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(coding_tasks)")}
            if "owner_hash" not in columns:
                db.execute("ALTER TABLE coding_tasks ADD COLUMN owner_hash TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS idx_coding_tasks_state ON coding_tasks(state, updated_at)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_coding_tasks_owner_updated ON coding_tasks(owner_hash, updated_at DESC)")

    @contextmanager
    def _connect(self):
        """Yield a bounded-wait SQLite connection and always close it.

        sqlite3.Connection's context manager commits/rolls back but does not
        close the connection. Explicit closure is important on Windows, where
        leaked handles can lock the database file during cleanup or replacement.
        """
        db = sqlite3.connect(self.database_path, timeout=5.0)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _bounded_text(value: Any, name: str, limit: int = _MAX_TEXT) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
            raise ValueError(f"{name} must be non-empty text within the configured size limit.")
        return value.strip()

    @staticmethod
    def _record(row) -> CodingTask:
        return CodingTask(
            task_id=row["task_id"], idempotency_key=row["idempotency_key"],
            goal=row["goal"], workspace=row["workspace"], state=row["state"],
            plan=json.loads(row["plan_json"]), patch=row["patch"],
            patch_sha256=row["patch_sha256"], review=row["review"],
            created_at=row["created_at"], updated_at=row["updated_at"],
            version=row["version"], owner_hash=row["owner_hash"],
        )

    @staticmethod
    def owner_digest(owner_id: str) -> str:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256 or "\x00" in owner_id:
            raise ValueError("owner_id must be bounded non-empty text")
        return hashlib.sha256(owner_id.encode("utf-8")).hexdigest()

    def create(self, *, idempotency_key: str, goal: str, workspace: str,
               owner_id: str | None = None) -> CodingTask:
        key = self._bounded_text(idempotency_key, "idempotency_key", 200)
        goal = self._bounded_text(goal, "goal", 4000)
        workspace = self._bounded_text(workspace, "workspace", 4096)
        owner_hash = self.owner_digest(owner_id) if owner_id is not None else None
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            existing = db.execute("SELECT * FROM coding_tasks WHERE idempotency_key=?", (key,)).fetchone()
            if existing:
                task = self._record(existing)
                if task.goal != goal or task.workspace != workspace or task.owner_hash != owner_hash:
                    raise CodingTaskConflict("Idempotency key already used for a different task.")
                return task
            task_id = secrets.token_urlsafe(18)
            db.execute(
                """INSERT INTO coding_tasks
                    (task_id,idempotency_key,goal,workspace,state,plan_json,patch,patch_sha256,review,created_at,updated_at,version,owner_hash)
                    VALUES (?, ?, ?, ?, 'draft', '[]', NULL, NULL, NULL, ?, ?, 0, ?)""",
                (task_id, key, goal, workspace, now, now, owner_hash),
            )
        # Read back only after the INSERT transaction has committed.
        return self.get(task_id)

    def get(self, task_id: str) -> CodingTask:
        if not isinstance(task_id, str) or not task_id or "\x00" in task_id:
            raise ValueError("task_id must be a valid string.")
        with self._connect() as db:
            row = db.execute("SELECT * FROM coding_tasks WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise KeyError("Coding task not found.")
        return self._record(row)

    def get_for_owner(self, task_id: str, *, owner_id: str) -> CodingTask:
        if not isinstance(task_id, str) or not task_id or "\x00" in task_id:
            raise ValueError("task_id must be a valid string.")
        owner_hash = self.owner_digest(owner_id)
        with self._connect() as db:
            row = db.execute("SELECT * FROM coding_tasks WHERE task_id=? AND owner_hash=?", (task_id, owner_hash)).fetchone()
        if row is None:
            raise KeyError("Coding task not found.")
        return self._record(row)

    def list_for_owner(self, *, owner_id: str, states: tuple[str, ...] = (), limit: int = 50) -> list[CodingTask]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200.")
        if any(state not in _STATES for state in states):
            raise ValueError("Unknown task state.")
        owner_hash = self.owner_digest(owner_id)
        with self._connect() as db:
            if states:
                placeholders = ",".join("?" for _ in states)
                rows = db.execute(f"SELECT * FROM coding_tasks WHERE owner_hash=? AND state IN ({placeholders}) ORDER BY updated_at DESC LIMIT ?", (owner_hash, *states, limit)).fetchall()
            else:
                rows = db.execute("SELECT * FROM coding_tasks WHERE owner_hash=? ORDER BY updated_at DESC LIMIT ?", (owner_hash, limit)).fetchall()
        return [self._record(row) for row in rows]

    def list_tasks(self, *, states: tuple[str, ...] = (), limit: int = 50) -> list[CodingTask]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200.")
        if any(state not in _STATES for state in states):
            raise ValueError("Unknown task state.")
        with self._connect() as db:
            if states:
                placeholders = ",".join("?" for _ in states)
                rows = db.execute(
                    f"SELECT * FROM coding_tasks WHERE state IN ({placeholders}) ORDER BY updated_at DESC LIMIT ?",
                    (*states, limit),
                ).fetchall()
            else:
                rows = db.execute("SELECT * FROM coding_tasks ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
        return [self._record(row) for row in rows]

    def update_plan(self, task_id: str, *, expected_version: int, plan: list[dict[str, str]], owner_id: str | None = None) -> CodingTask:
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if not isinstance(plan, list) or len(plan) > 50:
            raise ValueError("plan must contain at most 50 steps.")
        clean = []
        for step in plan:
            if not isinstance(step, dict) or set(step) - {"title", "description"}:
                raise ValueError("Each plan step must contain only title and description.")
            title = self._bounded_text(step.get("title"), "step title", 200)
            description = self._bounded_text(step.get("description"), "step description", 2000)
            clean.append({"title": title, "description": description})
        return self._mutate(task_id, expected_version, "draft", "draft",
                            {"plan_json": json.dumps(clean, ensure_ascii=True)}, owner_hash=self.owner_digest(owner_id) if owner_id is not None else None, enforce_owner=owner_id is not None)

    def attach_patch(self, task_id: str, *, expected_version: int, patch: str, owner_id: str | None = None) -> CodingTask:
        if not isinstance(patch, str) or not patch or len(patch.encode("utf-8")) > _MAX_PATCH or "\x00" in patch:
            raise ValueError("patch must be non-empty text no larger than 256 KiB and NUL-free.")
        if not patch.startswith("diff --git "):
            raise ValueError("patch must be a unified Git diff beginning with 'diff --git '.")
        digest = hashlib.sha256(patch.encode("utf-8")).hexdigest()
        return self._mutate(task_id, expected_version, "draft", "draft",
                            {"patch": patch, "patch_sha256": digest, "review": None}, owner_hash=self.owner_digest(owner_id) if owner_id is not None else None, enforce_owner=owner_id is not None)

    def transition(self, task_id: str, *, expected_version: int, new_state: str,
                   review: str | None = None, owner_id: str | None = None) -> CodingTask:
        if new_state not in _STATES:
            raise ValueError("Unknown coding task state.")
        current = self.get_for_owner(task_id, owner_id=owner_id) if owner_id is not None else self.get(task_id)
        if current.version != expected_version:
            raise CodingTaskConflict("Task version changed; reload before retrying.")
        if new_state not in _TRANSITIONS[current.state]:
            raise CodingTaskTransitionError(f"Transition {current.state!r} -> {new_state!r} is not permitted.")
        if new_state == "ready_for_review":
            if current.patch is None or current.patch_sha256 is None:
                raise CodingTaskTransitionError("A patch must be attached before review submission.")
            digest = hashlib.sha256(current.patch.encode("utf-8")).hexdigest()
            if not secrets.compare_digest(digest, current.patch_sha256):
                raise CodingTaskTransitionError("Patch integrity check failed.")
        updates = {"review": review}
        if review is not None:
            updates["review"] = self._bounded_text(review, "review", 8000)
        return self._mutate(task_id, expected_version, current.state, new_state, updates, owner_hash=self.owner_digest(owner_id) if owner_id is not None else None, enforce_owner=owner_id is not None)

    def _mutate(self, task_id: str, expected_version: int, expected_state: str,
                new_state: str, updates: dict[str, Any], *, owner_hash: str | None = None, enforce_owner: bool = False) -> CodingTask:
        now = datetime.now(timezone.utc).isoformat()
        allowed_columns = {"state", "plan_json", "patch", "patch_sha256", "review", "updated_at", "version"}
        if set(updates) - allowed_columns:
            raise ValueError("Unsupported update field.")
        with self._connect() as db:
            row = db.execute("SELECT state, version FROM coding_tasks WHERE task_id=?" + (" AND owner_hash=?" if enforce_owner else ""), (task_id, owner_hash) if enforce_owner else (task_id,)).fetchone()
            if row is None:
                raise KeyError("Coding task not found.")
            if row["version"] != expected_version or row["state"] != expected_state:
                raise CodingTaskConflict("Task changed concurrently; reload before retrying.")
            fields = dict(updates)
            fields.update({"state": new_state, "updated_at": now, "version": expected_version + 1})
            assignments = ", ".join(f"{name}=?" for name in fields)
            cur = db.execute(
                f"UPDATE coding_tasks SET {assignments} WHERE task_id=? AND version=? AND state=?" + (" AND owner_hash=?" if enforce_owner else ""),
                (*fields.values(), task_id, expected_version, expected_state, owner_hash) if enforce_owner else (*fields.values(), task_id, expected_version, expected_state),
            )
            if cur.rowcount != 1:
                raise CodingTaskConflict("Task changed concurrently; reload before retrying.")
        return self.get(task_id)

    def patch_integrity_ok(self, task_id: str) -> bool:
        task = self.get(task_id)
        if task.patch is None or task.patch_sha256 is None:
            return False
        return secrets.compare_digest(hashlib.sha256(task.patch.encode("utf-8")).hexdigest(), task.patch_sha256)

    def delete(self, task_id: str, *, expected_version: int, owner_id: str | None = None) -> None:
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        with self._connect() as db:
            owner_hash = self.owner_digest(owner_id) if owner_id is not None else None
            predicate = "task_id=?" + (" AND owner_hash=?" if owner_id is not None else "")
            identity = (task_id, owner_hash) if owner_id is not None else (task_id,)
            row = db.execute(f"SELECT version, state FROM coding_tasks WHERE {predicate}", identity).fetchone()
            if row is None:
                if owner_id is not None:
                    raise KeyError("Coding task not found.")
                raise CodingTaskConflict("Task changed or does not exist.")
            if row["version"] != expected_version:
                raise CodingTaskConflict("Task version changed; reload before retrying.")
            if owner_id is not None and row["state"] != "draft":
                raise CodingTaskTransitionError("Only an owned draft task can be deleted.")
            cur = db.execute(
                "DELETE FROM coding_tasks WHERE " + predicate + " AND version=?",
                (*identity, expected_version),
            )
            if cur.rowcount != 1:
                raise CodingTaskConflict("Task changed concurrently; reload before retrying.")
