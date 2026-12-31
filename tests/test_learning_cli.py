"""CLI tests for explicit owner-controlled local learning consent."""
import json
import tempfile
import unittest
from pathlib import Path

from automation.local_worker_runtime import LOCAL_OPERATOR_ACTOR
from learning.service import OwnerLearningService
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from unittest.mock import patch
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


    def test_reconcile_command_replays_only_consent_eligible_local_task_events(self):
        with tempfile.TemporaryDirectory() as directory:
            service = OwnerLearningService(Path(directory) / "learning")
            service.set_consent(
                LOCAL_OPERATOR_ACTOR,
                local_learning=True,
                model_training=False,
                confirm=True,
            )
            store = WorkflowRunStore(str(Path(directory) / "yuki_tasks.sqlite3"))
            runtime = TaskRuntime(
                store,
                authorize=lambda actor, action, _task: (
                    (actor == "worker" and action in {"task:create", "task:complete"})
                    or (actor == LOCAL_OPERATOR_ACTOR and action == "task:learning:reconcile")
                ),
                learning_service=service,
                learning_owner_resolver=lambda _run: LOCAL_OPERATOR_ACTOR,
            )
            task = runtime.enqueue(
                actor_id="worker",
                idempotency_key="cli-learning-reconcile",
                name="cli-learning-reconcile",
                steps=[{
                    "name": "step", "action": "emit", "argument": "safe",
                    "requires_approval": False,
                }],
            )
            claimed = store.claim_next(worker_id="worker-a")
            self.assertIsNotNone(claimed)
            with patch.object(
                OwnerLearningService, "record_task_outcome",
                side_effect=OSError("defer learning"),
            ):
                runtime.complete(
                    actor_id="worker",
                    task_id=task.task_id,
                    expected_version=claimed.version,
                    worker_id="worker-a",
                    result={},
                )
            output = []
            status = run_cli(
                ["learning", "reconcile", "--limit", "10"],
                config_loader=lambda: {"workspace": directory},
                output_fn=output.append,
            )
            self.assertEqual(status, 0)
            report = json.loads(output[-1])
            self.assertEqual(report["recorded"], 1)
            self.assertEqual(report["consent"]["local_learning"], True)
            self.assertEqual(service.summary(LOCAL_OPERATOR_ACTOR)["total"], 1)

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
