"""Shared SQLite-backed ASGI rate limiting for sensitive public endpoints.

Client identity is taken only from the ASGI server's trusted scope['client'];
forwarding headers are intentionally ignored unless a trusted proxy has already
normalized the ASGI scope. Raw client addresses are never persisted.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from core.sqlite_file_security import prepare_private_sqlite_path


_RULES = (
    (re.compile(r"^/v1/auth/login$"), "auth-login", 10, 900),
    (re.compile(r"^/v1/integrations/oauth/"), "oauth", 20, 60),
    (re.compile(r"^/v1/devices/pair$"), "device-pair", 10, 900),
    (re.compile(r"^/v1/devices/pairing-challenges$"), "device-challenge", 5, 900),
    (re.compile(r"^/v1/devices/[^/]+$"), "device-revoke", 20, 60),
    (re.compile(r"^/v1/inference/jobs$"), "inference-submit", 30, 60),
    (re.compile(r"^/v1/inference/jobs/[0-9a-f]{32}/cancel$"), "inference-cancel", 30, 60),
    (re.compile(r"^/v1/integrations/mcp(?:/|$)"), "mcp-management", 60, 60),
)


class SQLiteSlidingWindowLimiter:
    """Atomic sliding-window counters shared by processes using one SQLite DB."""

    def __init__(self, database_path: str, *, clock=time.time):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path")
        if not callable(clock):
            raise TypeError("clock must be callable")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.clock = clock
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS http_rate_limit_events (
                    bucket_hash TEXT NOT NULL,
                    occurred_at REAL NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_http_rate_limit_bucket_time
                ON http_rate_limit_events(bucket_hash, occurred_at)
            """)
            db.commit()

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        try:
            db.execute("PRAGMA busy_timeout=5000")
            yield db
        finally:
            db.close()

    @staticmethod
    def _bucket(identity: str, policy: str) -> str:
        # Persist only a one-way digest; never store IP addresses or tokens.
        return hashlib.sha256(
            b"yuki-http-rate-limit-v1\0" + policy.encode("ascii") + b"\0" + identity.encode("utf-8")
        ).hexdigest()

    def consume(self, identity: str, policy: str, *, limit: int, window_seconds: int):
        if (not isinstance(identity, str) or not identity or len(identity) > 256
                or not isinstance(policy, str) or not re.fullmatch(r"[a-z0-9-]{1,64}", policy)
                or type(limit) is not int or limit < 1
                or type(window_seconds) is not int or window_seconds < 1):
            raise ValueError("invalid_rate_limit_arguments")
        now = float(self.clock())
        bucket = self._bucket(identity, policy)
        cutoff = now - window_seconds
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "DELETE FROM http_rate_limit_events WHERE bucket_hash=? AND occurred_at<=?",
                (bucket, cutoff),
            )
            row = db.execute(
                "SELECT COUNT(*), MIN(occurred_at) FROM http_rate_limit_events WHERE bucket_hash=?",
                (bucket,),
            ).fetchone()
            count, oldest = row
            if count >= limit:
                retry_after = max(1, math.ceil(oldest + window_seconds - now))
                db.commit()
                return False, retry_after
            db.execute(
                "INSERT INTO http_rate_limit_events(bucket_hash,occurred_at) VALUES(?,?)",
                (bucket, now),
            )
            # Opportunistic bounded cleanup; never hold a process-local counter.
            if int(now) % 97 == 0:
                db.execute(
                    "DELETE FROM http_rate_limit_events WHERE occurred_at<=?",
                    (now - 86400,),
                )
            db.commit()
        return True, 0


class SensitiveEndpointRateLimitMiddleware:
    """Apply per-client limits to login, OAuth, device, inference and MCP writes."""

    def __init__(self, app, database_path: str, *, clock=time.time):
        if not callable(app):
            raise TypeError("app must be callable")
        self.app = app
        self.limiter = SQLiteSlidingWindowLimiter(database_path, clock=clock)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method", "GET").upper() not in {
            "POST", "PUT", "PATCH", "DELETE",
        }:
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        rule = next((item for item in _RULES if item[0].match(path)), None)
        if rule is None:
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        identity = "unknown-client"
        if isinstance(client, (tuple, list)) and client and isinstance(client[0], str):
            candidate = client[0].strip()
            if candidate and len(candidate) <= 128:
                identity = candidate
        _, policy, limit, window = rule
        try:
            allowed, retry_after = await asyncio.to_thread(
                self.limiter.consume, identity, policy,
                limit=limit, window_seconds=window,
            )
        except Exception:
            # Fail closed for the protected endpoints if the shared limiter is unavailable.
            return await self._respond(send, 503, {"error": "rate_limit_unavailable"})
        if not allowed:
            return await self._respond(
                send, 429, {"error": "rate_limited"},
                extra=[(b"retry-after", str(retry_after).encode("ascii"))],
            )
        await self.app(scope, receive, send)

    @staticmethod
    async def _respond(send, status, payload, *, extra=()):
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
            *extra,
        ]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
