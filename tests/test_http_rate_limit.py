import asyncio
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from core.auth import BuiltInAuthService
from core.http_rate_limit import SensitiveEndpointRateLimitMiddleware, SQLiteSlidingWindowLimiter


class FakeClock:
    def __init__(self, value=1000.0):
        self.value = value
    def __call__(self):
        return self.value


class SQLiteSlidingWindowLimiterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.database = str(Path(self.tmp.name) / "auth.sqlite")
        self.auth = BuiltInAuthService(self.database, password_iterations=100_000)
        self.clock = FakeClock()
        self.limiter = SQLiteSlidingWindowLimiter(
            self.database, bucket_hasher=self.auth.rate_limit_bucket_hash,
            clock=self.clock,
        )

    def test_window_is_atomic_and_expires(self):
        self.assertEqual(self.limiter.consume("203.0.113.8", "oauth", limit=2, window_seconds=60),
                         (True, 0))
        self.assertEqual(self.limiter.consume("203.0.113.8", "oauth", limit=2, window_seconds=60),
                         (True, 0))
        allowed, retry = self.limiter.consume("203.0.113.8", "oauth", limit=2, window_seconds=60)
        self.assertFalse(allowed)
        self.assertEqual(retry, 60)
        self.clock.value += 61
        self.assertEqual(self.limiter.consume("203.0.113.8", "oauth", limit=2, window_seconds=60),
                         (True, 0))

    def test_bucket_hash_is_keyed_and_raw_identity_is_not_persisted(self):
        first = self.auth.rate_limit_bucket_hash("203.0.113.8", "oauth")
        restarted = BuiltInAuthService(self.database, password_iterations=100_000)
        self.assertEqual(first, restarted.rate_limit_bucket_hash("203.0.113.8", "oauth"))
        self.limiter.consume("203.0.113.8", "oauth", limit=5, window_seconds=60)
        with closing(sqlite3.connect(self.database)) as db:
            values = [row[0] for row in db.execute("SELECT bucket_hash FROM http_rate_limit_events")]
        self.assertEqual(len(values), 1)
        self.assertNotIn("203.0.113.8", values[0])

    def test_global_cardinality_cap_fails_closed(self):
        limiter = SQLiteSlidingWindowLimiter(
            self.database, bucket_hasher=self.auth.rate_limit_bucket_hash,
            clock=self.clock, max_events=100,
        )
        for index in range(100):
            allowed, _ = limiter.consume(f"192.0.2.{index}", "oauth", limit=10, window_seconds=60)
            self.assertTrue(allowed)
        allowed, retry = limiter.consume("198.51.100.1", "oauth", limit=10, window_seconds=60)
        self.assertFalse(allowed)
        self.assertEqual(retry, 900)


class SensitiveEndpointRateLimitMiddlewareTests(unittest.TestCase):
    def test_sensitive_mutations_are_limited_and_login_uses_its_own_limiter(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "auth.sqlite")
            auth = BuiltInAuthService(database, password_iterations=100_000)
            calls = []
            async def app(scope, receive, send):
                calls.append(scope["path"])
                await send({"type": "http.response.start", "status": 204, "headers": []})
                await send({"type": "http.response.body", "body": b""})
            middleware = SensitiveEndpointRateLimitMiddleware(
                app, database, bucket_hasher=auth.rate_limit_bucket_hash,
            )
            async def request(path, method="POST"):
                sent = []
                async def receive():
                    return {"type": "http.request", "body": b"", "more_body": False}
                async def send(message):
                    sent.append(message)
                await middleware({
                    "type": "http", "method": method, "path": path,
                    "client": ("203.0.113.44", 5000), "headers": [],
                }, receive, send)
                return sent[0]["status"], sent[0].get("headers", [])
            async def run():
                for _ in range(20):
                    self.assertEqual((await request("/v1/integrations/oauth/connect"))[0], 204)
                status, headers = await request("/v1/integrations/oauth/connect")
                self.assertEqual(status, 429)
                retry_after = next(
                    int(value) for name, value in headers if name == b"retry-after"
                )
                # The sliding window expires from the oldest event; time spent
                # running the test legitimately reduces this value below 60.
                self.assertGreaterEqual(retry_after, 1)
                self.assertLessEqual(retry_after, 60)
                self.assertEqual((await request("/v1/auth/login"))[0], 204)
                self.assertEqual(calls.count("/v1/integrations/oauth/connect"), 20)
                self.assertEqual(calls.count("/v1/auth/login"), 1)
            asyncio.run(run())


    def test_high_cost_mutation_surfaces_have_explicit_policies(self):
        from core.http_rate_limit import _RULES

        paths = {
            "/v1/cloud-consent/approvals": "cloud-consent",
            "/v1/cloud-consent/grants": "cloud-consent",
            "/v1/cloud-consent/grants/revoke": "cloud-consent",
            "/v1/sandbox/goals": "sandbox-submission",
            "/v1/sandbox/approvals": "sandbox-submission",
            "/v1/sandbox/goals/123e4567-e89b-12d3-a456-426614174000/tasks": "sandbox-submission",
            "/v1/income/opportunities": "income-opportunity",
            "/v1/income/opportunities/0123456789abcdef0123456789abcdef/status": "income-opportunity",
            "/v1/evaluations/runs": "evaluation-run",
            "/v1/events": "event-inbox",
            "/v1/memory": "owner-memory",
            "/v1/memory/consent": "owner-memory",
            "/v1/memory/0123456789abcdef": "owner-memory",
            "/v1/learning/consent": "owner-learning",
            "/v1/learning/summary": "owner-learning",
            "/v1/agents/example/enabled": "agent-management",
            "/v1/agent-manifests/pending": "agent-management",
            "/v1/agent-deployments/example": "agent-management",
            "/v1/agent-activations/example/rollback": "agent-management",
        }
        for path, expected_policy in paths.items():
            with self.subTest(path=path):
                match = next((rule for rule in _RULES if rule[0].match(path)), None)
                self.assertIsNotNone(match)
                self.assertEqual(match[1], expected_policy)

    def test_limiter_storage_failure_fails_closed(self):
        async def app(scope, receive, send):
            self.fail("protected request must not reach the app")
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "auth.sqlite")
            auth = BuiltInAuthService(database, password_iterations=100_000)
            middleware = SensitiveEndpointRateLimitMiddleware(
                app, database, bucket_hasher=auth.rate_limit_bucket_hash,
            )
            middleware.limiter.consume = lambda *args, **kwargs: (_ for _ in ()).throw(OSError("db unavailable"))
            sent = []
            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}
            async def send(message):
                sent.append(message)
            asyncio.run(middleware({
                "type": "http", "method": "POST", "path": "/v1/devices/pair",
                "client": ("203.0.113.44", 5000), "headers": [],
            }, receive, send))
            self.assertEqual(sent[0]["status"], 503)
            self.assertIn(b"rate_limit_unavailable", sent[1]["body"])


if __name__ == "__main__":
    unittest.main()
