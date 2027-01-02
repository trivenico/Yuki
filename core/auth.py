"""Built-in authentication for local and hosted Yuki deployments.

Uses only the Python standard library. Passwords are PBKDF2-HMAC-SHA256 hashes;
bearer session secrets are random and only their SHA-256 digests are persisted.
This module is a service layer, not an HTTP server or a substitute for TLS.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from pathlib import Path
import re
import secrets
import sqlite3

from core.sqlite_file_security import prepare_private_sqlite_path

_MIN_ITERATIONS = 100_000
_DEFAULT_ITERATIONS = 600_000
_MAX_PASSWORD_LENGTH = 1024
_SESSION_BYTES = 32
_USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@+-]{2,127}$")
_ROLE_PERMISSIONS = {
    # Registry and audit visibility is read-only for operators; only admins
    # can register, enable, or otherwise manage specialist agents.
    "admin": frozenset({
        "workflow:read", "workflow:approve", "task:create", "task:approve", "task:cancel", "task:list", "task:read", "users:manage",
        "agents:read", "agents:manage", "workers:read", "workers:manage",
    }),
    "operator": frozenset({"workflow:read", "workflow:approve", "task:create", "task:approve", "task:cancel", "task:list", "task:read", "agents:read", "workers:read"}),
    # Task visibility is owner-scoped by TaskRuntime and the durable store;
    # these permissions never grant cross-owner inventory or worker operations.
    "user": frozenset({"workflow:read", "task:create", "task:list", "task:read"}),
}


def _utcnow():
    return datetime.now(timezone.utc)


def _timestamp(value):
    return value.astimezone(timezone.utc).isoformat()


@dataclass(frozen=True)
class AuthenticatedUser:
    user_id: str
    username: str
    role: str
    permissions: frozenset[str]


@dataclass(frozen=True)
class IssuedSession:
    token: str
    user: AuthenticatedUser
    expires_at: str


class AuthenticationError(PermissionError):
    """Generic authentication failure; avoids account enumeration."""


class BuiltInAuthService:
    """SQLite accounts and opaque server-side sessions for local or hosted use."""

    def __init__(self, database_path, *, password_iterations=_DEFAULT_ITERATIONS,
                 session_ttl_seconds=12 * 60 * 60, max_failed_logins=5,
                 lockout_seconds=300):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path.")
        if isinstance(password_iterations, bool) or not isinstance(password_iterations, int) or not _MIN_ITERATIONS <= password_iterations <= 2_000_000:
            raise ValueError("password_iterations must be between 100000 and 2000000.")
        if isinstance(session_ttl_seconds, bool) or not isinstance(session_ttl_seconds, int) or not 60 <= session_ttl_seconds <= 30 * 24 * 3600:
            raise ValueError("session_ttl_seconds must be between 60 seconds and 30 days.")
        if isinstance(max_failed_logins, bool) or not isinstance(max_failed_logins, int) or not 3 <= max_failed_logins <= 20:
            raise ValueError("max_failed_logins must be between 3 and 20.")
        if isinstance(lockout_seconds, bool) or not isinstance(lockout_seconds, int) or not 30 <= lockout_seconds <= 86400:
            raise ValueError("lockout_seconds must be between 30 seconds and 24 hours.")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.password_iterations = password_iterations
        self.session_ttl_seconds = session_ttl_seconds
        self.max_failed_logins = max_failed_logins
        self.lockout_seconds = lockout_seconds
        self._session_revocation_handler = None
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS auth_users (
                    user_id TEXT PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    password_salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    password_iterations INTEGER NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('admin','operator','user')),
                    failed_logins INTEGER NOT NULL DEFAULT 0,
                    locked_until TEXT,
                    created_at TEXT NOT NULL,
                    disabled INTEGER NOT NULL DEFAULT 0
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS auth_sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES auth_users(user_id) ON DELETE CASCADE,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    revoked_at TEXT
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_auth_sessions_expiry ON auth_sessions(expires_at)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS auth_session_revocation_outbox (
                    token_hash TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    processed_at TEXT
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_auth_revocation_outbox_pending
                ON auth_session_revocation_outbox(processed_at, created_at)
            """)

    def _connect(self):
        return _Connection(sqlite3.connect(self.database_path, timeout=5.0))

    def set_session_revocation_handler(self, handler):
        """Install a host-owned idempotent handler for durable session revocations."""
        if handler is not None and not callable(handler):
            raise TypeError("session revocation handler must be callable or None.")
        self._session_revocation_handler = handler

    def pending_session_revocations(self, *, limit=100):
        """Return bounded pending token hashes; raw bearer secrets are never stored."""
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer from 1 to 1000.")
        with self._connect() as db:
            rows = db.execute("""
                SELECT token_hash FROM auth_session_revocation_outbox
                WHERE processed_at IS NULL
                ORDER BY created_at, token_hash LIMIT ?
            """, (limit,)).fetchall()
        return [row["token_hash"] for row in rows]

    def _mark_session_revocation_processed(self, token_hash):
        with self._connect() as db:
            db.execute("""
                UPDATE auth_session_revocation_outbox SET processed_at=?
                WHERE token_hash=? AND processed_at IS NULL
            """, (_timestamp(_utcnow()), token_hash))

    def dispatch_pending_session_revocations(self, *, limit=100):
        """Deliver durable revocations; failures remain pending for startup retry."""
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer from 1 to 1000.")
        handler = self._session_revocation_handler
        if handler is None:
            return {"processed": 0, "deferred": bool(self.pending_session_revocations(limit=1))}
        processed = 0
        for token_hash in self.pending_session_revocations(limit=limit):
            try:
                handler(token_hash)
                self._mark_session_revocation_processed(token_hash)
                processed += 1
            except Exception:
                break
        with self._connect() as db:
            remaining = db.execute("""
                SELECT 1 FROM auth_session_revocation_outbox
                WHERE processed_at IS NULL LIMIT 1
            """).fetchone() is not None
        return {"processed": processed, "deferred": remaining}

    @staticmethod
    def _validate_username(username):
        if not isinstance(username, str) or not _USERNAME_RE.fullmatch(username):
            raise ValueError("Username must be 3-128 characters using letters, digits, '.', '_', '@', '+', or '-'.")
        return username

    @staticmethod
    def _validate_password(password):
        if not isinstance(password, str) or not 12 <= len(password) <= _MAX_PASSWORD_LENGTH or not password.strip():
            raise ValueError("Password must contain between 12 and 1024 non-blank characters.")
        return password

    @staticmethod
    def _user(row):
        return AuthenticatedUser(row["user_id"], row["username"], row["role"], _ROLE_PERMISSIONS[row["role"]])

    def _password_digest(self, password, salt):
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, self.password_iterations)

    def create_account(self, username, password):
        """Create a least-privileged account; public signup policy belongs to the app."""
        username = self._validate_username(username)
        password = self._validate_password(password)
        salt = secrets.token_bytes(16)
        digest = self._password_digest(password, salt)
        user_id, now = secrets.token_urlsafe(18), _timestamp(_utcnow())
        with self._connect() as db:
            db.execute(
                "INSERT INTO auth_users(user_id,username,password_salt,password_hash,password_iterations,role,created_at) VALUES(?,?,?,?,?,?,?)",
                (user_id, username, salt, digest, self.password_iterations, "user", now),
            )
        return AuthenticatedUser(user_id, username, "user", _ROLE_PERMISSIONS["user"])

    def bootstrap_admin(self, username, password):
        """Create the initial admin exactly once, including under concurrent bootstrap attempts."""
        username = self._validate_username(username)
        password = self._validate_password(password)
        salt = secrets.token_bytes(16)
        digest = self._password_digest(password, salt)
        user_id, now = secrets.token_urlsafe(18), _timestamp(_utcnow())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM auth_users LIMIT 1").fetchone():
                raise PermissionError("Initial administrator already exists.")
            db.execute(
                "INSERT INTO auth_users(user_id,username,password_salt,password_hash,password_iterations,role,created_at) VALUES(?,?,?,?,?,?,?)",
                (user_id, username, salt, digest, self.password_iterations, "admin", now),
            )
        return AuthenticatedUser(user_id, username, "admin", _ROLE_PERMISSIONS["admin"])

    def authenticate(self, username, password):
        if not isinstance(username, str) or len(username) > 128 or not isinstance(password, str) or len(password) > _MAX_PASSWORD_LENGTH:
            raise AuthenticationError("Invalid username or password.")
        now = _utcnow()
        invalid = False
        issued = None
        with self._connect() as db:
            row = db.execute("SELECT * FROM auth_users WHERE username=? COLLATE NOCASE", (username,)).fetchone()
            if row is None:
                hashlib.pbkdf2_hmac("sha256", (password or "invalid").encode("utf-8"), b"yuki-auth-dummy-salt", self.password_iterations)
                invalid = True
            elif row["disabled"]:
                # Preserve password-hash work for disabled accounts so the
                # generic authentication failure does not reveal account state.
                hashlib.pbkdf2_hmac(
                    "sha256", password.encode("utf-8"),
                    row["password_salt"], row["password_iterations"],
                )
                invalid = True
            else:
                locked = False
                lockout_expired = bool(row["locked_until"])
                if row["locked_until"]:
                    try:
                        locked = datetime.fromisoformat(row["locked_until"]) > now
                    except ValueError:
                        locked = False
                if locked:
                    # A locked account still performs the stored password hash
                    # workload before returning the same generic failure.
                    hashlib.pbkdf2_hmac(
                        "sha256", password.encode("utf-8"),
                        row["password_salt"], row["password_iterations"],
                    )
                    invalid = True
                else:
                    candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), row["password_salt"], row["password_iterations"])
                    if not hmac.compare_digest(candidate, row["password_hash"]):
                        # A completed lockout starts a fresh failure window.
                        failures = (0 if lockout_expired else row["failed_logins"]) + 1
                        locked_until = _timestamp(now + timedelta(seconds=self.lockout_seconds)) if failures >= self.max_failed_logins else None
                        # Do not raise inside this transaction: that would roll back the lockout counter.
                        db.execute("UPDATE auth_users SET failed_logins=?,locked_until=? WHERE user_id=?", (failures, locked_until, row["user_id"]))
                        invalid = True
                    else:
                        db.execute("UPDATE auth_users SET failed_logins=0,locked_until=NULL WHERE user_id=?", (row["user_id"],))
                        token = secrets.token_urlsafe(_SESSION_BYTES)
                        expires = now + timedelta(seconds=self.session_ttl_seconds)
                        db.execute(
                            "INSERT INTO auth_sessions(token_hash,user_id,created_at,expires_at) VALUES(?,?,?,?)",
                            (hashlib.sha256(token.encode("ascii")).hexdigest(), row["user_id"], _timestamp(now), _timestamp(expires)),
                        )
                        issued = IssuedSession(token, self._user(row), _timestamp(expires))
        if invalid or issued is None:
            raise AuthenticationError("Invalid username or password.")
        return issued

    def resolve_session(self, token):
        if not isinstance(token, str) or not 20 <= len(token) <= 256:
            return None
        digest, now = hashlib.sha256(token.encode("utf-8")).hexdigest(), _timestamp(_utcnow())
        with self._connect() as db:
            row = db.execute("""
                SELECT u.* FROM auth_sessions s JOIN auth_users u ON u.user_id=s.user_id
                WHERE s.token_hash=? AND s.revoked_at IS NULL AND s.expires_at>? AND u.disabled=0
            """, (digest, now)).fetchone()
            return self._user(row) if row else None

    def is_session_hash_active(self, token_hash):
        """Revalidate a persisted approval against the live auth session by digest."""
        if not isinstance(token_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", token_hash):
            return False
        now = _timestamp(_utcnow())
        with self._connect() as db:
            row = db.execute("""
                SELECT 1 FROM auth_sessions s
                JOIN auth_users u ON u.user_id=s.user_id
                WHERE s.token_hash=? AND s.revoked_at IS NULL
                    AND s.expires_at>? AND u.disabled=0
            """, (token_hash, now)).fetchone()
        return row is not None

    def authorize_task_execution(
        self, *, session_hash, owner_id, task_id, approval_digest,
    ):
        """Linearize a task's approval check against session revocation.

        BEGIN IMMEDIATE serializes this decision with revoke_session and
        disable_user. If this check commits first, the task was authorized
        before revocation; if revocation commits first, execution is denied.
        """
        if not isinstance(session_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", session_hash):
            return False
        if (not isinstance(owner_id, str) or not owner_id.strip()
                or len(owner_id) > 200 or "\x00" in owner_id):
            return False
        if (not isinstance(task_id, str) or not task_id.strip()
                or len(task_id) > 200 or "\x00" in task_id):
            return False
        if not isinstance(approval_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", approval_digest):
            return False
        now = _timestamp(_utcnow())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT u.user_id FROM auth_sessions s
                JOIN auth_users u ON u.user_id=s.user_id
                WHERE s.token_hash=? AND s.revoked_at IS NULL
                    AND s.expires_at>? AND u.disabled=0
            """, (session_hash, now)).fetchone()
            return row is not None and row["user_id"] == owner_id.strip()

    def revoke_session(self, token):
        if not isinstance(token, str) or not 20 <= len(token) <= 256:
            return False
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with self._connect() as db:
            now = _timestamp(_utcnow())
            result = db.execute(
                "UPDATE auth_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                (now, digest),
            )
            if result.rowcount == 1:
                db.execute("""
                    INSERT OR IGNORE INTO auth_session_revocation_outbox
                    (token_hash, created_at) VALUES(?, ?)
                """, (digest, now))
        if result.rowcount == 1:
            self.dispatch_pending_session_revocations()
        return result.rowcount == 1

    def disable_user(self, user_id):
        if not isinstance(user_id, str) or not user_id or len(user_id) > 200 or "\x00" in user_id:
            return False
        with self._connect() as db:
            now = _timestamp(_utcnow())
            active_hashes = [
                row["token_hash"] for row in db.execute(
                    "SELECT token_hash FROM auth_sessions WHERE user_id=? AND revoked_at IS NULL",
                    (user_id,),
                ).fetchall()
            ]
            result = db.execute("UPDATE auth_users SET disabled=1 WHERE user_id=?", (user_id,))
            if result.rowcount == 1:
                db.execute(
                    "UPDATE auth_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                    (now, user_id),
                )
                db.executemany("""
                    INSERT OR IGNORE INTO auth_session_revocation_outbox
                    (token_hash, created_at) VALUES(?, ?)
                """, [(digest, now) for digest in active_hashes])
        if result.rowcount == 1 and active_hashes:
            self.dispatch_pending_session_revocations()
        return result.rowcount == 1

    def cleanup_sessions(self, *, retention_days=30, limit=1000):
        """Delete old expired/revoked session rows in a bounded transaction.

        Session validity is checked independently by resolve_session() and
        authorization methods, so cleanup never grants or extends access.
        Revocation outbox rows are deliberately retained: pending host-side
        revocations must remain deliverable even after their session row ages out.
        """
        if (isinstance(retention_days, bool) or not isinstance(retention_days, int)
                or not 1 <= retention_days <= 365):
            raise ValueError("retention_days must be between 1 and 365.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10000:
            raise ValueError("limit must be between 1 and 10000.")
        cutoff = _timestamp(_utcnow() - timedelta(days=retention_days))
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            result = db.execute("""
                DELETE FROM auth_sessions
                WHERE token_hash IN (
                    SELECT token_hash FROM auth_sessions
                    WHERE expires_at < ?
                       OR (revoked_at IS NOT NULL AND revoked_at < ?)
                    ORDER BY expires_at, token_hash
                    LIMIT ?
                )
            """, (cutoff, cutoff, limit))
            return result.rowcount

    def list_users(self):
        """List all accounts for administrative inventory, including disabled accounts."""
        with self._connect() as db:
            return [self._user(row) for row in db.execute(
                "SELECT user_id,username,role FROM auth_users ORDER BY username COLLATE NOCASE"
            ).fetchall()]

    def list_active_users(self):
        """List only enabled accounts for trusted background-service scheduling."""
        with self._connect() as db:
            return [self._user(row) for row in db.execute(
                "SELECT user_id,username,role FROM auth_users "
                "WHERE disabled=0 ORDER BY username COLLATE NOCASE"
            ).fetchall()]

    def is_active_user(self, user_id):
        """Revalidate an account immediately before an owner-scoped background action."""
        if not isinstance(user_id, str) or not user_id or len(user_id) > 200 or "\x00" in user_id:
            return False
        with self._connect() as db:
            row = db.execute(
                "SELECT 1 FROM auth_users WHERE user_id=? AND disabled=0",
                (user_id,),
            ).fetchone()
            return row is not None

    def task_runtime_authorizer(self):
        """Return a fail-closed authorizer for owner-scoped task operations.

        Approval is restricted to roles carrying workflow:approve and remains
        scoped to the authenticated owner's exact queued task version.
        """
        def authorize(actor_id, action, task_id):
            if (
                not isinstance(actor_id, str) or not actor_id.strip()
                or len(actor_id) > 200 or "\x00" in actor_id
            ):
                return False
            if action in {"task:create", "task:list"}:
                if task_id != "":
                    return False
            elif action in {"task:read", "task:approve", "task:cancel"}:
                if (
                    not isinstance(task_id, str) or not task_id.strip()
                    or len(task_id) > 200 or "\x00" in task_id
                ):
                    return False
            else:
                return False
            with self._connect() as db:
                row = db.execute(
                    "SELECT role FROM auth_users WHERE user_id=? AND disabled=0",
                    (actor_id.strip(),),
                ).fetchone()
            return row is not None and action in _ROLE_PERMISSIONS.get(row["role"], frozenset())
        return authorize


class _Connection:
    def __init__(self, connection):
        self.connection = connection
    def __enter__(self):
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA busy_timeout=5000")
        self.connection.execute("PRAGMA foreign_keys=ON")
        return self.connection
    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.connection.commit()
        else:
            self.connection.rollback()
        self.connection.close()
        return False


def task_permission_authorizer(auth_service, *, session_token_provider):
    """Build a fail-closed task/agent authorizer bound to a live auth session.

    Actor IDs supplied by task orchestration are not credentials. Each decision
    resolves the current opaque session token and requires its principal to match
    the actor. Worker lifecycle operations remain unavailable to user sessions.
    """
    if not isinstance(auth_service, BuiltInAuthService):
        raise TypeError("auth_service must be a BuiltInAuthService")
    if not callable(session_token_provider):
        raise TypeError("session_token_provider must be callable")

    required_permission = {
        "task:create": "task:create",
        "task:list": "task:list",
        "task:read": "task:read",
        "task:progress": "workflow:read",
        "task:approve": "task:approve",
        "task:cancel": "task:cancel",
        "agent:read": "agents:read",
        "agent:plan": "agents:read",
        "agent:dispatch": "workflow:approve",
        "agent:cancel": "workflow:approve",
        "agent:manage": "agents:manage",
        "agent:register": "agents:manage",
    }

    def authorize(actor_id, action, _resource_id):
        permission = required_permission.get(action) if isinstance(action, str) else None
        if (
            permission is None or not isinstance(actor_id, str)
            or not actor_id.strip() or len(actor_id) > 200 or "\x00" in actor_id
        ):
            return False
        if action in {"task:create", "task:list"}:
            if _resource_id != "":
                return False
        elif action in {"task:read", "task:progress", "task:approve", "task:cancel"}:
            if (
                not isinstance(_resource_id, str) or not _resource_id.strip()
                or len(_resource_id) > 200 or "\x00" in _resource_id
            ):
                return False
        try:
            token = session_token_provider()
            user = auth_service.resolve_session(token)
        except Exception:
            return False
        return (
            user is not None
            and user.user_id == actor_id.strip()
            and permission in user.permissions
        )

    return authorize


def workflow_principal_resolver(auth_service):
    """Resolve workflow approval identity from a trusted, transport-extracted session token."""
    from automation.workflow_approval import AuthenticatedPrincipal
    if not isinstance(auth_service, BuiltInAuthService):
        raise TypeError("auth_service must be a BuiltInAuthService")

    def resolve(request_context):
        user = auth_service.resolve_session(request_context)
        if user is None:
            raise AuthenticationError("Authentication required.")
        return AuthenticatedPrincipal(user.user_id, request_context, user.permissions)
    return resolve
