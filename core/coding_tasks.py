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


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate object keys instead of silently accepting the last value."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _is_strict_utf8(value: str) -> bool:
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        return False
    return True


@dataclass(frozen=True)
class CodingTask:
    task_id: str
    idempotency_key: str
    goal: str
    workspace: str
    base_commit_sha: str | None
    state: str
    plan: list[dict[str, str]]
    patch: str | None
    patch_sha256: str | None
    review: str | None
    created_at: str
    updated_at: str
    version: int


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
                    base_commit_sha TEXT,
                    state TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    patch TEXT,
                    patch_sha256 TEXT,
                    review TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(coding_tasks)")}
            if "base_commit_sha" not in columns:
                db.execute("ALTER TABLE coding_tasks ADD COLUMN base_commit_sha TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS idx_coding_tasks_state ON coding_tasks(state, updated_at)")
            # Defense in depth: application methods are not the only way a
            # process with database access can issue writes. Completion stays
            # impossible at the storage layer until the trusted staging and
            # execution pipeline is implemented.
            db.execute("""CREATE TRIGGER IF NOT EXISTS coding_tasks_no_completed_insert
                BEFORE INSERT ON coding_tasks WHEN NEW.state = 'completed'
                BEGIN SELECT RAISE(ABORT, 'coding task completion is disabled'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS coding_tasks_insert_draft_only
                BEFORE INSERT ON coding_tasks WHEN NEW.state != 'draft'
                BEGIN SELECT RAISE(ABORT, 'new coding tasks must begin in draft'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS coding_tasks_no_completed_update
                BEFORE UPDATE OF state ON coding_tasks WHEN NEW.state = 'completed'
                BEGIN SELECT RAISE(ABORT, 'coding task completion is disabled'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS coding_tasks_require_review
                BEFORE UPDATE OF state ON coding_tasks
                WHEN NEW.state = 'approved' AND (trim(COALESCE(NEW.review, '')) = '' OR length(COALESCE(NEW.base_commit_sha, '')) != 40 OR NEW.base_commit_sha GLOB '*[^0-9a-f]*')
                BEGIN SELECT RAISE(ABORT, 'coding task approval requires a review record'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS coding_tasks_require_review_on_insert
                BEFORE INSERT ON coding_tasks
                WHEN NEW.state = 'approved' AND (
                    trim(COALESCE(NEW.review, '')) = '' OR
                    COALESCE(NEW.patch, '') = '' OR
                    COALESCE(NEW.patch_sha256, '') = '' OR
                    length(COALESCE(NEW.base_commit_sha, '')) != 40 OR
                    NEW.base_commit_sha GLOB '*[^0-9a-f]*'
                )
                BEGIN SELECT RAISE(ABORT, 'approved coding task requires reviewed patch metadata'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS coding_tasks_preserve_approved_rows
                BEFORE DELETE ON coding_tasks WHEN OLD.state IN ('approved', 'completed')
                BEGIN SELECT RAISE(ABORT, 'approved coding task records cannot be deleted'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS coding_tasks_require_base_sha
                BEFORE UPDATE OF state ON coding_tasks
                WHEN NEW.state = 'approved' AND (
                    length(COALESCE(NEW.base_commit_sha, '')) != 40 OR
                    NEW.base_commit_sha GLOB '*[^0-9a-f]*'
                )
                BEGIN SELECT RAISE(ABORT, 'coding task approval requires a pinned base commit'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS coding_tasks_require_base_sha_on_insert
                BEFORE INSERT ON coding_tasks
                WHEN NEW.state = 'approved' AND (
                    length(COALESCE(NEW.base_commit_sha, '')) != 40 OR
                    NEW.base_commit_sha GLOB '*[^0-9a-f]*'
                )
                BEGIN SELECT RAISE(ABORT, 'approved coding task requires a pinned base commit'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS coding_tasks_require_review_ready
                BEFORE UPDATE OF state ON coding_tasks
                WHEN NEW.state = 'ready_for_review' AND (
                    COALESCE(NEW.patch, '') = '' OR
                    length(COALESCE(NEW.patch_sha256, '')) != 64 OR
                    NEW.patch_sha256 GLOB '*[^0-9a-f]*' OR
                    length(COALESCE(NEW.base_commit_sha, '')) != 40 OR
                    NEW.base_commit_sha GLOB '*[^0-9a-f]*'
                )
                BEGIN SELECT RAISE(ABORT, 'review requires a patch digest and pinned base commit'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS coding_tasks_require_patch_on_approval
                BEFORE UPDATE OF state ON coding_tasks
                WHEN NEW.state = 'approved' AND (
                    COALESCE(NEW.patch, '') = '' OR
                    length(COALESCE(NEW.patch_sha256, '')) != 64 OR
                    NEW.patch_sha256 GLOB '*[^0-9a-f]*'
                )
                BEGIN SELECT RAISE(ABORT, 'coding task approval requires a patch and SHA-256 digest'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS coding_tasks_enforce_state_machine
                BEFORE UPDATE OF state ON coding_tasks
                WHEN NOT (
                    (OLD.state = 'draft' AND NEW.state IN ('ready_for_review', 'cancelled')) OR
                    (OLD.state = 'ready_for_review' AND NEW.state IN ('approved', 'rejected', 'cancelled')) OR
                    (OLD.state = 'approved' AND NEW.state = 'cancelled')
                )
                BEGIN SELECT RAISE(ABORT, 'invalid coding task state transition'); END""")
            freeze_trigger_sql = """CREATE TRIGGER coding_tasks_freeze_approved_payload
                BEFORE UPDATE OF goal, workspace, base_commit_sha, patch, patch_sha256, review ON coding_tasks
                WHEN (
                    (OLD.state = 'ready_for_review' AND (
                        NEW.goal IS NOT OLD.goal OR
                        NEW.workspace IS NOT OLD.workspace OR
                        NEW.base_commit_sha IS NOT OLD.base_commit_sha OR
                        NEW.patch IS NOT OLD.patch OR
                        NEW.patch_sha256 IS NOT OLD.patch_sha256
                    )) OR
                    (OLD.state = 'approved' AND (
                        NEW.goal IS NOT OLD.goal OR
                        NEW.workspace IS NOT OLD.workspace OR
                        NEW.base_commit_sha IS NOT OLD.base_commit_sha OR
                        NEW.patch IS NOT OLD.patch OR
                        NEW.patch_sha256 IS NOT OLD.patch_sha256 OR
                        NEW.review IS NOT OLD.review
                    ))
                )
                BEGIN SELECT RAISE(ABORT, 'reviewed coding task payload is immutable'); END"""
            existing_freeze_trigger = db.execute(
                "SELECT sql FROM sqlite_master WHERE type='trigger' AND name=?",
                ("coding_tasks_freeze_approved_payload",),
            ).fetchone()
            normalize_sql = lambda value: " ".join(value.split()) if value else ""
            if not existing_freeze_trigger or normalize_sql(existing_freeze_trigger["sql"]) != normalize_sql(freeze_trigger_sql):
                db.execute("DROP TRIGGER IF EXISTS coding_tasks_freeze_approved_payload")
                db.execute(freeze_trigger_sql)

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
        value = value.strip()
        try:
            value.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError(f"{name} must contain valid UTF-8 text.") from exc
        return value

    @staticmethod
    def _record(row) -> CodingTask:
        try:
            plan = json.loads(row["plan_json"], object_pairs_hook=_unique_json_object)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise CodingTaskError("Stored coding task plan is not valid JSON.") from exc
        if (
            not isinstance(plan, list)
            or len(plan) > 50
            or any(
                not isinstance(step, dict)
                or set(step) != {"title", "description"}
                or any(
                    not isinstance(step[field], str)
                    or not step[field].strip()
                    or len(step[field]) > limit
                    or "\x00" in step[field]
                    or not _is_strict_utf8(step[field])
                    for field, limit in (("title", 200), ("description", 2000))
                )
                for step in plan
            )
        ):
            raise CodingTaskError("Stored coding task plan does not match the validated plan schema.")

        patch = row["patch"]
        patch_sha256 = row["patch_sha256"]
        if (patch is None) != (patch_sha256 is None):
            raise CodingTaskError("Stored coding task patch and digest must be present together.")
        if patch is not None:
            if not isinstance(patch, str) or not patch or "\x00" in patch or not patch.startswith("diff --git "):
                raise CodingTaskError("Stored coding task patch does not match the validated patch schema.")
            try:
                patch_bytes = patch.encode("utf-8", errors="strict")
            except UnicodeEncodeError as exc:
                raise CodingTaskError("Stored coding task patch is not valid UTF-8 text.") from exc
            if len(patch_bytes) > _MAX_PATCH:
                raise CodingTaskError("Stored coding task patch exceeds the configured size limit.")
            if (
                not isinstance(patch_sha256, str)
                or len(patch_sha256) != 64
                or any(ch not in "0123456789abcdef" for ch in patch_sha256)
            ):
                raise CodingTaskError("Stored coding task patch digest is malformed.")
            actual_digest = hashlib.sha256(patch_bytes).hexdigest()
            if not secrets.compare_digest(actual_digest, patch_sha256):
                raise CodingTaskError("Stored coding task patch digest does not match its content.")

        text_fields = (
            ("task_id", 200), ("idempotency_key", 200), ("goal", 4000),
            ("workspace", 4096),
        )
        for field, limit in text_fields:
            value = row[field]
            if (
                not isinstance(value, str) or not value.strip()
                or len(value) > limit or "\x00" in value
                or not _is_strict_utf8(value)
            ):
                raise CodingTaskError(f"Stored coding task field {field} is invalid.")

        base_commit_sha = row["base_commit_sha"]
        if base_commit_sha is not None and (
            not isinstance(base_commit_sha, str)
            or len(base_commit_sha) != 40
            or any(ch not in "0123456789abcdef" for ch in base_commit_sha)
        ):
            raise CodingTaskError("Stored coding task base commit SHA is malformed.")
        state = row["state"]
        if not isinstance(state, str) or state not in _STATES:
            raise CodingTaskError("Stored coding task state is invalid.")
        version = row["version"]
        if type(version) is not int or version < 0:
            raise CodingTaskError("Stored coding task version is invalid.")
        review = row["review"]
        if review is not None and (
            not isinstance(review, str) or not review.strip()
            or len(review) > 8000 or "\x00" in review
            or not _is_strict_utf8(review)
        ):
            raise CodingTaskError("Stored coding task review is invalid.")
        timestamps = (row["created_at"], row["updated_at"])
        try:
            parsed_timestamps = [datetime.fromisoformat(value) for value in timestamps]
        except (TypeError, ValueError) as exc:
            raise CodingTaskError("Stored coding task timestamps are malformed.") from exc
        if any(value.tzinfo is None or value.utcoffset() is None for value in parsed_timestamps):
            raise CodingTaskError("Stored coding task timestamps must include a timezone.")
        if parsed_timestamps[1] < parsed_timestamps[0]:
            raise CodingTaskError("Stored coding task update timestamp precedes its creation timestamp.")

        if state in {"ready_for_review", "approved", "completed"}:
            if (
                base_commit_sha is None or patch is None or patch_sha256 is None
            ):
                raise CodingTaskError("Stored reviewed coding task is missing its pinned patch metadata.")
        if state in {"approved", "completed"} and review is None:
            raise CodingTaskError("Stored approved coding task is missing its human review record.")

        return CodingTask(
            task_id=row["task_id"], idempotency_key=row["idempotency_key"],
            goal=row["goal"], workspace=row["workspace"], base_commit_sha=base_commit_sha, state=state,
            plan=plan, patch=patch,
            patch_sha256=patch_sha256, review=review,
            created_at=row["created_at"], updated_at=row["updated_at"],
            version=version,
        )

    def create(self, *, idempotency_key: str, goal: str, workspace: str, base_commit_sha: str | None = None) -> CodingTask:
        key = self._bounded_text(idempotency_key, "idempotency_key", 200)
        goal = self._bounded_text(goal, "goal", 4000)
        workspace = self._bounded_text(workspace, "workspace", 4096)
        if base_commit_sha is not None and (not isinstance(base_commit_sha, str) or len(base_commit_sha) != 40 or any(ch not in "0123456789abcdef" for ch in base_commit_sha)):
            raise ValueError("base_commit_sha must be a 40-character lowercase Git commit SHA.")
        now = datetime.now(timezone.utc).isoformat()
        task_id = secrets.token_urlsafe(18)
        with self._connect() as db:
            db.execute(
                """INSERT INTO coding_tasks
                (task_id, idempotency_key, goal, workspace, state, plan_json, patch,
                 patch_sha256, review, created_at, updated_at, version, base_commit_sha)
                VALUES (?, ?, ?, ?, 'draft', '[]', NULL, NULL, NULL, ?, ?, 0, ?)
                ON CONFLICT(idempotency_key) DO NOTHING""",
                (task_id, key, goal, workspace, now, now, base_commit_sha),
            )
            row = db.execute(
                "SELECT * FROM coding_tasks WHERE idempotency_key=?", (key,),
            ).fetchone()
            if row is None:
                raise CodingTaskError("Coding task insert did not produce an idempotency record.")
            task = self._record(row)
            if task.goal != goal or task.workspace != workspace or task.base_commit_sha != base_commit_sha:
                raise CodingTaskConflict("Idempotency key already used for a different task.")
        # Both newly inserted and concurrent duplicate requests resolve to the
        # single row committed under the unique idempotency-key constraint.
        return task

    @staticmethod
    def _validate_task_id(task_id: Any) -> str:
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 200 or "\x00" in task_id:
            raise ValueError("task_id must be non-empty bounded text.")
        return task_id

    def get(self, task_id: str) -> CodingTask:
        task_id = self._validate_task_id(task_id)
        with self._connect() as db:
            row = db.execute("SELECT * FROM coding_tasks WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise KeyError("Coding task not found.")
        return self._record(row)

    def list_tasks(self, *, states: tuple[str, ...] = (), limit: int = 50) -> list[CodingTask]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200.")
        if not isinstance(states, tuple) or any(
            not isinstance(state, str) or state not in _STATES for state in states
        ):
            raise ValueError("states must be a tuple of supported task-state strings.")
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

    def update_plan(self, task_id: str, *, expected_version: int, plan: list[dict[str, str]]) -> CodingTask:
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
                            {"plan_json": json.dumps(clean, ensure_ascii=True)})

    def attach_patch(self, task_id: str, *, expected_version: int, patch: str) -> CodingTask:
        if not isinstance(patch, str) or not patch or "\x00" in patch:
            raise ValueError("patch must be non-empty text no larger than 256 KiB and NUL-free.")
        try:
            patch_bytes = patch.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("patch must contain valid UTF-8 text.") from exc
        if len(patch_bytes) > _MAX_PATCH:
            raise ValueError("patch must be non-empty text no larger than 256 KiB and NUL-free.")
        if not patch.startswith("diff --git "):
            raise ValueError("patch must be a unified Git diff beginning with 'diff --git '.")
        digest = hashlib.sha256(patch_bytes).hexdigest()
        return self._mutate(task_id, expected_version, "draft", "draft",
                            {"patch": patch, "patch_sha256": digest, "review": None})

    def transition(self, task_id: str, *, expected_version: int, new_state: str,
                   review: str | None = None) -> CodingTask:
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if not isinstance(new_state, str) or new_state not in _STATES:
            raise ValueError("Unknown coding task state.")
        if new_state == "completed":
            raise CodingTaskTransitionError(
                "coding tasks require complete_with_execution_evidence(); direct completion is disabled."
            )
        current = self.get(task_id)
        if current.version != expected_version:
            raise CodingTaskConflict("Task version changed; reload before retrying.")
        if new_state == "ready_for_review" and (
            not isinstance(current.base_commit_sha, str)
            or len(current.base_commit_sha) != 40
            or any(ch not in "0123456789abcdef" for ch in current.base_commit_sha)
        ):
            raise CodingTaskTransitionError(
                "review requires a valid immutable base Git commit SHA."
            )
        if new_state == "ready_for_review" and (
            not current.patch or not current.patch_sha256 or not self.patch_integrity_ok(task_id)
        ):
            raise CodingTaskTransitionError(
                "review requires a patch whose stored SHA-256 digest verifies."
            )
        if new_state == "approved":
            if review is None:
                raise CodingTaskTransitionError(
                    "approval requires a non-empty human review record."
                )
            review = self._bounded_text(review, "review", 8000)
        if new_state == "approved" and (
            not isinstance(current.base_commit_sha, str)
            or len(current.base_commit_sha) != 40
            or any(ch not in "0123456789abcdef" for ch in current.base_commit_sha)
        ):
            raise CodingTaskTransitionError(
                "approval requires a valid immutable base Git commit SHA."
            )
        if new_state == "approved" and (
            not current.patch or not current.patch_sha256 or not self.patch_integrity_ok(task_id)
        ):
            raise CodingTaskTransitionError(
                "approval requires a patch whose stored SHA-256 digest verifies."
            )
        if new_state not in _TRANSITIONS[current.state]:
            raise CodingTaskTransitionError(f"Transition {current.state!r} -> {new_state!r} is not permitted.")
        updates = {"review": review}
        if review is not None:
            updates["review"] = self._bounded_text(review, "review", 8000)
        return self._mutate(task_id, expected_version, current.state, new_state, updates)

    def complete_with_execution_evidence(
        self, task_id: str, *, expected_version: int, run_id: str, evidence_store: Any,
    ) -> CodingTask:
        """Complete only against a persisted successful run for the current reviewed patch.

        The evidence store is deliberately injected to avoid coupling this plan
        store to the execution subsystem. Evidence records are append-only; this
        check binds the run to the exact task and patch digest.
        """
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        run_id = self._bounded_text(run_id, "run_id", 200)
        current = self.get(task_id)
        if current.version != expected_version:
            raise CodingTaskConflict("Task version changed; reload before retrying.")
        if current.state != "approved":
            raise CodingTaskTransitionError("only an approved coding task can be completed.")
        if not current.patch_sha256 or not self.patch_integrity_ok(task_id):
            raise CodingTaskTransitionError("the approved patch is missing or its digest is invalid.")
        getter = getattr(evidence_store, "get", None)
        if not callable(getter):
            raise CodingTaskTransitionError("trusted execution evidence store is required.")
        try:
            evidence = getter(run_id.strip())
        except Exception as exc:
            raise CodingTaskTransitionError("successful execution evidence could not be retrieved.") from exc
        if (
            getattr(evidence, "run_id", None) != run_id.strip()
            or getattr(evidence, "task_id", None) != current.task_id
            or getattr(evidence, "patch_sha256", None) != current.patch_sha256
            or type(getattr(evidence, "returncode", None)) is not int
            or evidence.returncode != 0
            or getattr(evidence, "timed_out", True) is not False
            or getattr(evidence, "output_truncated", True) is not False
            or type(getattr(evidence, "output_bytes", None)) is not int
            or evidence.output_bytes < 0
        ):
            raise CodingTaskTransitionError("execution evidence does not prove a successful run of the current patch.")
        raise CodingTaskTransitionError(
            "completion is disabled: the runner does not apply the reviewed patch before testing."
        )

    def _mutate(self, task_id: str, expected_version: int, expected_state: str,
                new_state: str, updates: dict[str, Any]) -> CodingTask:
        task_id = self._validate_task_id(task_id)
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if not isinstance(expected_state, str) or expected_state not in _STATES:
            raise ValueError("expected_state must be a supported task state.")
        if not isinstance(new_state, str) or new_state not in _STATES:
            raise ValueError("new_state must be a supported task state.")
        if new_state == "completed":
            raise CodingTaskTransitionError("completion must use the evidence-verified completion path.")
        if expected_state != new_state and new_state not in _TRANSITIONS[expected_state]:
            raise CodingTaskTransitionError(
                f"Transition {expected_state!r} -> {new_state!r} is not permitted."
            )
        if not isinstance(updates, dict) or any(not isinstance(key, str) for key in updates):
            raise ValueError("updates must be a mapping with string keys.")
        now = datetime.now(timezone.utc).isoformat()
        # State, version, and timestamps are controlled exclusively here;
        # callers may update only the task payload fields.
        allowed_columns = {"plan_json", "patch", "patch_sha256", "review"}
        if set(updates) - allowed_columns:
            raise ValueError("Unsupported update field.")
        with self._connect() as db:
            row = db.execute("SELECT state, version FROM coding_tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError("Coding task not found.")
            if row["version"] != expected_version or row["state"] != expected_state:
                raise CodingTaskConflict("Task changed concurrently; reload before retrying.")
            fields = dict(updates)
            fields.update({"state": new_state, "updated_at": now, "version": expected_version + 1})
            assignments = ", ".join(f"{name}=?" for name in fields)
            cur = db.execute(
                f"UPDATE coding_tasks SET {assignments} WHERE task_id=? AND version=? AND state=?",
                (*fields.values(), task_id, expected_version, expected_state),
            )
            if cur.rowcount != 1:
                raise CodingTaskConflict("Task changed concurrently; reload before retrying.")
        return self.get(task_id)

    def patch_integrity_ok(self, task_id: str) -> bool:
        try:
            task = self.get(task_id)
        except CodingTaskError:
            # A corrupted persisted record is not an integrity success. Keep
            # this predicate's bool contract while get() remains fail-closed.
            return False
        if task.patch is None or task.patch_sha256 is None:
            return False
        return secrets.compare_digest(hashlib.sha256(task.patch.encode("utf-8")).hexdigest(), task.patch_sha256)

    def delete(self, task_id: str, *, expected_version: int) -> None:
        task_id = self._validate_task_id(task_id)
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        try:
            with self._connect() as db:
                cur = db.execute(
                    "DELETE FROM coding_tasks WHERE task_id=? AND version=?",
                    (task_id, expected_version),
                )
                if cur.rowcount != 1:
                    raise CodingTaskConflict("Task changed or does not exist.")
        except sqlite3.IntegrityError as exc:
            raise CodingTaskTransitionError(
                "approved or completed coding task records cannot be deleted."
            ) from exc
