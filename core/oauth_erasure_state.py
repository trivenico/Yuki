"""Shared, non-secret tombstone primitives for local OAuth erasure stores."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import sqlite3


class OAuthOwnerErasureError(PermissionError):
    """OAuth writes are fenced because this owner is being or has been erased."""


def owner_key(owner_id: str) -> str:
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
        raise ValueError("invalid_owner_id")
    return hashlib.sha256(owner_id.encode("utf-8")).hexdigest()


def request_key(request_id: str) -> str:
    if (not isinstance(request_id, str) or not request_id.strip()
            or len(request_id) > 100
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in request_id)):
        raise ValueError("invalid_erasure_request_id")
    return hashlib.sha256(request_id.strip().encode("utf-8")).hexdigest()


def ensure_owner_erasure_schema(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS oauth_owner_erasure_tombstones (
            owner_key TEXT PRIMARY KEY,
            request_key TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('in_progress','completed')),
            started_at TEXT NOT NULL,
            completed_at TEXT
        )
    """)
    columns = db.execute("PRAGMA table_info(oauth_owner_erasure_tombstones)").fetchall()
    expected = {"owner_key", "request_key", "status", "started_at", "completed_at"}
    if {row[1] for row in columns} != expected:
        raise RuntimeError("oauth_owner_erasure_schema_invalid")
    definitions = {row[1]: (row[2].upper(), row[3], row[5]) for row in columns}
    if (definitions.get("owner_key") != ("TEXT", 0, 1)
            or any(definitions.get(name) != ("TEXT", 1, 0)
                   for name in ("request_key", "status", "started_at"))
            or definitions.get("completed_at") != ("TEXT", 0, 0)):
        raise RuntimeError("oauth_owner_erasure_schema_invalid")


def owner_erasure_state(db: sqlite3.Connection, owner_id: str):
    row = db.execute(
        "SELECT request_key,status FROM oauth_owner_erasure_tombstones WHERE owner_key=?",
        (owner_key(owner_id),),
    ).fetchone()
    return None if row is None else (row[0], row[1])


def assert_owner_not_erasing(db: sqlite3.Connection, owner_id: str) -> None:
    try:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='oauth_owner_erasure_tombstones'"
        ).fetchone()
        if exists is None:
            raise OAuthOwnerErasureError("oauth_erasure_tombstone_unavailable")
        state = owner_erasure_state(db, owner_id)
    except sqlite3.Error as exc:
        raise OAuthOwnerErasureError("oauth_erasure_tombstone_unavailable") from exc
    if state is not None:
        raise OAuthOwnerErasureError("oauth_owner_erasure_in_progress_or_complete")


def begin_owner_erasure(db: sqlite3.Connection, owner_id: str, request_id: str) -> bool:
    key = owner_key(owner_id)
    request = request_key(request_id)
    existing = owner_erasure_state(db, owner_id)
    if existing is not None:
        if existing[0] != request:
            raise OAuthOwnerErasureError("oauth_owner_already_erasing")
        return False
    db.execute(
        """INSERT INTO oauth_owner_erasure_tombstones
           (owner_key,request_key,status,started_at,completed_at)
           VALUES (?,?,'in_progress',?,NULL)""",
        (key, request, datetime.now(timezone.utc).isoformat()),
    )
    return True


def complete_owner_erasure(db: sqlite3.Connection, owner_id: str, request_id: str) -> None:
    key = owner_key(owner_id)
    request = request_key(request_id)
    existing = owner_erasure_state(db, owner_id)
    if existing is None or existing[0] != request:
        raise OAuthOwnerErasureError("oauth_erasure_request_mismatch")
    db.execute(
        """UPDATE oauth_owner_erasure_tombstones
           SET status='completed',completed_at=COALESCE(completed_at,?)
           WHERE owner_key=? AND request_key=?""",
        (datetime.now(timezone.utc).isoformat(), key, request),
    )
