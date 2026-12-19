"""Bounded lexical retrieval over published Knowledge Core generations.

Candidate text is never returned from the initial ranking query. Each candidate
is independently authorized against a live session and then rechecked against
current local grants and the active-generation pointer before its text is read.
"""
from __future__ import annotations

from dataclasses import dataclass
from collections import Counter
import hashlib
import re
import sqlite3
from typing import Any, Callable


from knowledge.erasure import assert_owner_not_erased


class KnowledgeRetrievalError(RuntimeError):
    """A retrieval request was invalid or its trust boundary failed."""


@dataclass(frozen=True)
class KnowledgeSearchResult:
    source_id: str
    scope_id: str
    generation_id: str
    chunk_id: str
    ordinal: int
    text: str
    score: int


def _term_frequencies(value: str) -> list[tuple[str, int]]:
    return sorted(Counter(
        token.lower() for token in re.findall(r"[A-Za-z0-9_]{2,64}", value)
    ).items())


def _query_terms(value: str) -> list[str]:
    if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > 2048:
        raise KnowledgeRetrievalError("invalid_query")
    terms = sorted(set(token.lower() for token in re.findall(r"[A-Za-z0-9_]{2,64}", value)))
    if not terms:
        raise KnowledgeRetrievalError("query_has_no_searchable_terms")
    if len(terms) > 16:
        raise KnowledgeRetrievalError("query_term_limit_exceeded")
    return terms


class KnowledgeRetrievalRepository:
    """Read-only lexical retrieval with per-candidate fresh authorization.

    authorize(session_token, workspace_id, source_id, "knowledge:read",
              policy_revision) must resolve the current session on every call
    and return an actor-bound context. The SQLite connection is caller-owned
    and must be idle on entry.
    """

    MAX_LIMIT = 20
    MAX_CANDIDATES = 200

    def __init__(self, connection: sqlite3.Connection, *, authorize: Callable[..., Any]):
        if not isinstance(connection, sqlite3.Connection):
            raise TypeError("connection must be a sqlite3.Connection")
        if not callable(authorize):
            raise TypeError("fresh authorization callback is required")
        self._db = connection
        self._db.row_factory = sqlite3.Row
        self._authorize = authorize
        self._db.execute("PRAGMA foreign_keys=ON")
        if self._db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise KnowledgeRetrievalError("sqlite_foreign_keys_unavailable")
        if self._db.execute("PRAGMA user_version").fetchone()[0] != 4:
            raise KnowledgeRetrievalError("knowledge_schema_v4_required")

    @staticmethod
    def _text(value: str, name: str, maximum: int = 200) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
            raise KnowledgeRetrievalError(f"invalid_{name}")
        return value

    def _authorize_candidate(
        self, session_token: str, workspace_id: str, source_id: str
    ) -> tuple[str, str] | None:
        token = self._text(session_token, "session_token", 512)
        workspace = self._text(workspace_id, "workspace_id")
        source = self._text(source_id, "source_id")
        try:
            policy = self._db.execute(
                """SELECT sc.policy_version
               FROM knowledge_sources s
               JOIN knowledge_scopes sc ON sc.scope_id=s.scope_id
               WHERE s.source_id=? AND s.workspace_id=? AND s.status='active'
                 AND sc.status='active'""",
                (source, workspace),
            ).fetchone()
        except sqlite3.Error:
            return None
        if policy is None:
            return None
        revision = self._text(policy["policy_version"], "policy_revision")
        try:
            context = self._authorize(
                token, workspace, source, "knowledge:read", revision
            )
        except Exception:
            return None
        if context is None:
            return None
        actor = getattr(context, "actor_id", None)
        if (not isinstance(actor, str) or not actor.strip() or len(actor) > 200 or "\x00" in actor
                or getattr(context, "workspace_id", None) != workspace
                or getattr(context, "resource_id", None) != source
                or getattr(context, "action", None) != "knowledge:read"
                or getattr(context, "policy_revision", None) != revision):
            return None
        try:
            assert_owner_not_erased(self._db, actor)
        except Exception:
            return None
        return actor, revision

    def _locally_authorized(self, actor: str, workspace: str, source: str, revision: str) -> bool:
        row = self._db.execute(
            """SELECT 1
               FROM knowledge_workspace_memberships m
               JOIN knowledge_source_grants g
                 ON g.workspace_id=m.workspace_id AND g.user_id=m.user_id
               JOIN knowledge_sources s
                 ON s.source_id=g.source_id AND s.workspace_id=g.workspace_id
               JOIN knowledge_scopes sc
                 ON sc.scope_id=s.scope_id AND sc.workspace_id=s.workspace_id
               WHERE m.user_id=? AND m.workspace_id=? AND m.status='active'
                 AND g.source_id=? AND g.action='knowledge:read' AND g.status='active'
                 AND s.status='active' AND sc.status='active' AND sc.policy_version=?
               LIMIT 1""",
            (actor, workspace, source, revision),
        ).fetchone()
        return row is not None

    def search(
        self, *, session_token: str, workspace_id: str, query: str, limit: int = 5
    ) -> list[KnowledgeSearchResult]:
        if self._db.in_transaction:
            raise KnowledgeRetrievalError("repository_operation_requires_idle_connection")
        token = self._text(session_token, "session_token", 512)
        workspace = self._text(workspace_id, "workspace_id")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= self.MAX_LIMIT:
            raise KnowledgeRetrievalError("invalid_result_limit")
        terms = _query_terms(query)
        placeholders = ",".join("?" for _ in terms)
        try:
            candidates = self._db.execute(
                f"""SELECT c.chunk_id,c.source_id,c.scope_id,c.generation_id,c.ordinal,
                           SUM(t.frequency) AS score
                    FROM knowledge_terms t
                    JOIN knowledge_chunks c ON c.chunk_id=t.chunk_id
                    JOIN knowledge_source_activation a
                      ON a.source_id=c.source_id AND a.scope_id=c.scope_id
                     AND a.generation_id=c.generation_id
                    JOIN knowledge_generations g
                      ON g.generation_id=a.generation_id AND g.state='active'
                    JOIN knowledge_sources s
                      ON s.source_id=a.source_id AND s.scope_id=a.scope_id
                    JOIN knowledge_scopes sc
                      ON sc.scope_id=a.scope_id AND sc.workspace_id=s.workspace_id
                    WHERE s.workspace_id=? AND s.status='active' AND sc.status='active'
                      AND t.term IN ({placeholders})
                    GROUP BY c.chunk_id,c.source_id,c.scope_id,c.generation_id,c.ordinal
                    ORDER BY score DESC,c.source_id,c.ordinal
                    LIMIT ?""",
                (workspace, *terms, self.MAX_CANDIDATES),
            ).fetchall()
        except sqlite3.Error as exc:
            raise KnowledgeRetrievalError("candidate_ranking_failed") from exc

        results: list[KnowledgeSearchResult] = []
        for candidate in candidates:
            authorized = self._authorize_candidate(
                token, workspace, candidate["source_id"]
            )
            if authorized is None:
                continue
            actor, revision = authorized
            try:
                self._db.execute("BEGIN")
                if not self._locally_authorized(
                    actor, workspace, candidate["source_id"], revision
                ):
                    self._db.rollback()
                    continue
                row = self._db.execute(
                    """SELECT c.text,c.text_sha256,s.scope_id,c.source_id,c.generation_id,c.chunk_id,c.ordinal
                       FROM knowledge_chunks c
                       JOIN knowledge_source_activation a
                         ON a.source_id=c.source_id AND a.scope_id=c.scope_id
                        AND a.generation_id=c.generation_id
                       JOIN knowledge_generations g
                         ON g.generation_id=a.generation_id AND g.state='active'
                       JOIN knowledge_sources s
                         ON s.source_id=a.source_id AND s.scope_id=a.scope_id
                       JOIN knowledge_scopes sc
                         ON sc.scope_id=a.scope_id AND sc.workspace_id=s.workspace_id
                       WHERE c.chunk_id=? AND c.source_id=? AND c.scope_id=?
                         AND c.generation_id=? AND s.workspace_id=? AND s.status='active'
                         AND sc.status='active' AND sc.policy_version=?""",
                    (candidate["chunk_id"], candidate["source_id"], candidate["scope_id"],
                     candidate["generation_id"], workspace, revision),
                ).fetchone()
                if row is None:
                    self._db.rollback()
                    continue
                text_digest = hashlib.sha256(row["text"].encode("utf-8")).hexdigest()
                if text_digest != row["text_sha256"]:
                    raise KnowledgeRetrievalError("published_chunk_integrity_mismatch")
                stored_terms = self._db.execute(
                    "SELECT term,frequency FROM knowledge_terms WHERE chunk_id=? ORDER BY term",
                    (row["chunk_id"],),
                ).fetchall()
                expected_terms = _term_frequencies(row["text"])
                if [(term["term"], term["frequency"]) for term in stored_terms] != expected_terms:
                    raise KnowledgeRetrievalError("published_term_index_integrity_mismatch")
                verified_score = sum(dict(expected_terms).get(term, 0) for term in terms)
                if verified_score != int(candidate["score"]):
                    raise KnowledgeRetrievalError("published_candidate_score_mismatch")
                results.append(KnowledgeSearchResult(
                    source_id=row["source_id"], scope_id=row["scope_id"],
                    generation_id=row["generation_id"], chunk_id=row["chunk_id"],
                    ordinal=row["ordinal"], text=row["text"], score=int(candidate["score"]),
                ))
                self._db.commit()
            except KnowledgeRetrievalError:
                if self._db.in_transaction:
                    self._db.rollback()
                raise
            except sqlite3.Error as exc:
                if self._db.in_transaction:
                    self._db.rollback()
                raise KnowledgeRetrievalError("candidate_read_failed") from exc
            if len(results) >= limit:
                break
        return results
