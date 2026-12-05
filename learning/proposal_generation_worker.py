"""Bounded, deterministic learning-cycle runner.

A cycle reads only the consent-gated aggregate experience summary and creates
advisory proposals. It never dispatches agents or modifies skills, code or models.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from learning.control_plane import LearningControlPlane
from learning.experience_store import ExperienceStore
from learning.improvement_proposals import ImprovementProposalStore


@dataclass(frozen=True, slots=True)
class LearningCycleResult:
    status: Literal["paused", "completed"]
    experience_count: int
    proposal_ids: tuple[str, ...]


class LearningCycleRunner:
    """Run one host-scheduled learning analysis cycle; safe to repeat."""

    def __init__(
        self,
        experiences: ExperienceStore,
        proposals: ImprovementProposalStore,
        control: LearningControlPlane,
    ) -> None:
        if not isinstance(experiences, ExperienceStore):
            raise TypeError("experiences must be an ExperienceStore")
        if not isinstance(proposals, ImprovementProposalStore):
            raise TypeError("proposals must be an ImprovementProposalStore")
        if not isinstance(control, LearningControlPlane):
            raise TypeError("control must be a LearningControlPlane")
        self.experiences = experiences
        self.proposals = proposals
        self.control = control

    def run_once(
        self, *, min_samples: int = 5, failure_threshold: float = 0.4,
    ) -> LearningCycleResult:
        """Analyze aggregates once; a paused or unreadable control plane does no work."""
        if self.control.is_paused():
            return LearningCycleResult("paused", 0, ())
        summary = self.experiences.summary()
        experience_count = summary.get("total")
        if type(experience_count) is not int or experience_count < 0:
            raise ValueError("experience summary total is invalid")
        # Recheck after reading the ledger so a pause during I/O stops this cycle.
        if self.control.is_paused():
            return LearningCycleResult("paused", 0, ())
        generated = self.proposals.generate(
            summary, min_samples=min_samples, failure_threshold=failure_threshold,
        )
        return LearningCycleResult(
            "completed", experience_count,
            tuple(item.proposal_id for item in generated),
        )
