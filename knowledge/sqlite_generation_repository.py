"""Transactional staging and publication for Knowledge Core generations.

This repository is deliberately not wired to chat, tools, or KnowledgeIndexer.
The host must provide a fresh-session authorizer and a secure-reader verifier.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from knowledge.erasure import assert_owner_not_erased


class KnowledgeGenerationError(RuntimeError):
    """A generation could not be staged, verified, activated, or reclaimed."""


@dataclass(frozen=True)
class StagedGeneration:
    generation_id: str
    source_id: str
    scope_id: str
    content_sha256: str
    manifest_sha256: str
    chunk_count: int


def canonical_posix_file_identity(identity: Any) -> str:
    """Encode the secure reader's POSIX identity in a stable versioned format."""
    fields = ("device", "inode", "link_count", "size", "mtime_ns", "ctime_ns")
    values = {}
    for field in fields:
        value = getattr(identity, field, None)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise KnowledgeGenerationError("invalid_posix_file_identity")
        values[field] = value
    if values["link_count"] != 1:
        raise KnowledgeGenerationError("source_must_have_single_link")
    return json.dumps(
        {"kind": "posix-stat-v1", **values},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    )


def _identity_text(value: str) -> str:
    if not isinstance(value, str) or not 2 <= len(value) <= 512:
        raise KnowledgeGenerationError("invalid_source_file_identity")
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError) as exc:
        raise KnowledgeGenerationError("invalid_source_file_identity") from exc
    expected = {"kind", "device", "inode", "link_count", "size", "mtime_ns", "ctime_ns"}
    if not isinstance(parsed, dict) or set(parsed) != expected or parsed.get("kind") != "posix-stat-v1":
        raise KnowledgeGenerationError("unsupported_source_file_identity")
    for key in expected - {"kind"}:
        number = parsed[key]
        if isinstance(number, bool) or not isinstance(number, int) or number < 0:
            raise KnowledgeGenerationError("invalid_source_file_identity")
    if parsed["link_count"] != 1:
        raise KnowledgeGenerationError("source_must_have_single_link")
    canonical = json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    if canonical != value:
        raise KnowledgeGenerationError("noncanonical_source_file_identity")
    return canonical


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_json(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _terms(text: str) -> list[tuple[str, int]]:
    counts = Counter(token.lower() for token in re.findall(r"[A-Za-z0-9_]{2,64}", text))
    return sorted(counts.items())


class KnowledgeGenerationRepository:
    """Caller-owned SQLite connection plus host-supplied trust boundaries.

    authorize(session_token, workspace_id, source_id, action, policy_revision)
    must resolve the live session on every call and return a context with
    actor_id/workspace_id/resource_id/action/policy_revision fields.
    verify_source(session_token, workspace_id, source_id, relative_path,
                  source_file_identity, content_sha256) must perform a fresh
    secure-reader read and return literal True. The callback receives an explicit
    action keyword (knowledge:ingest for activation, knowledge:read for retrieval).
    verify_parsed_chunks(source_bytes,
    parser_id, parser_version, chunks) must use a trusted, version-pinned parser
    implementation and confirm every supplied chunk/range is its exact output.
    """

    MAX_SOURCE_BYTES = 16 * 1024 * 1024
    MAX_CHUNKS = 512
    MAX_TOTAL_CHUNK_BYTES = 2 * 1024 * 1024
    MAX_TERMS_PER_CHUNK = 512
    TERM_INDEXER_ID = "ascii-token-regex"
    TERM_INDEXER_VERSION = "1"

    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        authorize: Callable[..., Any],
        verify_source: Callable[..., bool],
        verify_parsed_chunks: Callable[..., bool],
    ):
        if not isinstance(connection, sqlite3.Connection):
            raise TypeError("connection must be a sqlite3.Connection")
        if (not callable(authorize) or not callable(verify_source)
                or not callable(verify_parsed_chunks)):
            raise TypeError("fresh authorization, source verification, and trusted parser callbacks are required")
        self._db = connection
        self._db.row_factory = sqlite3.Row
        self._authorize = authorize
        self._verify_source = verify_source
        self._verify_parsed_chunks = verify_parsed_chunks
        self._db.execute("PRAGMA foreign_keys=ON")
        if self._db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise KnowledgeGenerationError("sqlite_foreign_keys_unavailable")
        if self._db.execute("PRAGMA user_version").fetchone()[0] != 4:
            raise KnowledgeGenerationError("knowledge_schema_v4_required")

    def _require_idle_connection(self) -> None:
        if self._db.in_transaction:
            raise KnowledgeGenerationError("repository_operation_requires_idle_connection")

    @staticmethod
    def _text(value: str, name: str, maximum: int = 200) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
            raise KnowledgeGenerationError(f"invalid_{name}")
        return value

    @classmethod
    def _timestamp(cls, value: str, name: str) -> str:
        """Require an explicit timezone and persist a canonical UTC timestamp."""
        text = cls._text(value, name, 64)
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            raise KnowledgeGenerationError(f"invalid_{name}") from None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise KnowledgeGenerationError(f"invalid_{name}")
        return parsed.astimezone(timezone.utc).isoformat()

    def _authorization(self, session_token: str, workspace_id: str,
                        source_id: str, action: str) -> tuple[str, str]:
        token = self._text(session_token, "session_token", 512)
        workspace = self._text(workspace_id, "workspace_id")
        source = self._text(source_id, "source_id")
        policy_row = self._db.execute(
            """SELECT sc.policy_version FROM knowledge_sources s
               JOIN knowledge_scopes sc ON sc.scope_id=s.scope_id
               WHERE s.source_id=? AND s.workspace_id=?""",
            (source, workspace),
        ).fetchone()
        if policy_row is None:
            raise KnowledgeGenerationError("source_or_scope_not_found")
        requested_revision = self._text(policy_row["policy_version"], "policy_revision")
        context = self._authorize(token, workspace, source, action, requested_revision)
        if context is None:
            raise KnowledgeGenerationError("fresh_authorization_denied")
        actor = self._text(getattr(context, "actor_id", None), "authenticated_actor")
        # A stale importer or restored scope must never revive an erased owner.
        assert_owner_not_erased(self._db, actor)
        if (getattr(context, "workspace_id", None) != workspace
                or getattr(context, "resource_id", None) != source
                or getattr(context, "action", None) != action):
            raise KnowledgeGenerationError("authorization_context_mismatch")
        revision = self._text(getattr(context, "policy_revision", None), "policy_revision")
        if revision != requested_revision:
            raise KnowledgeGenerationError("authorization_policy_revision_mismatch")
        return actor, revision

    def _local_authorized(self, actor: str, workspace: str, source: str,
                          action: str, revision: str) -> bool:
        try:
            row = self._db.execute(
                """
                SELECT 1 FROM knowledge_workspace_memberships AS m
                JOIN knowledge_source_grants AS g
                  ON g.workspace_id=m.workspace_id AND g.user_id=m.user_id
                JOIN knowledge_sources AS s
                  ON s.source_id=g.source_id AND s.workspace_id=g.workspace_id
                JOIN knowledge_scopes AS sc
                  ON sc.scope_id=s.scope_id AND sc.workspace_id=s.workspace_id
                WHERE m.user_id=? AND m.workspace_id=? AND m.status='active'
                  AND g.source_id=? AND g.action=? AND g.status='active'
                  AND s.status IN ('pending','active','stale')
                  AND sc.status='active' AND sc.policy_version=?
                LIMIT 1
                """, (actor, workspace, source, action, revision),
            ).fetchone()
            return row is not None
        except sqlite3.Error:
            return False

    def _manifest(self, *, source_id: str, scope_id: str, relative_path: str,
                  source_identity: str, source_bytes: int, content_sha256: str,
                  parser_id: str, parser_version: str, chunker_id: str,
                  chunker_version: str, expected_generation_id: str | None,
                  expected_file_identity: str, chunks: list[dict[str, Any]]) -> bytes:
        return _canonical_json({
            "format": "yuki-knowledge-generation-v1",
            "term_indexer_id": self.TERM_INDEXER_ID,
            "term_indexer_version": self.TERM_INDEXER_VERSION,
            "source_id": source_id, "scope_id": scope_id,
            "relative_path": relative_path,
            "source_file_identity": source_identity,
            "source_byte_count": source_bytes,
            "content_sha256": content_sha256,
            "parser_id": parser_id, "parser_version": parser_version,
            "chunker_id": chunker_id, "chunker_version": chunker_version,
            "expected_generation_id": expected_generation_id,
            "expected_file_identity": expected_file_identity,
            "chunks": chunks,
        })

    def _load_and_verify_manifest(self, generation_id: str) -> tuple[sqlite3.Row, sqlite3.Row, list[dict[str, Any]]]:
        self._db.row_factory = sqlite3.Row
        generation = self._db.execute(
            "SELECT * FROM knowledge_generations WHERE generation_id=?", (generation_id,)
        ).fetchone()
        inputs = self._db.execute(
            "SELECT * FROM knowledge_generation_inputs WHERE generation_id=?", (generation_id,)
        ).fetchone()
        if generation is None or inputs is None:
            raise KnowledgeGenerationError("generation_input_missing")
        rows = self._db.execute(
            "SELECT chunk_id,ordinal,text,text_sha256,byte_start,byte_end FROM knowledge_chunks "
            "WHERE generation_id=? ORDER BY ordinal", (generation_id,),
        ).fetchall()
        chunks: list[dict[str, Any]] = []
        for expected_ordinal, row in enumerate(rows):
            encoded = row["text"].encode("utf-8")
            if row["ordinal"] != expected_ordinal or _sha256(encoded) != row["text_sha256"]:
                raise KnowledgeGenerationError("staged_chunk_integrity_mismatch")
            if row["byte_start"] < 0 or row["byte_end"] <= row["byte_start"] or row["byte_end"] > inputs["source_byte_count"]:
                raise KnowledgeGenerationError("staged_chunk_range_invalid")
            expected_terms = _terms(row["text"])
            stored_terms = self._db.execute(
                "SELECT term,frequency FROM knowledge_terms WHERE chunk_id=? ORDER BY term",
                (row["chunk_id"],),
            ).fetchall()
            if len(expected_terms) > self.MAX_TERMS_PER_CHUNK or [
                (term["term"], term["frequency"]) for term in stored_terms
            ] != expected_terms:
                raise KnowledgeGenerationError("staged_term_index_integrity_mismatch")
            chunks.append({
                "ordinal": row["ordinal"], "byte_start": row["byte_start"],
                "byte_end": row["byte_end"], "text_sha256": row["text_sha256"],
                "text_byte_count": len(encoded),
            })
        if len(chunks) != generation["chunk_count"]:
            raise KnowledgeGenerationError("staged_chunk_count_mismatch")
        manifest = self._manifest(
            source_id=generation["source_id"], scope_id=generation["scope_id"],
            relative_path=inputs["relative_path"],
            source_identity=inputs["source_file_identity"],
            source_bytes=inputs["source_byte_count"],
            content_sha256=generation["content_sha256"],
            parser_id=generation["parser_id"], parser_version=generation["parser_version"],
            chunker_id=generation["chunker_id"], chunker_version=generation["chunker_version"],
            expected_generation_id=inputs["expected_generation_id"],
            expected_file_identity=inputs["expected_file_identity"], chunks=chunks,
        )
        if _sha256(manifest) != generation["manifest_sha256"]:
            raise KnowledgeGenerationError("staged_manifest_digest_mismatch")
        return generation, inputs, chunks

    def stage_generation(
        self, *, session_token: str, workspace_id: str, source_id: str,
        relative_path: str, source_file_identity: str, source_bytes: bytes,
        parser_id: str, parser_version: str, chunker_id: str, chunker_version: str,
        chunks: Iterable[dict[str, Any]], created_at: str,
    ) -> StagedGeneration:
        self._require_idle_connection()
        actor, revision = self._authorization(
            session_token, workspace_id, source_id, "knowledge:ingest"
        )
        if not self._local_authorized(actor, workspace_id, source_id, "knowledge:ingest", revision):
            raise KnowledgeGenerationError("local_ingest_grant_denied")
        path = self._text(relative_path, "relative_path", 2048)
        parts = path.split("/")
        if (path.startswith("/") or "\\" in path
                or any(part in ("", ".", "..", ".git", ".ssh", ".aws", ".config") for part in parts)):
            raise KnowledgeGenerationError("invalid_relative_path")
        identity = _identity_text(source_file_identity)
        if not isinstance(source_bytes, bytes) or len(source_bytes) > self.MAX_SOURCE_BYTES:
            raise KnowledgeGenerationError("source_byte_limit_exceeded")
        if json.loads(identity)["size"] != len(source_bytes):
            raise KnowledgeGenerationError("source_identity_size_mismatch")
        parser = self._text(parser_id, "parser_id", 100)
        parser_ver = self._text(parser_version, "parser_version", 100)
        chunker = self._text(chunker_id, "chunker_id", 100)
        chunker_ver = self._text(chunker_version, "chunker_version", 100)
        timestamp = self._timestamp(created_at, "created_at")
        prepared: list[dict[str, Any]] = []
        total_bytes = 0
        for ordinal, item in enumerate(chunks):
            if ordinal >= self.MAX_CHUNKS or not isinstance(item, dict):
                raise KnowledgeGenerationError("chunk_count_limit_exceeded")
            text = item.get("text")
            start, end = item.get("byte_start"), item.get("byte_end")
            if not isinstance(text, str) or not text or len(text) > 12000:
                raise KnowledgeGenerationError("invalid_chunk_text")
            if isinstance(start, bool) or not isinstance(start, int) or isinstance(end, bool) or not isinstance(end, int):
                raise KnowledgeGenerationError("invalid_chunk_range")
            if start < 0 or end <= start or end > len(source_bytes):
                raise KnowledgeGenerationError("invalid_chunk_range")
            encoded = text.encode("utf-8")
            total_bytes += len(encoded)
            if total_bytes > self.MAX_TOTAL_CHUNK_BYTES:
                raise KnowledgeGenerationError("chunk_storage_limit_exceeded")
            prepared.append({
                "ordinal": ordinal, "text": text, "text_sha256": _sha256(encoded),
                "byte_start": start, "byte_end": end,
                "text_byte_count": len(encoded),
            })
        if not prepared:
            raise KnowledgeGenerationError("empty_generation_not_allowed")
        # Parser identifiers supplied by a caller are metadata, not proof that
        # the chunks came from this source. Require a trusted host registry to
        # validate the exact parser/version output before persisting anything.
        try:
            parser_verified = self._verify_parsed_chunks(
                source_bytes, parser, parser_ver,
                tuple({key: value for key, value in chunk.items()} for chunk in prepared),
            )
        except Exception as exc:
            raise KnowledgeGenerationError("trusted_parser_verification_unavailable") from exc
        if parser_verified is not True:
            raise KnowledgeGenerationError("parsed_chunks_not_bound_to_source")
        # Parsing may be expensive. Re-resolve the live session after it and
        # require the same actor and policy context before persisting a stage.
        current_actor, current_revision = self._authorization(
            session_token, workspace_id, source_id, "knowledge:ingest"
        )
        if (current_actor, current_revision) != (actor, revision):
            raise KnowledgeGenerationError("authorization_context_changed_during_parsing")
        actor, revision = current_actor, current_revision
        content_digest = _sha256(source_bytes)
        generation_id = str(uuid.uuid4())
        try:
            self._db.execute("BEGIN IMMEDIATE")
            source = self._db.execute(
                """SELECT s.scope_id,s.relative_path,s.file_identity,s.status,s.workspace_id,
                          sc.status AS scope_status,sc.policy_version
                   FROM knowledge_sources s JOIN knowledge_scopes sc ON sc.scope_id=s.scope_id
                   WHERE s.source_id=? AND s.workspace_id=?""",
                (source_id, workspace_id),
            ).fetchone()
            if source is None or source["scope_status"] != "active" or source["status"] not in ("pending", "active", "stale"):
                raise KnowledgeGenerationError("source_or_scope_not_eligible")
            if source["relative_path"] != path or source["policy_version"] != revision:
                raise KnowledgeGenerationError("source_or_policy_changed")
            if not self._local_authorized(actor, workspace_id, source_id, "knowledge:ingest", revision):
                raise KnowledgeGenerationError("local_ingest_grant_revoked")
            pointer = self._db.execute(
                "SELECT generation_id FROM knowledge_source_activation WHERE source_id=? AND scope_id=?",
                (source_id, source["scope_id"]),
            ).fetchone()
            expected_generation = pointer[0] if pointer else None
            chunks_manifest = [{k: v for k, v in chunk.items() if k != "text"} for chunk in prepared]
            manifest = self._manifest(
                source_id=source_id, scope_id=source["scope_id"], relative_path=path,
                source_identity=identity, source_bytes=len(source_bytes),
                content_sha256=content_digest, parser_id=parser, parser_version=parser_ver,
                chunker_id=chunker, chunker_version=chunker_ver,
                expected_generation_id=expected_generation,
                expected_file_identity=source["file_identity"], chunks=chunks_manifest,
            )
            manifest_digest = _sha256(manifest)
            self._db.execute(
                """INSERT INTO knowledge_generations
                   (generation_id,source_id,scope_id,content_sha256,manifest_sha256,
                    parser_id,parser_version,chunker_id,chunker_version,state,chunk_count,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,'staging',?,?)""",
                (generation_id, source_id, source["scope_id"], content_digest, manifest_digest,
                 parser, parser_ver, chunker, chunker_ver, len(prepared), timestamp),
            )
            self._db.execute(
                """INSERT INTO knowledge_generation_inputs
                   (generation_id,source_id,scope_id,relative_path,source_file_identity,
                    source_byte_count,expected_generation_id,expected_file_identity,manifest_version)
                   VALUES (?,?,?,?,?,?,?,?,1)""",
                (generation_id, source_id, source["scope_id"], path, identity, len(source_bytes),
                 expected_generation, source["file_identity"]),
            )
            for chunk in prepared:
                chunk_id = str(uuid.uuid4())
                self._db.execute(
                    """INSERT INTO knowledge_chunks
                       (chunk_id,source_id,scope_id,generation_id,ordinal,text,text_sha256,
                        byte_start,byte_end,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (chunk_id, source_id, source["scope_id"], generation_id, chunk["ordinal"],
                     chunk["text"], chunk["text_sha256"], chunk["byte_start"], chunk["byte_end"], timestamp),
                )
                terms = _terms(chunk["text"])
                if len(terms) > self.MAX_TERMS_PER_CHUNK:
                    raise KnowledgeGenerationError("term_count_limit_exceeded")
                self._db.executemany(
                    """INSERT INTO knowledge_terms
                       (scope_id,source_id,generation_id,chunk_id,term,frequency)
                       VALUES (?,?,?,?,?,?)""",
                    [(source["scope_id"], source_id, generation_id, chunk_id, term, frequency)
                     for term, frequency in terms],
                )
            self._load_and_verify_manifest(generation_id)
            self._db.commit()
        except Exception as exc:
            if self._db.in_transaction:
                self._db.rollback()
            if isinstance(exc, KnowledgeGenerationError):
                raise
            raise KnowledgeGenerationError("generation_staging_failed") from exc
        return StagedGeneration(generation_id, source_id, source["scope_id"],
                                content_digest, manifest_digest, len(prepared))

    def verify_staged_generation(self, generation_id: str) -> StagedGeneration:
        self._require_idle_connection()
        try:
            self._db.execute("BEGIN")
            generation, _inputs, chunks = self._load_and_verify_manifest(generation_id)
            if generation["state"] != "staging":
                raise KnowledgeGenerationError("generation_not_staging")
            self._db.rollback()
            return StagedGeneration(generation["generation_id"], generation["source_id"],
                                    generation["scope_id"], generation["content_sha256"],
                                    generation["manifest_sha256"], len(chunks))
        except Exception as exc:
            if self._db.in_transaction:
                self._db.rollback()
            if isinstance(exc, KnowledgeGenerationError):
                raise
            raise KnowledgeGenerationError("generation_verification_failed") from exc

    def activate_generation(
        self, *, session_token: str, workspace_id: str, source_id: str,
        generation_id: str, activated_at: str,
    ) -> None:
        self._require_idle_connection()
        actor, revision = self._authorization(
            session_token, workspace_id, source_id, "knowledge:ingest"
        )
        # Verify staged metadata and capture the exact identity before external re-read.
        self._db.execute("BEGIN")
        try:
            generation, inputs, _chunks = self._load_and_verify_manifest(generation_id)
            if generation["state"] != "staging" or generation["source_id"] != source_id:
                raise KnowledgeGenerationError("generation_not_staging_for_source")
            path, identity, digest = (
                inputs["relative_path"], inputs["source_file_identity"], generation["content_sha256"]
            )
            self._db.rollback()
        except Exception as exc:
            if self._db.in_transaction:
                self._db.rollback()
            if isinstance(exc, KnowledgeGenerationError):
                raise
            raise KnowledgeGenerationError("generation_preflight_failed") from exc
        if not self._local_authorized(actor, workspace_id, source_id, "knowledge:ingest", revision):
            raise KnowledgeGenerationError("local_ingest_grant_revoked")
        try:
            verified = self._verify_source(
                session_token, workspace_id, source_id, path, identity, digest,
                action="knowledge:ingest",
            )
        except Exception as exc:
            raise KnowledgeGenerationError("fresh_source_verification_unavailable") from exc
        if verified is not True:
            raise KnowledgeGenerationError("source_identity_or_digest_changed")
        # Re-resolve the live session after filesystem verification and before the DB transaction.
        verified_actor, verified_revision = self._authorization(
            session_token, workspace_id, source_id, "knowledge:ingest"
        )
        if (verified_actor, verified_revision) != (actor, revision):
            raise KnowledgeGenerationError("authorization_context_changed_during_source_verification")
        actor, revision = verified_actor, verified_revision
        timestamp = self._timestamp(activated_at, "activated_at")
        try:
            self._db.execute("BEGIN IMMEDIATE")
            if not self._local_authorized(actor, workspace_id, source_id, "knowledge:ingest", revision):
                raise KnowledgeGenerationError("local_ingest_grant_revoked")
            generation, inputs, _chunks = self._load_and_verify_manifest(generation_id)
            if generation["state"] != "staging" or generation["source_id"] != source_id:
                raise KnowledgeGenerationError("generation_not_staging_for_source")
            source = self._db.execute(
                """SELECT s.scope_id,s.file_identity,s.status,s.workspace_id,s.relative_path,
                          sc.status AS scope_status,sc.policy_version
                   FROM knowledge_sources s JOIN knowledge_scopes sc ON sc.scope_id=s.scope_id
                   WHERE s.source_id=? AND s.workspace_id=?""", (source_id, workspace_id)
            ).fetchone()
            if source is None or source["scope_status"] != "active" or source["status"] not in ("pending", "active", "stale"):
                raise KnowledgeGenerationError("source_or_scope_not_eligible")
            if (source["policy_version"] != revision
                    or source["relative_path"] != inputs["relative_path"]
                    or source["file_identity"] != inputs["expected_file_identity"]):
                raise KnowledgeGenerationError("source_identity_or_policy_predecessor_changed")
            pointer = self._db.execute(
                "SELECT generation_id FROM knowledge_source_activation WHERE source_id=? AND scope_id=?",
                (source_id, source["scope_id"]),
            ).fetchone()
            current_generation = pointer[0] if pointer else None
            if current_generation != inputs["expected_generation_id"]:
                raise KnowledgeGenerationError("generation_predecessor_changed")
            if not self._local_authorized(actor, workspace_id, source_id, "knowledge:ingest", revision):
                raise KnowledgeGenerationError("local_ingest_grant_revoked")
            if source["status"] == "active":
                self._db.execute("UPDATE knowledge_sources SET status='stale' WHERE source_id=?", (source_id,))
            if current_generation is not None:
                self._db.execute("DELETE FROM knowledge_source_activation WHERE source_id=?", (source_id,))
                self._db.execute(
                    "UPDATE knowledge_generations SET state='superseded' WHERE generation_id=? AND state='active'",
                    (current_generation,),
                )
            self._db.execute(
                "INSERT INTO knowledge_source_activation(source_id,scope_id,generation_id,activated_at) VALUES (?,?,?,?)",
                (source_id, source["scope_id"], generation_id, timestamp),
            )
            self._db.execute(
                "UPDATE knowledge_sources SET file_identity=?,status='active',updated_at=? WHERE source_id=?",
                (inputs["source_file_identity"], timestamp, source_id),
            )
            self._db.commit()
        except Exception as exc:
            if self._db.in_transaction:
                self._db.rollback()
            if isinstance(exc, KnowledgeGenerationError):
                raise
            raise KnowledgeGenerationError("generation_activation_failed") from exc

    def search_published(
        self, *, session_token: str, workspace_id: str, query: str,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Return bounded lexical matches from authorized, published generations only.

        Each candidate source is freshly authorized with knowledge:read and
        checked against local membership/grants before its text is released.
        A read transaction pins the publication/authorization snapshot while
        candidates and their manifests are verified.
        """
        self._require_idle_connection()
        token = self._text(session_token, "session_token", 512)
        workspace = self._text(workspace_id, "workspace_id")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise KnowledgeGenerationError("invalid_search_limit")
        if not isinstance(query, str) or len(query) > 2000:
            raise KnowledgeGenerationError("invalid_search_query")
        query_terms = sorted({term for term, _count in _terms(query)})[:16]
        if not query_terms:
            return []
        placeholders = ",".join("?" for _ in query_terms)
        results: list[dict[str, Any]] = []
        try:
            self._db.execute("BEGIN")
            candidates = self._db.execute(
                f"""SELECT c.chunk_id,c.source_id,c.scope_id,c.generation_id,
                           c.ordinal,c.text,c.text_sha256,c.byte_start,c.byte_end,
                           s.relative_path,s.file_identity,g.content_sha256,g.created_at,
                           a.activated_at,g.parser_id,g.parser_version,
                           g.chunker_id,g.chunker_version,SUM(t.frequency) AS score
                    FROM knowledge_terms AS t
                    JOIN knowledge_chunks AS c ON c.chunk_id=t.chunk_id
                    JOIN knowledge_source_activation AS a
                      ON a.source_id=c.source_id AND a.scope_id=c.scope_id
                     AND a.generation_id=c.generation_id
                    JOIN knowledge_generations AS g
                      ON g.generation_id=a.generation_id AND g.source_id=a.source_id
                     AND g.scope_id=a.scope_id AND g.state='active'
                    JOIN knowledge_sources AS s
                      ON s.source_id=a.source_id AND s.scope_id=a.scope_id
                    JOIN knowledge_scopes AS sc
                      ON sc.scope_id=s.scope_id AND sc.workspace_id=s.workspace_id
                    WHERE s.workspace_id=? AND s.status='active'
                      AND sc.status='active' AND t.scope_id=c.scope_id
                      AND t.source_id=c.source_id AND t.generation_id=c.generation_id
                      AND t.term IN ({placeholders})
                    GROUP BY c.chunk_id
                    ORDER BY score DESC,c.source_id,c.generation_id,c.ordinal
                    LIMIT 200""",
                (workspace, *query_terms),
            ).fetchall()
            verified_generations: set[str] = set()
            audit_targets: dict[str, str] = {}
            authorization_snapshots: dict[str, tuple[str, str]] = {}
            for row in candidates:
                source_id = row["source_id"]
                if source_id not in audit_targets:
                    audit_targets[source_id] = "unresolved"
                    actor, revision = self._authorization(
                        token, workspace, source_id, "knowledge:read"
                    )
                    audit_targets[source_id] = actor
                    authorization_snapshots[source_id] = (actor, revision)
                    if not self._local_authorized(
                        actor, workspace, source_id, "knowledge:read", revision
                    ):
                        raise KnowledgeGenerationError("local_read_grant_denied")
                generation_id = row["generation_id"]
                if generation_id not in verified_generations:
                    generation, inputs, _chunks = self._load_and_verify_manifest(generation_id)
                    if (generation["state"] != "active"
                            or generation["source_id"] != source_id
                            or generation["scope_id"] != row["scope_id"]
                            or inputs["relative_path"] != row["relative_path"]
                            or inputs["source_file_identity"] != row["file_identity"]):
                        raise KnowledgeGenerationError("published_generation_state_mismatch")
                    pointer = self._db.execute(
                        "SELECT generation_id FROM knowledge_source_activation "
                        "WHERE source_id=? AND scope_id=?",
                        (source_id, row["scope_id"]),
                    ).fetchone()
                    if pointer is None or pointer[0] != generation_id:
                        raise KnowledgeGenerationError("published_generation_pointer_mismatch")
                    # A published index is not proof the workspace file is still
                    # unchanged. Re-read through the secure host reader before
                    # releasing any stored chunk text.
                    if not self._local_authorized(
                        actor, workspace, source_id, "knowledge:read", revision
                    ):
                        raise KnowledgeGenerationError("local_read_grant_revoked")
                    try:
                        source_verified = self._verify_source(
                            token, workspace, source_id, inputs["relative_path"],
                            inputs["source_file_identity"], generation["content_sha256"],
                            action="knowledge:read",
                        )
                    except Exception as exc:
                        raise KnowledgeGenerationError("fresh_source_verification_unavailable") from exc
                    if source_verified is not True:
                        raise KnowledgeGenerationError("published_source_changed")
                    actor, revision = self._authorization(
                        token, workspace, source_id, "knowledge:read"
                    )
                    if authorization_snapshots[source_id] != (actor, revision):
                        raise KnowledgeGenerationError("authorization_context_changed_during_source_read")
                    if not self._local_authorized(
                        actor, workspace, source_id, "knowledge:read", revision
                    ):
                        raise KnowledgeGenerationError("local_read_grant_denied")
                    verified_generations.add(generation_id)
                encoded = row["text"].encode("utf-8")
                if _sha256(encoded) != row["text_sha256"]:
                    raise KnowledgeGenerationError("published_chunk_integrity_mismatch")
                citation_id = _sha256(_canonical_json({
                    "format": "yuki-knowledge-citation-v1",
                    "source_id": source_id,
                    "generation_id": generation_id,
                    "content_sha256": row["content_sha256"],
                    "chunk_id": row["chunk_id"],
                    "chunk_sha256": row["text_sha256"],
                    "byte_start": row["byte_start"],
                    "byte_end": row["byte_end"],
                }))
                results.append({
                    "citation_format": "yuki-knowledge-citation-v1",
                    "citation_id": citation_id,
                    "source_id": source_id,
                    "scope_id": row["scope_id"],
                    "relative_path": row["relative_path"],
                    "generation_id": generation_id,
                    "generation_created_at": row["created_at"],
                    "generation_activated_at": row["activated_at"],
                    "content_sha256": row["content_sha256"],
                    "chunk_id": row["chunk_id"],
                    "chunk_sha256": row["text_sha256"],
                    "chunk_ordinal": row["ordinal"],
                    "byte_start": row["byte_start"],
                    "byte_end": row["byte_end"],
                    "parser_id": row["parser_id"],
                    "parser_version": row["parser_version"],
                    "chunker_id": row["chunker_id"],
                    "chunker_version": row["chunker_version"],
                    "text": row["text"],
                    "score": row["score"],
                })
                if len(results) >= limit:
                    break
            self._db.rollback()
            # Audit is a separate durable transaction. Never return retrieved
            # text if the authorization audit cannot be persisted.
            self._db.execute("BEGIN IMMEDIATE")
            occurred_at = datetime.now(timezone.utc).isoformat()
            self._db.executemany(
                """INSERT INTO knowledge_authorization_audit
                   (event_id,actor_id,workspace_id,action,target_id,outcome,occurred_at)
                   VALUES (?,?,?,?,?,'allowed',?)""",
                [(uuid.uuid4().hex, actor_id, workspace, "knowledge:read", source_id, occurred_at)
                 for source_id, actor_id in audit_targets.items()],
            )
            self._db.commit()
            return results
        except Exception as exc:
            if self._db.in_transaction:
                self._db.rollback()
            # Record fail-closed outcomes for every source considered. Use an
            # explicit unresolved actor marker if live session resolution failed.
            if "audit_targets" in locals() and audit_targets:
                try:
                    self._db.execute("BEGIN IMMEDIATE")
                    occurred_at = datetime.now(timezone.utc).isoformat()
                    self._db.executemany(
                        """INSERT INTO knowledge_authorization_audit
                           (event_id,actor_id,workspace_id,action,target_id,outcome,occurred_at)
                           VALUES (?,?,?,?,?,'denied',?)""",
                        [(uuid.uuid4().hex, actor_id, workspace, "knowledge:read", source_id, occurred_at)
                         for source_id, actor_id in audit_targets.items()],
                    )
                    self._db.commit()
                except Exception as audit_error:
                    if self._db.in_transaction:
                        self._db.rollback()
                    raise KnowledgeGenerationError("retrieval_audit_failed") from audit_error
            if isinstance(exc, KnowledgeGenerationError):
                raise
            raise KnowledgeGenerationError("published_search_failed") from exc

    def abort_generation(self, *, session_token: str, workspace_id: str,
                         source_id: str, generation_id: str) -> None:
        self._require_idle_connection()
        actor, revision = self._authorization(
            session_token, workspace_id, source_id, "knowledge:ingest"
        )
        try:
            self._db.execute("BEGIN IMMEDIATE")
            if not self._local_authorized(actor, workspace_id, source_id, "knowledge:ingest", revision):
                raise KnowledgeGenerationError("local_ingest_grant_denied")
            cursor = self._db.execute(
                """UPDATE knowledge_generations SET state='aborted'
                   WHERE generation_id=? AND source_id=? AND state='staging'""",
                (generation_id, source_id),
            )
            if cursor.rowcount != 1:
                raise KnowledgeGenerationError("generation_not_abortable")
            self._db.commit()
        except Exception as exc:
            if self._db.in_transaction:
                self._db.rollback()
            if isinstance(exc, KnowledgeGenerationError):
                raise
            raise KnowledgeGenerationError("generation_abort_failed") from exc

    def reclaim_generation(self, generation_id: str) -> bool:
        """Delete only unpublished terminal generations; caller must be a trusted worker."""
        self._require_idle_connection()
        try:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute(
                "SELECT state FROM knowledge_generations WHERE generation_id=?", (generation_id,)
            ).fetchone()
            if row is None:
                self._db.commit()
                return False
            if row[0] not in ("superseded", "aborted", "deleting"):
                raise KnowledgeGenerationError("generation_not_reclaimable")
            if self._db.execute(
                "SELECT 1 FROM knowledge_source_activation WHERE generation_id=?", (generation_id,)
            ).fetchone():
                raise KnowledgeGenerationError("published_generation_cannot_be_reclaimed")
            self._db.execute("DELETE FROM knowledge_generations WHERE generation_id=?", (generation_id,))
            self._db.commit()
            return True
        except Exception as exc:
            if self._db.in_transaction:
                self._db.rollback()
            if isinstance(exc, KnowledgeGenerationError):
                raise
            raise KnowledgeGenerationError("generation_reclamation_failed") from exc
