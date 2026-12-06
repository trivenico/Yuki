"""Durable SQLite token-bucket limiter shared by Yuki refresh workers.

This is an application-wide provider quota primitive. Callers must construct it
from trusted deployment configuration; provider limits are never model supplied.
"""
from __future__ import annotations

import math
import re
import sqlite3
import time
from dataclasses import dataclass
from typing import Callable, Mapping

from core.sqlite_file_security import prepare_private_sqlite_path

_PROVIDER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}$")


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    retry_after_seconds: float


class ProviderRateLimitLedger:
    """Coordinate provider-wide token buckets across processes and workspaces."""

    def __init__(
        self,
        database_path: str,
        *,
        policies: Mapping[str, tuple[int, float]],
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not callable(clock) or not isinstance(policies, Mapping) or not policies:
            raise TypeError("trusted provider policies and clock are required")
        normalized = {}
        for provider, policy in policies.items():
            if not isinstance(provider, str) or not _PROVIDER.fullmatch(provider):
                raise ValueError("invalid_provider_id")
            if not isinstance(policy, tuple) or len(policy) != 2:
                raise ValueError("provider policy must be (capacity, refill_per_second)")
            capacity, refill = policy
            if type(capacity) is not int or not 1 <= capacity <= 100000:
                raise ValueError("capacity must be from 1 to 100000")
            if isinstance(refill, bool) or not isinstance(refill, (int, float)):
                raise ValueError("invalid_refill_rate")
            refill = float(refill)
            if not math.isfinite(refill) or not 0 < refill <= 10000:
                raise ValueError("refill rate must be finite and positive")
            normalized[provider] = (capacity, refill)
        self.database_path = prepare_private_sqlite_path(database_path)
        self._policies = normalized
        self._clock = clock
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS provider_rate_limit_buckets (
                provider_id TEXT PRIMARY KEY,
                tokens REAL NOT NULL,
                updated_at REAL NOT NULL
            )""")

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10.0, isolation_level=None)
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def snapshot(self, provider_id: str) -> dict[str, float | int]:
        """Return a non-consuming provider-wide quota snapshot for trusted operators."""
        if not isinstance(provider_id, str) or provider_id not in self._policies:
            raise ValueError("provider has no configured rate-limit policy")
        capacity, refill = self._policies[provider_id]
        now = float(self._clock())
        if not math.isfinite(now) or now < 0:
            raise ValueError("invalid_clock")
        db = self._connect()
        try:
            row = db.execute(
                "SELECT tokens,updated_at FROM provider_rate_limit_buckets WHERE provider_id=?",
                (provider_id,),
            ).fetchone()
        finally:
            db.close()
        if row is None:
            tokens = float(capacity)
        else:
            previous_tokens, previous_time = row
            effective_now = max(now, previous_time)
            tokens = min(float(capacity), previous_tokens + (effective_now - previous_time) * refill)
        return {
            "capacity": capacity,
            "available_tokens": round(tokens, 6),
            "refill_per_second": refill,
            "retry_after_seconds": round(max(0.0, 1.0 - tokens) / refill, 6),
        }

    def acquire(self, provider_id: str) -> RateLimitDecision:
        if not isinstance(provider_id, str) or provider_id not in self._policies:
            raise ValueError("provider has no configured rate-limit policy")
        capacity, refill = self._policies[provider_id]
        now = float(self._clock())
        if not math.isfinite(now) or now < 0:
            raise ValueError("invalid_clock")
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT tokens,updated_at FROM provider_rate_limit_buckets WHERE provider_id=?",
                (provider_id,),
            ).fetchone()
            if row is None:
                tokens, updated_at = float(capacity), now
            else:
                previous_tokens, previous_time = row
                # A wall clock moving backwards must not mint quota.
                effective_now = max(now, previous_time)
                tokens = min(float(capacity), previous_tokens + (effective_now - previous_time) * refill)
                updated_at = effective_now
            if tokens >= 1.0:
                tokens -= 1.0
                decision = RateLimitDecision(True, 0.0)
            else:
                decision = RateLimitDecision(False, (1.0 - tokens) / refill)
            db.execute("""INSERT INTO provider_rate_limit_buckets(provider_id,tokens,updated_at)
                VALUES(?,?,?) ON CONFLICT(provider_id) DO UPDATE
                SET tokens=excluded.tokens,updated_at=excluded.updated_at""",
                (provider_id, tokens, updated_at))
            db.execute("COMMIT")
            return decision
        except Exception:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()
