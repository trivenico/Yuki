"""Durable, owner-scoped event inbox for approval-gated workflow dispatch.

Events are accepted only for server-allow-listed types. Their payload is stored
as bounded JSON but is never interpolated into a workflow definition or action.
Dispatch creates queued workflow runs; WorkflowRunStore remains responsible for
approval enforcement and execution lifecycle.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import secrets
import sqlite3
from pathlib import Path
from typing import Any

from core.sqlite_file_security import prepare_private_sqlite_path
from automation.workflow_store import WorkflowConflict, WorkflowRunStore

ALLOWED_EVENT_TYPES = frozenset({
    "task.created",
    "task.completed",
    "calendar.event.created",
    "email.received",
})
_MAX_PAYLOAD_BYTES = 16 * 1024
_MAX_DEFINITION_BYTES = 32 * 1024


class EventConflict(RuntimeError):
    """An event idempotency key was reused for a different request."""


class EventInboxStore:
    """SQLite inbox with owner-scoped deduplication and recoverable dispatch leases."""

    def __init__(self, database_path: str | Path):
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS event_inbox (
                    event_id TEXT PRIMARY KEY,
                    owner_hash TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    idempotency_hash TEXT NOT NULL,
                    request_digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    workflow_name TEXT NOT NULL,
                    definition_json TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('pending','claimed','dispatched')),
                    claimed_by TEXT,
                    claim_token TEXT,
                    lease_expires_at TEXT,
                    workflow_run_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(owner_hash, event_type, idempotency_hash)
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(event_inbox)")}
            if "claim_token" not in columns:
                db.execute("ALTER TABLE event_inbox ADD COLUMN claim_token TEXT")
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_event_inbox_claim
                ON event_inbox(state, lease_expires_at, created_at)
            """)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def _connection(self):
        db = self._connect()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _hash(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _json(value: Any, limit: int, field: str) -> str:
        # Accept only exact JSON primitives/containers. This prevents custom
        # serialization hooks, key coercion, cycles, non-finite numbers and
        # deeply nested payloads from entering the durable inbox.
        import math
        active: set[int] = set()
        stack: list[tuple[Any, int, bool]] = [(value, 0, False)]
        nodes = 0
        while stack:
            current, depth, exiting = stack.pop()
            if exiting:
                active.remove(id(current))
                continue
            nodes += 1
            if nodes > 1000 or depth > 8:
                raise ValueError(field + " exceeds structural limits.")
            kind = type(current)
            if current is None or kind in (bool, int):
                if kind is int and abs(current) > (2 ** 63 - 1):
                    raise ValueError(field + " contains an out-of-range integer.")
                continue
            if kind is float:
                if not math.isfinite(current):
                    raise ValueError(field + " contains a non-finite number.")
                continue
            if kind is str:
                if len(current) > limit:
                    raise ValueError(field + " exceeds its size limit.")
                try:
                    current.encode("utf-8")
                except UnicodeEncodeError as exc:
                    raise ValueError(field + " contains invalid Unicode.") from exc
                continue
            if kind not in (dict, list):
                raise ValueError(field + " must contain only exact JSON values.")
            child_count = len(current) * 2 if kind is dict else len(current)
            if child_count > 1000 - nodes:
                raise ValueError(field + " exceeds structural limits.")
            identity = id(current)
            if identity in active:
                raise ValueError(field + " contains a circular reference.")
            active.add(identity)
            stack.append((current, depth, True))
            if kind is dict:
                for key, item in current.items():
                    if type(key) is not str:
                        raise ValueError(field + " object keys must be strings.")
                    if len(key) > limit:
                        raise ValueError(field + " exceeds its size limit.")
                    stack.append((key, depth + 1, False))
                    stack.append((item, depth + 1, False))
            else:
                for item in current:
                    stack.append((item, depth + 1, False))
        try:
            encoded = json.dumps(
                value, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(field + " must be JSON-serializable.") from exc
        try:
            encoded_bytes = encoded.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError(field + " contains invalid Unicode.") from exc
        if len(encoded_bytes) > limit:
            raise ValueError(field + " exceeds its size limit.")
        return encoded

    def accept(
        self, *, owner_id: str, event_type: str, idempotency_key: str,
        payload: dict[str, Any], workflow_name: str,
        definition: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200 or "\x00" in owner_id:
            raise ValueError("owner_id must be non-empty bounded text.")
        if not isinstance(event_type, str) or event_type not in ALLOWED_EVENT_TYPES:
            raise ValueError("event_type is not allow-listed.")
        if (not isinstance(idempotency_key, str) or not idempotency_key.strip()
                or len(idempotency_key) > 200 or "\x00" in idempotency_key):
            raise ValueError("idempotency_key must be non-empty bounded text.")
        if not isinstance(payload, dict):
            raise ValueError("payload must be an object.")
        if (not isinstance(workflow_name, str) or not workflow_name.strip()
                or len(workflow_name) > 100 or "\x00" in workflow_name):
            raise ValueError("workflow_name must be non-empty text of at most 100 characters.")

        from automation.workflow_store import WorkflowRunStore
        canonical = WorkflowRunStore._validate_definition(definition)
        payload_json = self._json(payload, _MAX_PAYLOAD_BYTES, "payload")
        definition_json = self._json(canonical, _MAX_DEFINITION_BYTES, "definition")
        digest = self._hash("\n".join((event_type, workflow_name.strip(), payload_json, definition_json)))
        owner_hash = self._hash(owner_id.strip())
        key_hash = self._hash(idempotency_key.strip())
        now = datetime.now(timezone.utc).isoformat()
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""
                SELECT * FROM event_inbox
                WHERE owner_hash=? AND event_type=? AND idempotency_hash=?
            """, (owner_hash, event_type, key_hash)).fetchone()
            if existing:
                if existing["request_digest"] != digest:
                    raise EventConflict("event idempotency key was reused for a different request.")
                result = self._public(existing)
            else:
                event_id = secrets.token_urlsafe(18)
                db.execute("""
                    INSERT INTO event_inbox (
                        event_id,owner_hash,event_type,idempotency_hash,request_digest,
                        payload_json,workflow_name,definition_json,state,created_at,updated_at
                    ) VALUES (?,?,?,?,?,?,?,?, 'pending',?,?)
                """, (event_id, owner_hash, event_type, key_hash, digest, payload_json,
                      workflow_name.strip(), definition_json, now, now))
                result = self._public(db.execute(
                    "SELECT * FROM event_inbox WHERE event_id=?", (event_id,)
                ).fetchone())
            db.commit()
            return result
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _public(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "event_id": row["event_id"], "event_type": row["event_type"],
            "state": row["state"], "workflow_run_id": row["workflow_run_id"],
            "created_at": row["created_at"],
        }

    def dispatch_pending(
        self, workflow_store: WorkflowRunStore, *, worker_id: str,
        limit: int = 25, lease_seconds: int = 60,
        owner_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Create queued runs idempotently, then acknowledge each leased inbox event."""
        if not isinstance(workflow_store, WorkflowRunStore):
            raise TypeError("workflow_store must be a WorkflowRunStore.")
        if (not isinstance(worker_id, str) or not worker_id.strip()
                or len(worker_id) > 200 or "\x00" in worker_id):
            raise ValueError("worker_id must be non-empty bounded text.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        if owner_id is not None and (
            not isinstance(owner_id, str) or not owner_id.strip()
            or len(owner_id) > 200 or "\x00" in owner_id
        ):
            raise ValueError("owner_id must be non-empty bounded text.")
        owner_hash = self._hash(owner_id.strip()) if owner_id is not None else None

        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            if owner_hash is None:
                db.execute("""
                    UPDATE event_inbox SET state='pending',claimed_by=NULL,claim_token=NULL,lease_expires_at=NULL,
                        updated_at=?
                    WHERE state='claimed' AND lease_expires_at < ?
                """, (now, now))
                rows = db.execute("""
                    SELECT * FROM event_inbox WHERE state='pending'
                    ORDER BY created_at,event_id LIMIT ?
                """, (limit,)).fetchall()
            else:
                db.execute("""
                    UPDATE event_inbox SET state='pending',claimed_by=NULL,claim_token=NULL,lease_expires_at=NULL,
                        updated_at=?
                    WHERE state='claimed' AND lease_expires_at < ? AND owner_hash=?
                """, (now, now, owner_hash))
                rows = db.execute("""
                    SELECT * FROM event_inbox WHERE state='pending' AND owner_hash=?
                    ORDER BY created_at,event_id LIMIT ?
                """, (owner_hash, limit)).fetchall()
            claimed = []
            for row in rows:
                claim_token = secrets.token_urlsafe(24)
                updated = db.execute("""
                    UPDATE event_inbox SET state='claimed',claimed_by=?,claim_token=?,lease_expires_at=?,updated_at=?
                    WHERE event_id=? AND state='pending'
                """, (worker_id.strip(), claim_token, expires, now, row["event_id"]))
                if updated.rowcount == 1:
                    claimed_row = dict(row)
                    claimed_row["claim_token"] = claim_token
                    claimed.append(claimed_row)
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

        results = []
        for row in claimed:
            owner_hash = row["owner_hash"]
            stable_key = "event:" + owner_hash + ":" + self._hash(row["event_type"]) + ":" + row["idempotency_hash"]
            try:
                run = workflow_store.create(
                    idempotency_key=stable_key,
                    workflow_name=row["workflow_name"],
                    definition=json.loads(row["definition_json"]),
                    owner_hash=owner_hash,
                )
                ack = self._connect()
                try:
                    ack.execute("BEGIN IMMEDIATE")
                    updated = ack.execute("""
                        UPDATE event_inbox SET state='dispatched',workflow_run_id=?,
                            claimed_by=NULL,claim_token=NULL,lease_expires_at=NULL,updated_at=?
                        WHERE event_id=? AND state='claimed' AND claimed_by=?
                            AND claim_token=? AND lease_expires_at>=?
                    """, (run.run_id, datetime.now(timezone.utc).isoformat(),
                          row["event_id"], worker_id.strip(), row["claim_token"],
                          datetime.now(timezone.utc).isoformat()))
                    ack.commit()
                    state = "dispatched" if updated.rowcount == 1 else "lease_lost"
                finally:
                    ack.close()
                results.append({"event_id": row["event_id"], "state": state, "workflow_run_id": run.run_id})
            except WorkflowConflict:
                raise
            except Exception:
                # Keep the lease; a later worker reclaims it after expiry.
                results.append({"event_id": row["event_id"], "state": "retryable_failure"})
        return results

    def list(self, *, owner_id: str, limit: int = 50) -> tuple[dict[str, Any], ...]:
        if (not isinstance(owner_id, str) or not owner_id.strip()
                or len(owner_id) > 200 or "\x00" in owner_id):
            raise ValueError("owner_id must be non-empty bounded text.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        with self._connection() as db:
            rows = db.execute("""
                SELECT * FROM event_inbox WHERE owner_hash=?
                ORDER BY created_at DESC,event_id DESC LIMIT ?
            """, (self._hash(owner_id.strip()), limit)).fetchall()
            return tuple(self._public(row) for row in rows)

    def get(self, event_id: str, *, owner_id: str) -> dict[str, Any] | None:
        if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 128:
            raise ValueError("event_id must be non-empty bounded text.")
        if (not isinstance(owner_id, str) or not owner_id.strip()
                or len(owner_id) > 200 or "\x00" in owner_id):
            raise ValueError("owner_id must be non-empty bounded text.")
        with self._connection() as db:
            row = db.execute("""
                SELECT * FROM event_inbox WHERE event_id=? AND owner_hash=?
            """, (event_id, self._hash(owner_id.strip()))).fetchone()
            return self._public(row) if row else None
