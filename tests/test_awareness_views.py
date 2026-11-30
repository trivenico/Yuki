import unittest
from types import SimpleNamespace

from core.awareness import AwarenessSnapshot
from ui.awareness_views import render_operational_awareness


class OperationalAwarenessViewTests(unittest.TestCase):
    def test_awareness_view_renders_only_summary_and_attention_items(self):
        class Service:
            def snapshot(self, *, actor_id, current_goal):
                if actor_id != "owner-1":
                    raise AssertionError("unexpected actor")
                if current_goal != "Ship safely":
                    raise AssertionError("unexpected current goal")
                return SimpleNamespace(
                    snapshot=AwarenessSnapshot(
                        mode="background", current_goal=current_goal,
                        known_context=("2 tasks; 1 running",), open_questions=(),
                        recent_events=("1 task needs review",), uncertainty="medium",
                    ),
                    attention_items=("Task t-1 is failed and may need review.",),
                )

        rendered = render_operational_awareness(
            Service(), actor_id="owner-1", current_goal="Ship safely",
        )
        self.assertIn("Task t-1 is failed", rendered)
        self.assertIn("no actions taken", rendered)
        self.assertIn("untrusted context", rendered)

    def test_awareness_view_rejects_missing_actor_and_bad_service(self):
        class Service:
            def snapshot(self, *, actor_id, current_goal):
                raise AssertionError("snapshot must not be called for missing actor")

        with self.assertRaises(ValueError):
            render_operational_awareness(Service(), actor_id="")
        with self.assertRaises(TypeError):
            render_operational_awareness(object(), actor_id="owner-1")


if __name__ == "__main__":
    unittest.main()
