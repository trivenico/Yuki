"""CLI tests for owner-controlled learning permissions and statistics."""
import json
import tempfile
import unittest
from pathlib import Path

from yuki_cli import build_parser, run_cli


class YukiLearningCliTests(unittest.TestCase):
    def test_learning_commands_are_exposed(self):
        parser = build_parser()
        top = parser._subparsers._group_actions[0].choices
        self.assertIn("learning", top)
        commands = top["learning"]._subparsers._group_actions[0].choices
        self.assertEqual(set(commands), {"status", "summary", "insights", "consent", "delete"})
        consent = commands["consent"]._subparsers._group_actions[0].choices
        self.assertEqual(set(consent), {"status", "enable", "disable"})

    def test_learning_status_and_summary_do_not_initialize_provider(self):
        with tempfile.TemporaryDirectory() as workspace:
            config = lambda: {"workspace": workspace}
            forbidden = lambda _config: (_ for _ in ()).throw(
                AssertionError("learning management must not initialize a provider")
            )
            output = []
            self.assertEqual(run_cli(
                ["learning", "status"], config_loader=config,
                provider_factory=forbidden, output_fn=output.append,
            ), 0)
            self.assertEqual(json.loads(output[-1])["consent"], {
                "local_learning": False, "model_training": False,
            })
            self.assertEqual(run_cli(
                ["learning", "summary"], config_loader=config,
                provider_factory=forbidden, output_fn=output.append,
            ), 0)
            self.assertEqual(json.loads(output[-1])["total"], 0)

    def test_insights_are_advisory_and_do_not_initialize_provider(self):
        with tempfile.TemporaryDirectory() as workspace:
            config = lambda: {"workspace": workspace}
            forbidden = lambda _config: (_ for _ in ()).throw(
                AssertionError("learning insights must not initialize a provider")
            )
            output = []
            self.assertEqual(run_cli(
                ["learning", "insights"], config_loader=config,
                provider_factory=forbidden, output_fn=output.append,
            ), 0)
            result = json.loads(output[-1])
            self.assertEqual(result["mode"], "deterministic_advisory")
            self.assertFalse(result["execution_enabled"])
            self.assertEqual(result["insights"], [])

    def test_consent_changes_require_confirmation_and_are_independent(self):
        with tempfile.TemporaryDirectory() as workspace:
            config = lambda: {"workspace": workspace}
            output = []
            self.assertEqual(run_cli(
                ["learning", "consent", "enable", "local-learning"],
                config_loader=lambda: (_ for _ in ()).throw(
                    AssertionError("unconfirmed consent must not load config")
                ),
                output_fn=output.append,
            ), 2)
            self.assertEqual(json.loads(output[-1])["status"], "confirmation_required")
            self.assertEqual(run_cli(
                ["learning", "consent", "enable", "model-training", "--confirm"],
                config_loader=config, output_fn=output.append,
            ), 0)
            consent = json.loads(output[-1])["consent"]
            self.assertFalse(consent["local_learning"])
            self.assertTrue(consent["model_training"])
            self.assertEqual(run_cli(
                ["learning", "consent", "enable", "local-learning", "--confirm"],
                config_loader=config, output_fn=output.append,
            ), 0)
            self.assertEqual(json.loads(output[-1])["consent"], {
                "local_learning": True, "model_training": True,
            })

    def test_learning_history_deletion_requires_confirmation(self):
        with tempfile.TemporaryDirectory() as workspace:
            config = lambda: {"workspace": workspace}
            output = []
            self.assertEqual(run_cli(
                ["learning", "delete"],
                config_loader=lambda: (_ for _ in ()).throw(
                    AssertionError("unconfirmed deletion must not load config")
                ),
                output_fn=output.append,
            ), 2)
            self.assertFalse(json.loads(output[-1])["deleted"])
            self.assertEqual(run_cli(
                ["learning", "delete", "--confirm"],
                config_loader=config, output_fn=output.append,
            ), 0)
            self.assertTrue(json.loads(output[-1])["deleted"])


if __name__ == "__main__":
    unittest.main()
