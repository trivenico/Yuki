"""Single-owner, public-key-bound remote desktop authorization grants.

The HTTP/browser integration must authenticate the approving owner and pass that
principal to approve(). This store never accepts owner identity from an untrusted
desktop request. Raw device codes and access tokens are returned once and never
persisted. The server must keep this database private and protect TLS/proxy
configuration at the API boundary.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import re
import secrets
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from core.sqlite_file_security import prepare_private_sqlite_path

try:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
except ImportError:
    InvalidSignature = Exception
    Ed25519PublicKey = None


_ALLOWED_SCOPES = frozenset({"devices:read", "devices:pair", "devices:revoke"})
_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_MAX_CLIENT_NAME = 80
_MAX_TTL = 900
_ACCESS_TTL = 600
_DOMAIN = b"YUKI-OWNER-DEVICE-AUTHORIZATION-ED25519\x00"


class OwnerDeviceAuthorizationError(PermissionError):
    """Generic authorization failure; callers should avoid revealing code state."""


@dataclass(frozen=True)
class PendingOwnerAuthorization:
    transaction_id: str
    device_code: str
    user_code: str
    verification_uri: str
    expires_at: str
    interval_seconds: int


@dataclass(frozen=True)
class OwnerAuthorizationDecisionEvent:
    event_id: int
    transaction_id: str
    event_type: str
    owner_id: str
    occurred_at: str


@dataclass(frozen=True)
class OwnerGrantAuditEvent:
    event_id: int
    grant_id: str
    event_type: str
    owner_id: str
    actor_owner_id: str
    occurred_at: str


@dataclass(frozen=True)
class OwnerDeviceGrant:
    grant_id: str
    access_token: str
    owner_id: str
    server_origin: str
    public_key_fingerprint: str
    scopes: tuple[str, ...]
    expires_at: str


@dataclass(frozen=True)
class OwnerRequestChallenge:
    challenge_id: str
    nonce: str
    issued_at: int
    expires_at: str


@dataclass(frozen=True)
class OwnerGrantRecord:
    grant_id: str
    owner_id: str
    client_name: str
    server_origin: str
    public_key_fingerprint: str
    scopes: tuple[str, ...]
    created_at: str
    expires_at: str
    revoked_at: str | None


def _now():
    return datetime.now(timezone.utc)


def _stamp(value):
    return value.astimezone(timezone.utc).isoformat()


def _origin(value):
    if not isinstance(value, str) or len(value) > 512:
        raise ValueError("server_origin_invalid")
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        raise ValueError("server_origin_invalid") from None
    if (parsed.scheme != "https" or not hostname or parsed.username or
            parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise ValueError("server_origin_must_be_https_origin")
    if "%" in hostname:
        raise ValueError("server_origin_invalid")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        try:
            host = hostname.encode("idna").decode("ascii").lower()
        except UnicodeError:
            raise ValueError("server_origin_invalid") from None
        if host.endswith(".") or not host or len(host) > 253:
            raise ValueError("server_origin_invalid")
        labels = host.split(".")
        if any(
            not label or len(label) > 63
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in labels
        ):
            raise ValueError("server_origin_invalid")
        authority_host = host
    else:
        if address.version == 6:
            authority_host = f"[{address.compressed}]"
        else:
            authority_host = address.compressed
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("server_origin_invalid")
    return f"https://{authority_host}" + (f":{port}" if port and port != 443 else "")


def normalize_owner_device_server_origin(value: str) -> str:
    """Validate and canonicalize the deployment-configured public HTTPS origin."""
    return _origin(value)


def owner_authorization_proof_bytes(*, transaction_id: str, device_code: str,
                                    server_origin: str) -> bytes:
    """Canonical, domain-separated bytes signed by the desktop's Ed25519 key."""
    origin = _origin(server_origin)
    if not isinstance(transaction_id, str) or not _ID.fullmatch(transaction_id):
        raise ValueError("transaction_id_invalid")
    if (not isinstance(device_code, str) or not device_code.isascii()
            or not 32 <= len(device_code) <= 256):
        raise ValueError("device_code_invalid")
    body = json.dumps({
        "device_code_sha256": hashlib.sha256(device_code.encode("ascii")).hexdigest(),
        "domain": "YUKI-OWNER-DEVICE-AUTHORIZATION-ED25519",
        "server_origin": origin,
        "transaction_id": transaction_id,
        "version": 1,
    }, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    return _DOMAIN + body


class OwnerDeviceAuthorizationStore:
    """Transactional single-owner authorization requests and revocable grants."""

    def __init__(self, database_path: str | Path, *, request_ttl_seconds: int = 600,
                 access_ttl_seconds: int = _ACCESS_TTL, clock=_now):
        if isinstance(request_ttl_seconds, bool) or not isinstance(request_ttl_seconds, int) or not 60 <= request_ttl_seconds <= _MAX_TTL:
            raise ValueError("request_ttl_seconds_invalid")
        if isinstance(access_ttl_seconds, bool) or not isinstance(access_ttl_seconds, int) or not 60 <= access_ttl_seconds <= 3600:
            raise ValueError("access_ttl_seconds_invalid")
        if not callable(clock):
            raise TypeError("clock_must_be_callable")
        self.database_path = prepare_private_sqlite_path(database_path)
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self.request_ttl_seconds, self.access_ttl_seconds, self._clock = request_ttl_seconds, access_ttl_seconds, clock
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS owner_authorization_requests (
                    transaction_id TEXT PRIMARY KEY,
                    device_code_hash TEXT NOT NULL UNIQUE,
                    user_code_hash TEXT NOT NULL UNIQUE,
                    server_origin TEXT NOT NULL,
                    client_name TEXT NOT NULL,
                    public_key BLOB NOT NULL,
                    public_key_fingerprint TEXT NOT NULL,
                    requested_scopes_json TEXT NOT NULL,
                    approved_scopes_json TEXT,
                    owner_id TEXT,
                    state TEXT NOT NULL CHECK(state IN ('pending','approved','denied','redeemed','expired')),
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    approved_at TEXT,
                    redeemed_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_owner_auth_request_expiry
                    ON owner_authorization_requests(state, expires_at);
                CREATE TABLE IF NOT EXISTS owner_device_grants (
                    grant_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    transaction_id TEXT NOT NULL UNIQUE REFERENCES owner_authorization_requests(transaction_id),
                    server_origin TEXT NOT NULL,
                    public_key BLOB NOT NULL,
                    public_key_fingerprint TEXT NOT NULL,
                    scopes_json TEXT NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    revoked_at TEXT,
                    revoke_reason TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_owner_device_grants_owner
                    ON owner_device_grants(owner_id, created_at);
                CREATE TABLE IF NOT EXISTS owner_device_grant_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    grant_id TEXT NOT NULL REFERENCES owner_device_grants(grant_id),
                    event_type TEXT NOT NULL CHECK(event_type IN ('issued','revoked')),
                    owner_id TEXT NOT NULL,
                    actor_owner_id TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    UNIQUE(grant_id,event_type)
                );
                CREATE INDEX IF NOT EXISTS idx_owner_device_grant_events_owner
                    ON owner_device_grant_events(owner_id,event_id);
                CREATE TRIGGER IF NOT EXISTS trg_owner_grant_event_no_update
                BEFORE UPDATE ON owner_device_grant_events
                BEGIN SELECT RAISE(ABORT,'owner grant audit events are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS trg_owner_grant_event_no_delete
                BEFORE DELETE ON owner_device_grant_events
                BEGIN SELECT RAISE(ABORT,'owner grant audit events are retained'); END;
                CREATE TABLE IF NOT EXISTS owner_request_challenges (
                    challenge_id TEXT PRIMARY KEY,
                    grant_id TEXT NOT NULL REFERENCES owner_device_grants(grant_id),
                    nonce_hash TEXT NOT NULL,
                    server_origin TEXT NOT NULL,
                    method TEXT NOT NULL,
                    path TEXT NOT NULL,
                    body_sha256 TEXT NOT NULL,
                    required_scope TEXT NOT NULL,
                    issued_at INTEGER NOT NULL,
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_owner_request_challenge_expiry
                    ON owner_request_challenges(expires_at, consumed_at);
                CREATE TABLE IF NOT EXISTS owner_authorization_attempts (
                    owner_hash TEXT NOT NULL,
                    attempted_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS owner_authorization_decisions (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    transaction_id TEXT NOT NULL REFERENCES owner_authorization_requests(transaction_id),
                    event_type TEXT NOT NULL CHECK(event_type IN ('approved','denied')),
                    owner_id TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    UNIQUE(transaction_id,event_type)
                );
                CREATE INDEX IF NOT EXISTS idx_owner_authorization_decisions_owner
                    ON owner_authorization_decisions(owner_id,event_id);
                CREATE TRIGGER IF NOT EXISTS trg_owner_authorization_decision_no_update
                BEFORE UPDATE ON owner_authorization_decisions
                BEGIN SELECT RAISE(ABORT,'owner authorization decisions are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS trg_owner_authorization_decision_no_delete
                BEFORE DELETE ON owner_authorization_decisions
                BEGIN SELECT RAISE(ABORT,'owner authorization decisions are retained'); END;
                CREATE INDEX IF NOT EXISTS idx_owner_authorization_attempts_window
                    ON owner_authorization_attempts(owner_hash, attempted_at);
                CREATE TABLE IF NOT EXISTS owner_authorization_poll_attempts (
                    device_code_hash TEXT NOT NULL,
                    attempted_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_owner_authorization_poll_window
                    ON owner_authorization_poll_attempts(device_code_hash, attempted_at);
                CREATE TABLE IF NOT EXISTS owner_authorization_poll_sources (
                    source_hash TEXT NOT NULL,
                    attempted_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_owner_authorization_poll_source_window
                    ON owner_authorization_poll_sources(source_hash, attempted_at);
                CREATE TABLE IF NOT EXISTS owner_authorization_begin_sources (
                    source_hash TEXT NOT NULL,
                    attempted_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_owner_authorization_begin_source_window
                    ON owner_authorization_begin_sources(source_hash, attempted_at);
                CREATE TRIGGER IF NOT EXISTS trg_owner_auth_request_binding_immutable
                BEFORE UPDATE OF transaction_id,device_code_hash,user_code_hash,server_origin,
                    client_name,public_key,public_key_fingerprint,requested_scopes_json,created_at,expires_at
                ON owner_authorization_requests
                BEGIN SELECT RAISE(ABORT,'owner authorization request binding is immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_owner_grant_identity_immutable
                BEFORE UPDATE OF grant_id,owner_id,transaction_id,server_origin,public_key,
                    public_key_fingerprint,scopes_json,token_hash,created_at,expires_at
                ON owner_device_grants
                BEGIN SELECT RAISE(ABORT,'owner grant identity is immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_owner_grant_no_delete
                BEFORE DELETE ON owner_device_grants
                BEGIN SELECT RAISE(ABORT,'owner grants are retained for audit'); END;
            """)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return _DBConnection(db)

    def _now(self):
        value = self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("clock_must_return_aware_datetime")
        return value.astimezone(timezone.utc)

    @staticmethod
    def _scopes(scopes):
        if not isinstance(scopes, (tuple, list, set, frozenset)) or not scopes:
            raise ValueError("authorization_scopes_required")
        if any(not isinstance(x, str) or x not in _ALLOWED_SCOPES for x in scopes):
            raise ValueError("authorization_scope_invalid")
        values = tuple(sorted(set(scopes)))
        if len(values) != len(scopes):
            raise ValueError("authorization_scope_invalid")
        return values

    @staticmethod
    def _owner(owner_id):
        if not isinstance(owner_id, str) or not 1 <= len(owner_id) <= 128 or not owner_id.strip():
            raise ValueError("authenticated_owner_required")
        return owner_id

    def begin(self, *, server_origin: str, client_name: str, public_key: bytes,
              requested_scopes, verification_uri: str) -> PendingOwnerAuthorization:
        origin = _origin(server_origin)
        scopes = self._scopes(requested_scopes)
        if not isinstance(client_name, str) or not 1 <= len(client_name.strip()) <= _MAX_CLIENT_NAME or any(ord(c) < 32 for c in client_name):
            raise ValueError("client_name_invalid")
        if not isinstance(public_key, bytes) or len(public_key) != 32:
            raise ValueError("ed25519_public_key_invalid")
        if Ed25519PublicKey is None:
            raise RuntimeError("cryptography_dependency_required")
        try:
            Ed25519PublicKey.from_public_bytes(public_key)
        except Exception:
            raise ValueError("ed25519_public_key_invalid") from None
        uri = urlsplit(verification_uri)
        if uri.scheme != "https" or _origin(f"{uri.scheme}://{uri.netloc}") != origin or uri.username or uri.password or uri.fragment:
            raise ValueError("verification_uri_must_be_same_origin_https")
        transaction_id = secrets.token_urlsafe(18)
        device_code = secrets.token_urlsafe(32)
        user_code = "-".join("".join(secrets.choice(_CODE_ALPHABET) for _ in range(4)) for _ in range(3))
        fingerprint = hashlib.sha256(public_key).hexdigest()
        now = self._now()
        expires = now + timedelta(seconds=self.request_ttl_seconds)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM owner_authorization_requests WHERE state IN ('expired','denied','redeemed') AND expires_at<?",
                       (_stamp(now - timedelta(days=1)),))
            db.execute("""
                INSERT INTO owner_authorization_requests
                (transaction_id,device_code_hash,user_code_hash,server_origin,client_name,
                 public_key,public_key_fingerprint,requested_scopes_json,state,created_at,expires_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)
            """, (transaction_id, hashlib.sha256(device_code.encode("ascii")).hexdigest(),
                  hashlib.sha256(user_code.encode("ascii")).hexdigest(), origin, client_name.strip(),
                  public_key, fingerprint, json.dumps(scopes), "pending", _stamp(now), _stamp(expires)))
        return PendingOwnerAuthorization(transaction_id, device_code, user_code,
                                         verification_uri, _stamp(expires), 5)

    def allow_owner_code_attempt(self, *, authenticated_owner_id: str,
                                 max_attempts: int = 10, window_seconds: int = 60) -> bool:
        """Persistently throttle owner-code guesses across workers and restarts."""
        owner_id = self._owner(authenticated_owner_id)
        if (isinstance(max_attempts, bool) or not isinstance(max_attempts, int)
                or not 1 <= max_attempts <= 100
                or isinstance(window_seconds, bool) or not isinstance(window_seconds, int)
                or not 1 <= window_seconds <= 3600):
            raise ValueError("owner_code_rate_limit_invalid")
        now = self._now()
        issued_at = int(now.timestamp())
        owner_hash = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM owner_authorization_attempts WHERE attempted_at<?",
                       (issued_at - window_seconds,))
            attempts = db.execute(
                "SELECT COUNT(*) FROM owner_authorization_attempts WHERE owner_hash=? AND attempted_at>=?",
                (owner_hash, issued_at - window_seconds),
            ).fetchone()[0]
            if attempts >= max_attempts:
                return False
            db.execute(
                "INSERT INTO owner_authorization_attempts(owner_hash,attempted_at) VALUES(?,?)",
                (owner_hash, issued_at),
            )
        return True

    def allow_begin_source_attempt(self, *, peer_ip: str,
                                   max_attempts: int = 20,
                                   max_total_attempts: int = 600,
                                   window_seconds: int = 60) -> bool:
        """Persistently throttle public device-flow enrollment by source IP."""
        try:
            canonical_ip = ipaddress.ip_address(peer_ip).compressed
        except (TypeError, ValueError):
            raise ValueError("peer_ip_invalid") from None
        if (isinstance(max_attempts, bool) or not isinstance(max_attempts, int)
                or not 1 <= max_attempts <= 100
                or isinstance(max_total_attempts, bool) or not isinstance(max_total_attempts, int)
                or not 1 <= max_total_attempts <= 10000
                or isinstance(window_seconds, bool) or not isinstance(window_seconds, int)
                or not 1 <= window_seconds <= 3600):
            raise ValueError("begin_rate_limit_invalid")
        now = int(self._now().timestamp())
        source_hash = hashlib.sha256(canonical_ip.encode("ascii")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM owner_authorization_begin_sources WHERE attempted_at<?",
                       (now - window_seconds,))
            source_count = db.execute(
                "SELECT COUNT(*) FROM owner_authorization_begin_sources WHERE source_hash=? AND attempted_at>=?",
                (source_hash, now - window_seconds),
            ).fetchone()[0]
            total_count = db.execute(
                "SELECT COUNT(*) FROM owner_authorization_begin_sources WHERE attempted_at>=?",
                (now - window_seconds,),
            ).fetchone()[0]
            if source_count >= max_attempts or total_count >= max_total_attempts:
                return False
            db.execute(
                "INSERT INTO owner_authorization_begin_sources(source_hash,attempted_at) VALUES(?,?)",
                (source_hash, now),
            )
        return True

    def allow_poll_source_attempt(self, *, peer_ip: str,
                                  max_attempts: int = 120,
                                  max_total_attempts: int = 6000,
                                  window_seconds: int = 60) -> bool:
        """Persistently throttle poll traffic by the ASGI peer address.

        Callers must use the transport peer, never an untrusted forwarding header.
        Only a one-way address digest is stored.
        """
        if not isinstance(peer_ip, str):
            raise ValueError("poll_source_invalid")
        try:
            canonical_ip = ipaddress.ip_address(peer_ip).compressed
        except ValueError:
            raise ValueError("poll_source_invalid") from None
        if (isinstance(max_attempts, bool) or not isinstance(max_attempts, int)
                or not 1 <= max_attempts <= 1000
                or isinstance(max_total_attempts, bool) or not isinstance(max_total_attempts, int)
                or not 1 <= max_total_attempts <= 100000
                or isinstance(window_seconds, bool) or not isinstance(window_seconds, int)
                or not 1 <= window_seconds <= 3600):
            raise ValueError("poll_source_rate_limit_invalid")
        now = self._now()
        issued_at = int(now.timestamp())
        source_hash = hashlib.sha256(canonical_ip.encode("ascii")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "DELETE FROM owner_authorization_poll_sources WHERE attempted_at<?",
                (issued_at - window_seconds,),
            )
            attempts = db.execute(
                "SELECT COUNT(*) FROM owner_authorization_poll_sources "
                "WHERE source_hash=? AND attempted_at>=?",
                (source_hash, issued_at - window_seconds),
            ).fetchone()[0]
            total_attempts = db.execute(
                "SELECT COUNT(*) FROM owner_authorization_poll_sources WHERE attempted_at>=?",
                (issued_at - window_seconds,),
            ).fetchone()[0]
            if attempts >= max_attempts or total_attempts >= max_total_attempts:
                return False
            db.execute(
                "INSERT INTO owner_authorization_poll_sources(source_hash,attempted_at) "
                "VALUES(?,?)",
                (source_hash, issued_at),
            )
        return True

    def poll(self, *, device_code: str, max_attempts: int = 30,
             window_seconds: int = 60) -> dict[str, str | int]:
        """Return only device-flow status; never return owner or grant credentials."""
        if (not isinstance(device_code, str) or not 32 <= len(device_code) <= 256
                or not device_code.isascii()):
            raise OwnerDeviceAuthorizationError("authorization_not_available")
        if (isinstance(max_attempts, bool) or not isinstance(max_attempts, int)
                or not 1 <= max_attempts <= 120
                or isinstance(window_seconds, bool) or not isinstance(window_seconds, int)
                or not 1 <= window_seconds <= 3600):
            raise ValueError("poll_rate_limit_invalid")
        now = self._now()
        issued_at = int(now.timestamp())
        code_hash = hashlib.sha256(device_code.encode("ascii")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # Resolve the high-entropy capability before recording a poll. Unknown
            # guesses must not create durable rows, otherwise random-code floods
            # can grow the rate-limit table without bound.
            row = db.execute(
                "SELECT state,expires_at FROM owner_authorization_requests WHERE device_code_hash=?",
                (code_hash,),
            ).fetchone()
            if row is None:
                raise OwnerDeviceAuthorizationError("authorization_not_available")
            db.execute("DELETE FROM owner_authorization_poll_attempts WHERE attempted_at<?",
                       (issued_at - window_seconds,))
            attempts = db.execute(
                "SELECT COUNT(*) FROM owner_authorization_poll_attempts WHERE device_code_hash=? AND attempted_at>=?",
                (code_hash, issued_at - window_seconds),
            ).fetchone()[0]
            if attempts >= max_attempts:
                return {"status": "slow_down", "interval_seconds": 10}
            db.execute(
                "INSERT INTO owner_authorization_poll_attempts(device_code_hash,attempted_at) VALUES(?,?)",
                (code_hash, issued_at),
            )
            if row["state"] in {"pending", "approved"} and row["expires_at"] <= _stamp(now):
                db.execute(
                    "UPDATE owner_authorization_requests SET state='expired' WHERE device_code_hash=? AND state IN ('pending','approved')",
                    (code_hash,),
                )
                state = "expired"
            else:
                state = row["state"]
            status = {
                "pending": "authorization_pending",
                "approved": "authorization_approved",
                "denied": "access_denied",
                "redeemed": "already_redeemed",
                "expired": "expired_token",
            }[state]
            return {
                "status": status,
                "expires_at": row["expires_at"],
                "interval_seconds": 5,
            }

    def approve(self, *, user_code: str, authenticated_owner_id: str,
                approved_scopes, confirm: bool = False) -> None:
        owner_id = self._owner(authenticated_owner_id)
        scopes = self._scopes(approved_scopes)
        if confirm is not True:
            raise OwnerDeviceAuthorizationError("explicit_owner_confirmation_required")
        if not isinstance(user_code, str) or not re.fullmatch(r"[A-Z2-9]{4}(?:-[A-Z2-9]{4}){2}", user_code):
            raise OwnerDeviceAuthorizationError("authorization_not_available")
        now = self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM owner_authorization_requests WHERE user_code_hash=?",
                             (hashlib.sha256(user_code.encode("ascii")).hexdigest(),)).fetchone()
            if row is None or row["state"] != "pending" or row["expires_at"] <= _stamp(now):
                raise OwnerDeviceAuthorizationError("authorization_not_available")
            requested = tuple(json.loads(row["requested_scopes_json"]))
            if not set(scopes).issubset(requested):
                raise OwnerDeviceAuthorizationError("approved_scope_exceeds_request")
            db.execute("""
                UPDATE owner_authorization_requests SET owner_id=?,approved_scopes_json=?,
                    approved_at=?,state='approved'
                WHERE transaction_id=? AND state='pending'
            """, (owner_id, json.dumps(scopes), _stamp(now), row["transaction_id"]))
            db.execute("INSERT INTO owner_authorization_decisions "
                       "(transaction_id,event_type,owner_id,occurred_at) VALUES(?,?,?,?)",
                       (row["transaction_id"], "approved", owner_id, _stamp(now)))

    def deny(self, *, user_code: str, authenticated_owner_id: str, confirm: bool = False) -> None:
        owner_id = self._owner(authenticated_owner_id)
        if confirm is not True:
            raise OwnerDeviceAuthorizationError("explicit_owner_confirmation_required")
        if not isinstance(user_code, str) or not re.fullmatch(r"[A-Z2-9]{4}(?:-[A-Z2-9]{4}){2}", user_code):
            raise OwnerDeviceAuthorizationError("authorization_not_available")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT transaction_id,state,expires_at FROM owner_authorization_requests WHERE user_code_hash=?",
                             (hashlib.sha256(user_code.encode("ascii")).hexdigest(),)).fetchone()
            if row is None or row["state"] != "pending" or row["expires_at"] <= _stamp(self._now()):
                raise OwnerDeviceAuthorizationError("authorization_not_available")
            db.execute("UPDATE owner_authorization_requests SET owner_id=?,state='denied' WHERE transaction_id=? AND state='pending'",
                       (owner_id, row["transaction_id"]))
            db.execute("INSERT INTO owner_authorization_decisions "
                       "(transaction_id,event_type,owner_id,occurred_at) VALUES(?,?,?,?)",
                       (row["transaction_id"], "denied", owner_id, _stamp(self._now())))

    def redeem(self, *, device_code: str, signature: bytes) -> OwnerDeviceGrant:
        if (not isinstance(device_code, str) or not device_code.isascii()
                or not 32 <= len(device_code) <= 256
                or not isinstance(signature, bytes) or len(signature) != 64):
            raise OwnerDeviceAuthorizationError("authorization_not_available")
        now = self._now()
        code_hash = hashlib.sha256(device_code.encode("ascii")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM owner_authorization_requests WHERE device_code_hash=?", (code_hash,)).fetchone()
            if row is None or row["state"] != "approved" or row["expires_at"] <= _stamp(now):
                raise OwnerDeviceAuthorizationError("authorization_not_available")
            try:
                Ed25519PublicKey.from_public_bytes(row["public_key"]).verify(
                    signature, owner_authorization_proof_bytes(
                        transaction_id=row["transaction_id"], device_code=device_code,
                        server_origin=row["server_origin"]))
            except (InvalidSignature, ValueError, TypeError):
                raise OwnerDeviceAuthorizationError("authorization_not_available") from None
            grant_id = secrets.token_urlsafe(18)
            access_token = secrets.token_urlsafe(32)
            expires = now + timedelta(seconds=self.access_ttl_seconds)
            scopes = tuple(json.loads(row["approved_scopes_json"]))
            db.execute("""
                INSERT INTO owner_device_grants
                (grant_id,owner_id,transaction_id,server_origin,public_key,public_key_fingerprint,
                 scopes_json,token_hash,created_at,expires_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)
            """, (grant_id, row["owner_id"], row["transaction_id"], row["server_origin"],
                  row["public_key"], row["public_key_fingerprint"], json.dumps(scopes),
                  hashlib.sha256(access_token.encode("ascii")).hexdigest(), _stamp(now), _stamp(expires)))
            db.execute("INSERT INTO owner_device_grant_events "
                       "(grant_id,event_type,owner_id,actor_owner_id,occurred_at) VALUES(?,?,?,?,?)",
                       (grant_id, "issued", row["owner_id"], row["owner_id"], _stamp(now)))
            db.execute("UPDATE owner_authorization_requests SET state='redeemed',redeemed_at=? WHERE transaction_id=? AND state='approved'",
                       (_stamp(now), row["transaction_id"]))
        return OwnerDeviceGrant(grant_id, access_token, row["owner_id"], row["server_origin"],
                                row["public_key_fingerprint"], scopes, _stamp(expires))

    @staticmethod
    def _request_path(path: str) -> str:
        if (not isinstance(path, str) or not path.startswith("/") or len(path) > 2048
                or not path.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in path)
                or any(c in path for c in "?#%\\\\") or "//" in path):
            raise ValueError("request_path_invalid")
        if any(segment in (".", "..") for segment in path.split("/")):
            raise ValueError("request_path_invalid")
        return path

    @staticmethod
    def request_proof_bytes(*, grant_id: str, challenge_id: str, nonce: str,
                            server_origin: str, method: str, path: str,
                            body_sha256: str, required_scope: str, issued_at: int) -> bytes:
        origin = _origin(server_origin)
        if not isinstance(grant_id, str) or not _ID.fullmatch(grant_id):
            raise ValueError("grant_id_invalid")
        if not isinstance(challenge_id, str) or not _ID.fullmatch(challenge_id):
            raise ValueError("challenge_id_invalid")
        if not isinstance(nonce, str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}", nonce):
            raise ValueError("nonce_invalid")
        if not isinstance(method, str) or method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            raise ValueError("request_method_invalid")
        path = OwnerDeviceAuthorizationStore._request_path(path)
        if not isinstance(body_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", body_sha256):
            raise ValueError("body_digest_invalid")
        if required_scope not in _ALLOWED_SCOPES:
            raise ValueError("authorization_scope_invalid")
        if isinstance(issued_at, bool) or not isinstance(issued_at, int) or issued_at < 0:
            raise ValueError("issued_at_invalid")
        payload = json.dumps({
            "body_sha256": body_sha256, "challenge_id": challenge_id,
            "domain": "YUKI-OWNER-GRANT-REQUEST-ED25519", "grant_id": grant_id,
            "issued_at": issued_at, "method": method, "nonce": nonce,
            "path": path, "required_scope": required_scope,
            "server_origin": origin, "version": 1,
        }, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
        return _REQUEST_DOMAIN + payload

    def issue_request_challenge(self, *, access_token: str, server_origin: str,
                                method: str, path: str, body: bytes,
                                required_scope: str) -> OwnerRequestChallenge:
        if not isinstance(access_token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}", access_token):
            raise OwnerDeviceAuthorizationError("authorization_not_available")
        origin = _origin(server_origin)
        if not isinstance(method, str) or method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            raise ValueError("request_method_invalid")
        path = self._request_path(path)
        if not isinstance(body, bytes) or len(body) > 1_048_576:
            raise ValueError("request_body_invalid")
        if not isinstance(required_scope, str) or required_scope not in _ALLOWED_SCOPES:
            raise ValueError("authorization_scope_invalid")
        now = self._now()
        issued_at = int(now.timestamp())
        expires = now + timedelta(seconds=_REQUEST_TTL)
        challenge_id, nonce = secrets.token_urlsafe(18), secrets.token_urlsafe(32)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            grant = db.execute("""
                SELECT * FROM owner_device_grants WHERE token_hash=? AND server_origin=?
                    AND revoked_at IS NULL AND expires_at>?
            """, (hashlib.sha256(access_token.encode("ascii")).hexdigest(), origin, _stamp(now))).fetchone()
            if grant is None or required_scope not in json.loads(grant["scopes_json"]):
                raise OwnerDeviceAuthorizationError("authorization_not_available")
            recent = db.execute("""
                SELECT COUNT(*) FROM owner_request_challenges
                WHERE grant_id=? AND issued_at>=?
            """, (grant["grant_id"], issued_at - 60)).fetchone()[0]
            if recent >= 30:
                raise OwnerDeviceAuthorizationError("request_challenge_rate_limited")
            db.execute("DELETE FROM owner_request_challenges WHERE expires_at<? OR consumed_at IS NOT NULL",
                       (_stamp(now - timedelta(minutes=5)),))
            db.execute("""
                INSERT INTO owner_request_challenges
                (challenge_id,grant_id,nonce_hash,server_origin,method,path,body_sha256,
                 required_scope,issued_at,expires_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)
            """, (challenge_id, grant["grant_id"],
                  hashlib.sha256(nonce.encode("ascii")).hexdigest(), origin, method, path,
                  hashlib.sha256(body).hexdigest(), required_scope, issued_at, _stamp(expires)))
        return OwnerRequestChallenge(challenge_id, nonce, issued_at, _stamp(expires))

    def verify_request(self, *, access_token: str, challenge_id: str, nonce: str,
                       issued_at: int, method: str, path: str, body: bytes,
                       required_scope: str, signature: bytes) -> OwnerGrantRecord:
        if (not isinstance(access_token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}", access_token)
                or not isinstance(signature, bytes) or len(signature) != 64
                or not isinstance(body, bytes) or len(body) > 1_048_576
                or not isinstance(nonce, str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}", nonce)
                or isinstance(issued_at, bool) or not isinstance(issued_at, int)
                or not isinstance(required_scope, str) or required_scope not in _ALLOWED_SCOPES
                or not isinstance(challenge_id, str) or not _ID.fullmatch(challenge_id)):
            raise OwnerDeviceAuthorizationError("authorization_not_available")
        try:
            path = self._request_path(path)
            if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                raise ValueError("request_method_invalid")
        except (TypeError, ValueError):
            raise OwnerDeviceAuthorizationError("authorization_not_available") from None
        now = self._now()
        token_hash = hashlib.sha256(access_token.encode("ascii")).hexdigest()
        body_hash = hashlib.sha256(body).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            grant = db.execute("""
                SELECT * FROM owner_device_grants WHERE token_hash=? AND revoked_at IS NULL AND expires_at>?
            """, (token_hash, _stamp(now))).fetchone()
            challenge = db.execute("SELECT * FROM owner_request_challenges WHERE challenge_id=?",
                                   (challenge_id,)).fetchone()
            if (grant is None or challenge is None or challenge["grant_id"] != grant["grant_id"]
                    or challenge["consumed_at"] is not None or challenge["expires_at"] <= _stamp(now)
                    or challenge["server_origin"] != grant["server_origin"]
                    or challenge["method"] != method or challenge["path"] != path
                    or challenge["body_sha256"] != body_hash
                    or challenge["required_scope"] != required_scope
                    or challenge["issued_at"] != issued_at
                    or hashlib.sha256(nonce.encode("ascii")).hexdigest() != challenge["nonce_hash"]
                    or required_scope not in json.loads(grant["scopes_json"])
                    or abs(int(now.timestamp()) - issued_at) > _REQUEST_TTL):
                raise OwnerDeviceAuthorizationError("authorization_not_available")
            proof = self.request_proof_bytes(
                grant_id=grant["grant_id"], challenge_id=challenge_id, nonce=nonce,
                server_origin=grant["server_origin"], method=method, path=path,
                body_sha256=body_hash, required_scope=required_scope, issued_at=issued_at)
            try:
                Ed25519PublicKey.from_public_bytes(grant["public_key"]).verify(signature, proof)
            except (InvalidSignature, ValueError, TypeError):
                raise OwnerDeviceAuthorizationError("authorization_not_available") from None
            changed = db.execute("""
                UPDATE owner_request_challenges SET consumed_at=?
                WHERE challenge_id=? AND consumed_at IS NULL
            """, (_stamp(now), challenge_id)).rowcount
            if changed != 1:
                raise OwnerDeviceAuthorizationError("authorization_not_available")
            request = db.execute("SELECT client_name FROM owner_authorization_requests WHERE transaction_id=?",
                                 (grant["transaction_id"],)).fetchone()
        return OwnerGrantRecord(
            grant["grant_id"], grant["owner_id"], request["client_name"],
            grant["server_origin"], grant["public_key_fingerprint"],
            tuple(json.loads(grant["scopes_json"])), grant["created_at"],
            grant["expires_at"], grant["revoked_at"])

    def revoke(self, *, authenticated_owner_id: str, grant_id: str, confirm: bool = False) -> bool:
        owner_id = self._owner(authenticated_owner_id)
        if confirm is not True:
            raise OwnerDeviceAuthorizationError("explicit_owner_confirmation_required")
        if not isinstance(grant_id, str) or not _ID.fullmatch(grant_id):
            return False
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            revoked_at = _stamp(self._now())
            changed = db.execute("""
                UPDATE owner_device_grants SET revoked_at=?,revoke_reason='owner_revoked'
                WHERE owner_id=? AND grant_id=? AND revoked_at IS NULL
            """, (revoked_at, owner_id, grant_id)).rowcount
            if changed == 1:
                # Revocation and challenge cleanup share the grant database
                # transaction: no outstanding challenge survives a committed
                # owner revocation.
                db.execute(
                    "DELETE FROM owner_request_challenges WHERE grant_id=?",
                    (grant_id,),
                )
                db.execute("INSERT INTO owner_device_grant_events "
                           "(grant_id,event_type,owner_id,actor_owner_id,occurred_at) VALUES(?,?,?,?,?)",
                           (grant_id, "revoked", owner_id, owner_id, revoked_at))
        return changed == 1

    def list_authorization_decisions(
        self, *, authenticated_owner_id: str,
        transaction_id: str | None = None,
    ) -> tuple[OwnerAuthorizationDecisionEvent, ...]:
        owner_id = self._owner(authenticated_owner_id)
        if transaction_id is not None and (
            not isinstance(transaction_id, str) or not _ID.fullmatch(transaction_id)
        ):
            return ()
        with self._connect() as db:
            if transaction_id is None:
                rows = db.execute("""
                    SELECT event_id,transaction_id,event_type,owner_id,occurred_at
                    FROM owner_authorization_decisions
                    WHERE owner_id=? ORDER BY event_id LIMIT 500
                """, (owner_id,)).fetchall()
            else:
                rows = db.execute("""
                    SELECT event_id,transaction_id,event_type,owner_id,occurred_at
                    FROM owner_authorization_decisions
                    WHERE owner_id=? AND transaction_id=? ORDER BY event_id
                """, (owner_id, transaction_id)).fetchall()
        return tuple(OwnerAuthorizationDecisionEvent(
            row["event_id"], row["transaction_id"], row["event_type"],
            row["owner_id"], row["occurred_at"]) for row in rows)

    def list_grant_events(self, *, authenticated_owner_id: str,
                          grant_id: str | None = None) -> tuple[OwnerGrantAuditEvent, ...]:
        owner_id = self._owner(authenticated_owner_id)
        if grant_id is not None and (not isinstance(grant_id, str) or not _ID.fullmatch(grant_id)):
            return ()
        with self._connect() as db:
            if grant_id is None:
                rows = db.execute("""
                    SELECT event_id,grant_id,event_type,owner_id,actor_owner_id,occurred_at
                    FROM owner_device_grant_events WHERE owner_id=? ORDER BY event_id LIMIT 500
                """, (owner_id,)).fetchall()
            else:
                rows = db.execute("""
                    SELECT event_id,grant_id,event_type,owner_id,actor_owner_id,occurred_at
                    FROM owner_device_grant_events
                    WHERE owner_id=? AND grant_id=? ORDER BY event_id
                """, (owner_id, grant_id)).fetchall()
        return tuple(OwnerGrantAuditEvent(
            row["event_id"], row["grant_id"], row["event_type"], row["owner_id"],
            row["actor_owner_id"], row["occurred_at"]) for row in rows)

    def list_grants(self, *, authenticated_owner_id: str) -> tuple[OwnerGrantRecord, ...]:
        owner_id = self._owner(authenticated_owner_id)
        with self._connect() as db:
            rows = db.execute("""
                SELECT g.*,r.client_name FROM owner_device_grants g
                JOIN owner_authorization_requests r USING(transaction_id)
                WHERE g.owner_id=? ORDER BY g.created_at DESC LIMIT 100
            """, (owner_id,)).fetchall()
        return tuple(OwnerGrantRecord(
            row["grant_id"], row["owner_id"], row["client_name"], row["server_origin"],
            row["public_key_fingerprint"], tuple(json.loads(row["scopes_json"])),
            row["created_at"], row["expires_at"], row["revoked_at"]) for row in rows)


class _DBConnection:
    def __init__(self, db):
        self.db = db
    def __enter__(self):
        return self.db
    def __exit__(self, exc_type, exc, tb):
        try:
            self.db.commit() if exc_type is None else self.db.rollback()
        finally:
            self.db.close()
        return False
