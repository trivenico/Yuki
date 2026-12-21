import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.conversations import YukiConversationAPI
from core.auth import BuiltInAuthService
from core.agent_execution_loop import AgentExecutionLoop
from core.conversation_service import ConversationService
from core.conversation_store import ConversationStore
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol
from learning.service import OwnerLearningService


class _NoApprovals:
    def authorize_tool(self, name):
        return False


class LearningPreferenceAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
        self.user = self.auth.bootstrap_admin("owner", "a-secure-test-password")
        self.session = self.auth.authenticate("owner", "a-secure-test-password")
        loop = AgentExecutionLoop(
            lambda **kwargs: {"text": "ok", "tool_calls": {"tool_calls": []}},
            StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals())),
        )
        conversations = ConversationService(ConversationStore(root / "conversations.sqlite"), loop)
        self.learning = OwnerLearningService(root / "learning")
        self.app = YukiConversationAPI(
            self.auth, conversations, learning_service=self.learning,
        )

    def tearDown(self):
        self.temp.cleanup()

    def request(self, method, path, payload=None, token=None):
        async def run():
            body = json.dumps(payload).encode() if payload is not None else b""
            sent = False
            messages = []
            async def receive():
                nonlocal sent
                if sent:
                    return {"type": "http.disconnect"}
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            async def send(message):
                messages.append(message)
            headers = []
            if token:
                headers.append((b"authorization", f"Bearer {token}".encode()))
            scope = {"type": "http", "method": method, "path": path,
                     "headers": headers, "query_string": b""}
            await self.app(scope, receive, send)
            return messages[0]["status"], json.loads(messages[1]["body"])
        return asyncio.run(run())

    def test_feedback_rating_and_outcome_must_agree(self):
        self.learning.set_consent(
            self.user, local_learning=True, model_training=False, confirm=True,
        )
        mismatched = {"task_type": "coding", "outcome": "success", "rating": 1}
        status, data = self.request(
            "POST", "/v1/learning/feedback", mismatched, self.session.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "feedback_outcome_rating_mismatch")
        matched = {"task_type": "coding", "outcome": "failure", "rating": 1}
        status, data = self.request(
            "POST", "/v1/learning/feedback", matched, self.session.token,
        )
        self.assertEqual(status, 201)
        summary = self.learning.summary(self.user)
        self.assertEqual(summary["by_outcome"]["failure"], 1)

    def test_preference_feedback_requires_authentication_and_confirmation(self):
        payload = {
            "task_type": "coding", "preferred_strategy": "plan_first",
            "rejected_strategy": "direct_edit", "criterion": "accuracy",
            "confirm": True,
        }
        status, data = self.request("POST", "/v1/learning/preferences", payload)
        self.assertEqual(status, 401)
        self.learning.set_consent(
            self.user, local_learning=True, model_training=False, confirm=True,
        )
        invalid = dict(payload)
        invalid["extra"] = "not allowed"
        status, data = self.request(
            "POST", "/v1/learning/preferences", invalid, self.session.token,
        )
        self.assertEqual(status, 400)

    def test_preference_feedback_event_identity_is_replay_safe(self):
        self.learning.set_consent(
            self.user, local_learning=True, model_training=False, confirm=True,
        )
        payload = {
            "task_type": "coding", "preferred_strategy": "plan_first",
            "rejected_strategy": "direct_edit", "criterion": "accuracy",
            "confirm": True, "source_event_id": "task:42:feedback:v1",
        }
        for _ in range(2):
            status, data = self.request(
                "POST", "/v1/learning/preferences", payload, self.session.token,
            )
            self.assertEqual(status, 201)
            self.assertEqual(data, {"recorded": True})
        self.assertEqual(self.learning.preference_summary(self.user)["total_comparisons"], 1)

        conflicting = dict(payload, preferred_strategy="direct_edit",
                           rejected_strategy="plan_first")
        status, data = self.request(
            "POST", "/v1/learning/preferences", conflicting, self.session.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(
            self.learning.preference_summary(self.user)["total_comparisons"], 1,
        )

    def test_preference_feedback_rejects_malformed_event_identity(self):
        self.learning.set_consent(
            self.user, local_learning=True, model_training=False, confirm=True,
        )
        payload = {
            "task_type": "coding", "preferred_strategy": "plan_first",
            "rejected_strategy": "direct_edit", "criterion": "accuracy",
            "confirm": True, "source_event_id": "bad\nid",
        }
        status, data = self.request(
            "POST", "/v1/learning/preferences", payload, self.session.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(
            self.learning.preference_summary(self.user)["total_comparisons"], 0,
        )

    def test_strategy_recommendation_rejects_nested_path_segments(self):
        self.learning.set_consent(
            self.user, local_learning=True, model_training=False, confirm=True,
        )
        status, data = self.request(
            "GET", "/v1/learning/recommendations/coding/extra",
            token=self.session.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data, {"error": "invalid_task_type"})

    def test_preference_feedback_is_owner_scoped_and_consent_gated(self):
        payload = {
            "task_type": "coding", "preferred_strategy": "plan_first",
            "rejected_strategy": "direct_edit", "criterion": "accuracy",
            "confirm": True,
        }
        status, data = self.request(
            "POST", "/v1/learning/preferences", payload, self.session.token,
        )
        self.assertEqual(status, 403)
        self.learning.set_consent(
            self.user, local_learning=True, model_training=False, confirm=True,
        )
        status, data = self.request(
            "POST", "/v1/learning/preferences", payload, self.session.token,
        )
        self.assertEqual(status, 201)
        self.assertEqual(data, {"recorded": True})
        status, summary = self.request(
            "GET", "/v1/learning/preferences", token=self.session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(summary["total_comparisons"], 1)
        self.assertFalse(summary["trains_models"])
        self.assertNotIn("records", summary)


    def test_strategy_recommendation_endpoint_is_owner_scoped_and_advisory(self):
        self.learning.set_consent(
            self.user, local_learning=True, model_training=False, confirm=True,
        )
        for index, outcome in enumerate(("success", "success", "partial", "failure", "success")):
            self.learning.record_strategy_outcome(
                self.user, task_type="coding", strategy_id="plan_then_test",
                outcome=outcome, source_event_id=f"strategy-api:{index}",
            )
        status, data = self.request(
            "GET", "/v1/learning/strategy-recommendations/coding",
            token=self.session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["recommendation"]["strategy_id"], "plan_then_test")
        self.assertTrue(data["recommendation"]["recommendation_only"])
        self.assertFalse(data["recommendation"]["auto_applied"])
        self.assertFalse(data["recommendation"]["model_weights_changed"])
        status, data = self.request(
            "GET", "/v1/learning/strategy-recommendations/coding/extra",
            token=self.session.token,
        )
        self.assertEqual(status, 400)
    unittest.main()
