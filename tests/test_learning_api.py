import json
import tempfile
import unittest
from pathlib import Path

from api.learning import AuthenticatedLearningAPI
from core.auth import BuiltInAuthService
from learning.service import OwnerLearningService


class _Downstream:
    def __init__(self):
        self.calls = 0

    async def __call__(self, scope, receive, send):
        self.calls += 1
        body = b'{"downstream":true}'
        await send({"type": "http.response.start", "status": 200, "headers": [
            (b"content-type", b"application/json"),
        ]})
        await send({"type": "http.response.body", "body": body})


class AuthenticatedLearningAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite3"))
        self.auth.create_account("owner-one", "a-long-test-password-123")
        self.auth.create_account("owner-two", "another-long-test-password-456")
        self.one = self.auth.authenticate("owner-one", "a-long-test-password-123")
        self.two = self.auth.authenticate("owner-two", "another-long-test-password-456")
        self.learning = OwnerLearningService(root / "learning")
        self.downstream = _Downstream()
        self.app = AuthenticatedLearningAPI(self.downstream, self.auth, self.learning)

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def request(self, path, method="GET", payload=None, token=None, extra_headers=None):
        body = json.dumps(payload or {}).encode("utf-8")
        events = [{"type": "http.request", "body": body, "more_body": False}]
        sent = []

        async def receive():
            return events.pop(0) if events else {"type": "http.disconnect"}

        async def send(event):
            sent.append(event)

        headers = []
        if token is not None:
            headers.append((b"authorization", f"Bearer {token}".encode("ascii")))
        if extra_headers:
            headers.extend(extra_headers)
        await self.app({
            "type": "http", "method": method, "path": path,
            "headers": headers, "query_string": b"",
        }, receive, send)
        start = next(event for event in sent if event["type"] == "http.response.start")
        response_body = next(event for event in reversed(sent)
                             if event["type"] == "http.response.body")["body"]
        return start["status"], json.loads(response_body)

    async def test_learning_routes_require_authentication_and_other_routes_pass_through(self):
        status, body = await self.request("/v1/learning/consent")
        self.assertEqual((status, body["error"]), (401, "authentication_required"))
        status, body = await self.request("/v1/learning", method="DELETE")
        self.assertEqual((status, body["error"]), (401, "authentication_required"))
        status, body = await self.request("/v1/conversations", token=self.one.token)
        self.assertEqual(status, 200)
        self.assertTrue(body["downstream"])
        self.assertEqual(self.downstream.calls, 1)

    async def test_duplicate_or_ambiguous_authorization_headers_are_rejected(self):
        token = self.one.token.encode("ascii")
        for headers in (
            [(b"authorization", b"Bearer " + token),
             (b"Authorization", b"Bearer " + token)],
            [(b"authorization", b"Bearer " + token + b" ")],
            [(b"authorization", b"Bearer  " + token)],
            [(b"authorization", b"Bearer\t" + token)],
        ):
            with self.subTest(headers=headers):
                status, body = await self.request(
                    "/v1/learning/consent", extra_headers=headers,
                )
                self.assertEqual((status, body["error"]), (401, "authentication_required"))

    async def test_feedback_is_opt_in_and_owner_scoped(self):
        status, body = await self.request(
            "/v1/learning/consent", token=self.one.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["consent"], {
            "local_learning": False, "model_training": False, "consent_epoch": 0,
        })
        status, body = await self.request(
            "/v1/learning/feedback", method="POST",
            payload={"task_type": "coding", "rating": 5, "corrected": False, "consent_epoch": 0,
                     "source_event_id": "opt-in-denied-feedback"},
            token=self.one.token,
        )
        self.assertEqual((status, body["error"]), (403, "local_learning_consent_required"))

        status, body = await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        self.assertEqual(status, 200)
        status, body = await self.request(
            "/v1/learning/feedback", method="POST",
            payload={"task_type": "coding", "rating": 5, "corrected": False,
                     "consent_epoch": body["consent"]["consent_epoch"],
                     "source_event_id": "opt-in-success-feedback"},
            token=self.one.token,
        )
        self.assertEqual(status, 201)
        self.assertEqual(body["outcome"], "success")
        self.assertEqual(self.learning.summary(self.one.user)["total"], 1)
        self.assertEqual(self.learning.summary(self.two.user)["total"], 0)

    async def test_pairwise_preference_requires_explicit_confirmation_and_consent(self):
        payload = {
            "task_type": "research", "preferred_strategy": "cite_sources",
            "rejected_strategy": "freeform", "criterion": "accuracy", "confirm": True,
        }
        status, body = await self.request(
            "/v1/learning/preferences", method="POST",
            payload=payload, token=self.one.token,
        )
        self.assertEqual((status, body["error"]), (403, "local_learning_consent_required"))
        await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        status, body = await self.request(
            "/v1/learning/preferences", method="POST",
            payload=payload, token=self.one.token,
        )
        self.assertEqual((status, body["recorded"]), (201, True))
        status, body = await self.request(
            "/v1/learning/preferences", token=self.one.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["total_comparisons"], 1)

    async def test_revoking_consent_erases_owner_learning_signals(self):
        _status, consent_body = await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        await self.request(
            "/v1/learning/feedback", method="POST",
            payload={"task_type": "writing", "rating": 4, "corrected": False,
                     "consent_epoch": consent_body["consent"]["consent_epoch"],
                     "source_event_id": "revocation-test-feedback"},
            token=self.one.token,
        )
        self.assertEqual(self.learning.summary(self.one.user)["total"], 1)
        status, body = await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": False, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.learning.summary(self.one.user)["total"], 0)
        self.assertEqual(body["consent"]["local_learning"], False)

    async def test_preference_route_rejects_malformed_source_event_identity(self):
        await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        status, body = await self.request(
            "/v1/learning/preferences", method="POST",
            payload={
                "task_type": "research", "preferred_strategy": "cite_sources",
                "rejected_strategy": "freeform", "criterion": "accuracy",
                "confirm": True, "source_event_id": "bad\\nid",
            }, token=self.one.token,
        )
        self.assertEqual((status, body), (
            400, {"error": "invalid_explicit_preference_feedback"},
        ))
        self.assertEqual(
            self.learning.preference_summary(self.one.user)["total_comparisons"], 0,
        )

    async def test_preference_route_rejects_non_string_identifiers(self):
        await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        status, body = await self.request(
            "/v1/learning/preferences", method="POST",
            payload={
                "task_type": [], "preferred_strategy": "one", "rejected_strategy": "two",
                "criterion": "accuracy", "confirm": True,
            }, token=self.one.token,
        )
        self.assertEqual((status, body["error"]), (400, "invalid_explicit_preference_feedback"))

    async def test_feedback_source_event_replay_is_idempotent(self):
        await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        consent_status, consent_body = await self.request(
            "/v1/learning/consent", token=self.one.token,
        )
        self.assertEqual(consent_status, 200)
        payload = {
            "task_type": "coding", "rating": 4, "corrected": False,
            "consent_epoch": consent_body["consent"]["consent_epoch"],
            "source_event_id": "task-123-feedback-1",
        }
        first = await self.request(
            "/v1/learning/feedback", method="POST", payload=payload, token=self.one.token,
        )
        replay = await self.request(
            "/v1/learning/feedback", method="POST", payload=payload, token=self.one.token,
        )
        self.assertEqual(first[0], 201)
        self.assertEqual(replay[0], 201)
        self.assertEqual(self.learning.summary(self.one.user)["total"], 1)

    async def test_feedback_from_previous_consent_epoch_is_rejected_after_reenable(self):
        _status, enabled = await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        stale_epoch = enabled["consent"]["consent_epoch"]
        await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": False, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        _status, reenabled = await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        current_epoch = reenabled["consent"]["consent_epoch"]
        self.assertGreater(current_epoch, stale_epoch)
        status, body = await self.request(
            "/v1/learning/feedback", method="POST",
            payload={
                "task_type": "writing", "rating": 5, "corrected": False,
                "consent_epoch": stale_epoch, "source_event_id": "old-feedback-event",
            }, token=self.one.token,
        )
        self.assertEqual((status, body), (409, {"error": "stale_learning_consent_epoch"}))
        self.assertEqual(self.learning.summary(self.one.user)["total"], 0)
        status, body = await self.request(
            "/v1/learning/feedback", method="POST",
            payload={
                "task_type": "writing", "rating": 5, "corrected": False,
                "consent_epoch": current_epoch, "source_event_id": "current-feedback-event",
            }, token=self.one.token,
        )
        self.assertEqual(status, 201)
        self.assertEqual(self.learning.summary(self.one.user)["total"], 1)

    async def test_feedback_requires_stable_source_event_id(self):
        await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        consent = await self.request("/v1/learning/consent", token=self.one.token)
        status, body = await self.request(
            "/v1/learning/feedback", method="POST",
            payload={
                "task_type": "writing", "rating": 5, "corrected": False,
                "consent_epoch": consent[1]["consent"]["consent_epoch"],
            },
            token=self.one.token,
        )
        self.assertEqual((status, body), (400, {"error": "invalid_structured_feedback"}))
        self.assertEqual(self.learning.summary(self.one.user)["total"], 0)

    async def test_feedback_requires_observed_consent_epoch(self):
        await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        status, body = await self.request(
            "/v1/learning/feedback", method="POST",
            payload={"task_type": "writing", "rating": 5, "corrected": False,
                     "source_event_id": "missing-epoch-feedback"},
            token=self.one.token,
        )
        self.assertEqual((status, body), (400, {"error": "invalid_structured_feedback"}))
        self.assertEqual(self.learning.summary(self.one.user)["total"], 0)

    async def test_malformed_types_are_rejected_without_server_error(self):
        status, body = await self.request(
            "/v1/learning/feedback", method="POST",
            payload={"task_type": [], "rating": 4, "corrected": False,
                     "consent_epoch": 0, "source_event_id": "malformed-feedback"},
            token=self.one.token,
        )
        self.assertEqual((status, body["error"]), (400, "invalid_structured_feedback"))


    async def test_preference_source_event_replay_is_idempotent_and_conflicts_are_rejected(self):
        await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        payload = {
            "task_type": "coding",
            "preferred_strategy": "plan_first",
            "rejected_strategy": "direct_edit",
            "criterion": "accuracy",
            "confirm": True,
            "source_event_id": "task:42:preference:v1",
        }
        for _ in range(2):
            status, body = await self.request(
                "/v1/learning/preferences", method="POST",
                payload=payload, token=self.one.token,
            )
            self.assertEqual((status, body), (201, {"recorded": True}))

        conflicting = dict(
            payload,
            preferred_strategy="direct_edit",
            rejected_strategy="plan_first",
        )
        status, body = await self.request(
            "/v1/learning/preferences", method="POST",
            payload=conflicting, token=self.one.token,
        )
        self.assertEqual((status, body), (409, {"error": "preference_event_conflict"}))
        self.assertEqual(
            self.learning.preference_summary(self.one.user)["total_comparisons"], 1,
        )

    async def test_preference_recommendation_rejects_nested_path_segments(self):
        status, body = await self.request(
            "/v1/learning/recommendations/coding/extra", token=self.one.token,
        )
        self.assertEqual((status, body), (400, {"error": "invalid_task_type"}))


    async def test_proposal_generation_listing_and_dismissal_are_authenticated_and_consent_gated(self):
        status, body = await self.request(
            "/v1/learning/proposals", token=self.one.token,
        )
        self.assertEqual((status, body), (200, {"proposals": []}))

        status, body = await self.request(
            "/v1/learning/proposals/generate", method="POST",
            payload={}, token=self.one.token,
        )
        self.assertEqual((status, body), (
            403, {"error": "local_learning_consent_required"},
        ))

        await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        for index in range(5):
            self.learning.record_task_outcome(
                self.one.user, "failure", source_event_id=f"proposal-api-{index}",
            )

        status, body = await self.request(
            "/v1/learning/proposals/generate", method="POST",
            payload={}, token=self.one.token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["recommendation_only"])
        self.assertFalse(body["auto_applied"])
        self.assertEqual(len(body["proposals"]), 1)
        proposal_id = body["proposals"][0]["proposal_id"]

        status, body = await self.request(
            "/v1/learning/proposals", token=self.one.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(body["proposals"]), 1)

        status, body = await self.request(
            f"/v1/learning/proposals/{proposal_id}/dismiss",
            method="POST", payload={"confirm": True}, token=self.one.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["proposal"]["status"], "dismissed")
        self.assertFalse(body["auto_applied"])

    async def test_proposals_are_isolated_between_authenticated_owners(self):
        await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        for index in range(5):
            self.learning.record_task_outcome(
                self.one.user, "failure", source_event_id=f"owner-isolation-{index}",
            )
        status, body = await self.request(
            "/v1/learning/proposals/generate", method="POST",
            payload={}, token=self.one.token,
        )
        self.assertEqual(status, 200)
        proposal_id = body["proposals"][0]["proposal_id"]

        status, body = await self.request(
            "/v1/learning/proposals", token=self.two.token,
        )
        self.assertEqual((status, body), (200, {"proposals": []}))

        await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.two.token,
        )
        status, body = await self.request(
            f"/v1/learning/proposals/{proposal_id}/dismiss",
            method="POST", payload={"confirm": True}, token=self.two.token,
        )
        self.assertEqual((status, body), (404, {"error": "proposal_not_found"}))

    async def test_authenticated_learning_erasure_requires_confirmation_and_is_owner_scoped(self):
        await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": True, "confirm": True},
            token=self.one.token,
        )
        for index in range(3):
            self.learning.record_task_outcome(
                self.one.user, "success", source_event_id=f"erase-owner-one-{index}",
            )
        await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.two.token,
        )
        self.learning.record_task_outcome(
            self.two.user, "success", source_event_id="erase-owner-two",
        )
        status, body = await self.request(
            "/v1/learning", method="DELETE", payload={}, token=self.one.token,
        )
        self.assertEqual((status, body["error"]), (
            400, "explicit_learning_erasure_confirmation_required",
        ))
        status, body = await self.request(
            "/v1/learning", method="DELETE",
            payload={"confirm": True, "owner_id": "owner-two"}, token=self.one.token,
        )
        self.assertEqual((status, body["error"]), (
            400, "explicit_learning_erasure_confirmation_required",
        ))
        status, body = await self.request(
            "/v1/learning", method="DELETE",
            payload={"confirm": True}, token=self.one.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body, {
            "erased": True, "scope": "owner_learning_signals", "account_erasure": False,
        })
        self.assertEqual(self.learning.summary(self.one.user)["total"], 0)
        self.assertEqual(self.learning.preference_summary(self.one.user)["total_comparisons"], 0)
        self.assertEqual(self.learning.get_consent(self.one.user), {
            "local_learning": False, "model_training": False,
        })
        self.assertEqual(self.learning.summary(self.two.user)["total"], 1)

    async def test_proposal_dismissal_requires_explicit_confirmation(self):
        await self.request(
            "/v1/learning/consent", method="PUT",
            payload={"local_learning": True, "model_training": False, "confirm": True},
            token=self.one.token,
        )
        for index in range(5):
            self.learning.record_task_outcome(
                self.one.user, "failure", source_event_id=f"dismiss-confirm-{index}",
            )
        status, body = await self.request(
            "/v1/learning/proposals/generate", method="POST",
            payload={}, token=self.one.token,
        )
        proposal_id = body["proposals"][0]["proposal_id"]
        status, body = await self.request(
            f"/v1/learning/proposals/{proposal_id}/dismiss",
            method="POST", payload={}, token=self.one.token,
        )
        self.assertEqual((status, body), (
            400, {"error": "explicit_dismissal_confirmation_required"},
        ))


if __name__ == "__main__":
    unittest.main()
