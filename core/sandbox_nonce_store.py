"""Durable one-time nonce consumption for sandbox evidence verification."""
from __future__ import annotations

from contextlib import closing
import re
import sqlite3

from core.sqlite_file_security import prepare_private_sqlite_path

_NONCE = re.compile(r"^[0-9a-f]{64}$")


class SQLiteSandboxNonceStore:
    """Atomically consume challenge nonces across verifier processes on one host.

    The database is local SQLite storage; it is not a distributed multi-host
    replay store. A multi-host deployment must provide a shared atomic store.
    """

    def __init__(self, database_path: str):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("sandbox_nonce_database_path_invalid")
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS sandbox_evidence_nonces (
                    nonce TEXT PRIMARY KEY,
                    expires_at_unix_ns INTEGER NOT NULL,
                    consumed_at_unix_ns INTEGER NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS sandbox_evidence_nonce_expiry
                ON sandbox_evidence_nonces(expires_at_unix_ns)
            """)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10.0)
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def consume(self, *, nonce: str, expires_at_unix_ns: int, now_unix_ns: int) -> bool:
        if not isinstance(nonce, str) or _NONCE.fullmatch(nonce) is None:
            raise ValueError("sandbox_evidence_nonce_invalid")
        if type(expires_at_unix_ns) is not int or expires_at_unix_ns <= 0:
            raise ValueError("sandbox_evidence_expiry_invalid")
        if type(now_unix_ns) is not int or now_unix_ns <= 0:
            raise ValueError("sandbox_evidence_clock_invalid")
        if now_unix_ns > expires_at_unix_ns:
            return False
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "DELETE FROM sandbox_evidence_nonces WHERE expires_at_unix_ns < ?",
                (now_unix_ns,),
            )
            inserted = db.execute("""
                INSERT OR IGNORE INTO sandbox_evidence_nonces(
                    nonce, expires_at_unix_ns, consumed_at_unix_ns
                ) VALUES(?,?,?)
            """, (nonce, expires_at_unix_ns, now_unix_ns))
            return inserted.rowcount == 1
