import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.inference_metrics import AuthenticatedInferenceMetricsAPI
from evaluation.inference_metrics import InferenceMetricsStore

DIGEST = "b" * 64

class _App:
    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

class _Auth:
    def resolve_session(self, token):
        return SimpleNamespace(user_id="owner-a") if token == "valid" else None

class AuthenticatedInferenceMetricsAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = InferenceMetricsStore(Path(self.temp.name) / "metrics.sqlite3",
            authorize=lambda owner, action: owner == "owner-a" and action in {"inference_metrics:read", "inference_metrics:write"})
        self.store.record(actor_id="owner-a", task_id="task-a", model_id="model-a",
            model_digest=DIGEST, runtime_name="runtime", runtime_version="1",
            hardware_profile="cpu-8core", outcome="succeeded", generated_tokens=100,
            generation_duration_ms=2000)
        self.api = AuthenticatedInferenceMetricsAPI(_App(), _Auth(), self.store)

    def tearDown(self):
        self.temp.cleanup()

    def request(self, token="valid", digest=DIGEST, query=b""):
        sent = []
        async def receive(): return {"type": "http.request", "body": b"", "more_body": False}
        async def send(message): sent.append(message)
        scope = {"type": "http", "method": "GET", "path": "/v1/inference/metrics/" + digest,
                 "query_string": query,
                 "headers": [(b"authorization", ("Bearer " + token).encode())] if token else []}
        asyncio.run(self.api(scope, receive, send))
        return sent[0]["status"], json.loads(sent[1].get("body", b"{}"))

    def test_authenticated_owner_receives_aggregate_only(self):
        status, body = self.request()
        self.assertEqual(status, 200)
        self.assertEqual(body["metrics"]["sample_count"], 1)
        self.assertNotIn("records", body["metrics"])
        self.assertNotIn("owner_id", body["metrics"])
        self.assertIn("cancelled_count", body["metrics"])

    def test_missing_or_invalid_session_is_rejected(self):
        self.assertEqual(self.request(token="")[0], 401)
        self.assertEqual(self.request(token="invalid")[0], 401)

    def test_digest_and_query_are_bounded(self):
        self.assertEqual(self.request(digest="not-a-digest")[0], 404)
        self.assertEqual(self.request(query=b"limit=10001")[0], 400)
        self.assertEqual(self.request(query=b"limit")[0], 400)
        self.assertEqual(self.request(query=b"owner=owner-b")[0], 400)

    def test_other_owner_has_no_records(self):
        status, body = self.request(digest="c" * 64)
        self.assertEqual(status, 200)
        self.assertEqual(body["metrics"]["sample_count"], 0)

if __name__ == "__main__":
    unittest.main()
