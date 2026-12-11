"""Privacy-minimizing durable audit records for semantic verification attempts."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid

from core.sqlite_file_security import prepare_private_sqlite_path

MAX_EVIDENCE = 32
MAX_OWNER = 200
MAX_CONVERSATION = 128


class SemanticVerificationAuditStore:
    """Append-only metadata ledger; never stores prompts, answers, or raw evidence."""

    def __init__(self, database_path: str | Path, *, retention_days: int = 90):
        if type(retention_days) is not int or not 1 <= retention_days <= 3650:
            raise ValueError("retention_days must be between 1 and 3650")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.retention_days = retention_days
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS semantic_verification_audit (
                    event_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    answer_sha256 TEXT NOT NULL,
                    evidence_refs_json TEXT NOT NULL,
                    verifier_identity_json TEXT NOT NULL,
                    outcome TEXT NOT NULL CHECK(outcome IN ('valid','invalid','error')),
                    claim_count INTEGER NOT NULL CHECK(claim_count >= 0),
                    supported_count INTEGER NOT NULL CHECK(supported_count >= 0),
                    unsupported_count INTEGER NOT NULL CHECK(unsupported_count >= 0),
                    uncertain_count INTEGER NOT NULL CHECK(uncertain_count >= 0),
                    reason_code TEXT NOT NULL,
                    schema_version INTEGER NOT NULL
                )
            """)
            db.execute("""CREATE INDEX IF NOT EXISTS idx_semantic_audit_owner_time
                          ON semantic_verification_audit(owner_id, created_at DESC)""")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10)
        try:
            db.execute("PRAGMA busy_timeout=10000")
            yield db
        finally:
            db.close()

    @staticmethod
    def _digest(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def record(self, *, owner_id: str, conversation_id: str, answer: str,
               evidence, verifier_identity, report=None, reason_code="verification_error"):
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > MAX_OWNER:
            raise ValueError("invalid owner scope")
        if not isinstance(conversation_id, str) or not conversation_id.strip() or len(conversation_id) > MAX_CONVERSATION:
            raise ValueError("invalid conversation scope")
        if not isinstance(answer, str) or len(answer) > 24000:
            raise ValueError("answer digest input is invalid")
        if not isinstance(evidence, (list, tuple)) or len(evidence) > MAX_EVIDENCE:
            raise ValueError("evidence metadata exceeds bounds")
        refs = []
        for item in evidence:
            if not isinstance(item, dict):
                raise ValueError("evidence metadata must be mappings")
            source = item.get("source")
            record_id = item.get("source_record_id")
            claim_key = item.get("claim_key")
            kind = item.get("kind")
            projection_status = kind == "task_plan_projection_status"
            omitted_ids = item.get("omitted_step_ids", ()) if projection_status else ()
            if (
                projection_status
                and (
                    not isinstance(item.get("complete"), bool)
                    or not isinstance(omitted_ids, (list, tuple))
                    or len(omitted_ids) > 32
                    or any(not isinstance(step_id, str) or not step_id or len(step_id) > 128
                           for step_id in omitted_ids)
                )
            ):
                raise ValueError("task-plan projection audit metadata is invalid")
            refs.append({
                "source": str(source)[:80] if isinstance(source, str) else "unknown",
                "kind": str(kind)[:80] if isinstance(kind, str) else "unknown",
                "record_digest": self._digest(record_id) if isinstance(record_id, str) else None,
                "claim_key_digest": self._digest(claim_key) if isinstance(claim_key, str) else None,
                "projection_complete": item.get("complete") if projection_status else None,
                "omitted_step_count": len(omitted_ids) if projection_status else None,
                "omitted_step_ids_digest": self._digest(
                    json.dumps(sorted(omitted_ids), separators=(",", ":"))
                ) if projection_status and omitted_ids else None,
            })
        identity = verifier_identity if isinstance(verifier_identity, (list, tuple)) else ()
        safe_identity = [str(part)[:256] for part in identity[:3]]
        counts = {
            "claim_count": int(report.get("claim_count", 0)) if isinstance(report, dict) else 0,
            "supported_count": int(report.get("supported_count", 0)) if isinstance(report, dict) else 0,
            "unsupported_count": len(report.get("unsupported_claims", ())) if isinstance(report, dict) else 0,
            "uncertain_count": len(report.get("uncertain_claims", ())) if isinstance(report, dict) else 0,
        }
        if any(type(v) is not int or v < 0 or v > 64 for v in counts.values()):
            raise ValueError("verification counts are invalid")
        outcome = "valid" if isinstance(report, dict) and report.get("valid") is True else (
            "invalid" if isinstance(report, dict) else "error"
        )
        if not isinstance(reason_code, str) or not reason_code or len(reason_code) > 80:
            raise ValueError("invalid reason code")
        now = datetime.now(timezone.utc)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT INTO semantic_verification_audit
                (event_id, owner_id, conversation_id, created_at, answer_sha256,
                 evidence_refs_json, verifier_identity_json, outcome, claim_count,
                 supported_count, unsupported_count, uncertain_count, reason_code, schema_version)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)""",
                (uuid.uuid4().hex, owner_id, conversation_id, now.isoformat(),
                 self._digest(answer), json.dumps(refs, separators=(",", ":")),
                 json.dumps(safe_identity, separators=(",", ":")), outcome,
                 counts["claim_count"], counts["supported_count"],
                 counts["unsupported_count"], counts["uncertain_count"], reason_code))
            cutoff = (now.timestamp() - self.retention_days * 86400)
            cutoff_iso = datetime.fromtimestamp(cutoff, timezone.utc).isoformat()
            db.execute("DELETE FROM semantic_verification_audit WHERE created_at < ?", (cutoff_iso,))
            db.commit()
        return True

    def recent(self, *, owner_id: str, limit: int = 50):
        """Return metadata-only records for exactly one owner."""
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > MAX_OWNER:
            raise ValueError("invalid owner scope")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        with self._connect() as db:
            rows = db.execute(
                """SELECT event_id, conversation_id, created_at, answer_sha256,
                          evidence_refs_json, verifier_identity_json, outcome,
                          claim_count, supported_count, unsupported_count,
                          uncertain_count, reason_code, schema_version
                   FROM semantic_verification_audit
                   WHERE owner_id=? ORDER BY created_at DESC, event_id DESC LIMIT ?""",
                (owner_id.strip(), limit),
            ).fetchall()
        return [{
            "event_id": row[0], "conversation_id": row[1], "created_at": row[2],
            "answer_sha256": row[3], "evidence_refs": json.loads(row[4]),
            "verifier_identity": json.loads(row[5]), "outcome": row[6],
            "claim_count": row[7], "supported_count": row[8],
            "unsupported_count": row[9], "uncertain_count": row[10],
            "reason_code": row[11], "schema_version": row[12],
        } for row in rows]


__all__ = ["SemanticVerificationAuditStore"]
