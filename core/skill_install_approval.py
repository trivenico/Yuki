"""Durable, single-use local approval for exact Agent Skill installations.

This store is intended for interactive local CLI and native desktop sessions,
where a live local account session gates the owner confirmation. Hosted
applications must use an authenticated owner-approval service of their own; a
local owner ID is not a network authentication credential.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import math
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Callable, Iterator

from core.portable_paths import validate_portable_relative_path
from core.sqlite_file_security import prepare_private_sqlite_path

_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
_COMMIT_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{40,128}$")


class LocalSkillInstallApprovalStore:
    """Hash-only, owner/source/tree-bound, expiring one-shot local approvals."""

    def __init__(
        self,
        database: str | Path,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not callable(clock):
            raise TypeError("skill_approval_clock_must_be_callable")
        self.database = prepare_private_sqlite_path(database)
        self._clock = clock
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS skill_install_approvals (
                        grant_hash TEXT PRIMARY KEY,
                        owner_hash TEXT NOT NULL,
                        repository TEXT NOT NULL,
                        commit_sha TEXT NOT NULL,
                        skill_path TEXT NOT NULL,
                        tree_digest TEXT NOT NULL,
                        state TEXT NOT NULL CHECK (state IN ('active','consumed','revoked')),
                        created_at REAL NOT NULL,
                        expires_at REAL NOT NULL,
                        consumed_at REAL
                    )
                """)
                connection.execute("""
                    CREATE INDEX IF NOT EXISTS skill_install_approval_owner_idx
                    ON skill_install_approvals(owner_hash, state, expires_at)
                """)
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS skill_install_approval_audit (
                        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        grant_hash TEXT NOT NULL,
                        owner_hash TEXT NOT NULL,
                        action TEXT NOT NULL,
                        repository TEXT NOT NULL,
                        commit_sha TEXT NOT NULL,
                        skill_path TEXT NOT NULL,
                        tree_digest TEXT NOT NULL,
                        created_at REAL NOT NULL
                    )
                """)
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database, timeout=10.0, isolation_level=None)
        try:
            connection.execute("PRAGMA busy_timeout=10000")
            yield connection
        finally:
            connection.close()

    @staticmethod
    def _text(value: object, label: str, maximum: int = 160) -> str:
        if not isinstance(value, str) or not value or value != value.strip() or len(value) > maximum:
            raise ValueError("skill_install_" + label + "_invalid")
        return value

    @classmethod
    def _binding(
        cls,
        *,
        owner_id: str,
        repository: str,
        commit: str,
        skill_path: str,
        tree_digest: str,
    ) -> tuple[str, str, str, str, str]:
        owner = cls._text(owner_id, "owner")
        if not isinstance(repository, str) or not _REPOSITORY_RE.fullmatch(repository):
            raise ValueError("skill_install_repository_invalid")
        if not isinstance(commit, str) or not _COMMIT_RE.fullmatch(commit):
            raise ValueError("skill_install_commit_invalid")
        if not isinstance(tree_digest, str) or not _DIGEST_RE.fullmatch(tree_digest):
            raise ValueError("skill_install_tree_digest_invalid")
        validate_portable_relative_path(skill_path, max_length=240, max_depth=16)
        return owner, repository, commit, skill_path, tree_digest

    def _now(self) -> float:
        value = float(self._clock())
        if not math.isfinite(value) or value <= 0:
            raise ValueError("skill_install_approval_clock_invalid")
        return value

    @staticmethod
    def _hash(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def issue(
        self,
        *,
        owner_id: str,
        repository: str,
        commit: str,
        skill_path: str,
        tree_digest: str,
        confirmed: bool,
        ttl_seconds: int = 120,
    ) -> str:
        if confirmed is not True:
            raise PermissionError("explicit_local_skill_install_approval_required")
        owner, repository, commit, skill_path, tree_digest = self._binding(
            owner_id=owner_id, repository=repository, commit=commit,
            skill_path=skill_path, tree_digest=tree_digest,
        )
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 300:
            raise ValueError("skill_install_approval_ttl_invalid")
        now = self._now()
        token = secrets.token_urlsafe(32)
        grant_hash = self._hash(token)
        owner_hash = self._hash(owner)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute("""
                    INSERT INTO skill_install_approvals
                    (grant_hash, owner_hash, repository, commit_sha, skill_path,
                     tree_digest, state, created_at, expires_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?)
                """, (
                    grant_hash, owner_hash, repository, commit,
                    skill_path, tree_digest, now, now + ttl_seconds,
                ))
                self._audit(
                    connection, grant_hash, owner_hash, "issued",
                    repository, commit, skill_path, tree_digest, now,
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        return token

    def consume(
        self,
        *,
        token: str,
        owner_id: str,
        operation: str,
        repository: str,
        commit: str,
        skill_path: str,
        tree_digest: str,
    ) -> bool:
        if operation != "install" or not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
            return False
        owner, repository, commit, skill_path, tree_digest = self._binding(
            owner_id=owner_id, repository=repository, commit=commit,
            skill_path=skill_path, tree_digest=tree_digest,
        )
        now = self._now()
        grant_hash = self._hash(token)
        owner_hash = self._hash(owner)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = connection.execute("""
                    UPDATE skill_install_approvals
                    SET state='consumed', consumed_at=?
                    WHERE grant_hash=? AND owner_hash=? AND repository=?
                      AND commit_sha=? AND skill_path=? AND tree_digest=?
                      AND state='active' AND expires_at>?
                """, (
                    now, grant_hash, owner_hash, repository,
                    commit, skill_path, tree_digest, now,
                ))
                accepted = cursor.rowcount == 1
                if accepted:
                    self._audit(
                        connection, grant_hash, owner_hash, "consumed",
                        repository, commit, skill_path, tree_digest, now,
                    )
                connection.commit()
                return accepted
            except BaseException:
                connection.rollback()
                raise

    def revoke(self, *, token: str, owner_id: str) -> bool:
        owner = self._text(owner_id, "owner")
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
            return False
        now = self._now()
        grant_hash = self._hash(token)
        owner_hash = self._hash(owner)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute("""
                    SELECT repository, commit_sha, skill_path, tree_digest
                    FROM skill_install_approvals
                    WHERE grant_hash=? AND owner_hash=? AND state='active' AND expires_at>?
                """, (grant_hash, owner_hash, now)).fetchone()
                if row is None:
                    connection.commit()
                    return False
                cursor = connection.execute("""
                    UPDATE skill_install_approvals SET state='revoked'
                    WHERE grant_hash=? AND owner_hash=? AND state='active' AND expires_at>?
                """, (grant_hash, owner_hash, now))
                if cursor.rowcount == 1:
                    self._audit(
                        connection, grant_hash, owner_hash, "revoked",
                        row[0], row[1], row[2], row[3], now,
                    )
                connection.commit()
                return cursor.rowcount == 1
            except BaseException:
                connection.rollback()
                raise

    def audit_events(self, *, owner_id: str) -> tuple[dict[str, object], ...]:
        owner_hash = self._hash(self._text(owner_id, "owner"))
        with self._connect() as connection:
            rows = connection.execute("""
                SELECT action, repository, commit_sha, skill_path, tree_digest, created_at
                FROM skill_install_approval_audit
                WHERE owner_hash=? ORDER BY event_id
            """, (owner_hash,)).fetchall()
        return tuple({
            "action": row[0], "repository": row[1], "commit": row[2],
            "skill_path": row[3], "tree_digest": row[4], "created_at": row[5],
        } for row in rows)

    @staticmethod
    def _audit(
        connection, grant_hash, owner_hash, action,
        repository, commit, skill_path, tree_digest, now,
    ) -> None:
        connection.execute("""
            INSERT INTO skill_install_approval_audit
            (grant_hash, owner_hash, action, repository, commit_sha,
             skill_path, tree_digest, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            grant_hash, owner_hash, action, repository, commit,
            skill_path, tree_digest, now,
        ))
