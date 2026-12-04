"""Tests for the fail-closed learning control plane."""
import json
import tempfile
import unittest
from pathlib import Path

from learning.control_plane import LearningControlPlane, LearningControlError


class LearningControlPlaneTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "learning-control.json"
        self.control = LearningControlPlane(
            self.path, authorize=lambda actor, action: actor == "owner" and action in {
                "learning:read", "learning:pause", "learning:resume",
            },
        )

    def test_missing_state_defaults_to_paused(self):
        self.assertTrue(self.control.is_paused())
        self.assertTrue(self.control.status(actor_id="owner")["paused"])

    def test_only_authorized_owner_can_resume_or_pause(self):
        with self.assertRaises(PermissionError):
            self.control.resume(actor_id="intruder")
        self.control.resume(actor_id="owner")
        self.assertFalse(self.control.is_paused())
        self.control.pause(actor_id="owner")
        self.assertTrue(self.control.is_paused())

    def test_corrupt_state_fails_closed(self):
        self.path.write_text(json.dumps({"schema_version": 1, "paused": False}), encoding="utf-8")
        self.assertTrue(self.control.is_paused())
        with self.assertRaises(LearningControlError):
            self.control.status(actor_id="owner")

    def test_read_requires_separate_permission(self):
        control = LearningControlPlane(self.path, authorize=lambda actor, action: False)
        with self.assertRaises(PermissionError):
            control.status(actor_id="owner")


if __name__ == "__main__":
    unittest.main()