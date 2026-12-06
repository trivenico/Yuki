"""Workspace-scoped lifecycle registry for verified webhook destinations.

Endpoint URLs and secret references are supplied only by authorized workspace
administrators and are never copied into the notification outbox. Secret values
remain in the host secret store. A trusted verifier must perform an HTTPS
challenge using the same SSRF-safe transport policy as delivery.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import re
import secrets
import sqlite3
import time
from typing import Any, Callable
from urllib.parse import urlsplit

from core.sqlite_file_security import prepare_private_sqlite_path

_WORKSPACE = re.compile(r"^ws-[A-Za-z0-9_-]{20,80}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_HOST = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class WebhookDestinationDenied(PermissionError):
    pass


class WebhookDestinationVerificationError(RuntimeError):
    pass


@dataclass(frozen=True)
class WebhookDestination:
    workspace_id: str
    destination_id: str
    host: str
    status: str
    created_at: int
    updated_at: int


@dataclass(frozen=True)
class WebhookDestinationAuditEvent:
    event_id: str
    actor_id: str
    workspace_id: str
    destination_id: str
    action: str
    created_at: int


class SQLiteWebhookDestinationRegistry:
    """Manage verified endpoint metadata; never persist secret material."""

    def __init__(
        self, database_path: str, *, authorize: Callable[[Any, str, str], bool],
        verify_endpoint: Callable[[str, str, str], bool],
        allowed_hosts: set[str] | frozenset[str],
        clock: Callable[[], float] = time.time,
    ):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be non-empty")
        if not callable(authorize) or not callable(verify_endpoint) or not callable(clock):
            raise TypeError("trusted authorization, verifier and clock callbacks are required")
        if not isinstance(allowed_hosts, (set, frozenset)) or not allowed_hosts:
            raise ValueError("explicit webhook hostname allowlist is required")
        hosts = set()
        for host in allowed_hosts:
            if not isinstance(host, str) or host != host.lower() or not _HOST.fullmatch(host):
                raise ValueError("invalid webhook hostname allowlist")
            hosts.add(host)
        self.database_path = prepare_private_sqlite_path(database_path)
        self._authorize = authorize
        self._verify = verify_endpoint
        self._hosts = frozenset(hosts)
        self._clock = clock
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS webhook_destinations (
                workspace_id TEXT NOT NULL, destination_id TEXT NOT NULL,
                host TEXT NOT NULL, endpoint_url TEXT NOT NULL,
                secret_ref TEXT NOT NULL, status TEXT NOT NULL,
                created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
                PRIMARY KEY(workspace_id,destination_id)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS webhook_destination_audit (
                event_id TEXT PRIMARY KEY, actor_id TEXT NOT NULL,
                workspace_id TEXT NOT NULL, destination_id TEXT NOT NULL,
                action TEXT NOT NULL, created_at INTEGER NOT NULL
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_webhook_destination_audit
                ON webhook_destination_audit(workspace_id,created_at,event_id)""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS webhook_destination_audit_no_update
                BEFORE UPDATE ON webhook_destination_audit
                BEGIN SELECT RAISE(ABORT, 'webhook destination audit is immutable'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS webhook_destination_audit_no_delete
                BEFORE DELETE ON webhook_destination_audit
                BEGIN SELECT RAISE(ABORT, 'webhook destination audit is immutable'); END""")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _validate_identity(value, pattern, label):
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise ValueError("invalid_" + label)
        return value

    def authorize_action(self, actor, action: str, workspace_id: str) -> bool:
        """Expose the registry's fail-closed policy check to its API boundary."""
        try:
            self._require(actor, action, workspace_id)
            return True
        except (PermissionError, ValueError):
            return False

    def _require(self, actor, action, workspace_id):
        self._validate_identity(workspace_id, _WORKSPACE, "workspace_id")
        try:
            allowed = self._authorize(actor, action, workspace_id) is True
        except Exception:
            allowed = False
        if not allowed:
            raise WebhookDestinationDenied("webhook destination action denied")

    @classmethod
    def _actor_id(cls, actor):
        return cls._validate_identity(getattr(actor, "user_id", None), _ID, "actor_id")

    def _target(self, endpoint_url):
        if not isinstance(endpoint_url, str) or len(endpoint_url) > 4096:
            raise ValueError("invalid_webhook_endpoint")
        parsed = urlsplit(endpoint_url)
        if (parsed.scheme != "https" or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or parsed.port not in (None, 443)):
            raise ValueError("webhook_endpoint_must_be_https")
        host = parsed.hostname.lower()
        if host not in self._hosts:
            raise ValueError("webhook_host_not_allowlisted")
        if not parsed.path.startswith("/") or len(parsed.path) > 2048:
            raise ValueError("invalid_webhook_path")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in parsed.path):
            raise ValueError("invalid_webhook_path")
        return host

    def _audit(self, db, actor_id, workspace_id, destination_id, action, now):
        db.execute("INSERT INTO webhook_destination_audit VALUES(?,?,?,?,?,?)", (
            secrets.token_hex(16), actor_id, workspace_id, destination_id, action, now,
        ))

    def register(self, *, actor, workspace_id: str, destination_id: str,
                 endpoint_url: str, secret_ref: str) -> WebhookDestination:
        self._require(actor, "integrations:manage", workspace_id)
        actor_id = self._actor_id(actor)
        destination_id = self._validate_identity(destination_id, _ID, "destination_id")
        secret_ref = self._validate_identity(secret_ref, _ID, "secret_ref")
        host = self._target(endpoint_url)
        challenge = secrets.token_urlsafe(32)
        try:
            verified = self._verify(endpoint_url, challenge, secret_ref) is True
        except Exception:
            verified = False
        if not verified:
            raise WebhookDestinationVerificationError("webhook endpoint verification failed")
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""SELECT status FROM webhook_destinations
                WHERE workspace_id=? AND destination_id=?""",
                (workspace_id, destination_id)).fetchone()
            if existing is not None:
                db.execute("ROLLBACK")
                raise ValueError("destination_id_already_exists")
            db.execute("""INSERT INTO webhook_destinations VALUES(?,?,?,?,?,?,?,?)""", (
                workspace_id, destination_id, host, endpoint_url, secret_ref,
                "active", now, now,
            ))
            self._audit(db, actor_id, workspace_id, destination_id, "destination.verified", now)
            db.execute("COMMIT")
        return WebhookDestination(workspace_id, destination_id, host, "active", now, now)

    def rotate_secret(self, *, actor, workspace_id: str,
                      destination_id: str, new_secret_ref: str) -> WebhookDestination:
        self._require(actor, "integrations:manage", workspace_id)
        actor_id = self._actor_id(actor)
        destination_id = self._validate_identity(destination_id, _ID, "destination_id")
        new_secret_ref = self._validate_identity(new_secret_ref, _ID, "secret_ref")
        with self._connect() as db:
            row = db.execute("""SELECT * FROM webhook_destinations
                WHERE workspace_id=? AND destination_id=?""",
                (workspace_id, destination_id)).fetchone()
        if row is None or row["status"] != "active":
            raise ValueError("active_destination_not_found")
        challenge = secrets.token_urlsafe(32)
        try:
            verified = self._verify(row["endpoint_url"], challenge, new_secret_ref) is True
        except Exception:
            verified = False
        if not verified:
            raise WebhookDestinationVerificationError("webhook secret rotation verification failed")
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("""SELECT status,secret_ref FROM webhook_destinations
                WHERE workspace_id=? AND destination_id=?""",
                (workspace_id, destination_id)).fetchone()
            if current is None or current["status"] != "active" or current["secret_ref"] != row["secret_ref"]:
                db.execute("ROLLBACK")
                raise ValueError("destination_changed_during_rotation")
            db.execute("""UPDATE webhook_destinations SET secret_ref=?,updated_at=?
                WHERE workspace_id=? AND destination_id=?""",
                (new_secret_ref, now, workspace_id, destination_id))
            self._audit(db, actor_id, workspace_id, destination_id, "destination.secret_rotated", now)
            db.execute("COMMIT")
        return WebhookDestination(workspace_id, destination_id, row["host"], "active", row["created_at"], now)

    def disable(self, *, actor, workspace_id: str, destination_id: str) -> bool:
        self._require(actor, "integrations:manage", workspace_id)
        actor_id = self._actor_id(actor)
        destination_id = self._validate_identity(destination_id, _ID, "destination_id")
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT status FROM webhook_destinations
                WHERE workspace_id=? AND destination_id=?""",
                (workspace_id, destination_id)).fetchone()
            if row is None or row["status"] == "disabled":
                db.execute("COMMIT")
                return False
            db.execute("""UPDATE webhook_destinations SET status='disabled',updated_at=?
                WHERE workspace_id=? AND destination_id=?""",
                (now, workspace_id, destination_id))
            self._audit(db, actor_id, workspace_id, destination_id, "destination.disabled", now)
            db.execute("COMMIT")
            return True

    def get_active(self, *, actor, workspace_id: str, destination_id: str) -> WebhookDestination | None:
        self._require(actor, "integrations:read", workspace_id)
        destination_id = self._validate_identity(destination_id, _ID, "destination_id")
        with self._connect() as db:
            row = db.execute("""SELECT workspace_id,destination_id,host,
                status,created_at,updated_at FROM webhook_destinations
                WHERE workspace_id=? AND destination_id=? AND status='active'""",
                (workspace_id, destination_id)).fetchone()
        if row is None:
            return None
        return WebhookDestination(**dict(row))

    def list_active(self, *, actor, workspace_id: str, limit: int = 100):
        self._require(actor, "integrations:read", workspace_id)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("invalid_limit")
        with self._connect() as db:
            rows = db.execute("""SELECT workspace_id,destination_id,host,status,
                created_at,updated_at FROM webhook_destinations
                WHERE workspace_id=? AND status='active'
                ORDER BY created_at DESC,destination_id LIMIT ?""",
                (workspace_id, limit)).fetchall()
        return [WebhookDestination(**dict(row)) for row in rows]

    def trusted_resolver_for_workspace(self, workspace_id: str) -> Callable[[str], dict[str, str] | None]:
        """Bind an adapter resolver to one workspace; host code only."""
        self._validate_identity(workspace_id, _WORKSPACE, "workspace_id")
        return lambda destination_id: self.resolve_for_trusted_delivery(
            workspace_id=workspace_id, destination_id=destination_id,
        )

    def resolve_for_trusted_delivery(self, *, workspace_id: str, destination_id: str) -> dict[str, str] | None:
        """Host-only resolver for the delivery adapter; never expose as an API/tool."""
        self._validate_identity(workspace_id, _WORKSPACE, "workspace_id")
        destination_id = self._validate_identity(destination_id, _ID, "destination_id")
        with self._connect() as db:
            row = db.execute("""SELECT endpoint_url,secret_ref FROM webhook_destinations
                WHERE workspace_id=? AND destination_id=? AND status='active'""",
                (workspace_id, destination_id)).fetchone()
        if row is None:
            return None
        return {"url": row["endpoint_url"], "secret_id": row["secret_ref"]}

    def list_audit(self, *, actor, workspace_id: str, limit: int = 100):
        self._require(actor, "workspace:audit:read", workspace_id)
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("invalid_limit")
        with self._connect() as db:
            rows = db.execute("""SELECT event_id,actor_id,workspace_id,destination_id,
                action,created_at FROM webhook_destination_audit
                WHERE workspace_id=? ORDER BY created_at DESC,event_id DESC LIMIT ?""",
                (workspace_id, limit)).fetchall()
        return [WebhookDestinationAuditEvent(**dict(row)) for row in rows]
