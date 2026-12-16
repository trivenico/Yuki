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
import time

from core.sqlite_file_security import prepare_private_sqlite_path

_MIN_ITERATIONS = 100_000
_DEFAULT_ITERATIONS = 600_000
_MAX_PASSWORD_LENGTH = 1024
_SESSION_BYTES = 32
_USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@+-]{2,127}$")
_ROLE_PERMISSIONS = {
    "admin": frozenset({
        "workflow:read", "workflow:approve", "users:manage",
        "agents:read", "agents:manage",
    }),
    "operator": frozenset({"workflow:read", "workflow:approve", "agents:read"}),
    "user": frozenset({"workflow:read"}),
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
    authorization_version: int = 1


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
                 lockout_seconds=300, single_owner_mode=False):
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
        if type(single_owner_mode) is not bool:
            raise ValueError("single_owner_mode must be a boolean.")
        self.single_owner_mode = single_owner_mode
        self.database_path = prepare_private_sqlite_path(database_path)
        self.password_iterations = password_iterations
        self.session_ttl_seconds = session_ttl_seconds
        self.max_failed_logins = max_failed_logins
        self.lockout_seconds = lockout_seconds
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
                    disabled INTEGER NOT NULL DEFAULT 0,
                    authorization_version INTEGER NOT NULL DEFAULT 1 CHECK(authorization_version >= 1)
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
            user_columns = {row["name"] for row in db.execute("PRAGMA table_info(auth_users)")}
            if "authorization_version" not in user_columns:
                db.execute("ALTER TABLE auth_users ADD COLUMN authorization_version INTEGER NOT NULL DEFAULT 1")
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_auth_users_authorization_version
                AFTER UPDATE OF role, disabled ON auth_users
                WHEN OLD.role IS NOT NEW.role OR OLD.disabled IS NOT NEW.disabled
                BEGIN
                    UPDATE auth_users SET authorization_version=OLD.authorization_version + 1
                    WHERE user_id=NEW.user_id;
                END
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id)")

            db.execute("CREATE INDEX IF NOT EXISTS idx_auth_sessions_expiry ON auth_sessions(expires_at)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS auth_session_revocation_audit (
                    audit_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    revoked_count INTEGER NOT NULL DEFAULT 0 CHECK(revoked_count >= 0),
                    verified_at TEXT NOT NULL,
                    UNIQUE(user_id, request_id)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS auth_rate_limit_secret (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), secret BLOB NOT NULL
                )
            """)
            db.execute("INSERT OR IGNORE INTO auth_rate_limit_secret(singleton,secret) VALUES(1,?)",
                       (secrets.token_bytes(32),))
            db.execute("""
                CREATE TABLE IF NOT EXISTS auth_login_rate_limits (
                    bucket_hash TEXT PRIMARY KEY, window_started REAL NOT NULL,
                    attempts INTEGER NOT NULL CHECK(attempts >= 1)
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_auth_login_rate_window ON auth_login_rate_limits(window_started)")

    def _connect(self):
        return _Connection(sqlite3.connect(self.database_path, timeout=5.0))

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
        return AuthenticatedUser(row["user_id"], row["username"], row["role"], _ROLE_PERMISSIONS[row["role"]], row["authorization_version"])

    def _password_digest(self, password, salt):
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, self.password_iterations)

    def create_account(self, username, password):
        """Create a least-privileged account; disabled in private single-owner mode."""
        username = self._validate_username(username)
        password = self._validate_password(password)
        salt = secrets.token_bytes(16)
        digest = self._password_digest(password, salt)
        user_id, now = secrets.token_urlsafe(18), _timestamp(_utcnow())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if self.single_owner_mode:
                raise PermissionError(
                    "Single-owner mode permits initial administrator bootstrap only; account signup is disabled."
                )
            db.execute(
                "INSERT INTO auth_users(user_id,username,password_salt,password_hash,password_iterations,role,created_at) VALUES(?,?,?,?,?,?,?)",
                (user_id, username, salt, digest, self.password_iterations, "user", now),
            )
        return AuthenticatedUser(user_id, username, "user", _ROLE_PERMISSIONS["user"], 1)

    def assert_single_owner(self):
        """Fail closed if a private workspace contains more than one account."""
        with self._connect() as db:
            count = db.execute("SELECT COUNT(*) AS count FROM auth_users").fetchone()["count"]
        if count > 1:
            raise RuntimeError("single_owner_workspace_contains_multiple_accounts")
        return count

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
        return AuthenticatedUser(user_id, username, "admin", _ROLE_PERMISSIONS["admin"], 1)


    def consume_login_rate_limit(self, username, client_ip, *, limit=10, window_seconds=60):
        """Atomically enforce username and peer-IP budgets across app processes."""
        if not isinstance(username, str) or not isinstance(client_ip, str):
            raise ValueError("username and client_ip must be strings")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        if type(window_seconds) is not int or not 1 <= window_seconds <= 3600:
            raise ValueError("window_seconds must be between 1 and 3600")
        now = time.time()
        identity, address = username.strip().casefold()[:128], client_ip[:64]
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            secret = db.execute(
                "SELECT secret FROM auth_rate_limit_secret WHERE singleton=1"
            ).fetchone()["secret"]
            buckets = [
                hmac.new(secret, b"username\0" + identity.encode("utf-8"), hashlib.sha256).hexdigest(),
                hmac.new(secret, b"client-ip\0" + address.encode("utf-8"), hashlib.sha256).hexdigest(),
            ]
            db.execute("DELETE FROM auth_login_rate_limits WHERE window_started <= ?", (now-window_seconds,))
            count = db.execute("SELECT COUNT(*) AS n FROM auth_login_rate_limits").fetchone()["n"]
            if count > 20000:
                return window_seconds
            waits = []
            for bucket in buckets:
                row = db.execute(
                    "SELECT window_started,attempts FROM auth_login_rate_limits WHERE bucket_hash=?",
                    (bucket,),
                ).fetchone()
                if row is not None and row["attempts"] >= limit:
                    waits.append(max(1, int(window_seconds-(now-row["window_started"]))))
            if waits:
                return max(waits)
            for bucket in buckets:
                db.execute("""
                    INSERT INTO auth_login_rate_limits(bucket_hash,window_started,attempts)
                    VALUES(?,?,1)
                    ON CONFLICT(bucket_hash) DO UPDATE SET attempts=attempts+1
                """, (bucket, now))
        return 0


    def rate_limit_bucket_hash(self, identity: str, policy: str) -> str:
        """Return a keyed, non-reversible identity bucket for sensitive HTTP routes."""
        if (not isinstance(identity, str) or not identity or len(identity) > 128
                or not isinstance(policy, str) or not re.fullmatch(r"[a-z0-9-]{1,64}", policy)):
            raise ValueError("invalid_rate_limit_identity")
        with self._connect() as db:
            row = db.execute(
                "SELECT secret FROM auth_rate_limit_secret WHERE singleton=1"
            ).fetchone()
        if row is None or not isinstance(row["secret"], bytes) or len(row["secret"]) != 32:
            raise RuntimeError("rate_limit_secret_unavailable")
        message = (b"yuki-http-rate-limit-v1\\0" + policy.encode("ascii")
                   + b"\\0" + identity.encode("utf-8"))
        return hmac.new(row["secret"], message, hashlib.sha256).hexdigest()

    def authenticate(self, username, password):
        if not isinstance(username, str) or len(username) > 128 or not isinstance(password, str) or len(password) > _MAX_PASSWORD_LENGTH:
            raise AuthenticationError("Invalid username or password.")
        now = _utcnow()
        invalid = False
        issued = None
        with self._connect() as db:
            # Serialize the read/modify/write lockout decision. Without this,
            # concurrent failed attempts can race on a stale failure counter.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM auth_users WHERE username=? COLLATE NOCASE", (username,)).fetchone()
            if row is None:
                hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), b"yuki-auth-dummy-salt", self.password_iterations)
                invalid = True
            elif row["disabled"]:
                # Match the expensive password-verification path for disabled users.
                hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), row["password_salt"], row["password_iterations"])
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
                    # Keep locked and unknown account failures on a comparable
                    # PBKDF2 path; the public error remains deliberately generic.
                    hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), row["password_salt"], row["password_iterations"])
                    invalid = True
                else:
                    candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), row["password_salt"], row["password_iterations"])
                    if not hmac.compare_digest(candidate, row["password_hash"]):
                        failures = (0 if lockout_expired else row["failed_logins"]) + 1
                        locked_until = _timestamp(now + timedelta(seconds=self.lockout_seconds)) if failures >= self.max_failed_logins else None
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

    def resolve_session_hash(self, token_hash, *, expected_user_id=None):
        """Validate a stored session digest without recovering its bearer token."""
        if not isinstance(token_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", token_hash):
            return False
        now = _timestamp(_utcnow())
        with self._connect() as db:
            row = db.execute("""
                SELECT s.token_hash, u.user_id FROM auth_sessions s
                JOIN auth_users u ON u.user_id=s.user_id
                WHERE s.token_hash=? AND s.revoked_at IS NULL
                  AND s.expires_at>? AND u.disabled=0
            """, (token_hash, now)).fetchone()
        if row is None:
            return False
        if expected_user_id is not None and row["user_id"] != expected_user_id:
            return False
        return hmac.compare_digest(row["token_hash"], token_hash)

    def disable_and_revoke_sessions_for_erasure(self, user_id, request_id):
        """Disable local sign-in and revoke every local session for an erasure request.

        The disable and session revocation share one immediate transaction so a
        new local session cannot be issued between those operations. The audit
        reference contains no bearer token or user content. External identity
        providers and paired-device credentials are separate adapters.
        """
        if not isinstance(user_id, str) or not user_id.strip() or len(user_id) > 200:
            raise ValueError("user_id must be non-empty text of at most 200 characters.")
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 100:
            raise ValueError("request_id must be non-empty text of at most 100 characters.")
        owner = user_id.strip()
        request = request_id.strip()
        now = _timestamp(_utcnow())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            user = db.execute(
                "SELECT disabled FROM auth_users WHERE user_id=?", (owner,)
            ).fetchone()
            if user is None:
                return {
                    "owner_found": False,
                    "disabled": False,
                    "revoked_sessions": 0,
                    "remaining_unrevoked_sessions": None,
                    "verified": False,
                    "evidence_ref": None,
                }
            db.execute("UPDATE auth_users SET disabled=1 WHERE user_id=?", (owner,))
            updated = db.execute(
                """UPDATE auth_sessions SET revoked_at=?
                   WHERE user_id=? AND revoked_at IS NULL""",
                (now, owner),
            )
            remaining = db.execute(
                """SELECT COUNT(*) AS count FROM auth_sessions
                   WHERE user_id=? AND revoked_at IS NULL""",
                (owner,),
            ).fetchone()["count"]
            verified = remaining == 0
            evidence_ref = None
            if verified:
                audit = db.execute(
                    """SELECT audit_id FROM auth_session_revocation_audit
                       WHERE user_id=? AND request_id=?""",
                    (owner, request),
                ).fetchone()
                if audit is None:
                    audit_id = secrets.token_urlsafe(18)
                    db.execute(
                        """INSERT INTO auth_session_revocation_audit
                           (audit_id, user_id, request_id, revoked_count, verified_at)
                           VALUES (?, ?, ?, ?, ?)""",
                        (audit_id, owner, request, updated.rowcount, now),
                    )
                else:
                    audit_id = audit["audit_id"]
                    db.execute(
                        """UPDATE auth_session_revocation_audit
                           SET revoked_count=revoked_count+?, verified_at=?
                           WHERE audit_id=?""",
                        (updated.rowcount, now, audit_id),
                    )
                evidence_ref = "auth-session-revocation:" + audit_id
            return {
                "owner_found": True,
                "disabled": True,
                "revoked_sessions": updated.rowcount,
                "remaining_unrevoked_sessions": remaining,
                "verified": verified,
                "evidence_ref": evidence_ref,
            }

    def revoke_session(self, token):
        if not isinstance(token, str) or not 20 <= len(token) <= 256:
            return False
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with self._connect() as db:
            result = db.execute(
                "UPDATE auth_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                (_timestamp(_utcnow()), digest),
            )
            return result.rowcount == 1

    def disable_user(self, user_id):
        if not isinstance(user_id, str) or not user_id:
            return False
        with self._connect() as db:
            result = db.execute("UPDATE auth_users SET disabled=1 WHERE user_id=?", (user_id,))
            db.execute("UPDATE auth_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL", (_timestamp(_utcnow()), user_id))
            return result.rowcount == 1

    def list_users(self):
        with self._connect() as db:
            return [self._user(row) for row in db.execute(
                "SELECT user_id,username,role,authorization_version FROM auth_users ORDER BY username COLLATE NOCASE"
            ).fetchall()]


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

    The actor ID is never trusted by itself: every decision resolves the current
    opaque session token and requires its authenticated user ID to match actor_id.
    Internal worker lifecycle actions are deliberately absent from this allowlist.
    """
    if not isinstance(auth_service, BuiltInAuthService):
        raise TypeError("auth_service must be a BuiltInAuthService")
    if not callable(session_token_provider):
        raise TypeError("session_token_provider must be callable")
    required_permission = {
        "task:create": "workflow:read",
        "task:list": "workflow:read",
        "task:read": "workflow:read",
        "task:progress": "workflow:read",
        "task:approve": "workflow:approve",
        "task:cancel": "workflow:approve",
        "agent:read": "agents:read",
        "agent:plan": "agents:read",
        "agent:dispatch": "workflow:approve",
        "agent:cancel": "workflow:approve",
        "agent:manage": "agents:manage",
        "agent:register": "agents:manage",
    }

    def authorize(actor_id, action, _resource_id):
        permission = required_permission.get(action) if isinstance(action, str) else None
        if permission is None or not isinstance(actor_id, str) or not actor_id:
            return False
        try:
            token = session_token_provider()
            user = auth_service.resolve_session(token)
        except Exception:
            return False
        return (
            user is not None
            and user.user_id == actor_id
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
