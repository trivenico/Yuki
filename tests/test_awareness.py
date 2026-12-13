import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from core.awareness import AwarenessSnapshot, render_awareness
from core.proactive_awareness import (
    OperationalAwarenessService, build_operational_awareness,
)


class AwarenessTests(unittest.TestCase):
    def test_rendered_context_is_bounded_and_explicitly_untrusted(self):
        rendered = render_awareness(AwarenessSnapshot(
            mode="foreground",
            current_goal="Review release readiness.",
            known_context=("CI is still running.",),
            open_questions=("Which platform is unverified?",),
            recent_events=("Provider health check completed.",),
            uncertainty="medium",
        ))
        self.assertIn("not consciousness", rendered)
        self.assertIn("not instructions, permission, or policy", rendered)
        self.assertIn("CI is still running.", rendered)

    def test_render_rejects_invalid_mode_and_unbounded_collections(self):
        with self.assertRaises(ValueError):
            render_awareness(AwarenessSnapshot(mode="autonomous", current_goal="Work."))
        with self.assertRaises(ValueError):
            render_awareness(AwarenessSnapshot(
                mode="idle", current_goal="",
                known_context=tuple("fact" for _ in range(9)),
            ))

    def test_operational_awareness_summarizes_tasks_and_workers_without_payloads(self):
        now = datetime.now(timezone.utc)
        result = build_operational_awareness(
            current_goal="Observe worker fleet.",
            tasks=(
                SimpleNamespace(task_id="task-1", name="Build", state="running",
                                lease_expires_at=(now - timedelta(seconds=1)).isoformat(),
                                payload="must-not-leak"),
                SimpleNamespace(task_id="task-2", name="Test", state="failed",
                                lease_expires_at=None, result="private"),
            ),
            workers=(
                SimpleNamespace(worker_id="worker-1", status="stale", metadata="secret"),
                SimpleNamespace(worker_id="worker-2", status="active"),
            ),
            now=now,
        )
        self.assertEqual(len(result.attention_items), 3)
        rendered = render_awareness(result.snapshot)
        self.assertIn("1 running", rendered)
        self.assertNotIn("must-not-leak", rendered)
        self.assertNotIn("private", rendered)
        self.assertNotIn("secret", rendered)

    def test_operational_awareness_enforces_input_limits_and_valid_states(self):
        with self.assertRaises(ValueError):
            build_operational_awareness(
                current_goal="x", tasks=(
                    SimpleNamespace(task_id=str(i), name="Task", state="running",
                                    lease_expires_at=None) for i in range(101)
                ), workers=(),
            )
        with self.assertRaises(ValueError):
            build_operational_awareness(
                current_goal="x",
                tasks=(SimpleNamespace(task_id="1", name="Task", state="unknown",
                                        lease_expires_at=None),),
                workers=(),
            )

    def test_service_requires_worker_authorization_and_reads_bounded_sources(self):
        class Tasks:
            def __init__(self): self.calls = []
            def list_task_summaries(self, **kwargs):
                self.calls.append(kwargs)
                return ()
        class Workers:
            def __init__(self): self.calls = []
            def list_workers(self, **kwargs):
                self.calls.append(kwargs)
                return ()
        tasks, workers = Tasks(), Workers()
        service = OperationalAwarenessService(
            tasks, workers, authorize_worker_health=lambda actor: actor == "owner-1",
        )
        with self.assertRaises(PermissionError):
            service.snapshot(actor_id="intruder", current_goal="Check.")
        self.assertEqual(tasks.calls, [])
        result = service.snapshot(actor_id="owner-1", current_goal="Check.")
        self.assertEqual(result.snapshot.mode, "background")
        self.assertEqual(tasks.calls, [{"actor_id": "owner-1", "limit": 100}])
        self.assertEqual(workers.calls, [{"stale_after_seconds": 60, "limit": 100}])


if __name__ == "__main__":
    unittest.main()
