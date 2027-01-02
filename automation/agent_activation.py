"""Explicit, host-authorized activation pins for approved specialist manifests.

Manifest content never supplies executable code or import paths. Handlers are
provided by trusted host configuration and are resolved only while the pinned
catalog version remains approved and within the host-declared authority ceiling.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import re
import sqlite3
from typing import Callable, Mapping

from automation.agent_catalog import AgentManifestStore
from core.sqlite_file_security import prepare_private_sqlite_path

_AGENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
_VERSION = re.compile(r"^(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})$")
_IDENTIFIER = _AGENT_ID


class AgentActivationConflict(ValueError):
    """The active pin changed or the requested manifest is not deployable."""


@dataclass(frozen=True)
class TrustedHandlerBinding:
    """A handler and its authority, supplied by trusted host configuration."""

    handler: Callable[[str], str]
    capabilities: frozenset[str]
    permissions: frozenset[str]


class AgentActivationRegistry:
    """Persist explicit active-version pins; never import or execute manifest code."""

    def __init__(
        self,
        database_path: str,
        catalog: AgentManifestStore,
        handler_bindings: Mapping[str, TrustedHandlerBinding],
    ):
        if not isinstance(catalog, AgentManifestStore):
            raise TypeError("catalog_must_be_agent_manifest_store")
        if not isinstance(handler_bindings, Mapping):
            raise TypeError("handler_bindings_must_be_mapping")
        bindings = {}
        for agent_id, binding in handler_bindings.items():
            if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
                raise ValueError("handler_agent_id_invalid")
            if not isinstance(binding, TrustedHandlerBinding) or not callable(binding.handler):
                raise TypeError("trusted_handler_binding_invalid")
            if (not isinstance(binding.capabilities, frozenset)
                    or not isinstance(binding.permissions, frozenset)
                    or any(not isinstance(v, str) or not _IDENTIFIER.fullmatch(v)
                           for v in binding.capabilities)
                    or any(not isinstance(v, str) or not re.fullmatch(
                        r"^[A-Za-z][A-Za-z0-9_.:-]{0,99}$", v
                    ) for v in binding.permissions)):
                raise ValueError("trusted_handler_authority_invalid")
            bindings[agent_id] = binding
        self.database_path = prepare_private_sqlite_path(database_path)
        self.catalog = catalog
        self.handler_bindings = bindings
        with self._db() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_active_versions (
                    agent_id TEXT PRIMARY KEY,
                    version TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    activated_by TEXT NOT NULL,
                    activated_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_activation_audit (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor_id TEXT NOT NULL,
                    action TEXT NOT NULL CHECK(action IN ('activated','rolled_back','deactivated')),
                    agent_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    previous_version TEXT,
                    occurred_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_activation_audit_lookup
                ON agent_activation_audit(agent_id, audit_id)
            """)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def _db(self):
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
    def _validate_identity(value: str, field: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
            raise ValueError(f"{field}_invalid")
        return value.strip()

    @staticmethod
    def _timestamp(now: datetime | None) -> str:
        if now is None:
            value = datetime.now(timezone.utc)
        elif (not isinstance(now, datetime) or now.tzinfo is None
              or now.utcoffset() is None):
            raise ValueError("activation_timestamp_must_be_timezone_aware")
        else:
            value = now
        return value.astimezone(timezone.utc).isoformat()

    def _approved_binding(self, agent_id: str, version: str, digest: str):
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise ValueError("agent_id_invalid")
        if not isinstance(version, str) or not _VERSION.fullmatch(version):
            raise ValueError("version_invalid")
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("digest_invalid")
        record = self.catalog.get(agent_id=agent_id, version=version)
        if record is None or record["state"] != "approved" or record["digest"] != digest:
            raise AgentActivationConflict("manifest_not_approved_or_digest_mismatch")
        binding = self.handler_bindings.get(agent_id)
        if binding is None:
            raise AgentActivationConflict("trusted_handler_not_configured")
        manifest = record["manifest"]
        requested_capabilities = frozenset(manifest["capabilities"])
        requested_permissions = frozenset(manifest["permissions"])
        if not requested_capabilities.issubset(binding.capabilities):
            raise AgentActivationConflict("manifest_capabilities_exceed_host_binding")
        if not requested_permissions.issubset(binding.permissions):
            raise AgentActivationConflict("manifest_permissions_exceed_host_binding")
        # The host binding is an authority ceiling, not the specialist's
        # effective grant. Return only the immutable manifest's requested scope.
        effective_binding = TrustedHandlerBinding(
            handler=binding.handler,
            capabilities=requested_capabilities,
            permissions=requested_permissions,
        )
        return record, effective_binding

    def activate(
        self, *, actor_id: str, agent_id: str, version: str,
        expected_digest: str, expected_active_version: str | None,
        now: datetime | None = None,
    ) -> dict:
        actor_id = self._validate_identity(actor_id, "actor_id")
        if (expected_active_version is not None and
                (not isinstance(expected_active_version, str) or not _VERSION.fullmatch(expected_active_version))):
            raise ValueError("expected_active_version_invalid")
        record, _ = self._approved_binding(agent_id, version, expected_digest)
        timestamp = self._timestamp(now)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT version FROM agent_active_versions WHERE agent_id=?", (agent_id,)
            ).fetchone()
            previous_version = previous["version"] if previous else None
            if previous_version != expected_active_version:
                raise AgentActivationConflict("active_version_changed")
            db.execute("""
                INSERT INTO agent_active_versions(agent_id, version, digest, activated_by, activated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(agent_id) DO UPDATE SET
                    version=excluded.version, digest=excluded.digest,
                    activated_by=excluded.activated_by, activated_at=excluded.activated_at
            """, (agent_id, version, expected_digest, actor_id, timestamp))
            db.execute("""
                INSERT INTO agent_activation_audit
                (actor_id, action, agent_id, version, digest, previous_version, occurred_at)
                VALUES (?, 'activated', ?, ?, ?, ?, ?)
            """, (actor_id, agent_id, version, expected_digest, previous_version, timestamp))
        return {
            "agent_id": agent_id, "version": version, "digest": record["digest"],
            "state": "active", "previous_version": previous_version, "activated_at": timestamp,
        }

    def rollback(
        self, *, actor_id: str, agent_id: str, target_version: str,
        expected_digest: str, expected_active_version: str,
        now: datetime | None = None,
    ) -> dict:
        actor_id = self._validate_identity(actor_id, "actor_id")
        record, _ = self._approved_binding(agent_id, target_version, expected_digest)
        if not isinstance(expected_active_version, str) or not _VERSION.fullmatch(expected_active_version):
            raise ValueError("expected_active_version_invalid")
        timestamp = self._timestamp(now)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT version FROM agent_active_versions WHERE agent_id=?", (agent_id,)
            ).fetchone()
            if current is None or current["version"] != expected_active_version:
                raise AgentActivationConflict("active_version_changed")
            db.execute("""
                UPDATE agent_active_versions
                SET version=?, digest=?, activated_by=?, activated_at=?
                WHERE agent_id=? AND version=?
            """, (target_version, expected_digest, actor_id, timestamp, agent_id, expected_active_version))
            if db.total_changes != 1:
                raise AgentActivationConflict("active_version_changed")
            db.execute("""
                INSERT INTO agent_activation_audit
                (actor_id, action, agent_id, version, digest, previous_version, occurred_at)
                VALUES (?, 'rolled_back', ?, ?, ?, ?, ?)
            """, (actor_id, agent_id, target_version, expected_digest, expected_active_version, timestamp))
        return {
            "agent_id": agent_id, "version": target_version, "digest": record["digest"],
            "state": "active", "previous_version": expected_active_version, "activated_at": timestamp,
        }

    def deactivate(
        self, *, actor_id: str, agent_id: str, expected_version: str,
        expected_digest: str, now: datetime | None = None,
    ) -> dict:
        actor_id = self._validate_identity(actor_id, "actor_id")
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise ValueError("agent_id_invalid")
        timestamp = self._timestamp(now)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT * FROM agent_active_versions WHERE agent_id=?", (agent_id,)
            ).fetchone()
            if (current is None or current["version"] != expected_version
                    or current["digest"] != expected_digest):
                raise AgentActivationConflict("active_version_changed")
            db.execute("DELETE FROM agent_active_versions WHERE agent_id=? AND version=? AND digest=?",
                       (agent_id, expected_version, expected_digest))
            if db.total_changes != 1:
                raise AgentActivationConflict("active_version_changed")
            db.execute("""
                INSERT INTO agent_activation_audit
                (actor_id, action, agent_id, version, digest, previous_version, occurred_at)
                VALUES (?, 'deactivated', ?, ?, ?, ?, ?)
            """, (actor_id, agent_id, expected_version, expected_digest, expected_version, timestamp))
        return {"agent_id": agent_id, "version": expected_version, "state": "inactive"}


    def resolve_authority(
        self, *, agent_id: str,
    ) -> tuple[TrustedHandlerBinding, frozenset[str]] | None:
        """Resolve the host binding and exact manifest grants for the active pin."""
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise ValueError("agent_id_invalid")
        with self._db() as db:
            row = db.execute(
                "SELECT version, digest FROM agent_active_versions WHERE agent_id=?",
                (agent_id,),
            ).fetchone()
        if row is None:
            return None
        try:
            record, binding = self._approved_binding(
                agent_id, row["version"], row["digest"],
            )
        except AgentActivationConflict:
            return None
        grants = frozenset(record["manifest"]["permissions"])
        return binding, grants

    def resolve(self, *, agent_id: str) -> TrustedHandlerBinding | None:
        """Resolve only the pinned approved version against current host policy."""
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise ValueError("agent_id_invalid")
        with self._db() as db:
            row = db.execute(
                "SELECT version, digest FROM agent_active_versions WHERE agent_id=?", (agent_id,)
            ).fetchone()
        if row is None:
            return None
        try:
            _, binding = self._approved_binding(agent_id, row["version"], row["digest"])
        except AgentActivationConflict:
            return None
        return binding

    def get_active(self, *, agent_id: str) -> dict | None:
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise ValueError("agent_id_invalid")
        with self._db() as db:
            row = db.execute(
                "SELECT agent_id, version, digest, activated_by, activated_at "
                "FROM agent_active_versions WHERE agent_id=?", (agent_id,)
            ).fetchone()
        if row is None:
            return None
        try:
            self._approved_binding(agent_id, row["version"], row["digest"])
        except AgentActivationConflict:
            return None
        return dict(row)

    def list_active(self, *, limit: int = 200) -> tuple[dict, ...]:
        """Return bounded active pins that still satisfy current approval policy."""
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit_out_of_range")
        with self._db() as db:
            rows = db.execute(
                "SELECT agent_id, version, digest, activated_by, activated_at "
                "FROM agent_active_versions ORDER BY agent_id LIMIT ?",
                (limit,),
            ).fetchall()
        active = []
        for row in rows:
            item = dict(row)
            try:
                self._approved_binding(
                    item["agent_id"], item["version"], item["digest"],
                )
            except AgentActivationConflict:
                # Revoked or otherwise no-longer-deployable pins are not
                # represented as active, even if stale rows await cleanup.
                continue
            active.append(item)
        return tuple(active)

    def audit(self, *, agent_id: str, limit: int = 100) -> tuple[dict, ...]:
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise ValueError("agent_id_invalid")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit_out_of_range")
        with self._db() as db:
            rows = db.execute("""
                SELECT actor_id, action, agent_id, version, digest, previous_version, occurred_at
                FROM agent_activation_audit
                WHERE agent_id=? AND audit_id IN (
                    SELECT audit_id FROM agent_activation_audit
                    WHERE agent_id=? ORDER BY audit_id DESC LIMIT ?
                )
                ORDER BY audit_id ASC
            """, (agent_id, agent_id, limit)).fetchall()
        return tuple(dict(row) for row in rows)
