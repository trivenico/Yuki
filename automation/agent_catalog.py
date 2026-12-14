"""Versioned, immutable specialist-agent manifest catalog.

Catalog approval is metadata governance only. It never installs handlers,
grants permissions, enables an agent, or changes coordinator routing.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from typing import Any

from automation.workflow_engine import WorkflowEngine
from core.agent_results import validate_agent_result
from core.sqlite_file_security import prepare_private_sqlite_path

_AGENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
_PERMISSION = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,99}$")
_VERSION = re.compile(r"^(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})$")
_STATES = frozenset({"pending", "approved", "revoked"})
_MAX_MANIFEST_BYTES = 8_000


def _reject_json_constant(_value: str):
    raise ValueError("manifest_json_non_finite")


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("manifest_json_duplicate_key")
        result[key] = value
    return result


def _utc_timestamp(now: datetime | None) -> str:
    value = datetime.now(timezone.utc) if now is None else now
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp_must_be_timezone_aware")
    return value.astimezone(timezone.utc).isoformat()


class AgentManifestConflict(ValueError):
    """A version already exists or its review state changed."""


class AgentManifestStore:
    """Persist immutable manifest versions with explicit review transitions."""

    def __init__(self, database_path: str):
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._transaction() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_manifest_versions (
                    agent_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    manifest_json TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('pending','approved','revoked')),
                    submitted_at TEXT NOT NULL,
                    reviewed_at TEXT,
                    reviewed_by TEXT,
                    PRIMARY KEY(agent_id, version)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_manifest_owner
                ON agent_manifest_versions(owner_id, submitted_at DESC)
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_manifest_state
                ON agent_manifest_versions(state, submitted_at)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_manifest_audit (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor_id TEXT NOT NULL,
                    action TEXT NOT NULL CHECK(action IN ('submitted','approved','rejected','revoked')),
                    agent_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    occurred_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_manifest_audit_lookup
                ON agent_manifest_audit(agent_id, version, audit_id)
            """)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def _transaction(self):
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
    def _identity(value: str, field: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
            raise ValueError(f"{field}_invalid")
        return value.strip()

    @classmethod
    def _validate_manifest(cls, manifest: Any) -> dict:
        if type(manifest) is not dict or set(manifest) != {
            "agent_id", "name", "version", "capabilities", "action", "permissions"
        }:
            raise ValueError("manifest_fields_invalid")
        agent_id = manifest["agent_id"]
        name = manifest["name"]
        version = manifest["version"]
        action = manifest["action"]
        capabilities = manifest["capabilities"]
        permissions = manifest["permissions"]
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise ValueError("agent_id_invalid")
        if not isinstance(name, str) or not name.strip() or len(name) > 100:
            raise ValueError("agent_name_invalid")
        if not isinstance(version, str) or not _VERSION.fullmatch(version):
            raise ValueError("semantic_version_invalid")
        if not isinstance(action, str) or action != "emit" or action not in WorkflowEngine.ALLOWED_ACTIONS:
            raise ValueError("agent_action_not_allowed")
        if (not isinstance(capabilities, list) or not 1 <= len(capabilities) <= 32
                or any(not isinstance(item, str) or not _AGENT_ID.fullmatch(item) for item in capabilities)
                or len(set(capabilities)) != len(capabilities)):
            raise ValueError("capabilities_invalid")
        if (not isinstance(permissions, list) or len(permissions) > 32
                or any(not isinstance(item, str) or not _PERMISSION.fullmatch(item) for item in permissions)
                or len(set(permissions)) != len(permissions)):
            raise ValueError("permissions_invalid")
        normalized = {
            "agent_id": agent_id,
            "name": name.strip(),
            "version": version,
            "capabilities": sorted(capabilities),
            "action": action,
            "permissions": sorted(permissions),
        }
        encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        if len(encoded.encode("utf-8")) > _MAX_MANIFEST_BYTES:
            raise ValueError("manifest_too_large")
        return normalized

    def submit(self, *, owner_id: str, manifest: dict, now: datetime | None = None) -> dict:
        owner_id = self._identity(owner_id, "owner_id")
        normalized = self._validate_manifest(manifest)
        encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        timestamp = _utc_timestamp(now)
        with self._transaction() as db:
            try:
                db.execute("""
                    INSERT INTO agent_manifest_versions
                    (agent_id, version, owner_id, manifest_json, digest, state, submitted_at)
                    VALUES (?, ?, ?, ?, ?, 'pending', ?)
                """, (normalized["agent_id"], normalized["version"], owner_id, encoded, digest, timestamp))
                db.execute("""
                    INSERT INTO agent_manifest_audit
                    (actor_id, action, agent_id, version, digest, occurred_at)
                    VALUES (?, 'submitted', ?, ?, ?, ?)
                """, (owner_id, normalized["agent_id"], normalized["version"], digest, timestamp))
            except sqlite3.IntegrityError as exc:
                raise AgentManifestConflict("manifest_version_already_exists") from exc
        return self._public(normalized, owner_id, digest, "pending", timestamp, None, None)

    def review(self, *, reviewer_id: str, agent_id: str, version: str,
               expected_digest: str, approve: bool,
               now: datetime | None = None) -> dict:
        reviewer_id = self._identity(reviewer_id, "reviewer_id")
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise ValueError("agent_id_invalid")
        if not isinstance(version, str) or not _VERSION.fullmatch(version):
            raise ValueError("semantic_version_invalid")
        if not isinstance(expected_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_digest):
            raise ValueError("expected_digest_invalid")
        if type(approve) is not bool:
            raise ValueError("approve_must_be_boolean")
        timestamp = _utc_timestamp(now)
        with self._transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM agent_manifest_versions WHERE agent_id=? AND version=?
            """, (agent_id, version)).fetchone()
            if row is None:
                raise KeyError("manifest_not_found")
            if row["state"] != "pending" or row["digest"] != expected_digest:
                raise AgentManifestConflict("manifest_review_conflict")
            state = "approved" if approve else "revoked"
            cursor = db.execute("""
                UPDATE agent_manifest_versions
                SET state=?, reviewed_at=?, reviewed_by=?
                WHERE agent_id=? AND version=? AND state='pending' AND digest=?
            """, (state, timestamp, reviewer_id, agent_id, version, expected_digest))
            if cursor.rowcount != 1:
                raise AgentManifestConflict("manifest_review_conflict")
            db.execute("""
                INSERT INTO agent_manifest_audit
                (actor_id, action, agent_id, version, digest, occurred_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (reviewer_id, "approved" if approve else "rejected",
                  agent_id, version, expected_digest, timestamp))
            updated = db.execute("""
                SELECT * FROM agent_manifest_versions WHERE agent_id=? AND version=?
            """, (agent_id, version)).fetchone()
        return self._row_public(updated)

    def revoke(self, *, reviewer_id: str, agent_id: str, version: str,
               expected_digest: str, now: datetime | None = None) -> dict:
        """Revoke an approved version using digest-guarded compare-and-set."""
        reviewer_id = self._identity(reviewer_id, "reviewer_id")
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise ValueError("agent_id_invalid")
        if not isinstance(version, str) or not _VERSION.fullmatch(version):
            raise ValueError("semantic_version_invalid")
        if not isinstance(expected_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_digest):
            raise ValueError("expected_digest_invalid")
        timestamp = _utc_timestamp(now)
        with self._transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM agent_manifest_versions WHERE agent_id=? AND version=?",
                (agent_id, version),
            ).fetchone()
            if row is None:
                raise KeyError("manifest_not_found")
            if row["state"] != "approved" or row["digest"] != expected_digest:
                raise AgentManifestConflict("manifest_revoke_conflict")
            cursor = db.execute("""
                UPDATE agent_manifest_versions
                SET state='revoked', reviewed_at=?, reviewed_by=?
                WHERE agent_id=? AND version=? AND state='approved' AND digest=?
            """, (timestamp, reviewer_id, agent_id, version, expected_digest))
            if cursor.rowcount != 1:
                raise AgentManifestConflict("manifest_revoke_conflict")
            db.execute("""
                INSERT INTO agent_manifest_audit
                (actor_id, action, agent_id, version, digest, occurred_at)
                VALUES (?, 'revoked', ?, ?, ?, ?)
            """, (reviewer_id, agent_id, version, expected_digest, timestamp))
            updated = db.execute(
                "SELECT * FROM agent_manifest_versions WHERE agent_id=? AND version=?",
                (agent_id, version),
            ).fetchone()
        return self._row_public(updated)

    def audit(self, *, agent_id: str, version: str, limit: int = 100) -> tuple[dict, ...]:
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise ValueError("agent_id_invalid")
        if not isinstance(version, str) or not _VERSION.fullmatch(version):
            raise ValueError("semantic_version_invalid")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit_out_of_range")
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT actor_id, action, agent_id, version, digest, occurred_at
                FROM agent_manifest_audit
                WHERE agent_id=? AND version=?
                ORDER BY audit_id ASC LIMIT ?
            """, (agent_id, version, limit)).fetchall()
        return tuple(dict(row) for row in rows)

    def get(self, *, agent_id: str, version: str) -> dict | None:
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT * FROM agent_manifest_versions WHERE agent_id=? AND version=?
            """, (agent_id, version)).fetchone()
        return None if row is None else self._row_public(row)

    def list(self, *, owner_id: str | None = None, state: str | None = None,
             limit: int = 100) -> tuple[dict, ...]:
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit_out_of_range")
        clauses, values = [], []
        if owner_id is not None:
            clauses.append("owner_id=?")
            values.append(self._identity(owner_id, "owner_id"))
        if state is not None:
            if state not in _STATES:
                raise ValueError("manifest_state_invalid")
            clauses.append("state=?")
            values.append(state)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM agent_manifest_versions" + where
                + " ORDER BY submitted_at DESC, agent_id, version LIMIT ?",
                (*values, limit),
            ).fetchall()
        return tuple(self._row_public(row) for row in rows)

    @staticmethod
    def _public(manifest, owner_id, digest, state, submitted_at, reviewed_at, reviewed_by):
        return {
            "manifest": manifest, "owner_id": owner_id, "digest": digest,
            "state": state, "submitted_at": submitted_at,
            "reviewed_at": reviewed_at, "reviewed_by": reviewed_by,
        }

    @classmethod
    def _row_public(cls, row):
        encoded = row["manifest_json"]
        if not isinstance(encoded, str) or len(encoded.encode("utf-8")) > _MAX_MANIFEST_BYTES:
            raise ValueError("manifest_record_corrupt")
        try:
            parsed = json.loads(
                encoded,
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
            safe = validate_agent_result(
                parsed, max_bytes=_MAX_MANIFEST_BYTES, max_depth=4, max_nodes=128,
            )
            normalized = cls._validate_manifest(safe)
            canonical = json.dumps(
                normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                allow_nan=False,
            )
            expected_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            if canonical != encoded or expected_digest != row["digest"]:
                raise ValueError("manifest_record_integrity_failure")
            owner_id = cls._identity(row["owner_id"], "owner_id")
            if row["state"] not in _STATES:
                raise ValueError("manifest_record_state_invalid")
            if not isinstance(row["submitted_at"], str) or not row["submitted_at"]:
                raise ValueError("manifest_record_timestamp_invalid")
            if row["reviewed_at"] is not None and (
                not isinstance(row["reviewed_at"], str) or not row["reviewed_at"]
            ):
                raise ValueError("manifest_record_timestamp_invalid")
            if row["state"] == "pending" and (
                row["reviewed_at"] is not None or row["reviewed_by"] is not None
            ):
                raise ValueError("manifest_record_review_invalid")
            if row["state"] != "pending" and (
                row["reviewed_at"] is None or row["reviewed_by"] is None
            ):
                raise ValueError("manifest_record_review_invalid")
            reviewer_id = (
                cls._identity(row["reviewed_by"], "reviewer_id")
                if row["reviewed_by"] is not None else None
            )
        except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
            raise ValueError("manifest_record_corrupt") from exc
        return cls._public(
            normalized, owner_id, expected_digest, row["state"],
            row["submitted_at"], row["reviewed_at"], reviewer_id,
        )
