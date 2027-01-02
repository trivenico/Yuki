"""Durable HMAC-authenticated, single-use evidence receipts.

The signing key ring is supplied by trusted host composition (for example,
from an OS secret store or deployment secret manager); this module never
creates, persists, or exports signing keys. Issuance is a privileged host
operation. Workers receive only opaque receipt references.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Mapping

from core.sqlite_file_security import prepare_private_sqlite_path


class ReceiptConfigurationError(ValueError):
    """The receipt store has unsafe or incomplete trusted configuration."""


class StageEvidenceReceiptStore:
    """Issue and atomically consume stage receipts with key rotation support.

    All configured keys remain available for verification during rotation;
    only the active key ID signs new receipts. Key bytes must be supplied by
    the trusted host and be at least 256 bits. The SQLite database stores
    signed evidence and consumption state, never signing keys.
    """

    def __init__(
        self,
        database_path: str | Path,
        *,
        keys: Mapping[str, bytes],
        active_key_id: str,
        issuer: str,
        audience: str,
        clock=None,
    ) -> None:
        if not isinstance(keys, Mapping) or not keys:
            raise ReceiptConfigurationError("receipt_key_ring_required")
        normalized: dict[str, bytes] = {}
        for key_id, key in keys.items():
            if (not isinstance(key_id, str) or not key_id or len(key_id) > 80
                    or not isinstance(key, bytes) or len(key) < 32):
                raise ReceiptConfigurationError("receipt_key_invalid")
            normalized[key_id] = key
        if active_key_id not in normalized:
            raise ReceiptConfigurationError("active_receipt_key_missing")
        if not isinstance(issuer, str) or not issuer.strip() or len(issuer) > 200:
            raise ReceiptConfigurationError("receipt_issuer_invalid")
        if not isinstance(audience, str) or not audience.strip() or len(audience) > 200:
            raise ReceiptConfigurationError("receipt_audience_invalid")
        if clock is not None and not callable(clock):
            raise ReceiptConfigurationError("receipt_clock_invalid")

        self._keys = normalized
        self._active_key_id = active_key_id
        self._issuer = issuer.strip()
        self._audience = audience.strip()
        self._clock = clock or time.time
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                """CREATE TABLE IF NOT EXISTS stage_evidence_receipts (
                    evidence_ref TEXT PRIMARY KEY,
                    key_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    signature_hex TEXT NOT NULL,
                    issued_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    consumed_at INTEGER
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_stage_receipts_expiry "
                "ON stage_evidence_receipts(expires_at, consumed_at)"
            )

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=10000")
            yield db
        finally:
            db.close()

    @staticmethod
    def _canonical(value: dict) -> str:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
            allow_nan=False,
        )

    @staticmethod
    def _validate_claims(claims: dict) -> dict:
        if not isinstance(claims, dict) or not claims or len(claims) > 32:
            raise ReceiptConfigurationError("receipt_claims_invalid")
        try:
            encoded = StageEvidenceReceiptStore._canonical(claims)
        except (TypeError, ValueError, RecursionError) as exc:
            raise ReceiptConfigurationError("receipt_claims_invalid") from exc
        if len(encoded.encode("utf-8")) > 8192:
            raise ReceiptConfigurationError("receipt_claims_too_large")
        try:
            return json.loads(encoded)
        except (ValueError, RecursionError) as exc:
            raise ReceiptConfigurationError("receipt_claims_invalid") from exc

    def _signature(self, key: bytes, payload_json: str) -> str:
        return hmac.new(key, payload_json.encode("utf-8"), hashlib.sha256).hexdigest()

    def issue(self, claims: dict, *, ttl_seconds: int = 300) -> str:
        """Issue a receipt from a trusted adapter after its effect is confirmed.

        This method must only be exposed to trusted host adapters. It does not
        itself perform or attest to the external side effect represented by the
        claims.
        """
        normalized_claims = self._validate_claims(claims)
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 3600:
            raise ReceiptConfigurationError("receipt_ttl_invalid")
        now = int(self._clock())
        evidence_ref = secrets.token_urlsafe(32)
        payload = {
            "issuer": self._issuer,
            "audience": self._audience,
            "issued_at": now,
            "expires_at": now + ttl_seconds,
            "evidence_ref": evidence_ref,
            "claims": normalized_claims,
        }
        payload_json = self._canonical(payload)
        signature = self._signature(self._keys[self._active_key_id], payload_json)
        with self._connect() as db:
            db.execute(
                """INSERT INTO stage_evidence_receipts
                   (evidence_ref, key_id, payload_json, signature_hex,
                    issued_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (evidence_ref, self._active_key_id, payload_json, signature, now, now + ttl_seconds),
            )
        return evidence_ref

    def verify_and_consume(self, evidence_ref: str, claims: dict) -> bool:
        """Authenticate exact issuer/audience/claims and consume once atomically."""
        if (not isinstance(evidence_ref, str) or not evidence_ref
                or len(evidence_ref) > 500):
            return False
        try:
            expected_claims = self._validate_claims(claims)
        except ReceiptConfigurationError:
            return False

        with self._connect() as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT * FROM stage_evidence_receipts WHERE evidence_ref=?",
                    (evidence_ref,),
                ).fetchone()
                if row is None or row["consumed_at"] is not None:
                    db.rollback()
                    return False
                key = self._keys.get(row["key_id"])
                if key is None:
                    db.rollback()
                    return False
                try:
                    payload = json.loads(row["payload_json"])
                    canonical = self._canonical(payload)
                    now = int(self._clock())
                    valid = (
                        isinstance(payload, dict)
                        and canonical == row["payload_json"]
                        and payload.get("issuer") == self._issuer
                        and payload.get("audience") == self._audience
                        and payload.get("evidence_ref") == evidence_ref
                        and payload.get("claims") == expected_claims
                        and type(payload.get("issued_at")) is int
                        and type(payload.get("expires_at")) is int
                        and payload["issued_at"] <= now
                        and payload["expires_at"] > now
                        and payload["expires_at"] - payload["issued_at"] <= 3600
                        and row["issued_at"] == payload["issued_at"]
                        and row["expires_at"] == payload["expires_at"]
                        and hmac.compare_digest(
                            row["signature_hex"], self._signature(key, canonical)
                        )
                    )
                except (TypeError, ValueError, KeyError, json.JSONDecodeError, RecursionError):
                    valid = False
                if not valid:
                    db.rollback()
                    return False
                consumed = db.execute(
                    """UPDATE stage_evidence_receipts SET consumed_at=?
                       WHERE evidence_ref=? AND consumed_at IS NULL""",
                    (now, evidence_ref),
                )
                if consumed.rowcount != 1:
                    db.rollback()
                    return False
                db.commit()
                return True
            except Exception:
                db.rollback()
                raise
