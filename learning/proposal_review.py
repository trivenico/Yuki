"""Structured specialist review packets for improvement proposals.

This module creates bounded review work and records structured findings.
It does not invoke agents, generate artifacts, approve candidates or activate changes.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
from typing import Any

from core.json_file_store import atomic_write_json, file_lock
from learning.improvement_proposals import ImprovementProposalStore

_SCHEMA_VERSION = 1
_MAX_PACKETS = 2_000
_MAX_REVIEWS_PER_PACKET = 4
_REVIEWERS = {
    "security": ("Security reviewer", ("permission_scope", "data_minimization", "untrusted_input", "rollback_safety")),
    "architecture": ("Architecture reviewer", ("module_boundaries", "compatibility", "failure_modes", "operability")),
    "testing": ("Testing reviewer", ("unit_coverage", "integration_coverage", "regression_coverage", "failure_injection")),
    "evaluation": ("Evaluation reviewer", ("success_metrics", "baseline_comparison", "sample_quality", "regression_thresholds")),
}
_VERDICTS = frozenset({"pass", "concerns", "block"})
_FINDINGS = frozenset({
    "none", "missing_evidence", "scope_too_broad", "privacy_risk",
    "permission_risk", "compatibility_risk", "insufficient_tests",
    "weak_evaluation", "rollback_gap", "operational_risk",
})


class ProposalReviewError(ValueError):
    """Invalid review packet, reviewer submission or persisted state."""


@dataclass(frozen=True, slots=True)
class SpecialistReview:
    reviewer_role: str
    reviewer_id: str
    verdict: str
    findings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReviewPacket:
    packet_id: str
    proposal_id: str
    proposal_digest: str
    required_reviewers: tuple[str, ...]
    reviews: tuple[SpecialistReview, ...]
    status: str


class ProposalReviewEngine:
    """Create immutable-evidence review packets and collect structured opinions."""

    def __init__(self, path: str | Path, proposals: ImprovementProposalStore, *,
                 authorize: Any):
        if not isinstance(proposals, ImprovementProposalStore):
            raise TypeError("proposals must be an ImprovementProposalStore")
        if not callable(authorize):
            raise TypeError("a trusted reviewer authorization callback is required")
        self.path = Path(path).expanduser()
        self.proposals = proposals
        self.authorize = authorize

    def _load_unlocked(self) -> dict[str, Any]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {"schema_version": _SCHEMA_VERSION, "packets": []}
        except OSError as exc:
            raise ProposalReviewError("review store could not be read") from exc
        if len(raw.encode("utf-8")) > 5_000_000:
            raise ProposalReviewError("review store exceeds its size limit")
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise ProposalReviewError("review store contains invalid JSON") from exc
        if (not isinstance(data, dict) or data.get("schema_version") != _SCHEMA_VERSION
                or not isinstance(data.get("packets"), list) or len(data["packets"]) > _MAX_PACKETS):
            raise ProposalReviewError("review store schema is invalid")
        return data

    @staticmethod
    def _packet(record: Any) -> ReviewPacket:
        if not isinstance(record, dict):
            raise ProposalReviewError("review packet is malformed")
        try:
            reviews = tuple(SpecialistReview(
                reviewer_role=item["reviewer_role"], reviewer_id=item["reviewer_id"],
                verdict=item["verdict"], findings=tuple(item["findings"]),
            ) for item in record["reviews"])
            packet = ReviewPacket(
                packet_id=record["packet_id"], proposal_id=record["proposal_id"],
                proposal_digest=record["proposal_digest"],
                required_reviewers=tuple(record["required_reviewers"]),
                reviews=reviews, status=record["status"],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ProposalReviewError("review packet is malformed") from exc
        if (not isinstance(packet.packet_id, str) or len(packet.packet_id) != 27
                or not packet.packet_id.startswith("review-")
                or not isinstance(packet.proposal_id, str) or len(packet.proposal_id) != 28
                or not packet.proposal_id.startswith("insight-")
                or not isinstance(packet.proposal_digest, str) or len(packet.proposal_digest) != 64
                or any(ch not in "0123456789abcdef" for ch in packet.proposal_digest)
                or not isinstance(packet.required_reviewers, tuple)
                or packet.required_reviewers != tuple(_REVIEWERS)
                or not isinstance(packet.status, str)
                or packet.status not in {"pending", "reviewed", "blocked"}
                or len(packet.reviews) > _MAX_REVIEWS_PER_PACKET):
            raise ProposalReviewError("review packet failed validation")
        seen = set()
        for review in packet.reviews:
            if (not isinstance(review.reviewer_role, str) or review.reviewer_role not in _REVIEWERS
                    or review.reviewer_role in seen
                    or not isinstance(review.reviewer_id, str) or not review.reviewer_id.strip()
                    or len(review.reviewer_id) > 200
                    or not isinstance(review.verdict, str) or review.verdict not in _VERDICTS
                    or not isinstance(review.findings, tuple) or not review.findings
                    or len(review.findings) > 8
                    or any(not isinstance(item, str) or item not in _FINDINGS for item in review.findings)
                    or (review.verdict == "pass" and review.findings != ("none",))
                    or (review.verdict != "pass" and "none" in review.findings)):
                raise ProposalReviewError("specialist review failed validation")
            seen.add(review.reviewer_role)
        if packet.status == "reviewed" and len(seen) != len(_REVIEWERS):
            raise ProposalReviewError("completed review packet is missing reviewers")
        if packet.status == "blocked" and not any(item.verdict == "block" for item in packet.reviews):
            raise ProposalReviewError("blocked packet lacks a blocking review")
        return packet

    def create_packet(self, proposal_id: str) -> ReviewPacket:
        """Freeze proposal evidence and assign four independent review roles."""
        proposals = self.proposals.list_proposals(status="proposed", limit=500)
        proposal = next((item for item in proposals if item.proposal_id == proposal_id), None)
        if proposal is None:
            raise ProposalReviewError("pending proposal was not found")
        evidence = {
            "proposal_id": proposal.proposal_id, "kind": proposal.kind,
            "task_type": proposal.task_type, "sample_count": proposal.sample_count,
            "failure_count": proposal.failure_count, "failure_rate": proposal.failure_rate,
            "recommendation": proposal.recommendation, "evidence_digest": proposal.evidence_digest,
        }
        digest = hashlib.sha256(json.dumps(
            evidence, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        packet_id = "review-" + hashlib.sha256(
            (proposal_id + ":" + digest).encode("utf-8"),
        ).hexdigest()[:20]
        packet = ReviewPacket(packet_id, proposal_id, digest, tuple(_REVIEWERS), (), "pending")
        with file_lock(self.path):
            data = self._load_unlocked()
            packets = {item["packet_id"]: self._packet(item) for item in data["packets"]}
            existing = packets.get(packet_id)
            if existing is not None:
                return existing
            if len(packets) >= _MAX_PACKETS:
                raise ProposalReviewError("review packet limit reached")
            packets[packet_id] = packet
            data["packets"] = [asdict(item) for item in sorted(packets.values(), key=lambda p: p.packet_id)]
            atomic_write_json(self.path, data)
        return packet

    def submit_review(self, packet_id: str, *, reviewer_role: str, reviewer_id: str,
                      verdict: str, findings: tuple[str, ...]) -> ReviewPacket:
        """Record one role-scoped opinion; reviewer identity cannot self-approve changes."""
        if not isinstance(reviewer_role, str) or reviewer_role not in _REVIEWERS:
            raise ProposalReviewError("reviewer role is not allow-listed")
        if not isinstance(reviewer_id, str) or not reviewer_id.strip() or len(reviewer_id) > 200:
            raise ProposalReviewError("reviewer identity is required")
        if not isinstance(verdict, str) or verdict not in _VERDICTS or not isinstance(findings, tuple) or not 1 <= len(findings) <= 8:
            raise ProposalReviewError("verdict or structured findings are invalid")
        if any(not isinstance(item, str) or item not in _FINDINGS for item in findings):
            raise ProposalReviewError("findings must be unique allow-listed values")
        if len(set(findings)) != len(findings):
            raise ProposalReviewError("findings must be unique allow-listed values")
        if (verdict == "pass" and findings != ("none",)) or (verdict != "pass" and "none" in findings):
            raise ProposalReviewError("verdict and findings are inconsistent")
        try:
            authorized = self.authorize(reviewer_id.strip(), reviewer_role, packet_id) is True
        except Exception:
            authorized = False
        if not authorized:
            raise ProposalReviewError("reviewer is not authorized for this role and packet")
        with file_lock(self.path):
            data = self._load_unlocked()
            for index, record in enumerate(data["packets"]):
                packet = self._packet(record)
                if packet.packet_id != packet_id:
                    continue
                if packet.status != "pending":
                    raise ProposalReviewError("review packet is no longer pending")
                if any(item.reviewer_role == reviewer_role for item in packet.reviews):
                    raise ProposalReviewError("reviewer role has already submitted an opinion")
                review = SpecialistReview(reviewer_role, reviewer_id.strip(), verdict, findings)
                reviews = tuple(sorted(packet.reviews + (review,), key=lambda item: item.reviewer_role))
                blocked = any(item.verdict == "block" for item in reviews)
                complete = len(reviews) == len(packet.required_reviewers)
                updated = ReviewPacket(
                    packet.packet_id, packet.proposal_id, packet.proposal_digest,
                    packet.required_reviewers, reviews,
                    "blocked" if blocked else ("reviewed" if complete else "pending"),
                )
                data["packets"][index] = asdict(updated)
                atomic_write_json(self.path, data)
                return updated
        raise ProposalReviewError("review packet was not found")

    def list_packets(self, *, limit: int = 100) -> list[ReviewPacket]:
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ProposalReviewError("limit must be from 1 to 500")
        with file_lock(self.path):
            records = self._load_unlocked()["packets"]
        packets = [self._packet(item) for item in records]
        return sorted(packets, key=lambda item: item.packet_id)[:limit]

    @staticmethod
    def reviewer_brief(role: str) -> dict[str, Any]:
        """Return the fixed review rubric; no free-form prompt or tool authority."""
        if role not in _REVIEWERS:
            raise ProposalReviewError("reviewer role is not allow-listed")
        name, criteria = _REVIEWERS[role]
        return {"role": role, "name": name, "criteria": criteria,
                "allowed_verdicts": tuple(sorted(_VERDICTS)), "findings": tuple(sorted(_FINDINGS))}