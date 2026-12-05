"""Tests for the supervised, advisory learning-cycle runner."""
import tempfile
import unittest
from pathlib import Path

from learning.control_plane import LearningControlPlane
from learning.experience_store import ExperienceStore
from learning.improvement_proposals import ImprovementProposalStore
from learning.proposal_generation_worker import LearningCycleRunner


class LearningCycleRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.experiences = ExperienceStore(root / "experiences.json")
        self.proposals = ImprovementProposalStore(root / "proposals.json")
        self.control = LearningControlPlane(
            root / "control.json",
            authorize=lambda actor, action: actor == "owner" and action.startswith("learning:"),
        )
        self.runner = LearningCycleRunner(self.experiences, self.proposals, self.control)

    def _seed(self):
        for _ in range(3):
            self.experiences.record(
                task_type="coding", outcome="failure", strategy_id="plan_then_test",
                allow_local_learning=True,
            )
        for _ in range(2):
            self.experiences.record(
                task_type="coding", outcome="success", strategy_id="plan_then_test",
                allow_local_learning=True,
            )

    def test_missing_control_state_fails_closed_without_reading_or_writing(self):
        self._seed()
        result = self.runner.run_once()
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.experience_count, 0)
        self.assertEqual(result.proposal_ids, ())
        self.assertEqual(self.proposals.list_proposals(), [])

    def test_cycle_generates_only_advisory_proposals_after_owner_resume(self):
        self._seed()
        self.control.resume(actor_id="owner")
        result = self.runner.run_once(min_samples=5, failure_threshold=0.5)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.experience_count, 5)
        self.assertEqual(len(result.proposal_ids), 1)
        self.assertEqual(len(self.proposals.list_proposals()), 1)

    def test_pause_during_summary_prevents_proposal_generation(self):
        self._seed()
        self.control.resume(actor_id="owner")
        original_summary = self.experiences.summary

        def pause_after_read():
            summary = original_summary()
            self.control.pause(actor_id="owner")
            return summary

        self.experiences.summary = pause_after_read
        result = self.runner.run_once()
        self.assertEqual(result.status, "paused")
        self.assertEqual(self.proposals.list_proposals(), [])

    def test_repeated_cycle_is_idempotent(self):
        self._seed()
        self.control.resume(actor_id="owner")
        first = self.runner.run_once()
        second = self.runner.run_once()
        self.assertEqual(first.proposal_ids, second.proposal_ids)
        self.assertEqual(len(self.proposals.list_proposals()), 1)

    def test_pause_stops_later_cycles(self):
        self._seed()
        self.control.resume(actor_id="owner")
        self.runner.run_once()
        self.control.pause(actor_id="owner")
        result = self.runner.run_once()
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.proposal_ids, ())

    def test_invalid_runner_dependencies_are_rejected(self):
        with self.assertRaises(TypeError):
            LearningCycleRunner(object(), self.proposals, self.control)


if __name__ == "__main__":
    unittest.main()
