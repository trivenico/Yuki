"""Owner-scoped Knowledge Core erasure over the versioned SQLite repository.

Only Yuki's indexed records and access grants are deleted. Original workspace
files are deliberately never opened, moved, or unlinked by this adapter.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import sqlite3
from typing import Any

from knowledge.sqlite_repository import (
    KNOWLEDGE_SCHEMA_VERSION,
    KnowledgeSchemaError,
    initialize_knowledge_schema,
)


class KnowledgeErasureError(RuntimeError):
    """A Knowledge Core erasure operation failed closed."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _owner(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
        raise KnowledgeErasureError("knowledge_owner_id_invalid")
    return value.strip()


def _request(value: Any) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > 100
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
        raise KnowledgeErasureError("knowledge_erasure_request_id_invalid")
    return value.strip()


def _owner_key(owner_id: str) -> str:
    return hashlib.sha256(owner_id.encode("utf-8")).hexdigest()


def assert_owner_not_erased(connection: sqlite3.Connection, owner_id: str) -> None:
    """Fail closed when an owner-level Knowledge Core tombstone exists."""
    owner = _owner(owner_id)
    owner_key = _owner_key(owner)
    owner_marker = "erased:" + owner_key[:48]
    try:
        # Retained pseudonymized scopes are a second tombstone signal if the
        # dedicated owner tombstone table is damaged or accidentally dropped.
        if connection.execute(
            "SELECT 1 FROM knowledge_scopes WHERE owner_id=? LIMIT 1",
            (owner_marker,),
        ).fetchone() is not None:
            raise KnowledgeErasureError("owner_knowledge_erased")
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='yuki_knowledge_owner_erasure'"
        ).fetchone()
        if exists is None:
            return
        row = connection.execute(
            "SELECT 1 FROM yuki_knowledge_owner_erasure WHERE owner_key=?",
            (owner_key,),
        ).fetchone()
    except KnowledgeErasureError:
        raise
    except sqlite3.Error as exc:
        raise KnowledgeErasureError("knowledge_erasure_tombstone_unavailable") from exc
    if row is not None:
        raise KnowledgeErasureError("owner_knowledge_erased")


class KnowledgeCoreErasureService:
    """Delete one owner's indexed Knowledge Core records after its exact work fence.

    The connection is caller-owned, must target the canonical Knowledge Core
    database, and must be idle on entry. The work-fence store is trusted host
    composition, never a request-body value.
    """

    def __init__(self, connection: sqlite3.Connection, *, work_fence_store: Any):
        if not isinstance(connection, sqlite3.Connection):
            raise TypeError("knowledge_connection_must_be_sqlite")
        if connection.in_transaction:
            raise KnowledgeErasureError("knowledge_connection_must_be_idle")
        if not callable(getattr(work_fence_store, "is_owner_work_fenced", None)):
            raise TypeError("trusted_owner_work_fence_store_required")
        if connection.row_factory not in (None, sqlite3.Row):
            raise TypeError("knowledge_connection_row_factory_unsupported")
        self._db = connection
        self.work_fence_store = work_fence_store
        if self._db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise KnowledgeErasureError("knowledge_foreign_keys_required")
        if self._db.execute("PRAGMA user_version").fetchone()[0] != KNOWLEDGE_SCHEMA_VERSION:
            raise KnowledgeErasureError("knowledge_schema_v4_required")
        original_row_factory = self._db.row_factory
        try:
            # The schema verifier compares SQLite catalog tuples; a caller-owned
            # connection may already have sqlite3.Row configured by a repository.
            self._db.row_factory = None
            initialize_knowledge_schema(self._db)
            self._ensure_tombstone_table()
        except KnowledgeSchemaError as exc:
            raise KnowledgeErasureError("knowledge_schema_integrity_failed") from exc
        finally:
            self._db.row_factory = original_row_factory

    def _ensure_tombstone_table(self) -> None:
        if self._db.in_transaction:
            raise KnowledgeErasureError("knowledge_connection_must_be_idle")
        self._db.execute("""
            CREATE TABLE IF NOT EXISTS yuki_knowledge_owner_erasure (
                owner_key TEXT PRIMARY KEY,
                request_id TEXT NOT NULL,
                scope_count INTEGER NOT NULL CHECK(scope_count >= 0),
                source_count INTEGER NOT NULL CHECK(source_count >= 0),
                completed_at TEXT NOT NULL,
                evidence_ref TEXT NOT NULL
            )
        """)
        columns = self._db.execute(
            "PRAGMA table_info(yuki_knowledge_owner_erasure)"
        ).fetchall()
        expected = {
            "owner_key", "request_id", "scope_count", "source_count",
            "completed_at", "evidence_ref",
        }
        if {row[1] for row in columns} != expected:
            raise KnowledgeErasureError("knowledge_erasure_tombstone_schema_invalid")
        definitions = {row[1]: (row[2].upper(), row[3], row[5]) for row in columns}
        if (definitions.get("owner_key") != ("TEXT", 0, 1)
                or any(definitions.get(name) != ("TEXT", 1, 0)
                       for name in ("request_id", "completed_at", "evidence_ref"))
                or any(definitions.get(name) != ("INTEGER", 1, 0)
                       for name in ("scope_count", "source_count"))):
            raise KnowledgeErasureError("knowledge_erasure_tombstone_schema_invalid")
        self._db.commit()

    def _require_fence(self, owner_id: str, request_id: str) -> None:
        try:
            fenced = self.work_fence_store.is_owner_work_fenced(
                owner_id=owner_id, request_id=request_id,
            )
        except Exception as exc:
            raise KnowledgeErasureError("knowledge_owner_work_fence_unavailable") from exc
        if fenced is not True:
            raise KnowledgeErasureError("matching_owner_work_fence_required")

    def erase_owner(self, owner_id: str, *, request_id: str) -> dict[str, Any]:
        owner = _owner(owner_id)
        request = _request(request_id)
        self._require_fence(owner, request)
        if self._db.in_transaction:
            raise KnowledgeErasureError("knowledge_connection_must_be_idle")

        owner_key = _owner_key(owner)
        request_digest = hashlib.sha256(request.encode("utf-8")).hexdigest()
        owner_marker = "erased:" + owner_key[:48]
        evidence_ref = f"owner-knowledge-erasure:{owner_key[:16]}:{request_digest[:16]}"
        now = datetime.now(timezone.utc).isoformat()
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._require_fence(owner, request)
            existing = self._db.execute(
                "SELECT request_id,scope_count,source_count,evidence_ref "
                "FROM yuki_knowledge_owner_erasure WHERE owner_key=?",
                (owner_key,),
            ).fetchone()
            if existing is None and self._db.execute(
                "SELECT 1 FROM knowledge_scopes WHERE owner_id=? LIMIT 1",
                (owner_marker,),
            ).fetchone() is not None:
                raise KnowledgeErasureError("knowledge_erasure_owner_tombstone_missing")
            if existing is not None:
                if existing[0] != request:
                    raise KnowledgeErasureError("knowledge_owner_already_erased")
                if (self._db.execute(
                    "SELECT 1 FROM knowledge_scopes WHERE owner_id=? LIMIT 1", (owner,)
                ).fetchone() or self._db.execute(
                    "SELECT 1 FROM knowledge_sources WHERE owner_id=? LIMIT 1", (owner,)
                ).fetchone() or self._db.execute(
                    "SELECT 1 FROM knowledge_workspace_memberships WHERE user_id=? LIMIT 1", (owner,)
                ).fetchone() or self._db.execute(
                    "SELECT 1 FROM knowledge_source_grants WHERE user_id=? LIMIT 1", (owner,)
                ).fetchone()):
                    raise KnowledgeErasureError("knowledge_records_reappeared_after_erasure")
                retained_scopes = self._db.execute(
                    "SELECT COUNT(*) FROM knowledge_scopes WHERE owner_id=?", (owner_marker,)
                ).fetchone()[0]
                retained_tombstones = self._db.execute(
                    "SELECT COUNT(*) FROM knowledge_deletion_tombstones "
                    "WHERE scope_id IN (SELECT scope_id FROM knowledge_scopes WHERE owner_id=?) "
                    "AND reason='account_erasure'", (owner_marker,),
                ).fetchone()[0]
                if retained_scopes != existing[1] or retained_tombstones < existing[2]:
                    raise KnowledgeErasureError("knowledge_erasure_evidence_incomplete")
                for table in (
                    "knowledge_sources", "knowledge_generations", "knowledge_source_activation",
                    "knowledge_chunks", "knowledge_terms", "knowledge_generation_inputs",
                ):
                    if self._db.execute(
                        f"SELECT 1 FROM {table} WHERE scope_id IN "
                        "(SELECT scope_id FROM knowledge_scopes WHERE owner_id=?) LIMIT 1",
                        (owner_marker,),
                    ).fetchone():
                        raise KnowledgeErasureError("knowledge_records_reappeared_after_erasure")
                self._db.commit()
                return {
                    "verified": True, "tombstone_persisted": True,
                    "scopes_pseudonymized": True, "sources_deleted": True,
                    "derived_records_deleted": True, "access_revoked": True,
                    "original_files_preserved": True,
                    "scope_count": existing[1], "source_count": existing[2],
                    "evidence_ref": existing[3], "idempotent_replay": True,
                }

            scopes = self._db.execute(
                "SELECT scope_id,workspace_id FROM knowledge_scopes WHERE owner_id=? ORDER BY scope_id",
                (owner,),
            ).fetchall()
            scope_ids = [row[0] for row in scopes]
            source_rows = []
            for scope_id in scope_ids:
                source_rows.extend(self._db.execute(
                    "SELECT source_id,scope_id FROM knowledge_sources "
                    "WHERE scope_id=? AND owner_id=? ORDER BY source_id",
                    (scope_id, owner),
                ).fetchall())
            source_ids = [row[0] for row in source_rows]
            source_count = len(source_ids)
            scope_count = len(scope_ids)

            # Persist source tombstones before deleting any indexed material.
            for source_id, scope_id in source_rows:
                tombstone_id = hashlib.sha256(
                    (request + "\x00" + scope_id + "\x00" + source_id).encode("utf-8")
                ).hexdigest()
                pseudonymized_source = "erased-source:" + hashlib.sha256(
                    source_id.encode("utf-8")
                ).hexdigest()[:40]
                self._db.execute(
                    """INSERT OR IGNORE INTO knowledge_deletion_tombstones
                       (tombstone_id,scope_id,source_id,content_sha256,reason,requested_at,completed_at)
                       VALUES (?,?,?,NULL,'account_erasure',?,NULL)""",
                    (tombstone_id, scope_id, pseudonymized_source, now),
                )
                tombstone = self._db.execute(
                    "SELECT scope_id,source_id,content_sha256,reason FROM knowledge_deletion_tombstones "
                    "WHERE tombstone_id=?", (tombstone_id,),
                ).fetchone()
                if (tombstone is None or tombstone[0] != scope_id
                        or tombstone[1] != pseudonymized_source
                        or tombstone[2] is not None or tombstone[3] != "account_erasure"):
                    raise KnowledgeErasureError("knowledge_source_tombstone_conflict")

            # Deactivate first: schema triggers forbid removing a published pointer
            # while its source remains active, and forbid demoting a pointed generation.
            for scope_id, workspace_id in scopes:
                self._db.execute(
                    "UPDATE knowledge_scopes SET status='deleting',updated_at=? WHERE scope_id=? AND owner_id=?",
                    (now, scope_id, owner),
                )
                self._db.execute(
                    "UPDATE knowledge_sources SET status='deleting',updated_at=? "
                    "WHERE scope_id=? AND owner_id=?",
                    (now, scope_id, owner),
                )
                self._db.execute(
                    "DELETE FROM knowledge_source_activation WHERE scope_id=?",
                    (scope_id,),
                )
                self._db.execute(
                    "UPDATE knowledge_generations SET state='deleting' WHERE scope_id=?",
                    (scope_id,),
                )
                # Older source tombstones can contain path-derived identifiers or
                # content fingerprints; retain only a pseudonymous source marker.
                old_tombstones = self._db.execute(
                    "SELECT tombstone_id,source_id FROM knowledge_deletion_tombstones WHERE scope_id=?",
                    (scope_id,),
                ).fetchall()
                for tombstone_id, old_source_id in old_tombstones:
                    marker = "erased-source:" + hashlib.sha256(
                        old_source_id.encode("utf-8")
                    ).hexdigest()[:40]
                    self._db.execute(
                        """UPDATE knowledge_deletion_tombstones
                           SET source_id=?,content_sha256=NULL,reason='account_erasure'
                           WHERE tombstone_id=?""",
                        (marker, tombstone_id),
                    )
                self._db.execute(
                    "DELETE FROM knowledge_sources WHERE scope_id=? AND owner_id=?",
                    (scope_id, owner),
                )
                workspace_marker = "erased-ws:" + hashlib.sha256(
                    (owner + "\x00" + workspace_id + "\x00" + scope_id).encode("utf-8")
                ).hexdigest()[:40]
                self._db.execute(
                    """UPDATE knowledge_scopes
                       SET owner_id=?,workspace_id=?,policy_version='erased',
                           status='deleted',updated_at=?
                       WHERE scope_id=? AND owner_id=?""",
                    (owner_marker, workspace_marker, now, scope_id, owner),
                )
                self._db.execute(
                    "UPDATE knowledge_deletion_tombstones SET completed_at=? "
                    "WHERE scope_id=? AND reason='account_erasure' AND completed_at IS NULL",
                    (now, scope_id),
                )

            # Membership deletion cascades only this user's grants; source records
            # belonging to other users are not deleted.
            self._db.execute(
                "DELETE FROM knowledge_workspace_memberships WHERE user_id=?",
                (owner,),
            )

            # Verify every owner/source-derived record is gone before committing.
            checks = [
                ("knowledge_scopes", "owner_id", owner),
                ("knowledge_sources", "owner_id", owner),
                ("knowledge_workspace_memberships", "user_id", owner),
                ("knowledge_source_grants", "user_id", owner),
            ]
            for table, column, value in checks:
                if self._db.execute(
                    f"SELECT 1 FROM {table} WHERE {column}=? LIMIT 1", (value,)
                ).fetchone():
                    raise KnowledgeErasureError("knowledge_owner_record_remains")
            # Use a connection-local scope inventory rather than an unbounded
            # SQL IN list; workspaces may contain more sources than SQLite's
            # configured host-parameter limit.
            self._db.execute(
                "CREATE TEMP TABLE IF NOT EXISTS yuki_erasure_scope_ids "
                "(scope_id TEXT PRIMARY KEY)"
            )
            self._db.execute("DELETE FROM temp.yuki_erasure_scope_ids")
            self._db.executemany(
                "INSERT INTO temp.yuki_erasure_scope_ids(scope_id) VALUES (?)",
                ((scope_id,) for scope_id in scope_ids),
            )
            for table in (
                "knowledge_sources", "knowledge_generations", "knowledge_source_activation",
                "knowledge_chunks", "knowledge_terms", "knowledge_generation_inputs",
            ):
                if self._db.execute(
                    f"SELECT 1 FROM {table} WHERE scope_id IN "
                    "(SELECT scope_id FROM temp.yuki_erasure_scope_ids) LIMIT 1"
                ).fetchone():
                    raise KnowledgeErasureError("knowledge_derived_record_remains")
            if self._db.execute("PRAGMA foreign_key_check").fetchall():
                raise KnowledgeErasureError("knowledge_foreign_key_verification_failed")
            tombstone_count = self._db.execute(
                "SELECT COUNT(*) FROM knowledge_deletion_tombstones "
                "WHERE scope_id IN (SELECT scope_id FROM temp.yuki_erasure_scope_ids) "
                "AND reason='account_erasure'"
            ).fetchone()[0]
            if tombstone_count < source_count:
                raise KnowledgeErasureError("knowledge_source_tombstone_verification_failed")
            self._db.execute("DELETE FROM temp.yuki_erasure_scope_ids")

            self._require_fence(owner, request)
            self._db.execute(
                """INSERT INTO yuki_knowledge_owner_erasure
                   (owner_key,request_id,scope_count,source_count,completed_at,evidence_ref)
                   VALUES (?,?,?,?,?,?)""",
                (owner_key, request, scope_count, source_count, now, evidence_ref),
            )
            self._db.commit()
            return {
                "verified": True, "tombstone_persisted": True,
                "scopes_pseudonymized": True, "sources_deleted": True,
                "derived_records_deleted": True, "access_revoked": True,
                "original_files_preserved": True,
                "scope_count": scope_count, "source_count": source_count,
                "evidence_ref": evidence_ref, "idempotent_replay": False,
            }
        except Exception:
            if self._db.in_transaction:
                self._db.rollback()
            raise
