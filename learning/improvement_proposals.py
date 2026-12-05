"""Durable, privacy-safe improvement proposals from aggregate learning signals.

Proposals are advisory records. They are not executable changes and do not
constitute approval to generate, install, activate or deploy an artifact.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
from typing import Any

from core.json_file_store import atomic_write_json, file_lock
from learning.insight_engine import analyze_experience_summary

_SCHEMA_VERSION = 1
_MAX_PROPOSALS = 5_000
_MAX_BYTES = 5_000_000
_STATUSES = frozenset({"proposed", "dismissed"})


class ImprovementProposalError(ValueError):
    """Invalid proposal input or local proposal-store state."""


@dataclass(frozen=True, slots=True)
class ImprovementProposal:
    proposal_id: str
    kind: str
    task_type: str
    sample_count: int
    failure_count: int
    failure_rate: float
    recommendation: str
    evidence_digest: str
    status: str = "proposed"


class ImprovementProposalStore:
    """Cross-process-safe store of deduplicated, aggregate-only proposals."""

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser()

    def _load_unlocked(self) -> dict[str, Any]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {"schema_version": _SCHEMA_VERSION, "proposals": []}
        except OSError as exc:
            raise ImprovementProposalError("proposal store could not be read") from exc
        if len(raw.encode("utf-8")) > _MAX_BYTES:
            raise ImprovementProposalError("proposal store exceeds its size limit")
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise ImprovementProposalError("proposal store contains invalid JSON") from exc
        if (not isinstance(data, dict) or data.get("schema_version") != _SCHEMA_VERSION
                or not isinstance(data.get("proposals"), list)
                or len(data["proposals"]) > _MAX_PROPOSALS):
            raise ImprovementProposalError("proposal store schema is invalid")
        return data

    @staticmethod
    def _proposal_from_record(record: Any) -> ImprovementProposal:
        if not isinstance(record, dict):
            raise ImprovementProposalError("proposal record is malformed")
        try:
            proposal = ImprovementProposal(**record)
        except (TypeError, ValueError) as exc:
            raise ImprovementProposalError("proposal record is malformed") from exc
        if (not isinstance(proposal.proposal_id, str) or len(proposal.proposal_id) != 28
                or not proposal.proposal_id.startswith("insight-")
                or proposal.kind != "workflow"
                or not isinstance(proposal.task_type, str)
                or proposal.task_type not in {"coding", "research", "writing", "planning",
                    "file_management", "question_answering", "workflow", "other"}
                or type(proposal.sample_count) is not int or proposal.sample_count < 1
                or type(proposal.failure_count) is not int
                or not 0 <= proposal.failure_count <= proposal.sample_count
                or isinstance(proposal.failure_rate, bool)
                or not isinstance(proposal.failure_rate, (int, float))
                or not 0 <= proposal.failure_rate <= 1
                or not isinstance(proposal.recommendation, str)
                or not proposal.recommendation.strip() or len(proposal.recommendation) > 300
                or not isinstance(proposal.evidence_digest, str) or len(proposal.evidence_digest) != 64
                or any(ch not in "0123456789abcdef" for ch in proposal.evidence_digest)
                or not isinstance(proposal.status, str) or proposal.status not in _STATUSES
                or proposal.failure_rate != round(proposal.failure_count / proposal.sample_count, 4)):
            raise ImprovementProposalError("proposal record failed validation")
        return proposal

    def generate(self, summary: dict[str, Any], *, min_samples: int = 5,
                 failure_threshold: float = 0.4) -> list[ImprovementProposal]:
        """Create idempotent workflow proposals from aggregate-only insights."""
        insights = analyze_experience_summary(
            summary, min_samples=min_samples, failure_threshold=failure_threshold,
        )
        generated = []
        for insight in insights:
            counts = summary["by_task_type"][insight.task_type]
            evidence = {
                "task_type": insight.task_type,
                "success": counts.get("success", 0),
                "failure": counts.get("failure", 0),
                "user_corrected": counts.get("user_corrected", 0),
                "partial": counts.get("partial", 0),
                "min_samples": min_samples,
                "failure_threshold": float(failure_threshold),
            }
            digest = hashlib.sha256(json.dumps(
                evidence, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest()
            generated.append(ImprovementProposal(
                proposal_id="insight-" + digest[:20],
                kind="workflow", task_type=insight.task_type,
                sample_count=insight.sample_count, failure_count=insight.failure_count,
                failure_rate=insight.failure_rate, recommendation=insight.recommendation,
                evidence_digest=digest,
            ))
        with file_lock(self.path):
            data = self._load_unlocked()
            existing = {}
            for record in data["proposals"]:
                item = self._proposal_from_record(record)
                existing[item.proposal_id] = item
            for proposal in generated:
                existing.setdefault(proposal.proposal_id, proposal)
            if len(existing) > _MAX_PROPOSALS:
                raise ImprovementProposalError("proposal limit reached")
            data["proposals"] = [asdict(item) for item in sorted(
                existing.values(), key=lambda item: item.proposal_id,
            )]
            atomic_write_json(self.path, data)
        return [existing[item.proposal_id] for item in generated]

    def list_proposals(self, *, status: str = "proposed", limit: int = 100) -> list[ImprovementProposal]:
        if status not in _STATUSES:
            raise ImprovementProposalError("unsupported proposal status")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ImprovementProposalError("limit must be from 1 to 500")
        with file_lock(self.path):
            records = self._load_unlocked()["proposals"]
        proposals = [self._proposal_from_record(item) for item in records]
        return [item for item in sorted(proposals, key=lambda item: item.proposal_id)
                if item.status == status][:limit]

    def dismiss(self, proposal_id: str, *, actor_id: str) -> ImprovementProposal:
        """Dismiss a recommendation; this does not approve or reject code."""
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200:
            raise ImprovementProposalError("an operator identity is required")
        if not isinstance(proposal_id, str) or len(proposal_id) != 28 or not proposal_id.startswith("insight-"):
            raise ImprovementProposalError("proposal_id is invalid")
        with file_lock(self.path):
            data = self._load_unlocked()
            for index, record in enumerate(data["proposals"]):
                item = self._proposal_from_record(record)
                if item.proposal_id == proposal_id:
                    if item.status != "proposed":
                        raise ImprovementProposalError("proposal is not pending")
                    dismissed = ImprovementProposal(**{**asdict(item), "status": "dismissed"})
                    data["proposals"][index] = asdict(dismissed)
                    atomic_write_json(self.path, data)
                    return dismissed
        raise ImprovementProposalError("proposal was not found")