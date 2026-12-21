"""Keyed, bounded SQLite sliding-window limits for sensitive HTTP mutations."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from core.sqlite_file_security import prepare_private_sqlite_path

_RULES = (
    (re.compile(r"^/v1/integrations/oauth/"), "oauth", 20, 60),
    (re.compile(r"^/v1/cloud-consent(?:/|$)"), "cloud-consent", 10, 300),
    (re.compile(r"^/v1/devices/pair$"), "device-pair", 10, 900),
    (re.compile(r"^/v1/devices/pairing-challenges$"), "device-challenge", 5, 900),
    (re.compile(r"^/v1/devices/[^/]+$"), "device-revoke", 20, 60),
    (re.compile(r"^/v1/inference/jobs$"), "inference-submit", 30, 60),
    (re.compile(r"^/v1/inference/jobs/[0-9a-f]{32}/cancel$"), "inference-cancel", 30, 60),
    (re.compile(r"^/v1/integrations/mcp(?:/|$)"), "mcp-management", 60, 60),
    (re.compile(r"^/v1/sandbox(?:/|$)"), "sandbox-submission", 20, 60),
    (re.compile(r"^/v1/income/opportunities(?:/|$)"), "income-opportunity", 30, 60),
    (re.compile(r"^/v1/evaluations/runs(?:/|$)"), "evaluation-run", 10, 300),
    (re.compile(r"^/v1/events(?:/|$)"), "event-inbox", 60, 60),
    (re.compile(r"^/v1/memory(?:/|$)"), "owner-memory", 30, 60),
    (re.compile(r"^/v1/learning(?:/|$)"), "owner-learning", 20, 60),
    (re.compile(r"^/v1/(?:agents|agent-manifests|agent-deployments|agent-activations)(?:/|$)"),
     "agent-management", 30, 60),
)
_MAX_WINDOW_SECONDS = 900


class SQLiteSlidingWindowLimiter:
    """Atomic per-identity windows with HMAC buckets and a hard cardinality cap."""

    def __init__(self, database_path: str, *, bucket_hasher: Callable[[str, str], str],
                 clock=time.time, max_events: int = 50_000):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path")
        if not callable(bucket_hasher) or not callable(clock):
            raise TypeError("bucket_hasher and clock must be callable")
        if type(max_events) is not int or not 100 <= max_events <= 1_000_000:
            raise ValueError("invalid_max_events")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.bucket_hasher = bucket_hasher
        self.clock = clock
        self.max_events = max_events
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS http_rate_limit_events(
                bucket_hash TEXT NOT NULL, occurred_at REAL NOT NULL)""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_http_rate_limit_bucket_time
                ON http_rate_limit_events(bucket_hash, occurred_at)""")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        try:
            db.execute("PRAGMA busy_timeout=5000")
            yield db
        finally:
            db.close()

    def consume(self, identity: str, policy: str, *, limit: int, window_seconds: int):
        if (not isinstance(identity, str) or not identity or len(identity) > 128
                or not isinstance(policy, str) or not re.fullmatch(r"[a-z0-9-]{1,64}", policy)
                or type(limit) is not int or not 1 <= limit <= 1000
                or type(window_seconds) is not int or not 1 <= window_seconds <= _MAX_WINDOW_SECONDS):
            raise ValueError("invalid_rate_limit_arguments")
        bucket = self.bucket_hasher(identity, policy)
        if not isinstance(bucket, str) or not re.fullmatch(r"[0-9a-f]{64}", bucket):
            raise ValueError("invalid_rate_limit_bucket")
        now = float(self.clock())
        cutoff = now - window_seconds
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM http_rate_limit_events WHERE bucket_hash=? AND occurred_at<=?",
                       (bucket, cutoff))
            count, oldest = db.execute(
                "SELECT COUNT(*), MIN(occurred_at) FROM http_rate_limit_events WHERE bucket_hash=?",
                (bucket,),
            ).fetchone()
            if count >= limit:
                retry_after = max(1, math.ceil(oldest + window_seconds - now))
                db.commit()
                return False, retry_after
            total = db.execute("SELECT COUNT(*) FROM http_rate_limit_events").fetchone()[0]
            if total >= self.max_events:
                db.execute("DELETE FROM http_rate_limit_events WHERE occurred_at<=?",
                           (now - _MAX_WINDOW_SECONDS,))
                total = db.execute("SELECT COUNT(*) FROM http_rate_limit_events").fetchone()[0]
                if total >= self.max_events:
                    db.commit()
                    return False, _MAX_WINDOW_SECONDS
            db.execute("INSERT INTO http_rate_limit_events(bucket_hash,occurred_at) VALUES(?,?)",
                       (bucket, now))
            db.commit()
        return True, 0


class SensitiveEndpointRateLimitMiddleware:
    """Protect sensitive mutations; login has a separate username+IP limiter."""

    def __init__(self, app, database_path: str, *,
                 bucket_hasher: Callable[[str, str], str], clock=time.time):
        if not callable(app):
            raise TypeError("app must be callable")
        self.app = app
        self.limiter = SQLiteSlidingWindowLimiter(
            database_path, bucket_hasher=bucket_hasher, clock=clock,
        )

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
            try:
                identity = ipaddress.ip_address(client[0]).compressed
            except ValueError:
                identity = "unknown-client"
        _, policy, limit, window = rule
        try:
            allowed, retry_after = await asyncio.to_thread(
                self.limiter.consume, identity, policy,
                limit=limit, window_seconds=window,
            )
        except Exception:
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
