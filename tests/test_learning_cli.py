"""CLI tests for explicit owner-controlled local learning consent."""
import json
import tempfile
import unittest
from pathlib import Path

from automation.local_worker_runtime import LOCAL_OPERATOR_ACTOR
from learning.service import OwnerLearningService
from yuki_cli import run_cli


class LearningConsentCliTests(unittest.TestCase):
    def test_status_is_read_only_and_defaults_to_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            output = []
            status = run_cli(
                ["learning", "consent", "status"],
                config_loader=lambda: {"workspace": directory},
                output_fn=output.append,
            )
            self.assertEqual(status, 0)
            report = json.loads(output[-1])
            self.assertEqual(
                report["consent"],
                {"local_learning": False, "model_training": False},
            )
            self.assertFalse(report["model_weight_updates"])

    def test_enable_requires_confirmation_and_never_enables_model_training(self):
        with tempfile.TemporaryDirectory() as directory:
            output = []
            status = run_cli(
                ["learning", "consent", "enable"],
                config_loader=lambda: {"workspace": directory},
                input_fn=lambda _prompt: "yes",
                output_fn=output.append,
            )
            self.assertEqual(status, 0)
            report = json.loads(output[-1])
            self.assertEqual(
                report["consent"],
                {"local_learning": True, "model_training": False},
            )
            service = OwnerLearningService(Path(directory) / "learning")
            self.assertEqual(
                service.get_consent(LOCAL_OPERATOR_ACTOR),
                {"local_learning": True, "model_training": False},
            )

    def test_declined_enable_does_not_change_consent(self):
        with tempfile.TemporaryDirectory() as directory:
            output = []
            status = run_cli(
                ["learning", "consent", "enable"],
                config_loader=lambda: {"workspace": directory},
                input_fn=lambda _prompt: "no",
                output_fn=output.append,
            )
            self.assertEqual(status, 2)
            service = OwnerLearningService(Path(directory) / "learning")
            self.assertEqual(
                service.get_consent(LOCAL_OPERATOR_ACTOR),
                {"local_learning": False, "model_training": False},
            )

    def test_disable_requires_confirmation_and_revokes_consent(self):
        with tempfile.TemporaryDirectory() as directory:
            service = OwnerLearningService(Path(directory) / "learning")
            service.set_consent(
                LOCAL_OPERATOR_ACTOR,
                local_learning=True,
                model_training=False,
                confirm=True,
            )
            output = []
            status = run_cli(
                ["learning", "consent", "disable"],
                config_loader=lambda: {"workspace": directory},
                input_fn=lambda _prompt: "yes",
                output_fn=output.append,
            )
            self.assertEqual(status, 0)
            self.assertEqual(
                service.get_consent(LOCAL_OPERATOR_ACTOR),
                {"local_learning": False, "model_training": False},
            )


if __name__ == "__main__":
    unittest.main()
