import tempfile
from concurrent.futures import ThreadPoolExecutor
import unittest
from pathlib import Path

from core.http_rate_limit import SensitiveEndpointRateLimitMiddleware, SQLiteSlidingWindowLimiter


class SQLiteSlidingWindowLimiterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "auth.sqlite3")
        self.now = [1000.0]
        self.limiter = SQLiteSlidingWindowLimiter(self.path, clock=lambda: self.now[0])

    def test_limit_is_atomic_persistent_and_expires(self):
        for _ in range(2):
            self.assertEqual(
                self.limiter.consume("203.0.113.10", "auth-login", limit=2, window_seconds=60),
                (True, 0),
            )
        allowed, retry = SQLiteSlidingWindowLimiter(
            self.path, clock=lambda: self.now[0]
        ).consume("203.0.113.10", "auth-login", limit=2, window_seconds=60)
        self.assertFalse(allowed)
        self.assertEqual(retry, 60)
        self.now[0] += 61
        self.assertEqual(
            self.limiter.consume("203.0.113.10", "auth-login", limit=2, window_seconds=60),
            (True, 0),
        )

    def test_concurrent_requests_cannot_exceed_window_limit(self):
        def consume(_):
            return self.limiter.consume(
                "198.51.100.20", "oauth", limit=5, window_seconds=60
            )[0]
        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(consume, range(24)))
        self.assertEqual(sum(results), 5)

    def test_clients_and_policy_buckets_are_isolated(self):
        self.assertEqual(self.limiter.consume("192.0.2.1", "auth-login", limit=1, window_seconds=60), (True, 0))
        self.assertEqual(self.limiter.consume("192.0.2.2", "auth-login", limit=1, window_seconds=60), (True, 0))
        self.assertEqual(self.limiter.consume("192.0.2.1", "oauth", limit=1, window_seconds=60), (True, 0))

    def test_middleware_returns_429_and_retry_after(self):
        calls = []

        async def app(scope, receive, send):
            calls.append(scope["path"])
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        middleware = SensitiveEndpointRateLimitMiddleware(
            app, self.path, clock=lambda: self.now[0]
        )
        async def request():
            sent = []
            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}
            async def send(message):
                sent.append(message)
            await middleware({
                "type": "http", "method": "POST", "path": "/v1/auth/login",
                "headers": [(b"x-forwarded-for", b"198.51.100.99")],
                "client": ("203.0.113.7", 4000),
            }, receive, send)
            return sent

        async def run():
            for _ in range(10):
                self.assertEqual((await request())[0]["status"], 204)
            blocked = await request()
            self.assertEqual(blocked[0]["status"], 429)
            headers = dict(blocked[0]["headers"])
            self.assertEqual(headers[b"retry-after"], b"900")
        import asyncio
        asyncio.run(run())
        self.assertEqual(len(calls), 10)

    def test_mcp_policy_mutations_are_rate_limited_for_put_and_delete(self):
        calls = []
        async def app(scope, receive, send):
            calls.append(scope["method"])
        middleware = SensitiveEndpointRateLimitMiddleware(
            app, self.path, clock=lambda: self.now[0]
        )
        async def request(method):
            sent = []
            async def send(message):
                sent.append(message)
            await middleware({
                "type": "http", "method": method,
                "path": "/v1/integrations/mcp/provider/account/policies/tool",
                "headers": [], "client": ("203.0.113.33", 1234),
            }, None, send)
            return sent
        import asyncio
        async def run():
            for _ in range(60):
                await request("PUT")
            blocked = await request("DELETE")
            self.assertEqual(blocked[0]["status"], 429)
        asyncio.run(run())
        self.assertEqual(calls, ["PUT"] * 60)

    def test_non_sensitive_routes_are_not_limited(self):
        calls = []
        async def app(scope, receive, send):
            calls.append(scope["path"])
        middleware = SensitiveEndpointRateLimitMiddleware(app, self.path)
        import asyncio
        asyncio.run(middleware(
            {"type": "http", "method": "POST", "path": "/v1/conversations",
             "headers": [], "client": ("203.0.113.1", 1)},
            lambda: None, lambda message: None,
        ))
        self.assertEqual(calls, ["/v1/conversations"])


if __name__ == "__main__":
    unittest.main()
