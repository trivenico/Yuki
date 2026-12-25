"""Owner-scoped, durable proposals derived from aggregate learning evidence.

Proposals are advisory records only. They cannot edit code, change permissions,
install skills, or trigger deployment.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import stat
from typing import Any

from core.json_file_store import atomic_write_json, file_lock
from learning.insight_engine import analyze_experience_summary

_SCHEMA_VERSION = 1
_MAX_PROPOSALS = 5_000
_MAX_BYTES = 5_000_000
_STATUSES = frozenset({"proposed", "dismissed"})


class ImprovementProposalError(ValueError):
    """Invalid proposal input or durable proposal-store state."""


@dataclass(frozen=True, slots=True)
class ImprovementProposal:
    proposal_id: str
    task_type: str
    sample_count: int
    failure_count: int
    failure_rate: float
    recommendation: str
    evidence_digest: str
    status: str = "proposed"


class ImprovementProposalStore:
    """Cross-process-safe, idempotent store of content-free proposals."""

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser()

    def _read_store_text(self) -> str | None:
        """Read one bounded regular file without following POSIX symlinks."""
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ImprovementProposalError("proposal_store_unreadable") from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ImprovementProposalError("proposal_store_path_unsafe")

        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        if os.name == "posix":
            flags |= getattr(os, "O_NOFOLLOW", 0)
        else:
            flags |= getattr(os, "O_BINARY", 0)
            if self.path.is_symlink():
                raise ImprovementProposalError("proposal_store_path_unsafe")
        try:
            descriptor = os.open(self.path, flags)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ImprovementProposalError("proposal_store_unreadable") from exc
        try:
            opened = os.fstat(descriptor)
            if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                    or (os.name == "posix" and opened.st_uid != os.getuid())):
                raise ImprovementProposalError("proposal_store_path_unsafe")
            if os.name == "posix":
                os.fchmod(descriptor, 0o600)
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(descriptor, min(65_536, _MAX_BYTES + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > _MAX_BYTES:
                    raise ImprovementProposalError("proposal_store_too_large")
                chunks.append(chunk)
            try:
                return b"".join(chunks).decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ImprovementProposalError("proposal_store_unreadable") from exc
        finally:
            os.close(descriptor)

    def _load_unlocked(self) -> list[ImprovementProposal]:
        raw = self._read_store_text()
        if raw is None:
            return []
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise ImprovementProposalError("proposal_store_malformed") from exc
        if (not isinstance(data, dict) or set(data) != {"schema_version", "proposals"}
                or type(data.get("schema_version")) is not int
                or data["schema_version"] != _SCHEMA_VERSION
                or not isinstance(data.get("proposals"), list)
                or len(data["proposals"]) > _MAX_PROPOSALS):
            raise ImprovementProposalError("proposal_store_schema_invalid")
        proposals = [self._validate(item) for item in data["proposals"]]
        identifiers = [item.proposal_id for item in proposals]
        if len(identifiers) != len(set(identifiers)):
            raise ImprovementProposalError("proposal_store_duplicate_ids")
        return proposals

    @staticmethod
    def _validate(item: Any) -> ImprovementProposal:
        if not isinstance(item, dict) or set(item) != {
            "proposal_id", "task_type", "sample_count", "failure_count",
            "failure_rate", "recommendation", "evidence_digest", "status",
        }:
            raise ImprovementProposalError("proposal_record_invalid")
        try:
            proposal = ImprovementProposal(**item)
        except (TypeError, ValueError) as exc:
            raise ImprovementProposalError("proposal_record_invalid") from exc
        if (not isinstance(proposal.proposal_id, str)
                or len(proposal.proposal_id) != 28
                or not proposal.proposal_id.startswith("insight-")
                or not isinstance(proposal.task_type, str)
                or proposal.task_type not in {
                    "coding", "research", "writing", "planning",
                    "file_management", "question_answering", "workflow", "other",
                }
                or type(proposal.sample_count) is not int
                or not 1 <= proposal.sample_count <= 10_000
                or type(proposal.failure_count) is not int
                or not 0 <= proposal.failure_count <= proposal.sample_count
                or isinstance(proposal.failure_rate, bool)
                or not isinstance(proposal.failure_rate, (int, float))
                or proposal.failure_rate < 0 or proposal.failure_rate > 1
                or not math.isfinite(proposal.failure_rate)
                or proposal.failure_rate != round(
                    proposal.failure_count / proposal.sample_count, 4
                )
                or not isinstance(proposal.recommendation, str)
                or not proposal.recommendation.strip()
                or len(proposal.recommendation) > 300
                or not isinstance(proposal.evidence_digest, str)
                or len(proposal.evidence_digest) != 64
                or any(ch not in "0123456789abcdef" for ch in proposal.evidence_digest)
                or proposal.proposal_id != "insight-" + proposal.evidence_digest[:20]
                or not isinstance(proposal.status, str)
                or proposal.status not in _STATUSES):
            raise ImprovementProposalError("proposal_record_invalid")
        return proposal

    def generate(
        self, summary: dict[str, Any], *, min_samples: int = 5,
        failure_threshold: float = 0.4,
    ) -> list[ImprovementProposal]:
        insights = analyze_experience_summary(
            summary, min_samples=min_samples, failure_threshold=failure_threshold,
        )
        generated = []
        for insight in insights:
            counts = summary["by_task_type"][insight.task_type]
            evidence = {
                "task_type": insight.task_type,
                "success": counts["success"],
                "failure": counts["failure"],
                "user_corrected": counts["user_corrected"],
                "partial": counts["partial"],
                "min_samples": min_samples,
                "failure_threshold": float(failure_threshold),
            }
            digest = hashlib.sha256(json.dumps(
                evidence, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest()
            generated.append(ImprovementProposal(
                proposal_id="insight-" + digest[:20],
                task_type=insight.task_type,
                sample_count=insight.sample_count,
                failure_count=insight.failure_count,
                failure_rate=insight.failure_rate,
                recommendation=insight.recommendation,
                evidence_digest=digest,
            ))
        with file_lock(self.path):
            existing = {item.proposal_id: item for item in self._load_unlocked()}
            for proposal in generated:
                existing.setdefault(proposal.proposal_id, proposal)
            if len(existing) > _MAX_PROPOSALS:
                raise ImprovementProposalError("proposal_limit_reached")
            atomic_write_json(self.path, {
                "schema_version": _SCHEMA_VERSION,
                "proposals": [
                    asdict(item) for item in sorted(
                        existing.values(), key=lambda item: item.proposal_id,
                    )
                ],
            })
            return [existing[item.proposal_id] for item in generated]

    def list_proposals(
        self, *, status: str = "proposed", limit: int = 100,
    ) -> list[ImprovementProposal]:
        if not isinstance(status, str) or status not in _STATUSES:
            raise ImprovementProposalError("proposal_status_invalid")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ImprovementProposalError("proposal_limit_invalid")
        with file_lock(self.path):
            proposals = self._load_unlocked()
        return [
            item for item in sorted(proposals, key=lambda item: item.proposal_id)
            if item.status == status
        ][:limit]

    def dismiss(self, proposal_id: str, *, actor_id: str) -> ImprovementProposal:
        if (not isinstance(actor_id, str) or not actor_id.strip()
                or len(actor_id) > 200 or "\x00" in actor_id):
            raise ImprovementProposalError("proposal_actor_invalid")
        if (not isinstance(proposal_id, str) or len(proposal_id) != 28
                or not proposal_id.startswith("insight-")):
            raise ImprovementProposalError("proposal_id_invalid")
        with file_lock(self.path):
            proposals = self._load_unlocked()
            for index, item in enumerate(proposals):
                if item.proposal_id == proposal_id:
                    if item.status != "proposed":
                        raise ImprovementProposalError("proposal_not_pending")
                    dismissed = ImprovementProposal(
                        **{**asdict(item), "status": "dismissed"}
                    )
                    proposals[index] = dismissed
                    atomic_write_json(self.path, {
                        "schema_version": _SCHEMA_VERSION,
                        "proposals": [asdict(value) for value in proposals],
                    })
                    return dismissed
        raise ImprovementProposalError("proposal_not_found")

    def delete_all(self) -> None:
        with file_lock(self.path):
            self._load_unlocked()
            atomic_write_json(self.path, {
                "schema_version": _SCHEMA_VERSION, "proposals": [],
            })
