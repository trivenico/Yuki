"""Versioned SQLite schema for the isolated Knowledge Core repository.

Schema initialization only: no filesystem reads, authorization, ingestion, or retrieval.
The caller owns connection creation and the platform's private database-file policy.
"""
from __future__ import annotations
import sqlite3

KNOWLEDGE_SCHEMA_VERSION = 4


class KnowledgeSchemaError(RuntimeError):
    """The Knowledge Core database schema is incompatible or unsafe to migrate."""


_SCHEMA_V1 = """
CREATE TABLE knowledge_scopes (
 scope_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL CHECK(length(owner_id) BETWEEN 1 AND 200),
 workspace_id TEXT NOT NULL CHECK(length(workspace_id) BETWEEN 1 AND 200),
 policy_version TEXT NOT NULL CHECK(length(policy_version) BETWEEN 1 AND 200),
 status TEXT NOT NULL CHECK(status IN ('active','revoked','deleting','deleted')),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 UNIQUE(owner_id,workspace_id), UNIQUE(scope_id,owner_id,workspace_id)
);
CREATE TABLE knowledge_sources (
 source_id TEXT PRIMARY KEY, scope_id TEXT NOT NULL, owner_id TEXT NOT NULL,
 workspace_id TEXT NOT NULL,
 relative_path TEXT NOT NULL CHECK(length(relative_path) BETWEEN 1 AND 2048),
 file_identity TEXT NOT NULL CHECK(length(file_identity) BETWEEN 1 AND 512),
 status TEXT NOT NULL CHECK(status IN ('pending','active','stale','deleting','deleted','failed')),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 UNIQUE(scope_id,relative_path), UNIQUE(source_id,scope_id),
 FOREIGN KEY(scope_id,owner_id,workspace_id)
  REFERENCES knowledge_scopes(scope_id,owner_id,workspace_id)
);
CREATE TABLE knowledge_generations (
 generation_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, scope_id TEXT NOT NULL,
 content_sha256 TEXT NOT NULL CHECK(length(content_sha256)=64 AND content_sha256 NOT GLOB '*[^0-9a-f]*'),
 manifest_sha256 TEXT NOT NULL CHECK(length(manifest_sha256)=64 AND manifest_sha256 NOT GLOB '*[^0-9a-f]*'),
 parser_id TEXT NOT NULL, parser_version TEXT NOT NULL, chunker_id TEXT NOT NULL,
 chunker_version TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('staging','active','superseded','aborted','deleting')),
 chunk_count INTEGER NOT NULL DEFAULT 0 CHECK(chunk_count>=0),
 created_at TEXT NOT NULL, activated_at TEXT,
 UNIQUE(source_id,scope_id,generation_id),
 FOREIGN KEY(source_id,scope_id) REFERENCES knowledge_sources(source_id,scope_id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX knowledge_one_active_generation_per_source
 ON knowledge_generations(source_id) WHERE state='active';
CREATE TABLE knowledge_source_activation (
 source_id TEXT PRIMARY KEY, scope_id TEXT NOT NULL, generation_id TEXT NOT NULL,
 activated_at TEXT NOT NULL,
 FOREIGN KEY(source_id,scope_id) REFERENCES knowledge_sources(source_id,scope_id) ON DELETE CASCADE,
 FOREIGN KEY(source_id,scope_id,generation_id)
  REFERENCES knowledge_generations(source_id,scope_id,generation_id) ON DELETE CASCADE
);
CREATE TRIGGER knowledge_activation_insert_requires_staging_generation
BEFORE INSERT ON knowledge_source_activation
WHEN NOT EXISTS (SELECT 1 FROM knowledge_generations
 WHERE source_id=NEW.source_id AND scope_id=NEW.scope_id
 AND generation_id=NEW.generation_id AND state='staging')
BEGIN SELECT RAISE(ABORT,'activation_requires_staging_generation'); END;
CREATE TRIGGER knowledge_activation_insert_publishes_generation
AFTER INSERT ON knowledge_source_activation
BEGIN
 UPDATE knowledge_generations
 SET state='active', activated_at=NEW.activated_at
 WHERE source_id=NEW.source_id AND scope_id=NEW.scope_id
   AND generation_id=NEW.generation_id AND state='staging';
END;
CREATE TRIGGER knowledge_activation_update_forbidden
BEFORE UPDATE ON knowledge_source_activation
BEGIN SELECT RAISE(ABORT,'activation_pointer_is_immutable'); END;
CREATE TRIGGER knowledge_generation_insert_cannot_be_active
BEFORE INSERT ON knowledge_generations
WHEN NEW.state='active'
BEGIN SELECT RAISE(ABORT,'generation_must_be_published_through_activation'); END;
CREATE TRIGGER knowledge_generation_activation_requires_pointer
BEFORE UPDATE OF state ON knowledge_generations
WHEN NEW.state='active'
 AND NOT EXISTS (
   SELECT 1 FROM knowledge_source_activation
   WHERE source_id=NEW.source_id AND scope_id=NEW.scope_id
     AND generation_id=NEW.generation_id
 )
BEGIN SELECT RAISE(ABORT,'generation_must_be_published_through_activation'); END;
CREATE TRIGGER knowledge_active_generation_cannot_be_demoted_while_published
BEFORE UPDATE OF state ON knowledge_generations
WHEN OLD.state='active' AND NEW.state<>'active'
AND EXISTS (SELECT 1 FROM knowledge_source_activation
 WHERE source_id=OLD.source_id AND scope_id=OLD.scope_id AND generation_id=OLD.generation_id)
BEGIN SELECT RAISE(ABORT,'remove_activation_before_demoting_generation'); END;
CREATE TABLE knowledge_chunks (
 chunk_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, scope_id TEXT NOT NULL,
 generation_id TEXT NOT NULL, ordinal INTEGER NOT NULL CHECK(ordinal>=0),
 text TEXT NOT NULL CHECK(length(text) BETWEEN 1 AND 12000),
 text_sha256 TEXT NOT NULL CHECK(length(text_sha256)=64 AND text_sha256 NOT GLOB '*[^0-9a-f]*'),
 byte_start INTEGER NOT NULL CHECK(byte_start>=0), byte_end INTEGER NOT NULL CHECK(byte_end>byte_start),
 created_at TEXT NOT NULL, UNIQUE(generation_id,ordinal),
 UNIQUE(chunk_id,scope_id,source_id,generation_id),
 FOREIGN KEY(source_id,scope_id,generation_id)
  REFERENCES knowledge_generations(source_id,scope_id,generation_id) ON DELETE CASCADE
);
CREATE INDEX knowledge_chunks_scope_generation ON knowledge_chunks(scope_id,generation_id,ordinal);
CREATE TABLE knowledge_terms (
 scope_id TEXT NOT NULL, source_id TEXT NOT NULL, generation_id TEXT NOT NULL,
 chunk_id TEXT NOT NULL, term TEXT NOT NULL CHECK(length(term) BETWEEN 2 AND 64),
 frequency INTEGER NOT NULL CHECK(frequency>0), PRIMARY KEY(chunk_id,term),
 FOREIGN KEY(chunk_id,scope_id,source_id,generation_id)
  REFERENCES knowledge_chunks(chunk_id,scope_id,source_id,generation_id) ON DELETE CASCADE
);
CREATE INDEX knowledge_terms_lookup ON knowledge_terms(scope_id,term,chunk_id);
CREATE TABLE knowledge_deletion_tombstones (
 tombstone_id TEXT PRIMARY KEY, scope_id TEXT NOT NULL, source_id TEXT NOT NULL,
 content_sha256 TEXT, reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 200),
 requested_at TEXT NOT NULL, completed_at TEXT,
 FOREIGN KEY(scope_id) REFERENCES knowledge_scopes(scope_id)
);
CREATE INDEX knowledge_tombstones_source
 ON knowledge_deletion_tombstones(scope_id,source_id,requested_at);
"""




_SCHEMA_V2 = """
CREATE UNIQUE INDEX knowledge_sources_source_workspace
 ON knowledge_sources(source_id,workspace_id);
CREATE TABLE knowledge_workspace_memberships (
 workspace_id TEXT NOT NULL CHECK(length(workspace_id) BETWEEN 1 AND 200),
 user_id TEXT NOT NULL CHECK(length(user_id) BETWEEN 1 AND 200),
 role TEXT NOT NULL CHECK(role IN ('owner','admin','member')),
 status TEXT NOT NULL CHECK(status IN ('active','revoked')),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 PRIMARY KEY(workspace_id,user_id)
);
CREATE INDEX knowledge_memberships_user_status
 ON knowledge_workspace_memberships(user_id,status,workspace_id);
CREATE TABLE knowledge_source_grants (
 grant_id TEXT PRIMARY KEY,
 source_id TEXT NOT NULL, scope_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
 user_id TEXT NOT NULL, action TEXT NOT NULL
  CHECK(action IN ('knowledge:read','knowledge:ingest','knowledge:manage')),
 status TEXT NOT NULL CHECK(status IN ('active','revoked')),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 UNIQUE(source_id,user_id,action),
 FOREIGN KEY(source_id,scope_id) REFERENCES knowledge_sources(source_id,scope_id) ON DELETE CASCADE,
 FOREIGN KEY(source_id,workspace_id) REFERENCES knowledge_sources(source_id,workspace_id) ON DELETE CASCADE,
 FOREIGN KEY(workspace_id,user_id)
  REFERENCES knowledge_workspace_memberships(workspace_id,user_id) ON DELETE CASCADE
);
CREATE INDEX knowledge_source_grants_lookup
 ON knowledge_source_grants(workspace_id,user_id,source_id,action,status);

CREATE TABLE knowledge_authorization_audit (
 event_id TEXT PRIMARY KEY,
 actor_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
 action TEXT NOT NULL, target_id TEXT NOT NULL,
 outcome TEXT NOT NULL CHECK(outcome IN ('allowed','denied')),
 occurred_at TEXT NOT NULL
);
CREATE INDEX knowledge_authorization_audit_workspace_time
 ON knowledge_authorization_audit(workspace_id,occurred_at,event_id);
"""


_SCHEMA_V3 = """
CREATE TRIGGER knowledge_source_active_requires_activation_insert
BEFORE INSERT ON knowledge_sources
WHEN NEW.status='active'
BEGIN SELECT RAISE(ABORT,'active_source_requires_activation'); END;

CREATE TRIGGER knowledge_source_active_requires_activation_update
BEFORE UPDATE OF status ON knowledge_sources
WHEN NEW.status='active'
 AND NOT EXISTS (
    SELECT 1 FROM knowledge_source_activation AS a
    JOIN knowledge_generations AS g
      ON g.source_id=a.source_id AND g.scope_id=a.scope_id
     AND g.generation_id=a.generation_id AND g.state='active'
    WHERE a.source_id=NEW.source_id AND a.scope_id=NEW.scope_id
 )
BEGIN SELECT RAISE(ABORT,'active_source_requires_activation'); END;

CREATE TRIGGER knowledge_active_activation_cannot_be_removed
BEFORE DELETE ON knowledge_source_activation
WHEN EXISTS (
    SELECT 1 FROM knowledge_sources
    WHERE source_id=OLD.source_id AND scope_id=OLD.scope_id AND status='active'
)
BEGIN SELECT RAISE(ABORT,'deactivate_source_before_removing_activation'); END;
"""


_SCHEMA_V4 = """
CREATE TABLE knowledge_generation_inputs (
 generation_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, scope_id TEXT NOT NULL,
 relative_path TEXT NOT NULL CHECK(length(relative_path) BETWEEN 1 AND 2048),
 source_file_identity TEXT NOT NULL CHECK(length(source_file_identity) BETWEEN 1 AND 512),
 source_byte_count INTEGER NOT NULL CHECK(source_byte_count>=0),
 expected_generation_id TEXT,
 expected_file_identity TEXT NOT NULL CHECK(length(expected_file_identity) BETWEEN 1 AND 512),
 manifest_version INTEGER NOT NULL CHECK(manifest_version=1),
 FOREIGN KEY(source_id,scope_id,generation_id)
  REFERENCES knowledge_generations(source_id,scope_id,generation_id) ON DELETE CASCADE,
 FOREIGN KEY(source_id,scope_id,expected_generation_id)
  REFERENCES knowledge_generations(source_id,scope_id,generation_id)
);
CREATE INDEX knowledge_generation_inputs_source
 ON knowledge_generation_inputs(source_id,scope_id,generation_id);
"""

def initialize_knowledge_schema(connection: sqlite3.Connection) -> int:
    """Initialize/verify the versioned schema on a caller-owned connection."""
    if not isinstance(connection, sqlite3.Connection):
        raise TypeError("connection must be a sqlite3.Connection")
    if connection.in_transaction:
        raise KnowledgeSchemaError("knowledge_schema_requires_idle_connection")
    connection.execute("PRAGMA foreign_keys=ON")
    row = connection.execute("PRAGMA foreign_keys").fetchone()
    if row is None or row[0] != 1:
        raise KnowledgeSchemaError("sqlite_foreign_keys_unavailable")
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version > KNOWLEDGE_SCHEMA_VERSION:
        raise KnowledgeSchemaError("knowledge_schema_newer_than_runtime")

    def catalog(script: str):
        expected_connection = sqlite3.connect(":memory:")
        try:
            expected_connection.execute("PRAGMA foreign_keys=ON")
            expected_connection.executescript(script)
            return expected_connection.execute(
                "SELECT type,name,sql FROM sqlite_master WHERE name LIKE 'knowledge_%' "
                "AND type IN ('table','index','trigger','view') ORDER BY type,name"
            ).fetchall()
        finally:
            expected_connection.close()

    def actual_catalog():
        return connection.execute(
            "SELECT type,name,sql FROM sqlite_master WHERE name LIKE 'knowledge_%' "
            "AND type IN ('table','index','trigger','view') ORDER BY type,name"
        ).fetchall()

    def activation_state_is_consistent():
        invalid = connection.execute("""
            SELECT 1
            FROM knowledge_sources AS s
            WHERE s.status='active'
              AND NOT EXISTS (
                SELECT 1 FROM knowledge_source_activation AS a
                JOIN knowledge_generations AS g
                  ON g.source_id=a.source_id AND g.scope_id=a.scope_id
                 AND g.generation_id=a.generation_id AND g.state='active'
                WHERE a.source_id=s.source_id AND a.scope_id=s.scope_id
              )
            UNION ALL
            SELECT 1
            FROM knowledge_generations AS g
            WHERE g.state='active'
              AND NOT EXISTS (
                SELECT 1 FROM knowledge_source_activation AS a
                WHERE a.source_id=g.source_id AND a.scope_id=g.scope_id
                  AND a.generation_id=g.generation_id
              )
            UNION ALL
            SELECT 1
            FROM knowledge_source_activation AS a
            WHERE NOT EXISTS (
                SELECT 1 FROM knowledge_generations AS g
                WHERE g.source_id=a.source_id AND g.scope_id=a.scope_id
                  AND g.generation_id=a.generation_id AND g.state='active'
            )
            LIMIT 1
        """).fetchone()
        return invalid is None

    if version == KNOWLEDGE_SCHEMA_VERSION:
        if actual_catalog() != catalog(_SCHEMA_V1 + _SCHEMA_V2 + _SCHEMA_V3 + _SCHEMA_V4):
            raise KnowledgeSchemaError("knowledge_schema_v4_definition_mismatch")
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise KnowledgeSchemaError("knowledge_schema_foreign_key_check_failed")
        if not activation_state_is_consistent():
            raise KnowledgeSchemaError("knowledge_schema_activation_state_inconsistent")
        return version

    if version == 3:
        if actual_catalog() != catalog(_SCHEMA_V1 + _SCHEMA_V2 + _SCHEMA_V3):
            raise KnowledgeSchemaError("knowledge_schema_v3_definition_mismatch")
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise KnowledgeSchemaError("knowledge_schema_foreign_key_check_failed")
        if not activation_state_is_consistent():
            raise KnowledgeSchemaError("knowledge_schema_activation_state_inconsistent")
        migration = _SCHEMA_V4
        target = 4
        error_name = "knowledge_schema_v4_migration_failed"
    if version == 2:
        if actual_catalog() != catalog(_SCHEMA_V1 + _SCHEMA_V2):
            raise KnowledgeSchemaError("knowledge_schema_v2_definition_mismatch")
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise KnowledgeSchemaError("knowledge_schema_foreign_key_check_failed")
        if not activation_state_is_consistent():
            raise KnowledgeSchemaError("knowledge_schema_activation_state_inconsistent")
        migration = _SCHEMA_V3 + _SCHEMA_V4
        target = 4
        error_name = "knowledge_schema_v4_migration_failed"
    elif version == 1:
        if actual_catalog() != catalog(_SCHEMA_V1):
            raise KnowledgeSchemaError("knowledge_schema_v1_definition_mismatch")
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise KnowledgeSchemaError("knowledge_schema_foreign_key_check_failed")
        if not activation_state_is_consistent():
            raise KnowledgeSchemaError("knowledge_schema_activation_state_inconsistent")
        migration = _SCHEMA_V2 + _SCHEMA_V3 + _SCHEMA_V4
        target = 4
        error_name = "knowledge_schema_v4_migration_failed"
    elif version == 0:
        partial = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'knowledge_%' LIMIT 1"
        ).fetchone()
        if partial is not None:
            raise KnowledgeSchemaError("partial_or_unversioned_knowledge_schema")
        migration = _SCHEMA_V1 + _SCHEMA_V2 + _SCHEMA_V3 + _SCHEMA_V4
        target = 4
        error_name = "knowledge_schema_migration_failed"
    else:
        raise KnowledgeSchemaError("knowledge_schema_version_unsupported")

    try:
        connection.executescript(
            "BEGIN IMMEDIATE;\n" + migration
            + f"\nPRAGMA user_version={target};\nCOMMIT;"
        )
    except sqlite3.Error as exc:
        if connection.in_transaction:
            connection.rollback()
        raise KnowledgeSchemaError(error_name) from exc
    if connection.execute("PRAGMA foreign_key_check").fetchall():
        raise KnowledgeSchemaError("knowledge_schema_foreign_key_check_failed")
    if actual_catalog() != catalog(_SCHEMA_V1 + _SCHEMA_V2 + _SCHEMA_V3 + _SCHEMA_V4):
        raise KnowledgeSchemaError("knowledge_schema_post_migration_definition_mismatch")
    if not activation_state_is_consistent():
        raise KnowledgeSchemaError("knowledge_schema_post_migration_activation_state_inconsistent")
    return target
