"""Tenant-scoped, versioned SQLite conversation persistence.

This store persists conversation data only. It does not authenticate callers;
the application must pass the authenticated principal's stable owner_id.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import json
import hashlib

from core.structured_evidence import normalize_source_claims

from core.sqlite_file_security import prepare_private_sqlite_path
import time
import uuid
from typing import Any


MAX_OWNER_ID = 200
MAX_TITLE_CHARS = 160
MAX_USER_CHARS = 20_000
MAX_ASSISTANT_CHARS = 24_000
MAX_MESSAGES_PER_CONVERSATION = 5_000
VERIFICATION_SCHEMA = "yuki.verification-provenance.v1"
_VERIFICATION_FIELDS = {"schema", "citation_integrity", "independent_verifier", "semantic_entailment", "reason"}
_VERIFICATION_ENUMS = {
    "citation_integrity": {"passed", "failed", "not_run"},
    "independent_verifier": {"accepted", "rejected", "not_run", "unavailable"},
    "semantic_entailment": {"not_proven"},
    "reason": {"independent_verifier_accepted", "citation_integrity_failed", "independent_verifier_rejected", "verifier_not_configured", "verifier_unavailable", "no_claims_requiring_check", "direct_application_response", "generation_failed", "generation_cancelled", "audit_persistence_failed", "legacy_metadata_missing"},
}

def _normalize_verification(value: Any) -> dict[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != _VERIFICATION_FIELDS:
        raise ValueError("verification metadata has an invalid schema.")
    if value.get("schema") != VERIFICATION_SCHEMA:
        raise ValueError("verification metadata schema is unsupported.")
    normalized = {}
    for field, allowed in _VERIFICATION_ENUMS.items():
        item = value.get(field)
        if not isinstance(item, str) or item not in allowed:
            raise ValueError("verification metadata field is invalid.")
        normalized[field] = item
    normalized["schema"] = VERIFICATION_SCHEMA
    return normalized

def _read_verification(raw: str | None) -> dict[str, str] | None:
    if raw is None:
        return None
    try:
        return _normalize_verification(json.loads(raw))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("stored verification provenance is malformed.") from exc
def _legacy_verification() -> dict[str, str]:
    return {
        "schema": VERIFICATION_SCHEMA,
        "citation_integrity": "not_run",
        "independent_verifier": "not_run",
        "semantic_entailment": "not_proven",
        "reason": "legacy_metadata_missing",
    }


class ConversationError(RuntimeError):
    """Base error for conversation persistence."""


class ConversationNotFound(ConversationError):
    """Conversation does not exist or is not owned by the requesting user."""


class ConversationConflict(ConversationError):
    """Optimistic version or idempotency conflict."""


class ConversationIntegrityError(ConversationError, ValueError):
    """Persisted conversation data failed an integrity check."""


class ConversationStore:
    """SQLite conversation store with owner scoping and optimistic concurrency."""

    def __init__(self, database_path: str | Path):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path must be a non-empty path.")
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS conversations (
                    conversation_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0 CHECK(version >= 0),
                    archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0, 1))
                );
                CREATE INDEX IF NOT EXISTS idx_conversations_owner_updated
                    ON conversations(owner_id, archived, updated_at DESC);
                CREATE TABLE IF NOT EXISTS conversation_messages (
                    message_id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
                    sequence INTEGER NOT NULL CHECK(sequence > 0),
                    role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
                    content TEXT NOT NULL,
                    verification_json TEXT,
                    verification_answer_sha256 TEXT,
                    idempotency_key TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(conversation_id, sequence),
                    UNIQUE(conversation_id, idempotency_key)
                );
                CREATE INDEX IF NOT EXISTS idx_conversation_messages_order
                    ON conversation_messages(conversation_id, sequence);

                CREATE TABLE IF NOT EXISTS conversation_message_claims (
                    message_id TEXT PRIMARY KEY REFERENCES conversation_messages(message_id) ON DELETE CASCADE,
                    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
                    owner_id TEXT NOT NULL,
                    claims_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_message_claims_owner_conversation
                    ON conversation_message_claims(owner_id, conversation_id, created_at);
                CREATE TABLE IF NOT EXISTS conversation_generation_leases (
                    conversation_id TEXT PRIMARY KEY REFERENCES conversations(conversation_id) ON DELETE CASCADE,
                    owner_id TEXT NOT NULL,
                    lease_token TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_generation_leases_expiry ON conversation_generation_leases(expires_at);

                CREATE TABLE IF NOT EXISTS conversation_generation_runs (
                    generation_id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
                    owner_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    user_message_id TEXT NOT NULL UNIQUE REFERENCES conversation_messages(message_id) ON DELETE CASCADE,
                    status TEXT NOT NULL CHECK(status IN ('running', 'completed', 'interrupted', 'failed', 'cancelled')),
                    checkpoint TEXT NOT NULL DEFAULT '{}',
                    started_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    finished_at TEXT,
                    request_fingerprint TEXT,
                    UNIQUE(conversation_id, request_id)
                );
                CREATE INDEX IF NOT EXISTS idx_generation_runs_owner_status
                    ON conversation_generation_runs(owner_id, status, updated_at);
                CREATE TABLE IF NOT EXISTS conversation_memory_operations (
                    owner_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
                    request_id TEXT NOT NULL,
                    operation TEXT NOT NULL CHECK(operation IN ('remember', 'forget', 'correct')),
                    fingerprint TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('started', 'completed', 'unknown')),
                    result_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(owner_id, conversation_id, request_id)
                );
                CREATE INDEX IF NOT EXISTS idx_memory_operations_status
                    ON conversation_memory_operations(owner_id, status, updated_at);
            """)
            message_columns = {row["name"] for row in db.execute("PRAGMA table_info(conversation_messages)")}
            if "verification_json" not in message_columns:
                db.execute("ALTER TABLE conversation_messages ADD COLUMN verification_json TEXT")
            if "verification_answer_sha256" not in message_columns:
                db.execute("ALTER TABLE conversation_messages ADD COLUMN verification_answer_sha256 TEXT")
            generation_columns = {row["name"] for row in db.execute("PRAGMA table_info(conversation_generation_runs)")}
            if "request_fingerprint" not in generation_columns:
                db.execute("ALTER TABLE conversation_generation_runs ADD COLUMN request_fingerprint TEXT")

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _owner(owner_id: str) -> str:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > MAX_OWNER_ID:
            raise ValueError("owner_id must be non-empty text of at most 200 characters.")
        return owner_id.strip()

    @staticmethod
    def _conversation(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "conversation_id": row["conversation_id"],
            "owner_id": row["owner_id"],
            "title": row["title"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "version": row["version"],
            "archived": bool(row["archived"]),
        }

    @staticmethod
    def _message(row: sqlite3.Row) -> dict[str, Any]:
        verification_raw = row["verification_json"] if "verification_json" in row.keys() else None
        verification_digest = (
            row["verification_answer_sha256"]
            if "verification_answer_sha256" in row.keys() else None
        )
        try:
            verification = _read_verification(verification_raw)
        except ValueError as exc:
            raise ConversationIntegrityError("stored verification provenance is malformed.") from exc
        if row["role"] == "assistant" and verification is not None:
            # Existing rows created before answer binding are explicitly
            # downgraded. New provenance is released only when its digest binds
            # it to the exact UTF-8 answer bytes stored in this message.
            if verification_digest is None:
                verification = _legacy_verification()
            elif (
                not isinstance(verification_digest, str)
                or len(verification_digest) != 64
                or any(char not in "0123456789abcdef" for char in verification_digest)
                or hashlib.sha256(row["content"].encode("utf-8")).hexdigest()
                   != verification_digest
            ):
                raise ConversationIntegrityError("stored verification provenance does not match its answer content.")
        elif verification_digest is not None:
            raise ConversationIntegrityError("answer digest exists without assistant verification provenance.")
        return {
            "message_id": row["message_id"],
            "conversation_id": row["conversation_id"],
            "sequence": row["sequence"],
            "role": row["role"],
            "content": row["content"],
            "verification": verification or (_legacy_verification() if row["role"] == "assistant" else None),
            "created_at": row["created_at"],
            **ConversationStore._memory_status_from_row(row),
        }

    @staticmethod
    def _memory_status_from_row(row: sqlite3.Row) -> dict[str, str]:
        # History metadata is derived only from the durable operation receipt.
        # Never infer a mutation outcome from assistant prose.
        if "memory_operation_status" not in row.keys() or row["memory_operation_status"] is None:
            return {}
        if row["memory_operation_status"] != "completed":
            return {"memory_status": "outcome_unknown"}
        try:
            result = json.loads(row["memory_result_json"]) if row["memory_result_json"] is not None else None
        except (TypeError, ValueError, json.JSONDecodeError):
            return {"memory_status": "outcome_unknown"}
        if not isinstance(result, dict) or type(result.get("changed")) is not bool:
            return {"memory_status": "outcome_unknown"}
        operation = row["memory_operation"]
        if operation == "remember":
            status = "saved" if result["changed"] else "not_saved"
        elif operation in {"forget", "correct"}:
            status = operation if result["changed"] else "not_found"
        else:
            status = "outcome_unknown"
        return {"memory_status": status}

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA busy_timeout=10000")
            yield db
        finally:
            db.close()

    def create_conversation(self, *, owner_id: str, title: str = "New conversation") -> dict[str, Any]:
        owner = self._owner(owner_id)
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > MAX_TITLE_CHARS:
            raise ValueError("title must be non-empty text of at most 160 characters.")
        now, conversation_id = self._now(), str(uuid.uuid4())
        with self._connect() as db:
            db.execute(
                """INSERT INTO conversations
                   (conversation_id, owner_id, title, created_at, updated_at, version, archived)
                   VALUES (?, ?, ?, ?, ?, 0, 0)""",
                (conversation_id, owner, title.strip(), now, now),
            )
            row = db.execute(
                "SELECT * FROM conversations WHERE conversation_id=?", (conversation_id,)
            ).fetchone()
        return self._conversation(row)

    def get_conversation(self, *, owner_id: str, conversation_id: str) -> dict[str, Any]:
        owner = self._owner(owner_id)
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("conversation_id must be non-empty text.")
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM conversations WHERE conversation_id=? AND owner_id=?",
                (conversation_id, owner),
            ).fetchone()
        if row is None:
            raise ConversationNotFound("conversation not found.")
        return self._conversation(row)

    def begin_memory_operation(
        self, *, owner_id: str, conversation_id: str, request_id: str,
        operation: str, fingerprint: str, lease_token: str,
    ) -> dict[str, Any]:
        """Durably reserve a memory mutation before touching its external store.

        A surviving 'started' receipt is deliberately never auto-replayed: the
        memory backend may have committed immediately before a process crash.
        """
        owner = self._owner(owner_id)
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 160:
            raise ValueError("request_id must be non-empty text of at most 160 characters.")
        if operation not in {"remember", "forget", "correct"}:
            raise ValueError("unsupported memory operation.")
        if not isinstance(fingerprint, str) or len(fingerprint) != 64 or any(c not in "0123456789abcdef" for c in fingerprint):
            raise ValueError("fingerprint must be a lowercase SHA-256 digest.")
        if not isinstance(lease_token, str) or not lease_token.strip() or len(lease_token) > 200:
            raise ValueError("lease_token must be non-empty text of at most 200 characters.")
        now = self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                conversation = db.execute(
                    "SELECT 1 FROM conversations WHERE conversation_id=? AND owner_id=? AND archived=0",
                    (conversation_id, owner),
                ).fetchone()
                if conversation is None:
                    raise ConversationNotFound("conversation not found.")
                lease = db.execute(
                    """SELECT 1 FROM conversation_generation_leases
                       WHERE conversation_id=? AND owner_id=? AND lease_token=? AND expires_at>?""",
                    (conversation_id, owner, lease_token.strip(), time.time()),
                ).fetchone()
                if lease is None:
                    raise ConversationConflict("generation lease is no longer owned; memory operation was not started.")
                existing = db.execute(
                    """SELECT * FROM conversation_memory_operations
                       WHERE owner_id=? AND conversation_id=? AND request_id=?""",
                    (owner, conversation_id, request_id.strip()),
                ).fetchone()
                if existing is not None:
                    if existing["operation"] != operation or existing["fingerprint"] != fingerprint:
                        raise ConversationConflict("memory operation request ID was reused with different content.")
                    db.commit()
                    return {
                        "created": False, "status": existing["status"],
                        "result": json.loads(existing["result_json"]) if existing["result_json"] else None,
                    }
                db.execute(
                    """INSERT INTO conversation_memory_operations
                       (owner_id, conversation_id, request_id, operation, fingerprint,
                        status, result_json, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, 'started', NULL, ?, ?)""",
                    (owner, conversation_id, request_id.strip(), operation, fingerprint, now, now),
                )
                db.commit()
                return {"created": True, "status": "started", "result": None}
            except Exception:
                db.rollback()
                raise

    def finish_memory_operation(
        self, *, owner_id: str, conversation_id: str, request_id: str,
        status: str, result: dict[str, Any] | None, lease_token: str,
    ) -> dict[str, Any]:
        """Finalize a memory receipt only while the generation lease is current."""
        owner = self._owner(owner_id)
        if status not in {"completed", "unknown"}:
            raise ValueError("memory operation status must be completed or unknown.")
        if result is not None and (not isinstance(result, dict) or len(json.dumps(result)) > 4096):
            raise ValueError("memory operation result must be a small JSON object.")
        if not isinstance(lease_token, str) or not lease_token.strip() or len(lease_token) > 200:
            raise ValueError("lease_token must be non-empty text of at most 200 characters.")
        now = self._now()
        result_json = json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False) if result is not None else None
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                lease = db.execute(
                    """SELECT 1 FROM conversation_generation_leases
                       WHERE conversation_id=? AND owner_id=? AND lease_token=? AND expires_at>?""",
                    (conversation_id, owner, lease_token.strip(), time.time()),
                ).fetchone()
                if lease is None:
                    raise ConversationConflict("generation lease is no longer owned; memory receipt was not finalized.")
                cursor = db.execute(
                    """UPDATE conversation_memory_operations
                       SET status=?, result_json=?, updated_at=?
                       WHERE owner_id=? AND conversation_id=? AND request_id=? AND status='started'""",
                    (status, result_json, now, owner, conversation_id, request_id),
                )
                if cursor.rowcount != 1:
                    existing = db.execute(
                        """SELECT status, result_json FROM conversation_memory_operations
                           WHERE owner_id=? AND conversation_id=? AND request_id=?""",
                        (owner, conversation_id, request_id),
                    ).fetchone()
                    if (existing is None or existing["status"] != status
                            or existing["result_json"] != result_json):
                        raise ConversationConflict("memory operation receipt is missing or already finalized differently.")
                row = db.execute(
                    """SELECT status, result_json FROM conversation_memory_operations
                       WHERE owner_id=? AND conversation_id=? AND request_id=?""",
                    (owner, conversation_id, request_id),
                ).fetchone()
                db.commit()
                return {"status": row["status"], "result": json.loads(row["result_json"]) if row["result_json"] else None}
            except Exception:
                db.rollback()
                raise

    def get_memory_operation(self, *, owner_id: str, conversation_id: str, request_id: str) -> dict[str, Any] | None:
        owner = self._owner(owner_id)
        with self._connect() as db:
            row = db.execute(
                """SELECT operation, fingerprint, status, result_json, created_at, updated_at
                   FROM conversation_memory_operations
                   WHERE owner_id=? AND conversation_id=? AND request_id=?""",
                (owner, conversation_id, request_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "operation": row["operation"], "fingerprint": row["fingerprint"],
            "status": row["status"], "result": json.loads(row["result_json"]) if row["result_json"] else None,
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    def list_unresolved_memory_operations(
        self, *, owner_id: str, conversation_id: str, limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Inspect unresolved receipts for one owned conversation without replaying them."""
        owner = self._owner(owner_id)
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("conversation_id must be non-empty text.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        with self._connect() as db:
            owned = db.execute(
                "SELECT 1 FROM conversations WHERE conversation_id=? AND owner_id=?",
                (conversation_id, owner),
            ).fetchone()
            if owned is None:
                raise ConversationNotFound("conversation not found.")
            rows = db.execute(
                """SELECT mo.request_id, mo.operation, mo.status, mo.created_at, mo.updated_at
                   FROM conversation_memory_operations AS mo
                   JOIN conversations AS c ON c.conversation_id=mo.conversation_id
                   WHERE mo.owner_id=? AND mo.conversation_id=? AND c.owner_id=?
                     AND mo.status IN ('started', 'unknown')
                   ORDER BY mo.updated_at ASC, mo.request_id ASC LIMIT ?""",
                (owner, conversation_id, owner, limit),
            ).fetchall()
        # Deliberately omit fingerprints and result payloads. This endpoint is
        # review-only: it provides no operation that can replay or finalize a receipt.
        return [{
            "request_id": row["request_id"],
            "operation": row["operation"],
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        } for row in rows]

    def list_conversations(self, *, owner_id: str, limit: int = 50, include_archived: bool = False):
        owner = self._owner(owner_id)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        with self._connect() as db:
            rows = db.execute(
                """SELECT * FROM conversations
                   WHERE owner_id=? AND (?=1 OR archived=0)
                   ORDER BY updated_at DESC, conversation_id LIMIT ?""",
                (owner, int(bool(include_archived)), limit),
            ).fetchall()
        return [self._conversation(row) for row in rows]

    def append_message(
        self, *, owner_id: str, conversation_id: str, role: str, content: str,
        idempotency_key: str, expected_version: int | None = None,
        generation_request_id: str | None = None, request_fingerprint: str | None = None,
        lease_token: str | None = None, verification: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        owner = self._owner(owner_id)
        if not isinstance(role, str) or role not in {"user", "assistant"}:
            raise ValueError("role must be user or assistant.")
        maximum = MAX_USER_CHARS if role == "user" else MAX_ASSISTANT_CHARS
        if not isinstance(content, str) or not content.strip() or len(content) > maximum:
            raise ValueError(f"content must be non-empty text of at most {maximum} characters.")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200:
            raise ValueError("idempotency_key must be non-empty text of at most 200 characters.")
        if generation_request_id is not None and (role != "user" or not isinstance(generation_request_id, str) or not generation_request_id.strip() or len(generation_request_id) > 160):
            raise ValueError("generation_request_id must be non-empty text for user messages.")
        if request_fingerprint is not None and (
            generation_request_id is None or role != "user"
            or not isinstance(request_fingerprint, str) or len(request_fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in request_fingerprint)
        ):
            raise ValueError("request_fingerprint must be a lowercase SHA-256 digest bound to a generation request.")
        if lease_token is not None and (role != "assistant" or not isinstance(lease_token, str) or not lease_token.strip() or len(lease_token) > 200):
            raise ValueError("lease_token must be non-empty text for fenced assistant messages.")
        if expected_version is not None and (type(expected_version) is not int or expected_version < 0):
            raise ValueError("expected_version must be a non-negative integer.")
        if verification is not None and role != "assistant":
            raise ValueError("verification metadata is only valid for assistant messages.")
        if role == "assistant" and verification is None:
            verification = _legacy_verification()
        normalized_verification = _normalize_verification(verification)
        verification_json = json.dumps(normalized_verification, sort_keys=True, separators=(",", ":")) if normalized_verification is not None else None
        verification_answer_sha256 = (
            hashlib.sha256(content.encode("utf-8")).hexdigest()
            if normalized_verification is not None else None
        )
        now, message_id = self._now(), str(uuid.uuid4())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                conversation = db.execute(
                    "SELECT * FROM conversations WHERE conversation_id=? AND owner_id=?",
                    (conversation_id, owner),
                ).fetchone()
                if conversation is None:
                    raise ConversationNotFound("conversation not found.")
                if conversation["archived"]:
                    raise ConversationConflict("conversation is archived.")
                if lease_token is not None:
                    lease = db.execute(
                        """SELECT 1 FROM conversation_generation_leases
                           WHERE conversation_id=? AND owner_id=? AND lease_token=? AND expires_at>?""",
                        (conversation_id, owner, lease_token.strip(), time.time()),
                    ).fetchone()
                    if lease is None:
                        raise ConversationConflict("generation lease is no longer owned; assistant message was not persisted.")
                previous = db.execute(
                    """SELECT * FROM conversation_messages
                       WHERE conversation_id=? AND idempotency_key=?""",
                    (conversation_id, idempotency_key.strip()),
                ).fetchone()
                if previous is not None:
                    if previous["role"] != role or previous["content"] != content:
                        raise ConversationConflict("idempotency key was reused with different message content.")
                    if request_fingerprint is not None:
                        prior_generation = db.execute(
                            "SELECT request_fingerprint FROM conversation_generation_runs WHERE conversation_id=? AND request_id=?",
                            (conversation_id, generation_request_id.strip()),
                        ).fetchone()
                        if prior_generation is None or prior_generation["request_fingerprint"] != request_fingerprint:
                            raise ConversationConflict("request ID was reused with different execution context.")
                    db.commit()
                    return {
                        "message": self._message(previous),
                        "version": conversation["version"],
                        "created": False,
                    }
                if expected_version is not None and conversation["version"] != expected_version:
                    raise ConversationConflict("conversation version changed; reload before retrying.")
                if conversation["version"] >= MAX_MESSAGES_PER_CONVERSATION:
                    raise ConversationConflict("conversation message limit reached.")
                sequence = conversation["version"] + 1
                db.execute(
                    """INSERT INTO conversation_messages
                       (message_id, conversation_id, sequence, role, content, verification_json,
                        verification_answer_sha256, idempotency_key, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (message_id, conversation_id, sequence, role, content, verification_json,
                     verification_answer_sha256, idempotency_key.strip(), now),
                )
                title = conversation["title"]
                if role == "user" and sequence == 1 and title == "New conversation":
                    title = " ".join(content.strip().split())[:MAX_TITLE_CHARS]
                db.execute(
                    """UPDATE conversations SET title=?, updated_at=?, version=?
                       WHERE conversation_id=? AND owner_id=?""",
                    (title, now, sequence, conversation_id, owner),
                )
                if generation_request_id is not None:
                    db.execute(
                        """INSERT INTO conversation_generation_runs
                           (generation_id, conversation_id, owner_id, request_id, user_message_id,
                            status, checkpoint, started_at, updated_at, request_fingerprint)
                           VALUES (?, ?, ?, ?, ?, 'running', '{}', ?, ?, ?)""",
                        (str(uuid.uuid4()), conversation_id, owner, generation_request_id.strip(),
                         message_id, now, now, request_fingerprint),
                    )
                row = db.execute(
                    "SELECT * FROM conversation_messages WHERE message_id=?", (message_id,)
                ).fetchone()
                db.commit()
                return {"message": self._message(row), "version": sequence, "created": True}
            except Exception:
                db.rollback()
                raise

    def list_messages(
        self, *, owner_id: str, conversation_id: str, limit: int = 100,
        after_sequence: int | None = None,
    ) -> list[dict[str, Any]]:
        owner = self._owner(owner_id)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be an integer from 1 to 200.")
        if after_sequence is not None and (type(after_sequence) is not int or after_sequence < 0):
            raise ValueError("after_sequence must be a non-negative integer.")
        with self._connect() as db:
            exists = db.execute(
                "SELECT 1 FROM conversations WHERE conversation_id=? AND owner_id=?",
                (conversation_id, owner),
            ).fetchone()
            if exists is None:
                raise ConversationNotFound("conversation not found.")
            if after_sequence is None:
                rows = db.execute(
                    """SELECT m.*,
                              mo.operation AS memory_operation,
                              mo.status AS memory_operation_status,
                              mo.result_json AS memory_result_json
                       FROM (
                           SELECT * FROM conversation_messages
                           WHERE conversation_id=? ORDER BY sequence DESC LIMIT ?
                       ) AS m
                       LEFT JOIN conversation_generation_runs AS gr
                         ON m.role='assistant' AND gr.user_message_id=(
                             SELECT u.message_id FROM conversation_messages AS u
                             WHERE u.conversation_id=m.conversation_id AND u.role='user'
                               AND u.sequence<m.sequence
                             ORDER BY u.sequence DESC LIMIT 1
                         )
                       LEFT JOIN conversation_memory_operations AS mo
                         ON mo.owner_id=? AND mo.conversation_id=m.conversation_id
                            AND mo.request_id=gr.request_id
                       ORDER BY m.sequence ASC""",
                    (conversation_id, limit, owner),
                ).fetchall()
            else:
                rows = db.execute(
                    """SELECT m.*,
                              mo.operation AS memory_operation,
                              mo.status AS memory_operation_status,
                              mo.result_json AS memory_result_json
                       FROM conversation_messages AS m
                       LEFT JOIN conversation_generation_runs AS gr
                         ON m.role='assistant' AND gr.user_message_id=(
                             SELECT u.message_id FROM conversation_messages AS u
                             WHERE u.conversation_id=m.conversation_id AND u.role='user'
                               AND u.sequence<m.sequence
                             ORDER BY u.sequence DESC LIMIT 1
                         )
                       LEFT JOIN conversation_memory_operations AS mo
                         ON mo.owner_id=? AND mo.conversation_id=m.conversation_id
                            AND mo.request_id=gr.request_id
                       WHERE m.conversation_id=? AND m.sequence>?
                       ORDER BY m.sequence ASC LIMIT ?""",
                    (owner, conversation_id, after_sequence, limit),
                ).fetchall()
        return [self._message(row) for row in rows]



    def record_message_claims(
        self,
        *,
        owner_id: str,
        conversation_id: str,
        message_id: str,
        claims: Any,
    ) -> dict[str, Any]:
        """Persist explicit application-authored claims for one owned message.

        This API never extracts claims from message content. A claim record is
        immutable once created; callers may repeat the exact payload idempotently.
        """
        owner = self._owner(owner_id)
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("conversation_id must be non-empty text.")
        if not isinstance(message_id, str) or not message_id.strip() or len(message_id) > 128:
            raise ValueError("message_id must be non-empty bounded text.")
        normalized = normalize_source_claims("conversation_continuity", claims, max_claims=32)
        canonical = [{
            "claim_key": item["claim_key"],
            "claim_value": item["claim_value"],
            "text": item["text"],
        } for item in normalized]
        payload = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        now = self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                source = db.execute(
                    """SELECT m.message_id FROM conversation_messages m
                       JOIN conversations c ON c.conversation_id=m.conversation_id
                       WHERE m.message_id=? AND m.conversation_id=? AND c.owner_id=?""",
                    (message_id, conversation_id, owner),
                ).fetchone()
                if source is None:
                    raise ConversationNotFound("source message not found in the authenticated conversation.")
                previous = db.execute(
                    "SELECT claims_json FROM conversation_message_claims WHERE message_id=?",
                    (message_id,),
                ).fetchone()
                if previous is not None:
                    if previous["claims_json"] != payload:
                        raise ConversationConflict("explicit claim record already exists and is immutable.")
                    db.commit()
                    return {"message_id": message_id, "claim_count": len(canonical), "created": False}
                db.execute(
                    """INSERT INTO conversation_message_claims
                       (message_id, conversation_id, owner_id, claims_json, created_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (message_id, conversation_id, owner, payload, now),
                )
                db.commit()
                return {"message_id": message_id, "claim_count": len(canonical), "created": True}
            except Exception:
                db.rollback()
                raise

    def list_message_claims(
        self,
        *,
        owner_id: str,
        conversation_id: str,
        message_ids: Any,
        limit: int = 32,
    ) -> tuple[dict[str, Any], ...]:
        """Read claims only for exact owned messages selected by the caller."""
        owner = self._owner(owner_id)
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("conversation_id must be non-empty text.")
        if not isinstance(message_ids, (list, tuple)) or len(message_ids) > 200:
            raise ValueError("message_ids must be a bounded list or tuple.")
        if any(not isinstance(item, str) or not item.strip() or len(item) > 128 for item in message_ids):
            raise ValueError("message_ids must contain bounded non-empty identifiers.")
        if type(limit) is not int or not 1 <= limit <= 32:
            raise ValueError("limit must be an integer from 1 to 32.")
        if not message_ids:
            return ()
        placeholders = ",".join("?" for _ in message_ids)
        with self._connect() as db:
            rows = db.execute(
                f"""SELECT mc.message_id, mc.claims_json, m.sequence
                    FROM conversation_message_claims mc
                    JOIN conversation_messages m ON m.message_id=mc.message_id
                    JOIN conversations c ON c.conversation_id=mc.conversation_id
                    WHERE mc.owner_id=? AND mc.conversation_id=? AND c.owner_id=?
                      AND m.message_id IN ({placeholders})
                    ORDER BY m.sequence ASC LIMIT 200""",
                (owner, conversation_id, owner, *message_ids),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            try:
                stored = json.loads(row["claims_json"])
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ConversationError("stored explicit continuity claims are malformed.") from exc
            remaining = limit - len(result)
            if remaining <= 0:
                break
            normalized = normalize_source_claims(
                "conversation_continuity", stored, max_claims=32,
            )
            result.extend({
                "claim_key": item["claim_key"],
                "claim_value": item["claim_value"],
                "text": item["text"],
                "source_record_id": row["message_id"],
                "source_sequence": row["sequence"],
            } for item in normalized[:remaining])
        if len(result) > limit:
            raise ConversationError("stored explicit continuity claims exceed the read limit.")
        return tuple(result)

    def acquire_generation_lease(self, *, owner_id: str, conversation_id: str, lease_token: str, ttl_seconds: int = 600) -> dict[str, Any]:
        """Atomically claim one conversation's generation slot across processes."""
        owner = self._owner(owner_id)
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("conversation_id must be non-empty text.")
        if not isinstance(lease_token, str) or not lease_token.strip() or len(lease_token) > 200:
            raise ValueError("lease_token must be non-empty text of at most 200 characters.")
        if type(ttl_seconds) is not int or not 5 <= ttl_seconds <= 3600:
            raise ValueError("ttl_seconds must be an integer from 5 to 3600.")
        now = time.time()
        expires_at = now + ttl_seconds
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                conversation = db.execute(
                    "SELECT archived FROM conversations WHERE conversation_id=? AND owner_id=?",
                    (conversation_id, owner),
                ).fetchone()
                if conversation is None:
                    raise ConversationNotFound("conversation not found.")
                if conversation["archived"]:
                    raise ConversationConflict("conversation is archived.")
                current = db.execute(
                    "SELECT expires_at FROM conversation_generation_leases WHERE conversation_id=?",
                    (conversation_id,),
                ).fetchone()
                if current is not None and current["expires_at"] > now:
                    raise ConversationConflict("another generation is already active for this conversation.")
                db.execute(
                    """INSERT INTO conversation_generation_leases
                       (conversation_id, owner_id, lease_token, expires_at) VALUES (?, ?, ?, ?)
                       ON CONFLICT(conversation_id) DO UPDATE SET
                         owner_id=excluded.owner_id, lease_token=excluded.lease_token,
                         expires_at=excluded.expires_at""",
                    (conversation_id, owner, lease_token.strip(), expires_at),
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"conversation_id": conversation_id, "expires_at": expires_at}


    def renew_generation_lease(
        self, *, owner_id: str, conversation_id: str, lease_token: str,
        ttl_seconds: int = 600,
    ) -> dict[str, Any] | None:
        """Extend a live lease without allowing expired or superseded workers to revive it.

        A renewal is conditional on the same owner/token and an expiry strictly
        later than the current clock. Once expired, a worker must reacquire a
        fresh lease and cannot use renewal to reclaim ownership.
        """
        owner = self._owner(owner_id)
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("conversation_id must be non-empty text.")
        if not isinstance(lease_token, str) or not lease_token.strip() or len(lease_token) > 200:
            raise ValueError("lease_token must be non-empty text of at most 200 characters.")
        if type(ttl_seconds) is not int or not 5 <= ttl_seconds <= 3600:
            raise ValueError("ttl_seconds must be an integer from 5 to 3600.")
        now = time.time()
        expires_at = now + ttl_seconds
        with self._connect() as db:
            cursor = db.execute(
                """UPDATE conversation_generation_leases
                   SET expires_at=?
                   WHERE conversation_id=? AND owner_id=? AND lease_token=?
                     AND expires_at>?""",
                (expires_at, conversation_id, owner, lease_token.strip(), now),
            )
            if cursor.rowcount != 1:
                return None
        return {"conversation_id": conversation_id, "expires_at": expires_at}


    def release_generation_lease(self, *, owner_id: str, conversation_id: str, lease_token: str) -> bool:
        """Release only a lease matching its owner and unique fencing token."""
        owner = self._owner(owner_id)
        if not isinstance(lease_token, str) or not lease_token.strip():
            raise ValueError("lease_token must be non-empty text.")
        with self._connect() as db:
            cursor = db.execute(
                """DELETE FROM conversation_generation_leases
                   WHERE conversation_id=? AND owner_id=? AND lease_token=?""",
                (conversation_id, owner, lease_token.strip()),
            )
            return cursor.rowcount == 1


    def update_generation_checkpoint(
        self, *, owner_id: str, conversation_id: str, request_id: str,
        checkpoint: dict[str, Any], lease_token: str | None = None,
    ) -> bool:
        """Persist a bounded, non-sensitive execution checkpoint for recovery."""
        owner = self._owner(owner_id)
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 160:
            raise ValueError("request_id must be non-empty text of at most 160 characters.")
        if not isinstance(checkpoint, dict) or len(checkpoint) > 16:
            raise ValueError("checkpoint must be a small object.")
        import json
        encoded = json.dumps(checkpoint, ensure_ascii=True, separators=(",", ":"))
        if len(encoded) > 4096:
            raise ValueError("checkpoint exceeds 4096 characters.")
        if lease_token is not None and (
            not isinstance(lease_token, str) or not lease_token.strip() or len(lease_token) > 200
        ):
            raise ValueError("lease_token must be non-empty text of at most 200 characters.")
        with self._connect() as db:
            if lease_token is None:
                cursor = db.execute(
                    """UPDATE conversation_generation_runs
                       SET checkpoint=?, updated_at=?
                       WHERE owner_id=? AND conversation_id=? AND request_id=? AND status='running'""",
                    (encoded, self._now(), owner, conversation_id, request_id.strip()),
                )
            else:
                cursor = db.execute(
                    """UPDATE conversation_generation_runs
                       SET checkpoint=?, updated_at=?
                       WHERE owner_id=? AND conversation_id=? AND request_id=? AND status='running'
                         AND EXISTS (
                           SELECT 1 FROM conversation_generation_leases
                           WHERE conversation_id=? AND owner_id=? AND lease_token=? AND expires_at>?
                         )""",
                    (encoded, self._now(), owner, conversation_id, request_id.strip(),
                     conversation_id, owner, lease_token.strip(), time.time()),
                )
            if lease_token is not None and cursor.rowcount != 1:
                raise ConversationConflict("generation lease is no longer owned; checkpoint was not persisted.")
            return cursor.rowcount == 1

    def finish_generation(
        self, *, owner_id: str, conversation_id: str, request_id: str,
        status: str, lease_token: str | None = None,
    ) -> bool:
        owner = self._owner(owner_id)
        if status not in {"completed", "interrupted", "failed", "cancelled"}:
            raise ValueError("invalid generation terminal status.")
        if lease_token is not None and (
            not isinstance(lease_token, str) or not lease_token.strip() or len(lease_token) > 200
        ):
            raise ValueError("lease_token must be non-empty text of at most 200 characters.")
        now = self._now()
        with self._connect() as db:
            if lease_token is None:
                cursor = db.execute(
                    """UPDATE conversation_generation_runs
                       SET status=?, updated_at=?, finished_at=?
                       WHERE owner_id=? AND conversation_id=? AND request_id=? AND status='running'""",
                    (status, now, now, owner, conversation_id, request_id.strip()),
                )
            else:
                cursor = db.execute(
                    """UPDATE conversation_generation_runs
                       SET status=?, updated_at=?, finished_at=?
                       WHERE owner_id=? AND conversation_id=? AND request_id=? AND status='running'
                         AND EXISTS (
                           SELECT 1 FROM conversation_generation_leases
                           WHERE conversation_id=? AND owner_id=? AND lease_token=? AND expires_at>?
                         )""",
                    (status, now, now, owner, conversation_id, request_id.strip(),
                     conversation_id, owner, lease_token.strip(), time.time()),
                )
            if lease_token is not None and cursor.rowcount != 1:
                raise ConversationConflict("generation lease is no longer owned; generation state was not finalized.")
            return cursor.rowcount == 1

    def list_interrupted_generations(
        self, *, owner_id: str, conversation_id: str | None = None, limit: int = 100,
    ) -> list[dict[str, Any]]:
        owner = self._owner(owner_id)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        with self._connect() as db:
            if conversation_id is None:
                rows = db.execute(
                    """SELECT * FROM conversation_generation_runs
                       WHERE owner_id=? AND status='running'
                       ORDER BY started_at LIMIT ?""", (owner, limit)
                ).fetchall()
            else:
                rows = db.execute(
                    """SELECT * FROM conversation_generation_runs
                       WHERE owner_id=? AND conversation_id=? AND status='running'
                       ORDER BY started_at LIMIT ?""", (owner, conversation_id, limit)
                ).fetchall()
        import json
        return [{
            "generation_id": row["generation_id"], "conversation_id": row["conversation_id"],
            "request_id": row["request_id"], "user_message_id": row["user_message_id"],
            "status": row["status"], "checkpoint": json.loads(row["checkpoint"]),
            "started_at": row["started_at"], "updated_at": row["updated_at"],
        } for row in rows]

    def list_tool_recovery_status(
        self, *, owner_id: str, conversation_id: str, limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return bounded, owner-scoped tool recovery summaries without replay controls."""
        owner = self._owner(owner_id)
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("conversation_id must be non-empty text.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        with self._connect() as db:
            owned = db.execute(
                "SELECT 1 FROM conversations WHERE conversation_id=? AND owner_id=?",
                (conversation_id, owner),
            ).fetchone()
            if owned is None:
                raise ConversationNotFound("conversation not found.")
            rows = db.execute(
                """SELECT request_id, status, checkpoint, started_at, updated_at
                   FROM conversation_generation_runs
                   WHERE owner_id=? AND conversation_id=?
                     AND status IN ('interrupted', 'failed', 'cancelled')
                   ORDER BY updated_at DESC, request_id ASC LIMIT ?""",
                (owner, conversation_id, limit),
            ).fetchall()
        results = []
        for row in rows:
            try:
                checkpoint = json.loads(row["checkpoint"])
                recovery = checkpoint.get("tool_recovery") if isinstance(checkpoint, dict) else None
            except (TypeError, ValueError, json.JSONDecodeError):
                recovery = None
            if not isinstance(recovery, dict):
                continue
            counts = {}
            valid = True
            for key in ("call_count", "completed_count", "recoverable_result_count",
                        "prepared_count", "claimed_count", "started_count", "unknown_count"):
                value = recovery.get(key)
                if type(value) is not int or value < 0 or value > 1000:
                    valid = False
                    break
                counts[key] = value
            state = recovery.get("state")
            if state not in {
                "operator_review_required",
                "completed_result_unavailable_operator_review",
                "all_tool_calls_completed_with_results",
                "no_tool_call_started",
                "partially_completed_or_unresolved",
                "no_tool_calls_recorded",
            }:
                valid = False
            results.append({
                "request_id": row["request_id"],
                "generation_status": row["status"],
                "state": state if valid else "outcome_unknown",
                "counts": counts if valid else {},
                "automatic_replay": False,
                "started_at": row["started_at"],
                "updated_at": row["updated_at"],
            })
        return results
    def archive_conversation(self, *, owner_id: str, conversation_id: str) -> dict[str, Any]:
        owner = self._owner(owner_id)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "UPDATE conversations SET archived=1, updated_at=? WHERE conversation_id=? AND owner_id=?",
                (self._now(), conversation_id, owner),
            )
            if cursor.rowcount != 1:
                db.rollback()
                raise ConversationNotFound("conversation not found.")
            row = db.execute(
                "SELECT * FROM conversations WHERE conversation_id=?", (conversation_id,)
            ).fetchone()
            db.commit()
        return self._conversation(row)
