"""Promotion gate for evaluated, reusable task-harness components.

The component store is an immutable artifact store, not an approval boundary.
This service is the host-controlled path that binds a candidate to an exact
artifact digest, requires owner-scoped review and verified evaluation evidence,
and records promotion separately. Stored content remains inert text.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from typing import Any, Callable

from core.sqlite_file_security import prepare_private_sqlite_path
from core.task_harness import HarnessComponentRef
from evaluation.evolution_candidates import EvolutionCandidateRegistry
from evaluation.harness_component_store import HarnessComponentArtifact, HarnessComponentStore

_COMPONENT_REF_PREFIX = "harness-component:v1:"
_ALLOWED_COMPONENTS = frozenset({
    "system_prompt", "tool_guidance", "skills", "worker_plan",
})


@dataclass(frozen=True, slots=True)
class PromotedHarnessImprovement:
    owner_id: str
    candidate_id: str
    candidate_digest: str
    component_name: str
    component_version: str
    component_digest: str
    evaluation_run_id: str
    evaluation_record_digest: str
    promoted_at: str


class HarnessImprovementService:
    """Owner-authorized propose -> review -> evaluate -> promote workflow.

    `authorize_owner` and `authorize_reviewer` must be host callbacks backed by
    authenticated application identity; caller-supplied IDs are never proof.
    `evaluation_gate` is a trusted, deterministic acceptance policy. It must
    return the literal True for a run to be promoted.
    """

    def __init__(
        self,
        database_path: str | Path,
        *,
        candidate_registry: EvolutionCandidateRegistry,
        component_store: HarnessComponentStore,
        authorize_owner: Callable[[str, str], bool],
        authorize_reviewer: Callable[[str, str], bool],
        evaluation_gate: Callable[[Any, HarnessComponentArtifact, Any], bool],
    ):
        if not isinstance(candidate_registry, EvolutionCandidateRegistry):
            raise TypeError("candidate_registry must be an EvolutionCandidateRegistry")
        if not isinstance(component_store, HarnessComponentStore):
            raise TypeError("component_store must be a HarnessComponentStore")
        for callback, name in (
            (authorize_owner, "authorize_owner"),
            (authorize_reviewer, "authorize_reviewer"),
            (evaluation_gate, "evaluation_gate"),
        ):
            if not callable(callback):
                raise TypeError(f"{name} must be callable")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.candidates = candidate_registry
        self.components = component_store
        self.authorize_owner = authorize_owner
        self.authorize_reviewer = authorize_reviewer
        self.evaluation_gate = evaluation_gate
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS promoted_harness_improvements (
                    owner_id TEXT NOT NULL,
                    candidate_id TEXT NOT NULL,
                    candidate_digest TEXT NOT NULL,
                    component_name TEXT NOT NULL,
                    component_version TEXT NOT NULL,
                    component_digest TEXT NOT NULL,
                    evaluation_run_id TEXT NOT NULL,
                    evaluation_record_digest TEXT NOT NULL,
                    promoted_at TEXT NOT NULL,
                    PRIMARY KEY(owner_id, candidate_id),
                    UNIQUE(owner_id, component_name, component_digest)
                )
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
    def _owner(owner_id: str) -> str:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200 or "\x00" in owner_id:
            raise ValueError("owner_id must be non-empty bounded text")
        return owner_id.strip()

    def _require_owner(self, owner_id: str, action: str) -> str:
        owner = self._owner(owner_id)
        try:
            allowed = self.authorize_owner(owner, action)
        except Exception:
            allowed = False
        if allowed is not True:
            raise PermissionError("owner authorization denied")
        return owner

    @staticmethod
    def _component_reference(artifact: HarnessComponentArtifact) -> str:
        return (
            f"{_COMPONENT_REF_PREFIX}{artifact.component_name}:"
            f"{artifact.version}:{artifact.digest}"
        )

    @staticmethod
    def _parse_component_reference(candidate) -> HarnessComponentRef:
        refs = [
            value for value in candidate.evidence_refs
            if isinstance(value, str) and value.startswith(_COMPONENT_REF_PREFIX)
        ]
        if len(refs) != 1:
            raise ValueError("candidate must bind exactly one harness component artifact")
        suffix = refs[0][len(_COMPONENT_REF_PREFIX):]
        try:
            name, version, digest = suffix.split(":", 2)
        except ValueError as exc:
            raise ValueError("candidate harness component reference is malformed") from exc
        if name not in _ALLOWED_COMPONENTS:
            raise ValueError("candidate references a protected component")
        return HarnessComponentRef(name, version, digest)

    def propose_component(
        self, *, owner_id: str, component_name: str, version: str, content: str,
        title: str, rationale: str, expected_outcome: str,
        evidence_refs: tuple[str, ...] | list[str] = (),
        risk_tags: tuple[str, ...] | list[str] = (),
    ):
        """Persist an inert artifact and bind its exact digest into a proposal."""
        owner = self._require_owner(owner_id, "propose_harness_improvement")
        if component_name not in _ALLOWED_COMPONENTS:
            raise ValueError("component_name is protected or unsupported")
        artifact = self.components.put(
            owner_id=owner, component_name=component_name,
            version=version, content=content,
        )
        artifact_ref = self._component_reference(artifact)
        refs = tuple(evidence_refs)
        if artifact_ref in refs:
            raise ValueError("artifact reference is managed by the service")
        kind = "prompt" if component_name in {"system_prompt", "skills"} else "workflow"
        tags = tuple(dict.fromkeys((*risk_tags, "adaptive-harness")))
        candidate = self.candidates.propose(
            owner_id=owner, kind=kind, title=title, rationale=rationale,
            expected_outcome=expected_outcome,
            evidence_refs=(*refs, artifact_ref), risk_tags=tags,
        )
        return candidate, artifact

    def review_candidate(
        self, *, owner_id: str, reviewer_id: str, candidate_id: str,
        expected_digest: str, expected_revision: int, decision: str, note: str = "",
    ):
        owner = self._owner(owner_id)
        if not isinstance(reviewer_id, str) or not reviewer_id.strip() or len(reviewer_id) > 200:
            raise ValueError("reviewer_id must be non-empty bounded text")
        try:
            allowed = self.authorize_reviewer(owner, reviewer_id.strip())
        except Exception:
            allowed = False
        if allowed is not True:
            raise PermissionError("reviewer authorization denied")
        candidate = self.candidates.get(owner_id=owner, candidate_id=candidate_id)
        self._parse_component_reference(candidate)
        return self.candidates.review(
            owner_id=owner, candidate_id=candidate_id,
            expected_digest=expected_digest, expected_revision=expected_revision,
            reviewer_id=reviewer_id.strip(), decision=decision, note=note,
        )

    def promote(
        self, *, owner_id: str, candidate_id: str, expected_digest: str,
        run_id: str, run_store: Any, receipt_store: Any | None = None,
    ) -> PromotedHarnessImprovement:
        """Promote only a reviewed candidate with a verified, accepted evaluation."""
        owner = self._require_owner(owner_id, "promote_harness_improvement")
        candidate = self.candidates.get(owner_id=owner, candidate_id=candidate_id)
        if candidate.payload_digest != expected_digest:
            raise ValueError("candidate digest does not match the reviewed proposal")
        if candidate.state != "accepted_for_evaluation":
            raise ValueError("candidate must be accepted_for_evaluation before promotion")
        component_ref = self._parse_component_reference(candidate)
        artifact = self.components.resolve_ref(
            owner_id=owner, component_ref=component_ref,
        )
        if not callable(getattr(run_store, "get", None)) or not callable(getattr(run_store, "verify", None)):
            raise TypeError("run_store must provide get and verify methods")
        run = run_store.get(owner_id=owner, run_id=run_id)
        if run_store.verify(run) is not True:
            raise ValueError("evaluation run integrity verification failed")
        links = self.candidates.list_evaluations(
            owner_id=owner, candidate_id=candidate_id,
            run_store=run_store, receipt_store=receipt_store,
        )
        evidence = next((item for item in links if item.run_id == run_id), None)
        if evidence is None or evidence.run_record_digest != run.record_digest:
            raise ValueError("candidate has no verified link to the requested evaluation run")
        try:
            accepted = self.evaluation_gate(candidate, artifact, run)
        except Exception as exc:
            raise ValueError("evaluation acceptance policy failed closed") from exc
        if accepted is not True:
            raise ValueError("evaluation did not meet the trusted promotion policy")
        promoted_at = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM promoted_harness_improvements WHERE owner_id=? AND candidate_id=?",
                (owner, candidate_id),
            ).fetchone()
            if existing is not None:
                record = self._record(existing)
                if (record.candidate_digest != expected_digest
                    or record.component_digest != artifact.digest
                    or record.evaluation_run_id != run_id
                    or record.evaluation_record_digest != run.record_digest):
                    raise ValueError("candidate was already promoted with different evidence")
                return record
            try:
                db.execute(
                    "INSERT INTO promoted_harness_improvements "
                    "(owner_id,candidate_id,candidate_digest,component_name,component_version,"
                    "component_digest,evaluation_run_id,evaluation_record_digest,promoted_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (owner, candidate_id, expected_digest, artifact.component_name,
                     artifact.version, artifact.digest, run_id, run.record_digest, promoted_at),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("component digest is already promoted for this owner") from exc
            row = db.execute(
                "SELECT * FROM promoted_harness_improvements WHERE owner_id=? AND candidate_id=?",
                (owner, candidate_id),
            ).fetchone()
        return self._record(row)

    @staticmethod
    def _record(row: sqlite3.Row) -> PromotedHarnessImprovement:
        return PromotedHarnessImprovement(
            owner_id=row["owner_id"], candidate_id=row["candidate_id"],
            candidate_digest=row["candidate_digest"], component_name=row["component_name"],
            component_version=row["component_version"], component_digest=row["component_digest"],
            evaluation_run_id=row["evaluation_run_id"],
            evaluation_record_digest=row["evaluation_record_digest"],
            promoted_at=row["promoted_at"],
        )

    def list_promoted(
        self, *, owner_id: str, run_store: Any, receipt_store: Any | None = None,
    ) -> tuple[tuple[PromotedHarnessImprovement, HarnessComponentArtifact], ...]:
        """Return only promotions whose candidate, run, and artifact still verify."""
        owner = self._require_owner(owner_id, "read_harness_improvements")
        with closing(self._connect()) as db, db:
            rows = db.execute(
                "SELECT * FROM promoted_harness_improvements WHERE owner_id=? "
                "ORDER BY promoted_at, candidate_id", (owner,),
            ).fetchall()
        results = []
        for row in rows:
            record = self._record(row)
            candidate = self.candidates.get(
                owner_id=owner, candidate_id=record.candidate_id,
            )
            if candidate.payload_digest != record.candidate_digest or candidate.state != "accepted_for_evaluation":
                raise RuntimeError("promoted candidate review state or digest changed")
            artifact = self.components.get_by_digest(
                owner_id=owner, component_name=record.component_name,
                digest=record.component_digest,
            )
            if artifact.version != record.component_version:
                raise RuntimeError("promoted component version changed")
            links = self.candidates.list_evaluations(
                owner_id=owner, candidate_id=record.candidate_id,
                run_store=run_store, receipt_store=receipt_store,
            )
            evidence = next((item for item in links if item.run_id == record.evaluation_run_id), None)
            if evidence is None or evidence.run_record_digest != record.evaluation_record_digest:
                raise RuntimeError("promoted evaluation evidence no longer verifies")
            results.append((record, artifact))
        return tuple(results)
