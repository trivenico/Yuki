"""Durable, tenant-scoped reconciliation queue for failed per-record DEK cleanup.

Only opaque key references are persisted. The host must supply an authenticated,
least-privilege key service whose destroy operation is idempotent.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import re
import sqlite3
from pathlib import Path
from uuid import uuid4

from core.sqlite_file_security import prepare_private_sqlite_path
from automation.task_ownership import TaskOwnerContext


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class KeyCleanupQueueError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class KeyCleanupItem:
    item_id: str
    task_id: str
    key_ref: str
    reason: str
    status: str
    attempts: int
    lease_owner: str | None
    lease_expires_at: str | None


class EncryptedMemoryKeyCleanupQueue:
    """Private SQLite queue with tenant isolation, leases, and immutable attempts."""

    def __init__(self, database_path: str | Path, *, owner: TaskOwnerContext, authorize):
        if type(owner) is not TaskOwnerContext or not callable(authorize):
            raise TypeError("trusted owner and authorization callback are required")
        self.owner = owner
        self.authorize = authorize
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS memory_key_cleanup_items (
                    item_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    key_ref TEXT NOT NULL,
                    key_ref_digest TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending','leased','completed')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at TEXT NOT NULL,
                    lease_owner TEXT,
                    lease_expires_at TEXT,
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    UNIQUE(tenant_id, owner_principal_id, key_ref_digest)
                );
                CREATE INDEX IF NOT EXISTS idx_memory_key_cleanup_ready
                ON memory_key_cleanup_items(tenant_id,owner_principal_id,status,next_attempt_at);
                CREATE TRIGGER IF NOT EXISTS memory_cleanup_item_identity_immutable
                BEFORE UPDATE OF item_id,tenant_id,owner_principal_id,task_id,key_ref,
                                 key_ref_digest,reason,created_at
                ON memory_key_cleanup_items BEGIN
                    SELECT RAISE(ABORT,'cleanup item identity is immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS memory_cleanup_items_no_delete
                BEFORE DELETE ON memory_key_cleanup_items BEGIN
                    SELECT RAISE(ABORT,'cleanup items are retained for audit');
                END;
                CREATE TABLE IF NOT EXISTS memory_key_cleanup_attempts (
                    attempt_id TEXT PRIMARY KEY,
                    item_id TEXT NOT NULL REFERENCES memory_key_cleanup_items(item_id),
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    worker_id TEXT NOT NULL,
                    outcome TEXT NOT NULL CHECK(outcome IN ('claimed','failed','completed','lease_expired')),
                    detail_code TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS memory_cleanup_attempts_no_update
                BEFORE UPDATE ON memory_key_cleanup_attempts BEGIN
                    SELECT RAISE(ABORT,'cleanup attempts are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS memory_cleanup_attempts_no_delete
                BEFORE DELETE ON memory_key_cleanup_attempts BEGIN
                    SELECT RAISE(ABORT,'cleanup attempts are immutable');
                END;
            """)

    def _connect(self):
        db=sqlite3.connect(self.database_path,timeout=10.0)
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    from contextlib import contextmanager
    @contextmanager
    def _connection(self):
        db=self._connect()
        try:
            with db:
                yield db
        finally:
            db.close()

    def _allowed(self, actor_id: str, action: str, resource: str) -> bool:
        try:
            return isinstance(actor_id,str) and bool(actor_id.strip()) and self.authorize(actor_id,action,resource) is True
        except Exception:
            return False

    @staticmethod
    def _validate(value: object, field: str) -> str:
        if not isinstance(value,str) or not _ID.fullmatch(value):
            raise KeyCleanupQueueError(f"{field} is invalid")
        return value

    def enqueue(self, *, actor_id: str, task_id: str, key_ref: str, reason: str) -> KeyCleanupItem:
        task_id=self._validate(task_id,"task_id")
        if not isinstance(key_ref,str) or not key_ref.strip() or len(key_ref)>512:
            raise KeyCleanupQueueError("key reference is invalid")
        if not isinstance(reason,str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}",reason):
            raise KeyCleanupQueueError("reason code is invalid")
        if not self._allowed(actor_id,"memory:key_cleanup:enqueue",task_id):
            raise PermissionError("key cleanup enqueue is not authorized")
        digest=hashlib.sha256(key_ref.encode()).hexdigest()
        now=datetime.now(timezone.utc).isoformat()
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("""SELECT * FROM memory_key_cleanup_items
                WHERE tenant_id=? AND owner_principal_id=? AND key_ref_digest=?""",
                (self.owner.tenant_id,self.owner.owner_principal_id,digest)).fetchone()
            if row is not None:
                if row["task_id"]!=task_id:
                    raise KeyCleanupQueueError("key reference is already bound to another task")
                return self._item(row)
            item_id=uuid4().hex
            db.execute("""INSERT INTO memory_key_cleanup_items
                (item_id,tenant_id,owner_principal_id,task_id,key_ref,key_ref_digest,reason,
                 status,attempts,next_attempt_at,created_at)
                VALUES(?,?,?,?,?,?,?,'pending',0,?,?)""",
                (item_id,self.owner.tenant_id,self.owner.owner_principal_id,task_id,key_ref,digest,reason,now,now))
            return self._item(db.execute("SELECT * FROM memory_key_cleanup_items WHERE item_id=?",(item_id,)).fetchone())

    @staticmethod
    def _item(row) -> KeyCleanupItem:
        return KeyCleanupItem(row["item_id"],row["task_id"],row["key_ref"],row["reason"],
                              row["status"],row["attempts"],row["lease_owner"],row["lease_expires_at"])

    def enqueue_incident(self, *, actor_id: str, error, reason: str) -> KeyCleanupItem:
        """Durably enqueue a typed memory-store cleanup exception."""
        from automation.encrypted_tenant_agent_memory import EncryptedMemoryCleanupRequired
        if type(error) is not EncryptedMemoryCleanupRequired or not error.task_id:
            raise KeyCleanupQueueError("a task-bound cleanup incident is required")
        return self.enqueue(actor_id=actor_id,task_id=error.task_id,
                            key_ref=error.key_ref,reason=reason)

    def claim(self, *, actor_id: str, worker_id: str, lease_seconds: int=60) -> KeyCleanupItem | None:
        worker_id=self._validate(worker_id,"worker_id")
        if type(lease_seconds) is not int or not 5<=lease_seconds<=600:
            raise KeyCleanupQueueError("lease_seconds must be 5..600")
        if not self._allowed(actor_id,"memory:key_cleanup:claim","*"):
            raise PermissionError("key cleanup claim is not authorized")
        now=datetime.now(timezone.utc)
        now_s=now.isoformat()
        expiry=(now+timedelta(seconds=lease_seconds)).isoformat()
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("""SELECT * FROM memory_key_cleanup_items
                WHERE tenant_id=? AND owner_principal_id=? AND
                ((status='pending' AND next_attempt_at<=?) OR
                 (status='leased' AND lease_expires_at<=?))
                ORDER BY created_at,item_id LIMIT 1""",
                (self.owner.tenant_id,self.owner.owner_principal_id,now_s,now_s)).fetchone()
            if row is None:
                return None
            if row["status"]=="leased":
                self._attempt(db,row["item_id"],worker_id,"lease_expired","lease_expired",now_s)
            changed=db.execute("""UPDATE memory_key_cleanup_items SET status='leased',
                lease_owner=?,lease_expires_at=?,attempts=attempts+1
                WHERE item_id=? AND tenant_id=? AND owner_principal_id=?""",
                (worker_id,expiry,row["item_id"],self.owner.tenant_id,self.owner.owner_principal_id)).rowcount
            if changed!=1:
                raise KeyCleanupQueueError("cleanup claim compare-and-set failed")
            self._attempt(db,row["item_id"],worker_id,"claimed","claimed",now_s)
            return self._item(db.execute("SELECT * FROM memory_key_cleanup_items WHERE item_id=?",(row["item_id"],)).fetchone())

    def _attempt(self,db,item_id,worker_id,outcome,detail_code,now):
        db.execute("""INSERT INTO memory_key_cleanup_attempts
            (attempt_id,item_id,tenant_id,owner_principal_id,worker_id,outcome,detail_code,created_at)
            VALUES(?,?,?,?,?,?,?,?)""",
            (uuid4().hex,item_id,self.owner.tenant_id,self.owner.owner_principal_id,worker_id,outcome,detail_code,now))

    def complete(self, *, actor_id: str, item_id: str, worker_id: str) -> None:
        item_id=self._validate(item_id,"item_id")
        worker_id=self._validate(worker_id,"worker_id")
        if not self._allowed(actor_id,"memory:key_cleanup:complete",item_id):
            raise PermissionError("key cleanup completion is not authorized")
        now=datetime.now(timezone.utc).isoformat()
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            changed=db.execute("""UPDATE memory_key_cleanup_items SET status='completed',
                completed_at=?,lease_owner=NULL,lease_expires_at=NULL
                WHERE item_id=? AND tenant_id=? AND owner_principal_id=?
                AND status='leased' AND lease_owner=? AND lease_expires_at>?""",
                (now,item_id,self.owner.tenant_id,self.owner.owner_principal_id,worker_id,now)).rowcount
            if changed!=1:
                raise KeyCleanupQueueError("cleanup lease lost before completion")
            self._attempt(db,item_id,worker_id,"completed","revoked",now)

    def fail(self, *, actor_id: str, item_id: str, worker_id: str, detail_code: str) -> None:
        item_id=self._validate(item_id,"item_id")
        worker_id=self._validate(worker_id,"worker_id")
        if not isinstance(detail_code,str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}",detail_code):
            raise KeyCleanupQueueError("detail_code is invalid")
        if not self._allowed(actor_id,"memory:key_cleanup:complete",item_id):
            raise PermissionError("key cleanup failure recording is not authorized")
        now=datetime.now(timezone.utc)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("""SELECT attempts FROM memory_key_cleanup_items
                WHERE item_id=? AND tenant_id=? AND owner_principal_id=?
                AND status='leased' AND lease_owner=? AND lease_expires_at>?""",
                (item_id,self.owner.tenant_id,self.owner.owner_principal_id,worker_id,now.isoformat())).fetchone()
            if row is None:
                raise KeyCleanupQueueError("cleanup lease lost before failure recording")
            delay=min(3600,2 ** min(row["attempts"],11))
            next_at=(now+timedelta(seconds=delay)).isoformat()
            db.execute("""UPDATE memory_key_cleanup_items SET status='pending',
                next_attempt_at=?,lease_owner=NULL,lease_expires_at=NULL WHERE item_id=?""",
                (next_at,item_id))
            self._attempt(db,item_id,worker_id,"failed",detail_code,now.isoformat())

    def list_items(self, *, actor_id: str, limit: int=100) -> tuple[KeyCleanupItem,...]:
        if type(limit) is not int or not 1<=limit<=500:
            raise KeyCleanupQueueError("limit must be 1..500")
        if not self._allowed(actor_id,"memory:key_cleanup:read","*"):
            raise PermissionError("key cleanup read is not authorized")
        with self._connection() as db:
            rows=db.execute("""SELECT * FROM memory_key_cleanup_items
                WHERE tenant_id=? AND owner_principal_id=?
                ORDER BY created_at DESC LIMIT ?""",
                (self.owner.tenant_id,self.owner.owner_principal_id,limit)).fetchall()
            return tuple(self._item(row) for row in rows)


def build_cleanup_incident_handler(*, queue: EncryptedMemoryKeyCleanupQueue, actor_id: str):
    """Bind a queue and trusted service identity to memory-store cleanup failures."""
    if type(queue) is not EncryptedMemoryKeyCleanupQueue:
        raise TypeError("exact encrypted-memory cleanup queue is required")
    if not isinstance(actor_id, str) or not actor_id.strip():
        raise ValueError("trusted cleanup actor_id is required")

    def handle(error):
        return queue.enqueue_incident(
            actor_id=actor_id, error=error, reason="memory_write_cleanup_failed"
        )

    handle.owner_context = queue.owner
    handle.queue = queue
    return handle


class EncryptedMemoryKeyCleanupWorker:
    """Single-step worker; destroy is idempotent and only opaque refs leave queue."""

    def __init__(self, *, queue: EncryptedMemoryKeyCleanupQueue, key_service,
                 actor_id: str, worker_id: str):
        if type(queue) is not EncryptedMemoryKeyCleanupQueue:
            raise TypeError("exact cleanup queue is required")
        if not callable(getattr(key_service,"destroy",None)):
            raise TypeError("key service destroy operation is required")
        self.queue=queue
        self.key_service=key_service
        self.actor_id=actor_id
        self.worker_id=worker_id

    def run_once(self) -> bool:
        item=self.queue.claim(actor_id=self.actor_id,worker_id=self.worker_id)
        if item is None:
            return False
        try:
            self.key_service.destroy(key_ref=item.key_ref)
        except Exception:
            # Persist a bounded code, never provider exception text or secrets.
            self.queue.fail(actor_id=self.actor_id,item_id=item.item_id,
                            worker_id=self.worker_id,detail_code="vault_destroy_failed")
            return True
        self.queue.complete(actor_id=self.actor_id,item_id=item.item_id,worker_id=self.worker_id)
        return True
