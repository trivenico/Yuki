"""Tenant-scoped, versioned SQLite conversation persistence.

This store persists conversation data only. It does not authenticate callers;
the application must pass the authenticated principal's stable owner_id.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import hashlib
import sqlite3
import json
import re
import unicodedata

from core.sqlite_file_security import prepare_private_sqlite_path
import time
import uuid
from typing import Any


MAX_OWNER_ID = 200
MAX_TITLE_CHARS = 160
MAX_USER_CHARS = 20_000
MAX_ASSISTANT_CHARS = 24_000
MAX_MESSAGES_PER_CONVERSATION = 5_000


class ConversationError(RuntimeError):
    """Base error for conversation persistence."""


class ConversationNotFound(ConversationError):
    """Conversation does not exist or is not owned by the requesting user."""


class ConversationConflict(ConversationError):
    """Optimistic version or idempotency conflict."""


class AccountErasureInProgress(ConversationConflict):
    """Owner-scoped conversation writes are blocked during account erasure."""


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
                    citations_json TEXT NOT NULL DEFAULT '[]',
                    idempotency_key TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(conversation_id, sequence),
                    UNIQUE(conversation_id, idempotency_key)
                );
                CREATE INDEX IF NOT EXISTS idx_conversation_messages_order
                    ON conversation_messages(conversation_id, sequence);
                CREATE TABLE IF NOT EXISTS conversation_generation_leases (
                    conversation_id TEXT PRIMARY KEY REFERENCES conversations(conversation_id) ON DELETE CASCADE,
                    owner_id TEXT NOT NULL,
                    lease_token TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_generation_leases_expiry ON conversation_generation_leases(expires_at);
                CREATE TABLE IF NOT EXISTS owner_work_fences (
                    owner_id TEXT PRIMARY KEY,
                    request_id TEXT NOT NULL,
                    fenced_at TEXT NOT NULL
                );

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
                    UNIQUE(conversation_id, request_id)
                );
                CREATE INDEX IF NOT EXISTS idx_generation_runs_owner_status
                    ON conversation_generation_runs(owner_id, status, updated_at);
            """)
            # Additive migration for existing conversation databases.
            message_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(conversation_messages)")
            }
            if "citations_json" not in message_columns:
                db.execute(
                    "ALTER TABLE conversation_messages "
                    "ADD COLUMN citations_json TEXT NOT NULL DEFAULT '[]'"
                )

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
        return {
            "message_id": row["message_id"],
            "conversation_id": row["conversation_id"],
            "sequence": row["sequence"],
            "role": row["role"],
            "content": row["content"],
            "citations": json.loads(row["citations_json"]) if "citations_json" in row.keys() else [],
            "created_at": row["created_at"],
        }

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
            db.execute("BEGIN IMMEDIATE")
            try:
                fenced = db.execute(
                    "SELECT 1 FROM owner_work_fences WHERE owner_id=?", (owner,)
                ).fetchone()
                if fenced is not None:
                    raise ConversationConflict("owner work is fenced for account erasure.")
                db.execute(
                    """INSERT INTO conversations
                       (conversation_id, owner_id, title, created_at, updated_at, version, archived)
                       VALUES (?, ?, ?, ?, ?, 0, 0)""",
                    (conversation_id, owner, title.strip(), now, now),
                )
                row = db.execute(
                    "SELECT * FROM conversations WHERE conversation_id=?", (conversation_id,)
                ).fetchone()
                db.commit()
            except Exception:
                db.rollback()
                raise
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

    @staticmethod
    def _encode_citations(role: str, citations: Any) -> str:
        if citations is None:
            citations = []
        if role != "assistant" and citations:
            raise ValueError("only assistant messages may contain citations.")
        if not isinstance(citations, (list, tuple)) or len(citations) > 20:
            raise ValueError("citations must be a list of at most 20 records.")
        required = {
            "reference", "citation_id", "source_id", "source", "generation_id",
            "content_sha256", "chunk_id", "chunk_sha256", "chunk_ordinal",
            "byte_start", "byte_end", "parser_id", "parser_version",
            "chunker_id", "chunker_version",
        }
        checked = []
        for index, item in enumerate(citations, start=1):
            if not isinstance(item, dict) or set(item) != required:
                raise ValueError("citation record schema is invalid.")
            digest = item["citation_id"]
            reference = item["reference"]
            source = item["source"]
            if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                    or not isinstance(reference, str) or reference != f"[K{index}]"
                    or not isinstance(source, str) or not source or len(source) > 1024
                    or "\\" in source or source.startswith("/")
                    or any(unicodedata.category(char) in {"Cc", "Cf"} for char in source)):
                raise ValueError("citation record identity is invalid.")
            source_path = PurePosixPath(source)
            if (not source_path.parts or source_path.as_posix() != source
                    or source.endswith("/")
                    or any(part in {"", ".", ".."} for part in source_path.parts)):
                raise ValueError("citation source path is not canonical.")
            for field in ("source_id", "generation_id", "chunk_id", "parser_id",
                          "parser_version", "chunker_id", "chunker_version"):
                value = item[field]
                if (not isinstance(value, str) or not value.strip() or len(value) > 512
                        or any(unicodedata.category(char) in {"Cc", "Cf"} for char in value)):
                    raise ValueError("citation provenance field is invalid.")
            for field in ("content_sha256", "chunk_sha256"):
                value = item[field]
                if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                    raise ValueError("citation content digest is invalid.")
            for field in ("chunk_ordinal", "byte_start", "byte_end"):
                value = item[field]
                if type(value) is not int or value < 0:
                    raise ValueError("citation byte-range metadata is invalid.")
            if item["byte_end"] <= item["byte_start"]:
                raise ValueError("citation byte range is empty or reversed.")
            identity = {
                "format": "yuki-knowledge-citation-v1",
                "source_id": item["source_id"],
                "generation_id": item["generation_id"],
                "content_sha256": item["content_sha256"],
                "chunk_id": item["chunk_id"],
                "chunk_sha256": item["chunk_sha256"],
                "byte_start": item["byte_start"],
                "byte_end": item["byte_end"],
            }
            expected = hashlib.sha256(json.dumps(
                identity, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")).hexdigest()
            if digest != expected:
                raise ValueError("citation provenance digest does not match its metadata.")
            checked.append(dict(item))
        encoded = json.dumps(checked, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(encoded.encode("utf-8")) > 16_384:
            raise ValueError("citation metadata exceeds the storage budget.")
        return encoded

    def append_message(
        self, *, owner_id: str, conversation_id: str, role: str, content: str,
        idempotency_key: str, expected_version: int | None = None,
        generation_request_id: str | None = None, lease_token: str | None = None,
        citations: Any = None,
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
        if lease_token is not None and (role != "assistant" or not isinstance(lease_token, str) or not lease_token.strip() or len(lease_token) > 200):
            raise ValueError("lease_token must be non-empty text for fenced assistant messages.")
        if expected_version is not None and (type(expected_version) is not int or expected_version < 0):
            raise ValueError("expected_version must be a non-negative integer.")
        citations_json = self._encode_citations(role, citations)
        now, message_id = self._now(), str(uuid.uuid4())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                fenced = db.execute(
                    "SELECT 1 FROM owner_work_fences WHERE owner_id=?", (owner,)
                ).fetchone()
                if fenced is not None:
                    raise ConversationConflict("owner work is fenced for account erasure.")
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
                    if (previous["role"] != role or previous["content"] != content
                            or previous["citations_json"] != citations_json):
                        raise ConversationConflict("idempotency key was reused with different message content or citations.")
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
                       (message_id, conversation_id, sequence, role, content, citations_json, idempotency_key, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (message_id, conversation_id, sequence, role, content, citations_json, idempotency_key.strip(), now),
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
                            status, checkpoint, started_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, 'running', '{}', ?, ?)""",
                        (str(uuid.uuid4()), conversation_id, owner, generation_request_id.strip(),
                         message_id, now, now),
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
                    """SELECT * FROM (
                           SELECT * FROM conversation_messages
                           WHERE conversation_id=? ORDER BY sequence DESC LIMIT ?
                       ) ORDER BY sequence ASC""",
                    (conversation_id, limit),
                ).fetchall()
            else:
                rows = db.execute(
                    """SELECT * FROM conversation_messages
                       WHERE conversation_id=? AND sequence>? ORDER BY sequence ASC LIMIT ?""",
                    (conversation_id, after_sequence, limit),
                ).fetchall()
        return [self._message(row) for row in rows]


    def fence_owner_work(self, *, owner_id: str, request_id: str) -> dict[str, Any]:
        """Durably reject new owner generations and prevent existing leases renewing.

        Existing leases are deliberately retained until their workers release them.
        Lease expiry is not treated as proof that a worker stopped.
        """
        owner = self._owner(owner_id)
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 100:
            raise ValueError("request_id must be non-empty text of at most 100 characters.")
        request = request_id.strip()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                current = db.execute(
                    "SELECT request_id FROM owner_work_fences WHERE owner_id=?", (owner,)
                ).fetchone()
                if current is not None and current["request_id"] != request:
                    raise ConversationConflict("owner work is fenced by another erasure request.")
                db.execute(
                    """INSERT INTO owner_work_fences(owner_id, request_id, fenced_at)
                       VALUES (?, ?, ?)
                       ON CONFLICT(owner_id) DO NOTHING""",
                    (owner, request, self._now()),
                )
                active_leases = db.execute(
                    """SELECT COUNT(*) AS count FROM conversation_generation_leases l
                       JOIN conversations c ON c.conversation_id=l.conversation_id
                       WHERE c.owner_id=?""",
                    (owner,),
                ).fetchone()["count"]
                active_runs = db.execute(
                    """SELECT COUNT(*) AS count FROM conversation_generation_runs g
                       JOIN conversations c ON c.conversation_id=g.conversation_id
                       WHERE c.owner_id=? AND g.status='running'""",
                    (owner,),
                ).fetchone()["count"]
                db.commit()
                return {
                    "owner_id": owner,
                    "request_id": request,
                    "active_generation_leases": active_leases,
                    "active_generation_runs": active_runs,
                    "evidence_ref": "conversation-work-fence:" + request,
                }
            except Exception:
                db.rollback()
                raise

    @contextmanager

    @contextmanager

    @contextmanager
    def owner_work_write_guard(self, *, owner_id: str):
        """Serialize an external owner-scoped write against account erasure fencing.

        The IMMEDIATE transaction is held for the caller's bounded write. Thus
        either the write commits before the erasure fence, or the fence commits
        first and the write is rejected. Callers must not perform network I/O
        while holding this guard.
        """
        owner = self._owner(owner_id)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                fenced = db.execute(
                    "SELECT 1 FROM owner_work_fences WHERE owner_id=?", (owner,)
                ).fetchone()
                if fenced is not None:
                    raise PermissionError("owner_work_fenced")
                yield
                db.execute("COMMIT")
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def is_owner_work_fenced(self, *, owner_id: str, request_id: str | None = None) -> bool:
        owner = self._owner(owner_id)
        with self._connect() as db:
            if request_id is None:
                row = db.execute(
                    "SELECT 1 FROM owner_work_fences WHERE owner_id=?", (owner,)
                ).fetchone()
            else:
                if not isinstance(request_id, str) or not request_id.strip():
                    return False
                row = db.execute(
                    "SELECT 1 FROM owner_work_fences WHERE owner_id=? AND request_id=?",
                    (owner, request_id.strip()),
                ).fetchone()
        return row is not None

    def delete_all_owner_conversations(self, *, owner_id: str, request_id: str) -> dict[str, Any]:
        """Delete one fenced owner's complete conversation dataset transactionally.

        The durable owner fence and absence of active leases/runs are rechecked
        under the same immediate transaction as deletion. The fence tombstone
        itself is retained so this owner cannot resume writing conversation data.
        """
        owner = self._owner(owner_id)
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 100:
            raise ValueError("request_id must be non-empty text of at most 100 characters.")
        request = request_id.strip()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                fence = db.execute(
                    "SELECT request_id FROM owner_work_fences WHERE owner_id=?", (owner,)
                ).fetchone()
                if fence is None or fence["request_id"] != request:
                    raise ConversationConflict("matching_owner_work_fence_required.")
                leases = db.execute(
                    """SELECT COUNT(*) AS count FROM conversation_generation_leases l
                       JOIN conversations c ON c.conversation_id=l.conversation_id
                       WHERE c.owner_id=?""",
                    (owner,),
                ).fetchone()["count"]
                runs = db.execute(
                    """SELECT COUNT(*) AS count FROM conversation_generation_runs g
                       JOIN conversations c ON c.conversation_id=g.conversation_id
                       WHERE c.owner_id=? AND g.status='running'""",
                    (owner,),
                ).fetchone()["count"]
                if leases or runs:
                    raise ConversationConflict("owner_generation_work_not_drained.")
                conversations = db.execute(
                    "SELECT COUNT(*) AS count FROM conversations WHERE owner_id=?", (owner,)
                ).fetchone()["count"]
                messages = db.execute(
                    """SELECT COUNT(*) AS count FROM conversation_messages m
                       JOIN conversations c ON c.conversation_id=m.conversation_id
                       WHERE c.owner_id=?""",
                    (owner,),
                ).fetchone()["count"]
                db.execute("DELETE FROM conversations WHERE owner_id=?", (owner,))
                remaining_conversations = db.execute(
                    "SELECT COUNT(*) AS count FROM conversations WHERE owner_id=?", (owner,)
                ).fetchone()["count"]
                remaining_messages = db.execute(
                    """SELECT COUNT(*) AS count FROM conversation_messages m
                       JOIN conversations c ON c.conversation_id=m.conversation_id
                       WHERE c.owner_id=?""",
                    (owner,),
                ).fetchone()["count"]
                remaining_leases = db.execute(
                    "SELECT COUNT(*) AS count FROM conversation_generation_leases WHERE owner_id=?",
                    (owner,),
                ).fetchone()["count"]
                remaining_runs = db.execute(
                    "SELECT COUNT(*) AS count FROM conversation_generation_runs WHERE owner_id=?",
                    (owner,),
                ).fetchone()["count"]
                if any((remaining_conversations, remaining_messages, remaining_leases, remaining_runs)):
                    raise ConversationConflict("owner_conversation_erasure_verification_failed.")
                db.commit()
                return {
                    "owner_id": owner,
                    "request_id": request,
                    "conversations_deleted": conversations,
                    "messages_deleted": messages,
                    "remaining_conversations": remaining_conversations,
                    "remaining_messages": remaining_messages,
                    "remaining_generation_leases": remaining_leases,
                    "remaining_generation_runs": remaining_runs,
                    "evidence_ref": "conversation-erasure:" + request,
                }
            except Exception:
                db.rollback()
                raise

    def delete_conversation(self, *, owner_id: str, conversation_id: str) -> bool:
        """Permanently delete one owner's conversation and its FK-owned history.

        The owner predicate and active-lease check are evaluated in the same
        write transaction. Lease expiry is not proof that a worker has stopped;
        stale leases require supervised recovery before deletion.
        """
        owner = self._owner(owner_id)
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("conversation_id must be non-empty text.")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT 1 FROM conversations WHERE conversation_id=? AND owner_id=?",
                    (conversation_id, owner),
                ).fetchone()
                if row is None:
                    raise ConversationNotFound("conversation not found.")
                # Account erasure fences are authoritative for every owner-scoped
                # mutation. Check on this same BEGIN IMMEDIATE connection so a
                # concurrent fence cannot race between check and deletion.
                owner_fence = db.execute(
                    "SELECT 1 FROM owner_work_fences WHERE owner_id=?", (owner,),
                ).fetchone()
                if owner_fence is not None:
                    raise AccountErasureInProgress("account_erasure_in_progress")
                # Treat any lease row for this conversation as a blocker,
                # even if its owner binding is inconsistent. The conversation
                # row is already owner-verified above; a mismatched lease is
                # database-integrity uncertainty, not permission to delete.
                lease = db.execute(
                    "SELECT 1 FROM conversation_generation_leases WHERE conversation_id=?",
                    (conversation_id,),
                ).fetchone()
                active_run = db.execute(
                    """SELECT 1 FROM conversation_generation_runs
                       WHERE conversation_id=? AND owner_id=? AND status='running'
                       LIMIT 1""",
                    (conversation_id, owner),
                ).fetchone()
                if lease is not None or active_run is not None:
                    raise ConversationConflict("generation_active")
                cursor = db.execute(
                    "DELETE FROM conversations WHERE conversation_id=? AND owner_id=?",
                    (conversation_id, owner),
                )
                if cursor.rowcount != 1:
                    raise ConversationConflict("conversation_changed_during_deletion")
                db.commit()
                return True
            except Exception:
                db.rollback()
                raise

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
                fenced = db.execute(
                    "SELECT request_id FROM owner_work_fences WHERE owner_id=?", (owner,)
                ).fetchone()
                if fenced is not None:
                    raise ConversationConflict("owner work is fenced for account erasure.")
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
                     AND expires_at>?
                     AND NOT EXISTS (
                         SELECT 1 FROM owner_work_fences f WHERE f.owner_id=?
                     )""",
                (expires_at, conversation_id, owner, lease_token.strip(), now, owner),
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
        checkpoint: dict[str, Any],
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
        with self._connect() as db:
            cursor = db.execute(
                """UPDATE conversation_generation_runs
                   SET checkpoint=?, updated_at=?
                   WHERE owner_id=? AND conversation_id=? AND request_id=? AND status='running'
                     AND NOT EXISTS (SELECT 1 FROM owner_work_fences f WHERE f.owner_id=?)""",
                (encoded, self._now(), owner, conversation_id, request_id.strip(), owner),
            )
            return cursor.rowcount == 1

    def finish_generation(
        self, *, owner_id: str, conversation_id: str, request_id: str,
        status: str,
    ) -> bool:
        owner = self._owner(owner_id)
        if status not in {"completed", "interrupted", "failed", "cancelled"}:
            raise ValueError("invalid generation terminal status.")
        now = self._now()
        with self._connect() as db:
            cursor = db.execute(
                """UPDATE conversation_generation_runs
                   SET status=CASE WHEN EXISTS (
                           SELECT 1 FROM owner_work_fences f WHERE f.owner_id=?
                       ) THEN 'cancelled' ELSE ? END,
                       updated_at=?, finished_at=?
                   WHERE owner_id=? AND conversation_id=? AND request_id=? AND status='running'""",
                (owner, status, now, now, owner, conversation_id, request_id.strip()),
            )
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

    def archive_conversation(self, *, owner_id: str, conversation_id: str) -> dict[str, Any]:
        owner = self._owner(owner_id)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            fenced = db.execute(
                "SELECT 1 FROM owner_work_fences WHERE owner_id=?", (owner,)
            ).fetchone()
            if fenced is not None:
                db.rollback()
                raise ConversationConflict("owner work is fenced for account erasure.")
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
