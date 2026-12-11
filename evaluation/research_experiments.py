"""Owner-scoped, append-only journal for proposed research experiments.

The journal records plans and lifecycle decisions only. It does not execute
candidate code, authenticate a runner, or prove that any artifact was run.
SHA-256 digests detect accidental or unsophisticated record modification; they
are not signatures and do not protect against an attacker replacing the DB.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import sqlite3
from typing import Any, Mapping

from core.sqlite_file_security import prepare_private_sqlite_path
from evaluation.run_store import EvaluationRunStore
from evaluation.candidate_registry import CandidateRegistry, CandidateConflict
from evaluation.execution_receipt_store import ExecutionReceiptStore

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")
_DIGEST = re.compile(r"^[a-f0-9]{64}$")
_MAX_OWNER = 200
_MAX_KEY = 200
_MAX_RECORD_BYTES = 64 * 1024
_MAX_EVENT_BYTES = 16 * 1024
_STATUSES = frozenset({"proposed", "queued", "running", "evaluated", "failed", "cancelled", "rejected"})
_TRANSITIONS = {
    "proposed": frozenset({"queued", "cancelled", "rejected"}),
    "queued": frozenset({"running", "cancelled", "rejected"}),
    "running": frozenset({"evaluated", "failed", "cancelled"}),
    "evaluated": frozenset({"rejected"}),
    "failed": frozenset(),
    "cancelled": frozenset(),
    "rejected": frozenset(),
}


class ResearchExperimentConflict(RuntimeError):
    """An idempotency key or lifecycle transition conflicts with stored state."""


@dataclass(frozen=True, slots=True)
class ResearchExperiment:
    experiment_id: str
    owner_id: str
    idempotency_key: str
    hypothesis: str
    objective: str
    benchmark_id: str
    benchmark_version: int
    benchmark_digest: str
    baseline_candidate_id: str
    candidate_id: str
    candidate_digest: str
    parent_candidate_id: str | None
    parent_candidate_digest: str | None
    record_digest: str
    status: str
    created_at: str
    updated_at: str
    evaluation_run_id: str | None
    execution_receipt_id: str | None
    event_count: int
    event_head_digest: str


def _canonical(value: Any, limit: int, field: str) -> str:
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be finite JSON-compatible data") from exc
    if len(encoded.encode("utf-8")) > limit:
        raise ValueError(f"{field} exceeds the {limit}-byte limit")
    return encoded


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _text(value: str, field: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise ValueError(f"{field} must be non-empty bounded text")
    return value.strip()


def _optional_digest(value: str | None, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ValueError(f"{field} must be a lowercase SHA-256 hex digest")
    return value


class ResearchExperimentJournal:
    """SQLite experiment contract with owner-scoped idempotency and hash-chained events."""

    def __init__(self, database_path: str | Path, *, evaluation_run_store: EvaluationRunStore | None = None, candidate_registry: CandidateRegistry | None = None, execution_receipt_store: ExecutionReceiptStore | None = None, trusted_runner_id: str | None = None, trusted_runner_key_id: str | None = None, runner_config_digest: str | None = None, manifest_digest: str | None = None):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path must be a non-empty path")
        if evaluation_run_store is not None and not isinstance(evaluation_run_store, EvaluationRunStore):
            raise TypeError("evaluation_run_store must be an EvaluationRunStore")
        if candidate_registry is not None and not isinstance(candidate_registry, CandidateRegistry):
            raise TypeError("candidate_registry must be a CandidateRegistry")
        if execution_receipt_store is not None and not isinstance(execution_receipt_store, ExecutionReceiptStore):
            raise TypeError("execution_receipt_store must be an ExecutionReceiptStore")
        policy_values = (trusted_runner_id, trusted_runner_key_id, runner_config_digest, manifest_digest)
        if execution_receipt_store is None and any(value is not None for value in policy_values):
            raise ValueError("runner trust policy requires an execution receipt store")
        if execution_receipt_store is not None:
            if any(not isinstance(value, str) or not value.strip() for value in policy_values):
                raise ValueError("receipt enforcement requires operator-pinned runner, key, config, and manifest")
            _text(trusted_runner_id, "trusted_runner_id", 100)
            _text(trusted_runner_key_id, "trusted_runner_key_id", 100)
            for value, field in ((runner_config_digest, "runner_config_digest"), (manifest_digest, "manifest_digest")):
                if not isinstance(value, str) or not _DIGEST.fullmatch(value):
                    raise ValueError(f"{field} must be a lowercase SHA-256 hex digest")
        self.evaluation_run_store = evaluation_run_store
        self.candidate_registry = candidate_registry
        self.execution_receipt_store = execution_receipt_store
        self.trusted_runner_id = trusted_runner_id
        self.trusted_runner_key_id = trusted_runner_key_id
        self.runner_config_digest = runner_config_digest
        self.manifest_digest = manifest_digest
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS research_experiments (
                    experiment_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    hypothesis TEXT NOT NULL,
                    objective TEXT NOT NULL,
                    benchmark_id TEXT NOT NULL,
                    benchmark_version INTEGER NOT NULL CHECK(benchmark_version > 0),
                    benchmark_digest TEXT NOT NULL,
                    baseline_candidate_id TEXT NOT NULL,
                    candidate_id TEXT NOT NULL,
                    candidate_digest TEXT NOT NULL,
                    parent_candidate_id TEXT,
                    parent_candidate_digest TEXT,
                    record_digest TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    evaluation_run_id TEXT,
                    execution_receipt_id TEXT,
                    event_count INTEGER NOT NULL CHECK(event_count > 0),
                    event_head_digest TEXT NOT NULL,
                    UNIQUE(owner_id, idempotency_key)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS research_experiment_events (
                    experiment_id TEXT NOT NULL REFERENCES research_experiments(experiment_id),
                    sequence INTEGER NOT NULL CHECK(sequence > 0),
                    from_status TEXT,
                    to_status TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    note TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    previous_digest TEXT NOT NULL,
                    event_digest TEXT NOT NULL,
                    execution_receipt_id TEXT,
                    evaluation_run_id TEXT,
                    PRIMARY KEY(experiment_id, sequence)
                )
            """)
            for table, column in (("research_experiments", "execution_receipt_id"),
                                  ("research_experiment_events", "execution_receipt_id"),
                                  ("research_experiment_events", "evaluation_run_id")):
                columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                if column not in columns:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS idx_research_experiments_owner_created ON research_experiments(owner_id, created_at DESC, experiment_id)")

    def _connect(self):
        self.database_path = prepare_private_sqlite_path(self.database_path)
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return _Connection(db)

    @staticmethod
    def _record_fields(*, experiment_id: str, owner_id: str, idempotency_key: str,
                       hypothesis: str, objective: str, benchmark_id: str,
                       benchmark_version: int, benchmark_digest: str,
                       baseline_candidate_id: str, candidate_id: str,
                       candidate_digest: str, parent_candidate_id: str | None,
                       parent_candidate_digest: str | None, created_at: str) -> dict[str, Any]:
        return {
            "schema_version": 1, "experiment_id": experiment_id, "owner_id": owner_id,
            "idempotency_key": idempotency_key, "hypothesis": hypothesis,
            "objective": objective, "benchmark_id": benchmark_id,
            "benchmark_version": benchmark_version, "benchmark_digest": benchmark_digest,
            "baseline_candidate_id": baseline_candidate_id, "candidate_id": candidate_id,
            "candidate_digest": candidate_digest, "parent_candidate_id": parent_candidate_id,
            "parent_candidate_digest": parent_candidate_digest, "created_at": created_at,
            "execution_provenance": "unverified_not_recorded",
        }

    @staticmethod
    def _event_digest(fields: Mapping[str, Any]) -> str:
        return _sha(_canonical(dict(fields), _MAX_EVENT_BYTES, "event"))

    @staticmethod
    def _from_row(row: sqlite3.Row) -> ResearchExperiment:
        return ResearchExperiment(
            experiment_id=row["experiment_id"], owner_id=row["owner_id"],
            idempotency_key=row["idempotency_key"], hypothesis=row["hypothesis"],
            objective=row["objective"], benchmark_id=row["benchmark_id"],
            benchmark_version=row["benchmark_version"], benchmark_digest=row["benchmark_digest"],
            baseline_candidate_id=row["baseline_candidate_id"], candidate_id=row["candidate_id"],
            candidate_digest=row["candidate_digest"], parent_candidate_id=row["parent_candidate_id"],
            parent_candidate_digest=row["parent_candidate_digest"], record_digest=row["record_digest"],
            status=row["status"], created_at=row["created_at"], updated_at=row["updated_at"],
            evaluation_run_id=row["evaluation_run_id"], execution_receipt_id=row["execution_receipt_id"], event_count=row["event_count"],
            event_head_digest=row["event_head_digest"],
        )

    def create(self, *, owner_id: str, idempotency_key: str, hypothesis: str,
               objective: str, benchmark_id: str, benchmark_version: int,
               benchmark_digest: str, baseline_candidate_id: str,
               candidate_id: str, candidate_digest: str,
               parent_candidate_id: str | None = None,
               parent_candidate_digest: str | None = None) -> ResearchExperiment:
        owner = _text(owner_id, "owner_id", _MAX_OWNER)
        key = _text(idempotency_key, "idempotency_key", _MAX_KEY)
        hypothesis = _text(hypothesis, "hypothesis", 4000)
        objective = _text(objective, "objective", 2000)
        benchmark = _text(benchmark_id, "benchmark_id", 100)
        baseline = _text(baseline_candidate_id, "baseline_candidate_id", 200)
        candidate = _text(candidate_id, "candidate_id", 200)
        if not _ID.fullmatch(benchmark):
            raise ValueError("benchmark_id must be a bounded identifier")
        if type(benchmark_version) is not int or benchmark_version < 1:
            raise ValueError("benchmark_version must be a positive integer")
        for value, field in ((benchmark_digest, "benchmark_digest"), (candidate_digest, "candidate_digest")):
            if not isinstance(value, str) or not _DIGEST.fullmatch(value):
                raise ValueError(f"{field} must be a lowercase SHA-256 hex digest")
        if (parent_candidate_id is None) != (parent_candidate_digest is None):
            raise ValueError("parent candidate ID and digest must be supplied together")
        if parent_candidate_id is not None:
            parent_candidate_id = _text(parent_candidate_id, "parent_candidate_id", 200)
            parent_candidate_digest = _optional_digest(parent_candidate_digest, "parent_candidate_digest")
            if parent_candidate_id == candidate:
                raise ValueError("candidate cannot be its own parent")
        if self.candidate_registry is not None:
            registered = self.candidate_registry.get(owner_id=owner, candidate_id=candidate)
            if not self.candidate_registry.has_artifact(owner_id=owner, candidate_id=candidate):
                raise CandidateConflict("experiment candidate must have immutable artifact bytes stored")
            if registered.content_digest != candidate_digest:
                raise CandidateConflict("experiment candidate digest does not match registered candidate")
            if (
                registered.parent_candidate_id != parent_candidate_id
                or registered.parent_content_digest != parent_candidate_digest
            ):
                raise CandidateConflict("experiment parent lineage does not match registered candidate")
        now = datetime.now(timezone.utc).isoformat()
        experiment_id = secrets.token_urlsafe(18)
        fields = self._record_fields(
            experiment_id=experiment_id, owner_id=owner, idempotency_key=key,
            hypothesis=hypothesis, objective=objective, benchmark_id=benchmark,
            benchmark_version=benchmark_version, benchmark_digest=benchmark_digest,
            baseline_candidate_id=baseline, candidate_id=candidate,
            candidate_digest=candidate_digest, parent_candidate_id=parent_candidate_id,
            parent_candidate_digest=parent_candidate_digest, created_at=now,
        )
        record_digest = _sha(_canonical(fields, _MAX_RECORD_BYTES, "experiment"))
        event = {"sequence": 1, "from_status": None, "to_status": "proposed",
                 "actor": "owner", "note": "experiment proposed", "occurred_at": now,
                 "previous_digest": "0" * 64}
        event_digest = self._event_digest(event)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT * FROM research_experiments WHERE owner_id=? AND idempotency_key=?", (owner, key)).fetchone()
            if old is not None:
                existing = self._from_row(old)
                existing_events = db.execute(
                    "SELECT * FROM research_experiment_events WHERE experiment_id=? ORDER BY sequence",
                    (existing.experiment_id,),
                ).fetchall()
                if not self.verify(existing, existing_events):
                    raise RuntimeError("stored experiment failed integrity verification")
                requested = (owner, key, hypothesis, objective, benchmark, benchmark_version, benchmark_digest, baseline, candidate, candidate_digest, parent_candidate_id, parent_candidate_digest)
                stored = (existing.owner_id, existing.idempotency_key, existing.hypothesis, existing.objective, existing.benchmark_id, existing.benchmark_version, existing.benchmark_digest, existing.baseline_candidate_id, existing.candidate_id, existing.candidate_digest, existing.parent_candidate_id, existing.parent_candidate_digest)
                if stored != requested:
                    raise ResearchExperimentConflict("idempotency key was used for different experiment content")
                return existing
            db.execute("""
                INSERT INTO research_experiments (
                    experiment_id, owner_id, idempotency_key, hypothesis, objective,
                    benchmark_id, benchmark_version, benchmark_digest, baseline_candidate_id,
                    candidate_id, candidate_digest, parent_candidate_id, parent_candidate_digest,
                    record_digest, status, created_at, updated_at, evaluation_run_id, execution_receipt_id,
                    event_count, event_head_digest
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (experiment_id, owner, key, hypothesis, objective, benchmark,
                  benchmark_version, benchmark_digest, baseline, candidate, candidate_digest,
                  parent_candidate_id, parent_candidate_digest, record_digest, "proposed",
                  now, now, None, None, 1, event_digest))
            db.execute("""
                INSERT INTO research_experiment_events (
                    experiment_id, sequence, from_status, to_status, actor, note,
                    occurred_at, previous_digest, event_digest
                ) VALUES (?,?,?,?,?,?,?,?,?)
            """, (experiment_id, 1, None, "proposed", "owner", event["note"], now,
                  event["previous_digest"], event_digest))
            return self._from_row(db.execute("SELECT * FROM research_experiments WHERE experiment_id=?", (experiment_id,)).fetchone())

    def transition(self, *, owner_id: str, experiment_id: str, to_status: str,
                   actor: str = "owner", note: str = "", evaluation_run_id: str | None = None, execution_receipt_id: str | None = None) -> ResearchExperiment:
        owner = _text(owner_id, "owner_id", _MAX_OWNER)
        identifier = _text(experiment_id, "experiment_id", 100)
        if to_status not in _STATUSES or to_status == "proposed":
            raise ValueError("to_status is not a valid target status")
        actor = _text(actor, "actor", 40)
        if actor not in {"owner", "system", "reviewer"}:
            raise ValueError("actor must be owner, system, or reviewer")
        if not isinstance(note, str) or len(note) > 2000 or "\x00" in note:
            raise ValueError("note must be bounded text")
        if evaluation_run_id is not None:
            evaluation_run_id = _text(evaluation_run_id, "evaluation_run_id", 100)
        if to_status == "evaluated" and evaluation_run_id is None:
            raise ValueError("evaluated status requires an evaluation_run_id reference")
        if to_status != "evaluated" and evaluation_run_id is not None:
            raise ValueError("evaluation_run_id is only valid when transitioning to evaluated")
        if execution_receipt_id is not None:
            execution_receipt_id = _text(execution_receipt_id, "execution_receipt_id", 100)
        if to_status == "evaluated" and execution_receipt_id is None:
            raise ValueError("evaluated status requires an execution_receipt_id reference")
        if to_status != "evaluated" and execution_receipt_id is not None:
            raise ValueError("execution_receipt_id is only valid when transitioning to evaluated")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM research_experiments WHERE owner_id=? AND experiment_id=?", (owner, identifier)).fetchone()
            if row is None:
                raise KeyError("research experiment not found")
            existing_events = db.execute(
                "SELECT * FROM research_experiment_events WHERE experiment_id=? ORDER BY sequence",
                (identifier,),
            ).fetchall()
            current_record = self._from_row(row)
            if not self.verify(current_record, existing_events):
                raise ResearchExperimentConflict("stored experiment or event chain failed integrity verification")
            current = row["status"]
            if to_status == "evaluated":
                if self.evaluation_run_store is None:
                    raise ResearchExperimentConflict("verified evaluation-run store is not configured")
                if self.candidate_registry is None:
                    raise ResearchExperimentConflict("immutable candidate artifact registry is not configured")
                if self.execution_receipt_store is None:
                    raise ResearchExperimentConflict("trusted execution receipt store and operator runner policy are not configured")
                run = self.evaluation_run_store.get(owner_id=owner, run_id=evaluation_run_id)
                if (
                    run.candidate_id != row["candidate_id"]
                    or run.candidate_digest != row["candidate_digest"]
                    or run.benchmark_id != row["benchmark_id"]
                    or run.benchmark_version != row["benchmark_version"]
                    or run.benchmark_digest != row["benchmark_digest"]
                ):
                    raise ResearchExperimentConflict(
                        "evaluation run does not match experiment owner, candidate, and benchmark"
                    )
                try:
                    artifact = self.candidate_registry.get_artifact(
                        owner_id=owner, candidate_id=row["candidate_id"],
                    )
                except (KeyError, RuntimeError, ValueError) as exc:
                    raise ResearchExperimentConflict(
                        "experiment candidate artifact is missing or failed digest verification"
                    ) from exc
                artifact_digest = hashlib.sha256(artifact).hexdigest()
                if not hmac.compare_digest(artifact_digest, row["candidate_digest"]):
                    raise ResearchExperimentConflict(
                        "stored candidate artifact bytes do not match the experiment digest"
                    )
                try:
                    self.execution_receipt_store.get_successful_receipt(
                        owner_id=owner, experiment_id=identifier,
                        evaluation_run_id=evaluation_run_id, receipt_id=execution_receipt_id,
                        candidate_id=row["candidate_id"],
                        candidate_digest=row["candidate_digest"],
                        benchmark_id=row["benchmark_id"],
                        benchmark_version=row["benchmark_version"],
                        benchmark_digest=row["benchmark_digest"],
                        runner_id=self.trusted_runner_id,
                        key_id=self.trusted_runner_key_id,
                        runner_config_digest=self.runner_config_digest,
                        manifest_digest=self.manifest_digest,
                    )
                except (KeyError, ValueError, RuntimeError) as exc:
                    raise ResearchExperimentConflict(
                        "execution receipt is absent, unsuccessful, or does not match the operator-pinned policy"
                    ) from exc

            if to_status not in _TRANSITIONS.get(current, frozenset()):
                raise ResearchExperimentConflict(f"invalid experiment transition: {current} -> {to_status}")
            seq = row["event_count"] + 1
            event = {"sequence": seq, "from_status": current, "to_status": to_status,
                     "actor": actor, "note": note, "occurred_at": now,
                     "previous_digest": row["event_head_digest"]}
            if evaluation_run_id is not None:
                event["evaluation_run_id"] = evaluation_run_id
            if execution_receipt_id is not None:
                event["execution_receipt_id"] = execution_receipt_id
            event_digest = self._event_digest(event)
            db.execute("""
                INSERT INTO research_experiment_events (
                    experiment_id, sequence, from_status, to_status, actor, note,
                    occurred_at, previous_digest, event_digest, execution_receipt_id, evaluation_run_id
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, (identifier, seq, current, to_status, actor, note, now,
                  row["event_head_digest"], event_digest, execution_receipt_id, evaluation_run_id))
            db.execute("""
                UPDATE research_experiments SET status=?, updated_at=?, evaluation_run_id=COALESCE(?, evaluation_run_id),
                    execution_receipt_id=COALESCE(?, execution_receipt_id), event_count=?, event_head_digest=?
                WHERE experiment_id=? AND owner_id=? AND status=? AND event_count=?
            """, (to_status, now, evaluation_run_id, execution_receipt_id, seq, event_digest,
                  identifier, owner, current, row["event_count"]))
            if db.execute("SELECT changes()").fetchone()[0] != 1:
                raise ResearchExperimentConflict("experiment changed concurrently")
            return self._from_row(db.execute("SELECT * FROM research_experiments WHERE experiment_id=?", (identifier,)).fetchone())

    def get(self, *, owner_id: str, experiment_id: str) -> ResearchExperiment:
        owner = _text(owner_id, "owner_id", _MAX_OWNER)
        identifier = _text(experiment_id, "experiment_id", 100)
        with self._connect() as db:
            row = db.execute("SELECT * FROM research_experiments WHERE owner_id=? AND experiment_id=?", (owner, identifier)).fetchone()
            if row is None:
                raise KeyError("research experiment not found")
            result = self._from_row(row)
            events = db.execute("SELECT * FROM research_experiment_events WHERE experiment_id=? ORDER BY sequence", (identifier,)).fetchall()
        if not self.verify(result, events):
            raise RuntimeError("stored experiment failed integrity verification")
        return result

    def list(self, *, owner_id: str, limit: int = 100) -> tuple[ResearchExperiment, ...]:
        owner = _text(owner_id, "owner_id", _MAX_OWNER)
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer between 1 and 500")
        with self._connect() as db:
            rows = db.execute("SELECT * FROM research_experiments WHERE owner_id=? ORDER BY created_at DESC, experiment_id LIMIT ?", (owner, limit)).fetchall()
        return tuple(self.get(owner_id=owner, experiment_id=row["experiment_id"]) for row in rows)

    @classmethod
    def verify(cls, experiment: ResearchExperiment, events: Any = None) -> bool:
        if not isinstance(experiment, ResearchExperiment):
            return False
        fields = cls._record_fields(
            experiment_id=experiment.experiment_id, owner_id=experiment.owner_id,
            idempotency_key=experiment.idempotency_key, hypothesis=experiment.hypothesis,
            objective=experiment.objective, benchmark_id=experiment.benchmark_id,
            benchmark_version=experiment.benchmark_version, benchmark_digest=experiment.benchmark_digest,
            baseline_candidate_id=experiment.baseline_candidate_id,
            candidate_id=experiment.candidate_id, candidate_digest=experiment.candidate_digest,
            parent_candidate_id=experiment.parent_candidate_id,
            parent_candidate_digest=experiment.parent_candidate_digest,
            created_at=experiment.created_at,
        )
        if not hmac.compare_digest(_sha(_canonical(fields, _MAX_RECORD_BYTES, "experiment")), experiment.record_digest):
            return False
        if experiment.status not in _STATUSES or experiment.event_count < 1 or not _DIGEST.fullmatch(experiment.event_head_digest):
            return False
        if events is None:
            return True
        if len(events) != experiment.event_count:
            return False
        previous = "0" * 64
        current = None
        recorded_receipt_id = None
        for expected, row in enumerate(events, start=1):
            event = {"sequence": row["sequence"], "from_status": row["from_status"],
                     "to_status": row["to_status"], "actor": row["actor"],
                     "note": row["note"], "occurred_at": row["occurred_at"],
                     "previous_digest": row["previous_digest"]}
            if row["execution_receipt_id"] is not None:
                if row["to_status"] != "evaluated" or recorded_receipt_id is not None:
                    return False
                recorded_receipt_id = row["execution_receipt_id"]
                event["execution_receipt_id"] = recorded_receipt_id
            if row["evaluation_run_id"] is not None:
                if row["to_status"] != "evaluated":
                    return False
                event["evaluation_run_id"] = row["evaluation_run_id"]
            if row["sequence"] != expected or row["previous_digest"] != previous:
                return False
            if row["to_status"] not in _STATUSES:
                return False
            if expected == 1:
                if row["from_status"] is not None or row["to_status"] != "proposed":
                    return False
            elif row["from_status"] != current or row["to_status"] not in _TRANSITIONS.get(current, frozenset()):
                return False
            digest = cls._event_digest(event)
            if not hmac.compare_digest(digest, row["event_digest"]):
                return False
            previous, current = digest, row["to_status"]
        return (
            current == experiment.status
            and previous == experiment.event_head_digest
            and recorded_receipt_id == experiment.execution_receipt_id
            and (experiment.evaluation_run_id is None or any(
                row["to_status"] == "evaluated"
                and row["evaluation_run_id"] == experiment.evaluation_run_id
                for row in events
            ))
        )


class _Connection:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def __enter__(self):
        return self.connection

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            if exc_type is not None:
                if self.connection.in_transaction:
                    self.connection.rollback()
            elif self.connection.in_transaction:
                self.connection.commit()
        finally:
            self.connection.close()
        return False
