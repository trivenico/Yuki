"""Immutable owner-scoped storage for reusable task-harness components.

Artifacts are inert UTF-8 content. This module never executes, imports, or
interprets stored prompts, skills, guidance, or worker plans.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
import sqlite3

from core.sqlite_file_security import prepare_private_sqlite_path

_ALLOWED_COMPONENTS = frozenset({
    "system_prompt", "tool_guidance", "skills", "worker_plan",
})
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_MAX_CONTENT_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class HarnessComponentArtifact:
    owner_id: str
    component_name: str
    version: str
    digest: str
    content: str
    created_at: str


class HarnessComponentStore:
    """Append-only content-addressed storage; owner identity is supplied by host."""

    def __init__(self, database_path: str | Path, *, max_artifacts: int = 10_000):
        if type(max_artifacts) is not int or not 1 <= max_artifacts <= 1_000_000:
            raise ValueError("max_artifacts must be an integer between 1 and 1000000")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.max_artifacts = max_artifacts
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS harness_component_artifacts (
                    owner_id TEXT NOT NULL,
                    component_name TEXT NOT NULL,
                    version TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(owner_id, component_name, version),
                    UNIQUE(owner_id, component_name, digest)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_harness_component_digest
                ON harness_component_artifacts(owner_id, component_name, digest)
            """)

    def _connect(self):
        self.database_path = prepare_private_sqlite_path(self.database_path)
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @staticmethod
    def _validate(owner_id: str, component_name: str, version: str, content: str):
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200 or "\x00" in owner_id:
            raise ValueError("owner_id must be non-empty bounded text")
        if not isinstance(component_name, str) or component_name not in _ALLOWED_COMPONENTS:
            raise ValueError("component_name is not adaptable")
        if not isinstance(version, str) or not _ID.fullmatch(version):
            raise ValueError("version must be a bounded identifier")
        if not isinstance(content, str) or not content.strip() or "\x00" in content:
            raise ValueError("content must be non-empty UTF-8 text")
        try:
            encoded = content.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("content must be valid UTF-8") from exc
        if len(encoded) > _MAX_CONTENT_BYTES:
            raise ValueError("component content exceeds the 65536-byte limit")
        return owner_id.strip(), encoded

    @staticmethod
    def _artifact(row: sqlite3.Row) -> HarnessComponentArtifact:
        content = row["content"]
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if digest != row["digest"]:
            raise RuntimeError("harness component artifact integrity verification failed")
        return HarnessComponentArtifact(
            owner_id=row["owner_id"], component_name=row["component_name"],
            version=row["version"], digest=digest, content=content,
            created_at=row["created_at"],
        )

    def put(self, *, owner_id: str, component_name: str, version: str,
            content: str) -> HarnessComponentArtifact:
        owner, encoded = self._validate(owner_id, component_name, version, content)
        normalized_content = encoded.decode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        created = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM harness_component_artifacts "
                "WHERE owner_id=? AND component_name=? AND version=?",
                (owner, component_name, version),
            ).fetchone()
            if existing is not None:
                artifact = self._artifact(existing)
                if artifact.digest != digest:
                    raise ValueError("component version is immutable; choose a new version")
                return artifact
            count = db.execute(
                "SELECT COUNT(*) AS n FROM harness_component_artifacts WHERE owner_id=?",
                (owner,),
            ).fetchone()["n"]
            if count >= self.max_artifacts:
                raise ValueError("harness component artifact capacity reached")
            try:
                db.execute(
                    "INSERT INTO harness_component_artifacts "
                    "(owner_id,component_name,version,digest,content,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (owner, component_name, version, digest, normalized_content, created),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("component digest is already stored under another version") from exc
            row = db.execute(
                "SELECT * FROM harness_component_artifacts "
                "WHERE owner_id=? AND component_name=? AND version=?",
                (owner, component_name, version),
            ).fetchone()
        return self._artifact(row)

    def get(self, *, owner_id: str, component_name: str,
            version: str) -> HarnessComponentArtifact:
        owner, _ = self._validate(owner_id, component_name, version, "lookup")
        with closing(self._connect()) as db, db:
            row = db.execute(
                "SELECT * FROM harness_component_artifacts "
                "WHERE owner_id=? AND component_name=? AND version=?",
                (owner, component_name, version),
            ).fetchone()
        if row is None:
            raise KeyError("harness component artifact not found")
        return self._artifact(row)

    def get_by_digest(self, *, owner_id: str, component_name: str,
                      digest: str) -> HarnessComponentArtifact:
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("digest must be a SHA-256 hex digest")
        # Validate identity without imposing a content lookup side effect.
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200:
            raise ValueError("owner_id must be non-empty bounded text")
        if component_name not in _ALLOWED_COMPONENTS:
            raise ValueError("component_name is not adaptable")
        with closing(self._connect()) as db, db:
            row = db.execute(
                "SELECT * FROM harness_component_artifacts "
                "WHERE owner_id=? AND component_name=? AND digest=?",
                (owner_id.strip(), component_name, digest),
            ).fetchone()
        if row is None:
            raise KeyError("harness component artifact not found")
        return self._artifact(row)

    def resolve_ref(self, *, owner_id: str, component_ref) -> HarnessComponentArtifact:
        """Resolve a TaskHarness component ref only when name/version/digest all match."""
        from core.task_harness import HarnessComponentRef

        if not isinstance(component_ref, HarnessComponentRef):
            raise TypeError("component_ref must be a HarnessComponentRef")
        artifact = self.get_by_digest(
            owner_id=owner_id, component_name=component_ref.name,
            digest=component_ref.digest,
        )
        if artifact.version != component_ref.version:
            raise ValueError("component reference version does not match stored artifact")
        return artifact

    def list_versions(self, *, owner_id: str, component_name: str) -> tuple[HarnessComponentArtifact, ...]:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200:
            raise ValueError("owner_id must be non-empty bounded text")
        if component_name not in _ALLOWED_COMPONENTS:
            raise ValueError("component_name is not adaptable")
        with closing(self._connect()) as db, db:
            rows = db.execute(
                "SELECT * FROM harness_component_artifacts "
                "WHERE owner_id=? AND component_name=? ORDER BY created_at, version",
                (owner_id.strip(), component_name),
            ).fetchall()
        return tuple(self._artifact(row) for row in rows)
