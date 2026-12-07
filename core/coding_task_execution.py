"""Execute approved coding-task checks and persist non-secret evidence."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from contextlib import closing
import hashlib, json, secrets, sqlite3
from pathlib import Path
from core.sqlite_file_security import prepare_private_sqlite_path
from typing import Callable, FrozenSet
from core.coding_task_runner import SandboxExecutionError, SandboxExecutionRequest, SandboxExecutionResult, run_sandboxed_task
from core.coding_tasks import CodingTaskError, CodingTaskStore
from core.sandbox_policy import SandboxPolicy

class CodingTaskExecutionError(RuntimeError):
    """Execution request failed validation or execution."""

@dataclass(frozen=True)
class CodingTaskExecutionAttempt:
    attempt_id: str
    task_id: str
    patch_sha256: str
    command_sha256: str
    state: str
    created_at: str
    updated_at: str
    evidence: "CodingTaskExecutionEvidence | None"


@dataclass(frozen=True)
class CodingTaskExecutionReconciliation:
    reconciliation_id: str
    attempt_id: str
    operator_id: str
    resolution: str
    evidence_reference: str | None
    notes: str
    created_at: str


@dataclass(frozen=True)
class CodingTaskExecutionEvidence:
    run_id: str
    task_id: str
    patch_sha256: str
    command_sha256: str
    output_sha256: str
    output_bytes: int
    returncode: int
    timed_out: bool
    output_truncated: bool
    duration_seconds: float
    created_at: str

def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()

class CodingTaskExecutionStore:
    """SQLite evidence store that deliberately never persists raw logs."""
    def __init__(self, database_path: str):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path")
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("""CREATE TABLE IF NOT EXISTS coding_task_execution_attempts (
                attempt_id TEXT PRIMARY KEY, execution_key_hash TEXT NOT NULL UNIQUE,
                task_id TEXT NOT NULL, patch_sha256 TEXT NOT NULL, command_sha256 TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('reserved','completed','uncertain')),
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, owner_hash TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS coding_task_execution_reconciliations (
                reconciliation_id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL,
                operator_id TEXT NOT NULL, resolution TEXT NOT NULL CHECK(
                    resolution IN ('confirmed_completed','confirmed_not_executed','inconclusive')),
                evidence_reference TEXT, notes TEXT NOT NULL, created_at TEXT NOT NULL)""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(coding_task_execution_attempts)")}
            if "owner_hash" not in columns:
                db.execute("ALTER TABLE coding_task_execution_attempts ADD COLUMN owner_hash TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS idx_coding_attempts_created ON coding_task_execution_attempts(created_at DESC)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_coding_attempts_owner_created ON coding_task_execution_attempts(owner_hash, created_at DESC)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_coding_reconciliations_attempt ON coding_task_execution_reconciliations(attempt_id, created_at DESC)")
            db.execute("""CREATE TABLE IF NOT EXISTS coding_task_execution_evidence (
                run_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, patch_sha256 TEXT NOT NULL,
                command_sha256 TEXT NOT NULL, output_sha256 TEXT NOT NULL, output_bytes INTEGER NOT NULL,
                returncode INTEGER NOT NULL, timed_out INTEGER NOT NULL, output_truncated INTEGER NOT NULL,
                duration_seconds REAL NOT NULL, created_at TEXT NOT NULL)""")

    def reserve_attempt(self, *, execution_key: str, task_id: str,
                        patch_sha256: str, command_sha256: str, owner_hash: str | None = None) -> str:
        """Durably reserve an attempt before side effects; keys are single-use."""
        if (not isinstance(execution_key, str) or not 8 <= len(execution_key) <= 200
                or "\x00" in execution_key):
            raise CodingTaskExecutionError("execution_key must be bounded single-use text")
        for value, field in ((task_id, "task_id"), (patch_sha256, "patch_sha256"),
                             (command_sha256, "command_sha256")):
            if not isinstance(value, str) or not value:
                raise CodingTaskExecutionError(field + " is required")
        if owner_hash is not None and (not isinstance(owner_hash, str) or len(owner_hash) != 64 or any(ch not in "0123456789abcdef" for ch in owner_hash)):
            raise CodingTaskExecutionError("owner_hash must be a lowercase SHA-256 digest")
        key_hash = _digest(execution_key.encode("utf-8"))
        attempt_id = secrets.token_urlsafe(18)
        now = datetime.now(timezone.utc).isoformat()
        try:
            with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
                db.execute("PRAGMA busy_timeout=5000")
                db.execute("""INSERT INTO coding_task_execution_attempts
                    (attempt_id, execution_key_hash, task_id, patch_sha256,
                     command_sha256, state, created_at, updated_at, owner_hash)
                    VALUES (?, ?, ?, ?, ?, 'reserved', ?, ?, ?)""",
                    (attempt_id, key_hash, task_id, patch_sha256,
                     command_sha256, now, now, owner_hash))
                db.commit()
        except sqlite3.IntegrityError as exc:
            raise CodingTaskExecutionError(
                "execution key was already used; reconcile its prior attempt before retrying"
            ) from exc
        except sqlite3.Error as exc:
            raise CodingTaskExecutionError("execution attempt reservation failed") from exc
        return attempt_id

    def finish_attempt(self, attempt_id: str, *, state: str) -> None:
        """Finalize a reserved attempt; completed requires matching persisted evidence."""
        if state not in {"completed", "uncertain"}:
            raise ValueError("invalid execution attempt state")
        now = datetime.now(timezone.utc).isoformat()
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("BEGIN IMMEDIATE")
            if state == "completed":
                evidence = db.execute("""SELECT 1 FROM coding_task_execution_evidence
                    WHERE run_id=?""", (attempt_id,)).fetchone()
                if evidence is None:
                    raise CodingTaskExecutionError("completed attempts require persisted execution evidence")
            updated = db.execute("""UPDATE coding_task_execution_attempts
                SET state=?, updated_at=? WHERE attempt_id=? AND state='reserved'""",
                (state, now, attempt_id))
            if updated.rowcount != 1:
                raise CodingTaskExecutionError("execution attempt is missing or already finalized")
            db.commit()

    def record(self, e: CodingTaskExecutionEvidence) -> None:
        """Persist evidence only when it matches a live reserved attempt exactly."""
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("BEGIN IMMEDIATE")
            attempt = db.execute("""SELECT task_id, patch_sha256, command_sha256, state
                FROM coding_task_execution_attempts WHERE attempt_id=?""", (e.run_id,)).fetchone()
            if attempt is None or attempt[3] != "reserved":
                raise CodingTaskExecutionError("evidence requires a reserved execution attempt")
            if (attempt[0], attempt[1], attempt[2]) != (e.task_id, e.patch_sha256, e.command_sha256):
                raise CodingTaskExecutionError("execution evidence does not match its reserved attempt")
            db.execute("INSERT INTO coding_task_execution_evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (e.run_id,e.task_id,e.patch_sha256,e.command_sha256,e.output_sha256,e.output_bytes,
                 e.returncode,int(e.timed_out),int(e.output_truncated),e.duration_seconds,e.created_at))
            db.commit()

    def list_attempts(self, *, state: str | None = None, limit: int = 50) -> list[CodingTaskExecutionAttempt]:
        """List bounded attempt metadata with correlated evidence; never return key hashes."""
        if state is not None and state not in {"reserved", "completed", "uncertain"}:
            raise ValueError("invalid attempt state")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            query = """SELECT a.*, e.run_id AS evidence_run_id, e.task_id AS evidence_task_id,
                e.patch_sha256 AS evidence_patch_sha256, e.command_sha256 AS evidence_command_sha256,
                e.output_sha256, e.output_bytes, e.returncode, e.timed_out, e.output_truncated,
                e.duration_seconds, e.created_at AS evidence_created_at
                FROM coding_task_execution_attempts a
                LEFT JOIN coding_task_execution_evidence e ON e.run_id=a.attempt_id"""
            params: tuple = ()
            if state is not None:
                query += " WHERE a.state=?"
                params = (state,)
            query += " ORDER BY a.created_at DESC LIMIT ?"
            rows = db.execute(query, (*params, limit)).fetchall()
        result = []
        for row in rows:
            evidence = None
            if row["evidence_run_id"] is not None:
                evidence = CodingTaskExecutionEvidence(
                    row["evidence_run_id"], row["evidence_task_id"], row["evidence_patch_sha256"],
                    row["evidence_command_sha256"], row["output_sha256"], row["output_bytes"],
                    row["returncode"], bool(row["timed_out"]), bool(row["output_truncated"]),
                    row["duration_seconds"], row["evidence_created_at"])
            result.append(CodingTaskExecutionAttempt(
                row["attempt_id"], row["task_id"], row["patch_sha256"], row["command_sha256"],
                row["state"], row["created_at"], row["updated_at"], evidence))
        return result

    def get_attempt(self, attempt_id: str) -> CodingTaskExecutionAttempt:
        if not isinstance(attempt_id, str) or not attempt_id or len(attempt_id) > 128:
            raise ValueError("invalid attempt_id")
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            row = db.execute("SELECT * FROM coding_task_execution_attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            evidence_row = db.execute("SELECT * FROM coding_task_execution_evidence WHERE run_id=?", (attempt_id,)).fetchone()
        if row is None:
            raise KeyError("Execution attempt not found")
        evidence = None if evidence_row is None else CodingTaskExecutionEvidence(
            evidence_row["run_id"], evidence_row["task_id"], evidence_row["patch_sha256"],
            evidence_row["command_sha256"], evidence_row["output_sha256"], evidence_row["output_bytes"],
            evidence_row["returncode"], bool(evidence_row["timed_out"]), bool(evidence_row["output_truncated"]),
            evidence_row["duration_seconds"], evidence_row["created_at"])
        return CodingTaskExecutionAttempt(row["attempt_id"], row["task_id"], row["patch_sha256"],
            row["command_sha256"], row["state"], row["created_at"], row["updated_at"], evidence)

    def list_attempts_for_owner(self, *, owner_hash: str, state: str | None = None,
                                limit: int = 50) -> list[CodingTaskExecutionAttempt]:
        """List only attempts belonging to an authenticated owner's digest."""
        if not isinstance(owner_hash, str) or len(owner_hash) != 64 or any(ch not in "0123456789abcdef" for ch in owner_hash):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest")
        if state is not None and state not in {"reserved", "completed", "uncertain"}:
            raise ValueError("invalid attempt state")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            query = """SELECT a.*, e.run_id AS evidence_run_id, e.task_id AS evidence_task_id,
                e.patch_sha256 AS evidence_patch_sha256, e.command_sha256 AS evidence_command_sha256,
                e.output_sha256, e.output_bytes, e.returncode, e.timed_out, e.output_truncated,
                e.duration_seconds, e.created_at AS evidence_created_at
                FROM coding_task_execution_attempts a
                LEFT JOIN coding_task_execution_evidence e ON e.run_id=a.attempt_id
                WHERE a.owner_hash=?"""
            params: tuple = (owner_hash,)
            if state is not None:
                query += " AND a.state=?"
                params += (state,)
            query += " ORDER BY a.created_at DESC LIMIT ?"
            rows = db.execute(query, (*params, limit)).fetchall()
        return [self._attempt_from_row(row) for row in rows]

    def get_attempt_for_owner(self, attempt_id: str, *, owner_hash: str) -> CodingTaskExecutionAttempt:
        if not isinstance(owner_hash, str) or len(owner_hash) != 64 or any(ch not in "0123456789abcdef" for ch in owner_hash):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest")
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            row = db.execute("""SELECT a.*, e.run_id AS evidence_run_id, e.task_id AS evidence_task_id,
                e.patch_sha256 AS evidence_patch_sha256, e.command_sha256 AS evidence_command_sha256,
                e.output_sha256, e.output_bytes, e.returncode, e.timed_out, e.output_truncated,
                e.duration_seconds, e.created_at AS evidence_created_at
                FROM coding_task_execution_attempts a
                LEFT JOIN coding_task_execution_evidence e ON e.run_id=a.attempt_id
                WHERE a.attempt_id=? AND a.owner_hash=?""", (attempt_id, owner_hash)).fetchone()
        if row is None:
            raise KeyError("Execution attempt not found")
        return self._attempt_from_row(row)

    @staticmethod
    def _attempt_from_row(row):
        evidence = None
        if row["evidence_run_id"] is not None:
            evidence = CodingTaskExecutionEvidence(
                row["evidence_run_id"], row["evidence_task_id"], row["evidence_patch_sha256"],
                row["evidence_command_sha256"], row["output_sha256"], row["output_bytes"],
                row["returncode"], bool(row["timed_out"]), bool(row["output_truncated"]),
                row["duration_seconds"], row["evidence_created_at"])
        return CodingTaskExecutionAttempt(row["attempt_id"], row["task_id"], row["patch_sha256"],
            row["command_sha256"], row["state"], row["created_at"], row["updated_at"], evidence)

    def reconcile_attempt(self, attempt_id: str, *, operator_id: str, resolution: str,
                          evidence_reference: str | None = None, notes: str = "") -> CodingTaskExecutionReconciliation:
        """Append an operator decision atomically; never reopens or replays an attempt."""
        if not isinstance(attempt_id, str) or not attempt_id or len(attempt_id) > 128:
            raise ValueError("invalid attempt_id")
        if not isinstance(operator_id, str) or not operator_id.strip() or len(operator_id) > 200 or "\x00" in operator_id:
            raise ValueError("operator_id must be bounded text")
        if not isinstance(resolution, str) or resolution not in {"confirmed_completed", "confirmed_not_executed", "inconclusive"}:
            raise ValueError("invalid reconciliation resolution")
        if evidence_reference is not None and (
            not isinstance(evidence_reference, str) or not evidence_reference.strip()
            or len(evidence_reference) > 500 or "\x00" in evidence_reference
        ):
            raise ValueError("evidence_reference must be bounded text")
        if not isinstance(notes, str) or len(notes) > 4000 or "\x00" in notes:
            raise ValueError("notes must be bounded text")
        reconciliation = CodingTaskExecutionReconciliation(
            secrets.token_urlsafe(18), attempt_id, operator_id, resolution,
            evidence_reference.strip() if evidence_reference else None, notes.strip(),
            datetime.now(timezone.utc).isoformat())
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT a.state, e.run_id FROM coding_task_execution_attempts a
                LEFT JOIN coding_task_execution_evidence e ON e.run_id=a.attempt_id
                WHERE a.attempt_id=?""", (attempt_id,)).fetchone()
            if row is None:
                raise KeyError("Execution attempt not found")
            if row[0] not in {"reserved", "uncertain"}:
                raise CodingTaskExecutionError("only reserved or uncertain attempts require reconciliation")
            if resolution == "confirmed_completed" and row[1] is None and not evidence_reference:
                raise ValueError("completion requires correlated evidence or an external evidence reference")
            if resolution == "confirmed_not_executed" and row[1] is not None:
                raise ValueError("attempt already has completion evidence")
            db.execute("""INSERT INTO coding_task_execution_reconciliations
                (reconciliation_id, attempt_id, operator_id, resolution, evidence_reference, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (reconciliation.reconciliation_id, reconciliation.attempt_id, reconciliation.operator_id,
                 reconciliation.resolution, reconciliation.evidence_reference, reconciliation.notes,
                 reconciliation.created_at))
            db.commit()
        return reconciliation

    def list_reconciliations(self, attempt_id: str) -> list[CodingTaskExecutionReconciliation]:
        self.get_attempt(attempt_id)
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""SELECT * FROM coding_task_execution_reconciliations
                WHERE attempt_id=? ORDER BY created_at ASC""", (attempt_id,)).fetchall()
        return [CodingTaskExecutionReconciliation(
            row["reconciliation_id"], row["attempt_id"], row["operator_id"], row["resolution"],
            row["evidence_reference"], row["notes"], row["created_at"]) for row in rows]

    def get(self, run_id: str) -> CodingTaskExecutionEvidence:
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            row = db.execute("SELECT * FROM coding_task_execution_evidence WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError("Execution evidence not found")
        return CodingTaskExecutionEvidence(row["run_id"],row["task_id"],row["patch_sha256"],
            row["command_sha256"],row["output_sha256"],row["output_bytes"],row["returncode"],
            bool(row["timed_out"]),bool(row["output_truncated"]),row["duration_seconds"],row["created_at"])

def execute_approved_coding_task(
    task_store: CodingTaskStore, evidence_store: CodingTaskExecutionStore, policy: SandboxPolicy, *,
    task_id: str, execution_key: str, image: str, workspace: str, command: list[str] | tuple[str, ...],
    approve: Callable[[str, str, SandboxExecutionRequest], bool],
    allowed_executables: FrozenSet[str] = frozenset({"python", "python3", "pytest", "ruff", "mypy"}),
) -> tuple[SandboxExecutionResult, CodingTaskExecutionEvidence]:
    """Run a bounded check; approval is bound to task, patch digest, and exact request."""
    try:
        task = task_store.get(task_id)
    except (CodingTaskError, KeyError, ValueError) as exc:
        raise CodingTaskExecutionError("coding task does not exist or is invalid") from exc
    if task.state != "approved":
        raise CodingTaskExecutionError("task must be explicitly approved before execution")
    if not task.patch_sha256 or not task_store.patch_integrity_ok(task_id):
        raise CodingTaskExecutionError("approved task must have an intact reviewed patch")
    task_workspace, requested_workspace = str(Path(task.workspace).resolve()), str(Path(workspace).resolve())
    if task_workspace != requested_workspace:
        raise CodingTaskExecutionError("execution workspace differs from reviewed task workspace")
    if not isinstance(command, (list, tuple)) or not command or any(
        not isinstance(part, str) or not part or "\x00" in part for part in command
    ):
        raise CodingTaskExecutionError("command must be a non-empty argv list of NUL-free strings")
    executable = Path(command[0]).name
    if executable not in allowed_executables or command[0] != executable:
        raise CodingTaskExecutionError("command executable is not in the configured allowlist")
    if not callable(approve):
        raise CodingTaskExecutionError("trusted approval adapter is required")
    command_digest = _digest(json.dumps(list(command), ensure_ascii=True).encode("utf-8"))
    attempt_id = evidence_store.reserve_attempt(
        execution_key=execution_key, task_id=task_id,
        patch_sha256=task.patch_sha256, command_sha256=command_digest,
        owner_hash=task.owner_hash,
    )
    def bound_approval(request: SandboxExecutionRequest) -> bool:
        return approve(task_id, task.patch_sha256, request)
    try:
        result = run_sandboxed_task(policy, image=image, workspace=requested_workspace,
                                    command=command, approve=bound_approval)
    except Exception as exc:
        # A runner exception may occur after the external process started. Mark
        # the attempt uncertain and require explicit reconciliation, never replay.
        try:
            evidence_store.finish_attempt(attempt_id, state="uncertain")
        except Exception:
            pass
        raise CodingTaskExecutionError("sandbox execution outcome is uncertain; reconcile before retry") from exc
    output = result.output.encode("utf-8")
    evidence = CodingTaskExecutionEvidence(
        attempt_id, task_id, task.patch_sha256, command_digest,
        _digest(output), len(output), result.returncode, result.timed_out,
        result.output_truncated, result.duration_seconds, datetime.now(timezone.utc).isoformat())
    try:
        evidence_store.record(evidence)
        evidence_store.finish_attempt(attempt_id, state="completed")
    except sqlite3.Error as exc:
        # Leave the reservation in place: execution may have happened, so a
        # repeated request with this key must not start the same operation again.
        raise CodingTaskExecutionError("execution evidence persistence failed; reconcile before retry") from exc
    return result, evidence
