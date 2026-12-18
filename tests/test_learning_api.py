import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.conversations import YukiConversationAPI
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
from core.conversation_service import ConversationService
from core.conversation_store import ConversationStore
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol
from learning.service import OwnerLearningService


class _NoApprovals:
    def authorize_tool(self, name):
        return False


def _loop():
    def model(**kwargs):
        return {"text": "ready", "tool_calls": {"tool_calls": []}}
    return AgentExecutionLoop(
        model, StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals()))
    )


class LearningConsentAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.auth = BuiltInAuthService(
            str(self.root / "auth.sqlite"), password_iterations=100_000,
        )
        self.auth.create_account("alice", "long-enough-test-password")
        self.auth.create_account("bob", "long-enough-test-password")
        self.alice = self.auth.authenticate("alice", "long-enough-test-password")
        self.bob = self.auth.authenticate("bob", "long-enough-test-password")
        conversations = ConversationService(
            ConversationStore(self.root / "conversations.sqlite"), _loop(),
        )
        self.learning = OwnerLearningService(self.root / "learning")
        self.app = YukiConversationAPI(
            self.auth, conversations, learning_service=self.learning,
        )

    def tearDown(self):
        self.temp.cleanup()

    def request(self, method, path, token, payload=None):
        body = json.dumps(payload).encode("utf-8") if payload is not None else b""
        events = [{"type": "http.request", "body": body, "more_body": False}]
        sent = []

        async def receive():
            return events.pop(0)

        async def send(message):
            sent.append(message)

        asyncio.run(self.app({
            "type": "http", "method": method, "path": path,
            "headers": [(b"authorization", ("Bearer " + token).encode("ascii"))],
        }, receive, send))
        start = next(item for item in sent if item["type"] == "http.response.start")
        response = next(item for item in sent if item["type"] == "http.response.body")
        return start["status"], json.loads(response["body"])

    def test_learning_consent_requires_explicit_confirmation_and_owner_scope(self):
        status, payload = self.request("GET", "/v1/learning/consent", self.alice.token)
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"local_learning": False, "model_training": False})

        status, payload = self.request(
            "PUT", "/v1/learning/consent", self.alice.token,
            {"local_learning": False, "model_training": True, "confirm": True},
        )
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "model_training_requires_local_learning")

        status, payload = self.request(
            "PUT", "/v1/learning/consent", self.alice.token,
            {"local_learning": True, "model_training": False, "confirm": True},
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"local_learning": True, "model_training": False})

        status, payload = self.request("GET", "/v1/learning/consent", self.bob.token)
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"local_learning": False, "model_training": False})

    def test_structured_human_feedback_requires_consent_and_is_owner_scoped(self):
        payload = {"task_type": "writing", "outcome": "user_corrected", "rating": 2}
        status, body = self.request("POST", "/v1/learning/feedback", self.alice.token, payload)
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "learning_consent_required")

        owner_id = self.auth.resolve_session(self.alice.token).user_id
        self.learning.set_consent(
            owner_id, local_learning=True, model_training=False, confirm=True,
        )
        status, body = self.request("POST", "/v1/learning/feedback", self.alice.token, payload)
        self.assertEqual((status, body), (201, {"recorded": True}))
        summary = self.learning.summary(owner_id)
        self.assertEqual(summary["by_outcome"]["user_corrected"], 1)
        self.assertEqual(summary["training_eligible_signals"], 0)
        self.assertEqual(summary["human_feedback"]["rating_count"], 1)
        self.assertEqual(summary["human_feedback"]["average_rating"], 2.0)
        self.assertEqual(summary["human_feedback"]["rating_distribution"]["2"], 1)
        self.assertEqual(self.learning.summary(self.auth.resolve_session(self.bob.token).user_id)["total"], 0)

    def test_structured_feedback_event_replay_is_idempotent(self):
        owner_id = self.auth.resolve_session(self.alice.token).user_id
        self.learning.set_consent(
            owner_id, local_learning=True, model_training=False, confirm=True,
        )
        payload = {
            "task_type": "writing", "outcome": "success", "rating": 5,
            "source_event_id": "ui-feedback:task-7:rating:v1",
        }
        first = self.request("POST", "/v1/learning/feedback", self.alice.token, payload)
        replay = self.request("POST", "/v1/learning/feedback", self.alice.token, payload)
        self.assertEqual(first, (201, {"recorded": True}))
        self.assertEqual(replay, first)
        self.assertEqual(self.learning.summary(owner_id)["total"], 1)

        conflict = self.request(
            "POST", "/v1/learning/feedback", self.alice.token,
            {**payload, "rating": 1, "outcome": "failure"},
        )
        self.assertEqual(conflict, (409, {"error": "feedback_event_conflict"}))
        self.assertEqual(self.learning.summary(owner_id)["total"], 1)

    def test_structured_feedback_rejects_malformed_event_identity(self):
        owner_id = self.auth.resolve_session(self.alice.token).user_id
        self.learning.set_consent(
            owner_id, local_learning=True, model_training=False, confirm=True,
        )
        for event_id in ("", "bad\nidentity", "x" * 257, "ghp_abcdefghijklmnopqrstuvwxyz123456"):
            payload = {
                "task_type": "writing", "outcome": "success", "rating": 5,
                "source_event_id": event_id,
            }
            status, _body = self.request(
                "POST", "/v1/learning/feedback", self.alice.token, payload,
            )
            self.assertEqual(status, 400)
        self.assertEqual(self.learning.summary(owner_id)["total"], 0)

    def test_structured_feedback_returns_unavailable_on_ledger_failure(self):
        owner_id = self.auth.resolve_session(self.alice.token).user_id
        self.learning.set_consent(
            owner_id, local_learning=True, model_training=False, confirm=True,
        )

        def unavailable(*_args, **_kwargs):
            raise RuntimeError("private storage failure detail")

        self.learning.record_user_feedback = unavailable
        status, body = self.request(
            "POST", "/v1/learning/feedback", self.alice.token,
            {"task_type": "writing", "outcome": "success", "rating": 5,
             "source_event_id": "ui-feedback:task-8:rating:v1"},
        )
        self.assertEqual((status, body), (503, {"error": "learning_unavailable"}))
        self.assertNotIn("private storage failure detail", json.dumps(body))

    def test_structured_feedback_rejects_unbounded_text_and_invalid_rating(self):
        owner_id = self.auth.resolve_session(self.alice.token).user_id
        self.learning.set_consent(
            owner_id, local_learning=True, model_training=False, confirm=True,
        )
        for payload in (
            {"task_type": "writing", "outcome": "success", "rating": True},
            {"task_type": "writing", "outcome": "success", "rating": 6},
            {"task_type": "writing", "outcome": "success", "rating": 5, "comment": "private"},
        ):
            status, body = self.request("POST", "/v1/learning/feedback", self.alice.token, payload)
            self.assertEqual(status, 400)
        self.assertEqual(self.learning.summary(owner_id)["total"], 0)

    def test_preference_recommendation_api_is_consent_gated_and_advisory(self):
        owner_id = self.auth.resolve_session(self.alice.token).user_id
        status, body = self.request(
            "GET", "/v1/learning/recommendations/writing", self.alice.token,
        )
        self.assertEqual((status, body), (200, {"recommendation": None}))

        self.learning.set_consent(
            owner_id, local_learning=True, model_training=False, confirm=True,
        )
        for _ in range(5):
            self.assertTrue(self.learning.record_preference(
                owner_id,
                task_type="writing",
                preferred_strategy="concise",
                rejected_strategy="verbose",
                criterion="clarity",
            ))

        status, body = self.request(
            "GET", "/v1/learning/recommendations/writing", self.alice.token,
        )
        self.assertEqual(status, 200)
        recommendation = body["recommendation"]
        self.assertEqual(recommendation["strategy_id"], "concise")
        self.assertTrue(recommendation["recommendation_only"])
        self.assertFalse(recommendation["auto_applied"])
        self.assertFalse(recommendation["model_weights_changed"])

        status, body = self.request(
            "GET", "/v1/learning/recommendations/not-a-task!", self.alice.token,
        )
        self.assertEqual((status, body), (400, {"error": "invalid_task_type"}))

        status, body = self.request(
            "GET", "/v1/learning/recommendations/writing", self.bob.token,
        )
        self.assertEqual((status, body), (200, {"recommendation": None}))

    def test_summary_and_delete_are_owner_scoped_and_explicit(self):
        owner_id = self.auth.resolve_session(self.alice.token).user_id
        self.learning.set_consent(
            owner_id, local_learning=True, model_training=False, confirm=True,
        )
        self.learning.record_task_outcome(owner_id, "success")
        for _ in range(5):
            self.learning.record_task_outcome(owner_id, "failure")
        status, summary = self.request(
            "GET", "/v1/learning/summary", self.alice.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(summary["by_task_type"]["workflow"]["success"], 1)
        status, insight_payload = self.request(
            "GET", "/v1/learning/insights", self.alice.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(insight_payload["insights"]), 1)
        self.assertEqual(insight_payload["insights"][0]["task_type"], "workflow")
        self.assertEqual(insight_payload["insights"][0]["sample_count"], 6)

        status, other = self.request(
            "GET", "/v1/learning/summary", self.bob.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(other["total"], 0)

        status, payload = self.request("DELETE", "/v1/learning", self.alice.token, {})
        self.assertEqual(status, 400)
        status, payload = self.request(
            "DELETE", "/v1/learning", self.alice.token, {"confirm": True},
        )
        self.assertEqual((status, payload), (200, {"deleted": True}))
        self.assertEqual(self.learning.summary(owner_id)["total"], 0)


if __name__ == "__main__":
    unittest.main()
