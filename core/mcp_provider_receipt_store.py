"""Protected durable storage and replay registry for signed MCP receipts."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import sqlite3

from core.sqlite_file_security import prepare_private_sqlite_path


class MCPProviderReceiptConflict(RuntimeError):
    """A receipt identity was reused with different evidence or scope."""


class SQLiteMCPProviderReceiptStore:
    """Persist opaque signed receipts and atomically claim provider receipt IDs.

    Database permissions are owner-only on POSIX. Production deployments should
    also use encrypted storage/volume protection and restrictive backups.
    """
    def __init__(self, database_path: str):
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS mcp_provider_receipts (
                owner_id TEXT NOT NULL, provider_id TEXT NOT NULL, account_id TEXT NOT NULL,
                execution_id TEXT NOT NULL, call_id TEXT NOT NULL, receipt TEXT NOT NULL,
                receipt_sha256 TEXT NOT NULL, stored_at TEXT NOT NULL,
                PRIMARY KEY(owner_id, execution_id, call_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS mcp_provider_receipt_replays (
                provider_id TEXT NOT NULL, account_id TEXT NOT NULL, receipt_id TEXT NOT NULL,
                execution_id TEXT, call_id TEXT, claimed_at TEXT NOT NULL,
                PRIMARY KEY(provider_id, account_id, receipt_id))""")
            replay_columns = {row[1] for row in db.execute("PRAGMA table_info(mcp_provider_receipt_replays)")}
            if "execution_id" not in replay_columns:
                db.execute("ALTER TABLE mcp_provider_receipt_replays ADD COLUMN execution_id TEXT")
            if "call_id" not in replay_columns:
                db.execute("ALTER TABLE mcp_provider_receipt_replays ADD COLUMN call_id TEXT")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        try:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA foreign_keys=ON")
            yield db
        finally:
            db.close()

    @staticmethod
    def _validate_text(value, field):
        if not isinstance(value, str) or not value.strip() or len(value) > 256:
            raise ValueError(field + "_invalid")

    def store(self, *, owner_id: str, provider_id: str, account_id: str,
              receipt: str, execution_id: str, call_id: str) -> str:
        for value, field in ((owner_id,"owner_id"),(provider_id,"provider_id"),
                             (account_id,"account_id"),(execution_id,"execution_id"),
                             (call_id,"call_id")):
            self._validate_text(value, field)
        if not isinstance(receipt, str) or not receipt.strip() or len(receipt.encode("utf-8")) > 16384:
            raise ValueError("provider_receipt_invalid")
        digest = hashlib.sha256(receipt.encode("utf-8")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT provider_id,account_id,receipt_sha256 FROM mcp_provider_receipts
                WHERE owner_id=? AND execution_id=? AND call_id=?""",
                (owner_id,execution_id,call_id)).fetchone()
            if row is not None and (row[0] != provider_id or row[1] != account_id or row[2] != digest):
                db.rollback()
                raise MCPProviderReceiptConflict("provider_receipt_identity_conflict")
            db.execute("""INSERT OR IGNORE INTO mcp_provider_receipts
                (owner_id,provider_id,account_id,execution_id,call_id,receipt,receipt_sha256,stored_at)
                VALUES (?,?,?,?,?,?,?,?)""",
                (owner_id,provider_id,account_id,execution_id,call_id,receipt,digest,datetime.now(timezone.utc).isoformat()))
            db.commit()
        return digest

    def get(self, *, owner_id: str, provider_id: str, account_id: str,
            execution_id: str, call_id: str) -> str | None:
        for value, field in ((owner_id,"owner_id"),(provider_id,"provider_id"),
                             (account_id,"account_id"),(execution_id,"execution_id"),
                             (call_id,"call_id")):
            self._validate_text(value, field)
        with self._connect() as db:
            row = db.execute("""SELECT receipt,receipt_sha256 FROM mcp_provider_receipts
                WHERE owner_id=? AND provider_id=? AND account_id=? AND execution_id=? AND call_id=?""",
                (owner_id,provider_id,account_id,execution_id,call_id)).fetchone()
        if row is None:
            return None
        if hashlib.sha256(row[0].encode("utf-8")).hexdigest() != row[1]:
            raise RuntimeError("provider_receipt_store_integrity_failure")
        return row[0]

    def get_for_execution(self, *, owner_id: str, execution_id: str, call_id: str) -> str | None:
        for value, field in ((owner_id,"owner_id"),(execution_id,"execution_id"),(call_id,"call_id")):
            self._validate_text(value, field)
        with self._connect() as db:
            rows = db.execute("""SELECT receipt,receipt_sha256 FROM mcp_provider_receipts
                WHERE owner_id=? AND execution_id=? AND call_id=?""",
                (owner_id,execution_id,call_id)).fetchall()
        if not rows:
            return None
        if len(rows) != 1:
            raise MCPProviderReceiptConflict("provider_receipt_execution_not_unique")
        receipt, digest = rows[0]
        if hashlib.sha256(receipt.encode("utf-8")).hexdigest() != digest:
            raise RuntimeError("provider_receipt_store_integrity_failure")
        return receipt
    def claim_replay(self, provider_id: str, account_id: str, receipt_id: str,
                     execution_id: str, call_id: str) -> bool:
        for value, field in ((provider_id,"provider_id"),(account_id,"account_id"),
                             (receipt_id,"receipt_id"),(execution_id,"execution_id"),
                             (call_id,"call_id")):
            self._validate_text(value, field)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT execution_id,call_id FROM mcp_provider_receipt_replays
                WHERE provider_id=? AND account_id=? AND receipt_id=?""",
                (provider_id,account_id,receipt_id)).fetchone()
            if row is not None:
                db.commit()
                return row == (execution_id, call_id)
            db.execute("""INSERT INTO mcp_provider_receipt_replays
                (provider_id,account_id,receipt_id,execution_id,call_id,claimed_at)
                VALUES (?,?,?,?,?,?)""",
                (provider_id,account_id,receipt_id,execution_id,call_id,
                 datetime.now(timezone.utc).isoformat()))
            db.commit()
            return True