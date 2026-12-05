"""Keyed, tamper-evident audit ledger.

The integrity key is supplied by a trusted host key provider and is never stored
in the audit database. This protects the ledger against offline database edits;
it does not protect against compromise of both the application process and its
OS credential store.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import re
import sqlite3
from typing import Callable, Protocol

from core.sqlite_file_security import prepare_private_sqlite_path

_ZERO = "0" * 64
_EVENT = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_KEY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_MAX_EVENT_BYTES = 8192
_EVENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")


class AuditIntegrityError(RuntimeError):
    """The keyed audit chain is missing keys or failed integrity verification."""


class AuditIdempotencyConflict(ValueError):
    """An event ID was reused with a different canonical event payload."""


class AuditIntegrityKeyProvider(Protocol):
    def current_integrity_key(self) -> tuple[str, bytes]: ...
    def get_integrity_key(self, key_id: str) -> bytes: ...


class HMACSQLiteAuditLedger:
    """Append-only HMAC-SHA-256 chain with externally held integrity keys."""

    def __init__(
        self,
        database_path: str,
        *,
        key_provider: AuditIntegrityKeyProvider,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path_required")
        if not callable(getattr(key_provider, "current_integrity_key", None)) or not callable(
            getattr(key_provider, "get_integrity_key", None)
        ):
            raise TypeError("trusted_integrity_key_provider_required")
        if not callable(clock):
            raise TypeError("clock_must_be_callable")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._keys, self._clock = key_provider, clock
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS cryptographic_audit_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    key_id TEXT NOT NULL,
                    event_json TEXT NOT NULL,
                    previous_mac TEXT NOT NULL,
                    event_mac TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            columns = {row["name"] for row in db.execute(
                "PRAGMA table_info(cryptographic_audit_events)"
            ).fetchall()}
            if "event_id" not in columns:
                db.execute("ALTER TABLE cryptographic_audit_events ADD COLUMN event_id TEXT")
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_crypto_audit_event_id "
                "ON cryptographic_audit_events(event_id) WHERE event_id IS NOT NULL"
            )
            db.executescript("""
                CREATE TRIGGER IF NOT EXISTS trg_crypto_audit_no_update
                BEFORE UPDATE ON cryptographic_audit_events
                BEGIN SELECT RAISE(ABORT, 'cryptographic audit events are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_crypto_audit_no_delete
                BEFORE DELETE ON cryptographic_audit_events
                BEGIN SELECT RAISE(ABORT, 'cryptographic audit events are immutable'); END;
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA synchronous=FULL")
            yield db
        finally:
            db.close()

    @staticmethod
    def _canonical(event: dict) -> str:
        if not isinstance(event, dict) or not event:
            raise ValueError("audit_event_must_be_nonempty_object")
        def validate(value):
            if isinstance(value, dict):
                if any(not isinstance(key, str) for key in value):
                    raise ValueError("audit_event_keys_must_be_strings")
                for child in value.values():
                    validate(child)
            elif isinstance(value, list):
                for child in value:
                    validate(child)
            elif value is not None and not isinstance(value, (str, int, float, bool)):
                raise ValueError("audit_event_contains_unsupported_value")
        validate(event)
        try:
            encoded = json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            raise ValueError("audit_event_must_be_canonical_json") from None
        if len(encoded.encode("utf-8")) > _MAX_EVENT_BYTES:
            raise ValueError("audit_event_too_large")
        return encoded

    @staticmethod
    def _mac(key: bytes, sequence: int, key_id: str, previous_mac: str, event_json: str, created_at: str) -> str:
        body = json.dumps(
            [1, sequence, key_id, previous_mac, event_json, created_at],
            separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8")
        return hmac.new(key, b"YUKI-AUDIT-HMAC-SHA256\x00" + body, hashlib.sha256).hexdigest()

    @staticmethod
    def _validate_key(key_id, key):
        if not isinstance(key_id, str) or not _KEY_ID.fullmatch(key_id):
            raise AuditIntegrityError("invalid_audit_key_id")
        if not isinstance(key, bytes) or len(key) < 32:
            raise AuditIntegrityError("invalid_audit_integrity_key")
        return key

    def append(self, event: dict) -> int:
        event_json = self._canonical(event)
        event_id = event.get("event_id")
        if event_id is not None and (
            not isinstance(event_id, str) or not _EVENT_ID.fullmatch(event_id)
        ):
            raise ValueError("invalid_audit_event_id")
        try:
            key_id, key = self._keys.current_integrity_key()
            key = self._validate_key(key_id, key)
        except AuditIntegrityError:
            raise
        except Exception:
            raise AuditIntegrityError("audit_integrity_key_unavailable") from None
        timestamp = self._clock()
        if not isinstance(timestamp, datetime) or timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("audit_clock_must_return_timezone_aware_datetime")
        created_at = timestamp.astimezone(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                rows = db.execute(
                    "SELECT sequence,key_id,event_json,previous_mac,event_mac,created_at "
                    "FROM cryptographic_audit_events ORDER BY sequence"
                ).fetchall()
                # Never extend a ledger whose existing history is already corrupt.
                # The IMMEDIATE transaction keeps this verification and append atomic
                # with respect to concurrent writers.
                valid_history, _, _ = self._verify_rows(rows)
                if not valid_history:
                    raise AuditIntegrityError("existing_audit_chain_failed_verification")
                if event_id is not None:
                    existing = db.execute(
                        "SELECT sequence,event_json FROM cryptographic_audit_events WHERE event_id=?",
                        (event_id,),
                    ).fetchone()
                    if existing is not None:
                        if existing["event_json"] != event_json:
                            raise AuditIdempotencyConflict(
                                "audit_event_id_reused_with_different_payload"
                            )
                        db.execute("COMMIT")
                        return existing["sequence"]
                previous = rows[-1] if rows else None
                previous_mac = previous["event_mac"] if previous else _ZERO
                sequence = (previous["sequence"] + 1) if previous else 1
                event_mac = self._mac(key, sequence, key_id, previous_mac, event_json, created_at)
                db.execute(
                    "INSERT INTO cryptographic_audit_events "
                    "(sequence,key_id,event_json,previous_mac,event_mac,created_at,event_id) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (sequence, key_id, event_json, previous_mac, event_mac, created_at, event_id),
                )
                db.execute("COMMIT")
                return sequence
            except Exception:
                db.execute("ROLLBACK")
                raise

    def head(self) -> tuple[int, str]:
        """Return the latest sequence/MAC for storage in an independent anchor."""
        with self._connect() as db:
            row = db.execute(
                "SELECT sequence,event_mac FROM cryptographic_audit_events "
                "ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
        return (row["sequence"], row["event_mac"]) if row else (0, _ZERO)

    def verify(self, *, expected_head: tuple[int, str] | None = None) -> bool:
        """Verify the chain and, when supplied, compare it with an external head anchor."""
        if expected_head is not None:
            if (
                not isinstance(expected_head, tuple) or len(expected_head) != 2
                or type(expected_head[0]) is not int or expected_head[0] < 0
                or not isinstance(expected_head[1], str)
                or not re.fullmatch(r"[a-f0-9]{64}", expected_head[1])
                or (expected_head[0] == 0 and expected_head[1] != _ZERO)
                or (expected_head[0] > 0 and expected_head[1] == _ZERO)
            ):
                raise ValueError("invalid_external_audit_head")
        with self._connect() as db:
            rows = db.execute(
                "SELECT sequence,key_id,event_json,previous_mac,event_mac,created_at "
                "FROM cryptographic_audit_events ORDER BY sequence"
            ).fetchall()
        valid, sequence, previous_mac = self._verify_rows(rows)
        if not valid:
            return False
        if expected_head is not None:
            return (sequence, previous_mac) == expected_head
        return True

    def _verify_rows(self, rows) -> tuple[bool, int, str]:
        """Verify a caller-supplied snapshot; safe inside an append transaction."""
        previous_mac = _ZERO
        expected_sequence = 1
        for row in rows:
            if row["sequence"] != expected_sequence or row["previous_mac"] != previous_mac:
                return False, expected_sequence - 1, previous_mac
            try:
                key = self._validate_key(
                    row["key_id"], self._keys.get_integrity_key(row["key_id"]),
                )
                event = json.loads(row["event_json"])
                if self._canonical(event) != row["event_json"]:
                    return False, expected_sequence - 1, previous_mac
                expected = self._mac(
                    key, row["sequence"], row["key_id"], row["previous_mac"],
                    row["event_json"], row["created_at"],
                )
            except Exception:
                return False, expected_sequence - 1, previous_mac
            if not hmac.compare_digest(expected, row["event_mac"]):
                return False, expected_sequence - 1, previous_mac
            previous_mac = row["event_mac"]
            expected_sequence += 1
        return True, expected_sequence - 1, previous_mac

    def list_events(self, *, limit: int = 100) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit_must_be_between_1_and_1000")
        with self._connect() as db:
            rows = db.execute(
                "SELECT sequence,event_json,created_at FROM cryptographic_audit_events "
                "ORDER BY sequence DESC LIMIT ?", (limit,),
            ).fetchall()
        return [
            {"sequence": row["sequence"], "event": json.loads(row["event_json"]), "created_at": row["created_at"]}
            for row in rows
        ]
