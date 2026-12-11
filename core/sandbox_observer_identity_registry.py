"""Durable certificate-to-sandbox authorization registry for observer ingress.

Provisioning and revocation are operator/control-plane operations. The registry
stores certificate fingerprints, not private keys or certificate material.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import re
import sqlite3
from pathlib import Path

from core.sandbox_docker_evidence_transport import (
    AuthorizedObserverAttempt,
    ObserverIdentityRegistry,
)
from core.sqlite_file_security import prepare_private_sqlite_path

_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_SPIFFE = re.compile(r"^spiffe://[A-Za-z0-9._-]{1,128}/yuki/observer/[A-Za-z0-9_.:-]{1,128}$")
_OWNER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,199}$")
_ATTEMPT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class ObserverCertificateRecord:
    certificate_sha256: str
    spiffe_id: str
    owner_id: str
    attempt_id: str
    signing_key_id: str
    enabled: bool
    created_at: str
    revoked_at: str | None


class SQLiteObserverIdentityRegistry(ObserverIdentityRegistry):
    """Private durable allowlist with atomic upsert and immediate revocation."""

    def __init__(self, database_path: str | Path):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("observer_identity_database_path_required")
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS observer_certificate_identities (
                    certificate_sha256 TEXT PRIMARY KEY,
                    spiffe_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    attempt_id TEXT NOT NULL,
                    signing_key_id TEXT NOT NULL,
                    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
                    created_at TEXT NOT NULL,
                    revoked_at TEXT
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_observer_identity_scope
                ON observer_certificate_identities(owner_id, attempt_id, enabled)
            """)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @staticmethod
    def _validate(
        certificate_sha256: str, spiffe_id: str, owner_id: str,
        attempt_id: str, signing_key_id: str,
    ) -> None:
        if type(certificate_sha256) is not str or not _SHA256.fullmatch(certificate_sha256):
            raise ValueError("observer_certificate_fingerprint_invalid")
        if type(spiffe_id) is not str or not _SPIFFE.fullmatch(spiffe_id):
            raise ValueError("observer_spiffe_identity_invalid")
        if type(owner_id) is not str or not _OWNER.fullmatch(owner_id):
            raise ValueError("observer_owner_identity_invalid")
        if type(attempt_id) is not str or not _ATTEMPT.fullmatch(attempt_id):
            raise ValueError("observer_attempt_identity_invalid")
        if type(signing_key_id) is not str or not _KEY.fullmatch(signing_key_id):
            raise ValueError("observer_signing_key_identity_invalid")

    def provision(
        self, *, certificate_sha256: str, spiffe_id: str, owner_id: str,
        attempt_id: str, signing_key_id: str,
    ) -> ObserverCertificateRecord:
        self._validate(certificate_sha256, spiffe_id, owner_id, attempt_id, signing_key_id)
        now = _now()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                existing = db.execute(
                    "SELECT * FROM observer_certificate_identities WHERE certificate_sha256=?",
                    (certificate_sha256,),
                ).fetchone()
                if existing is not None:
                    exact = (
                        existing["spiffe_id"], existing["owner_id"],
                        existing["attempt_id"], existing["signing_key_id"],
                    ) == (spiffe_id, owner_id, attempt_id, signing_key_id)
                    if not exact or existing["revoked_at"] is not None:
                        raise ValueError("observer_certificate_fingerprint_conflict")
                    db.execute(
                        "UPDATE observer_certificate_identities SET enabled=1 WHERE certificate_sha256=?",
                        (certificate_sha256,),
                    )
                else:
                    db.execute("""
                        INSERT INTO observer_certificate_identities
                        (certificate_sha256,spiffe_id,owner_id,attempt_id,signing_key_id,
                         enabled,created_at,revoked_at)
                        VALUES (?,?,?,?,?,1,?,NULL)
                    """, (certificate_sha256, spiffe_id, owner_id, attempt_id, signing_key_id, now))
                row = db.execute(
                    "SELECT * FROM observer_certificate_identities WHERE certificate_sha256=?",
                    (certificate_sha256,),
                ).fetchone()
                db.commit()
            except Exception:
                db.rollback()
                raise
        return self._record(row)

    def revoke(self, *, certificate_sha256: str) -> bool:
        if type(certificate_sha256) is not str or not _SHA256.fullmatch(certificate_sha256):
            raise ValueError("observer_certificate_fingerprint_invalid")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute("""
                UPDATE observer_certificate_identities
                SET enabled=0, revoked_at=COALESCE(revoked_at, ?)
                WHERE certificate_sha256=? AND enabled=1
            """, (_now(), certificate_sha256))
            changed = cursor.rowcount == 1
            db.commit()
        return changed

    def authorize(self, *, certificate_sha256: str, spiffe_id: str) -> AuthorizedObserverAttempt:
        if (type(certificate_sha256) is not str or not _SHA256.fullmatch(certificate_sha256)
                or type(spiffe_id) is not str or not _SPIFFE.fullmatch(spiffe_id)):
            raise PermissionError("observer_peer_not_authorized")
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT owner_id,attempt_id,signing_key_id
                FROM observer_certificate_identities
                WHERE certificate_sha256=? AND spiffe_id=? AND enabled=1 AND revoked_at IS NULL
            """, (certificate_sha256, spiffe_id)).fetchone()
        if row is None:
            raise PermissionError("observer_peer_not_authorized")
        return AuthorizedObserverAttempt(
            owner_id=row["owner_id"], attempt_id=row["attempt_id"],
            signing_key_id=row["signing_key_id"],
        )

    @staticmethod
    def _record(row: sqlite3.Row) -> ObserverCertificateRecord:
        return ObserverCertificateRecord(
            certificate_sha256=row["certificate_sha256"], spiffe_id=row["spiffe_id"],
            owner_id=row["owner_id"], attempt_id=row["attempt_id"],
            signing_key_id=row["signing_key_id"], enabled=bool(row["enabled"]),
            created_at=row["created_at"], revoked_at=row["revoked_at"],
        )
