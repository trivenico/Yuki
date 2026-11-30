"""Validate approved coding-task execution requests and store evidence records."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
from contextlib import closing
import sqlite3, math, re
from pathlib import Path
from typing import Callable, FrozenSet
from core.coding_tasks import CodingTaskError, CodingTaskStore
from core.coding_task_runner import SandboxExecutionRequest, SandboxExecutionResult
from core.sandbox_policy import SandboxPolicy

class CodingTaskExecutionError(RuntimeError):
    """Execution request failed validation or execution."""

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

class CodingTaskExecutionStore:
    """SQLite evidence store that deliberately never persists raw logs."""
    def __init__(self, database_path: str):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path")
        self.database_path = str(Path(database_path).expanduser())
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("""CREATE TABLE IF NOT EXISTS coding_task_execution_evidence (
                run_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, patch_sha256 TEXT NOT NULL,
                command_sha256 TEXT NOT NULL, output_sha256 TEXT NOT NULL, output_bytes INTEGER NOT NULL,
                returncode INTEGER NOT NULL, timed_out INTEGER NOT NULL, output_truncated INTEGER NOT NULL,
                duration_seconds REAL NOT NULL, created_at TEXT NOT NULL)""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS coding_execution_evidence_no_update
                BEFORE UPDATE ON coding_task_execution_evidence
                BEGIN SELECT RAISE(ABORT, 'execution evidence is append-only'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS coding_execution_evidence_no_delete
                BEFORE DELETE ON coding_task_execution_evidence
                BEGIN SELECT RAISE(ABORT, 'execution evidence is append-only'); END""")

    @staticmethod
    def _validate(e: CodingTaskExecutionEvidence) -> None:
        if not isinstance(e, CodingTaskExecutionEvidence):
            raise ValueError("evidence must be a CodingTaskExecutionEvidence record")
        for name, value, limit in (("run_id", e.run_id, 200), ("task_id", e.task_id, 200)):
            if (
                not isinstance(value, str) or not value.strip()
                or value != value.strip() or len(value) > limit or chr(0) in value
            ):
                raise ValueError(f"{name} must be canonical non-empty bounded text")
            try:
                value.encode("utf-8", errors="strict")
            except UnicodeEncodeError as exc:
                raise ValueError(f"{name} must contain valid UTF-8 text") from exc
        for name, value in (("patch_sha256", e.patch_sha256), ("command_sha256", e.command_sha256),
                            ("output_sha256", e.output_sha256)):
            if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
                raise ValueError(f"{name} must be a lowercase SHA-256 digest")
        if type(e.output_bytes) is not int or not 0 <= e.output_bytes <= (2**63 - 1):
            raise ValueError("output_bytes must be a non-negative SQLite-safe integer")
        if type(e.returncode) is not int or not -(2**63) <= e.returncode <= (2**63 - 1):
            raise ValueError("returncode must be a SQLite-safe integer")
        if type(e.timed_out) is not bool or type(e.output_truncated) is not bool:
            raise ValueError("timeout and truncation flags must be booleans")
        if isinstance(e.duration_seconds, bool) or not isinstance(e.duration_seconds, (int, float)):
            raise ValueError("duration_seconds must be a finite non-negative number")
        try:
            duration_seconds = float(e.duration_seconds)
        except (OverflowError, ValueError) as exc:
            raise ValueError("duration_seconds must fit a finite SQLite REAL value") from exc
        if not math.isfinite(duration_seconds) or duration_seconds < 0:
            raise ValueError("duration_seconds must be a finite non-negative number")
        if not isinstance(e.created_at, str):
            raise ValueError("created_at must be timezone-aware ISO-8601 text")
        try:
            e.created_at.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("created_at must contain valid UTF-8 text") from exc
        try:
            created = datetime.fromisoformat(e.created_at)
        except ValueError as exc:
            raise ValueError("created_at must be timezone-aware ISO-8601 text") from exc
        if created.tzinfo is None or created.utcoffset() is None:
            raise ValueError("created_at must include a timezone")

    def record(self, e: CodingTaskExecutionEvidence) -> None:
        self._validate(e)
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("INSERT INTO coding_task_execution_evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (e.run_id,e.task_id,e.patch_sha256,e.command_sha256,e.output_sha256,e.output_bytes,
                 e.returncode,int(e.timed_out),int(e.output_truncated),float(e.duration_seconds),e.created_at))
            db.commit()

    def get(self, run_id: str) -> CodingTaskExecutionEvidence:
        if (
            not isinstance(run_id, str) or not run_id.strip()
            or run_id != run_id.strip() or len(run_id) > 200 or chr(0) in run_id
        ):
            raise ValueError("run_id must be canonical non-empty bounded text")
        try:
            run_id.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("run_id must contain valid UTF-8 text") from exc
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            row = db.execute("SELECT * FROM coding_task_execution_evidence WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError("Execution evidence not found")
        if type(row["timed_out"]) is not int or row["timed_out"] not in (0, 1):
            raise CodingTaskExecutionError("stored execution evidence has an invalid timeout flag")
        if type(row["output_truncated"]) is not int or row["output_truncated"] not in (0, 1):
            raise CodingTaskExecutionError("stored execution evidence has an invalid truncation flag")
        evidence = CodingTaskExecutionEvidence(
            row["run_id"], row["task_id"], row["patch_sha256"],
            row["command_sha256"], row["output_sha256"], row["output_bytes"],
            row["returncode"], bool(row["timed_out"]), bool(row["output_truncated"]),
            row["duration_seconds"], row["created_at"],
        )
        try:
            self._validate(evidence)
        except (TypeError, ValueError, OverflowError) as exc:
            raise CodingTaskExecutionError("stored execution evidence is malformed") from exc
        return evidence

def execute_approved_coding_task(
    task_store: CodingTaskStore, evidence_store: CodingTaskExecutionStore, policy: SandboxPolicy, *,
    task_id: str, image: str, workspace: str, command: list[str] | tuple[str, ...],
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
    # Fail closed until the reviewed diff is applied to an isolated, disposable
    # workspace and the resulting workspace snapshot is bound into evidence.
    # Running checks against the caller-supplied workspace would otherwise
    # create misleading evidence for code that was never reviewed.
    raise CodingTaskExecutionError(
        "execution disabled: reviewed patch staging and workspace-digest verification are not implemented"
    )
