"""Owner-bound pairing and proof-of-possession for trusted Yuki devices.

Pairing codes and legacy bearer credentials are stored as hashes. Cryptographic
devices store only an Ed25519 public key and short-lived challenge metadata;
their private keys remain on the device. The embedding API must authenticate
the owner, deliver pairing codes securely, and require HTTPS off loopback.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import re
import secrets
import sqlite3
import uuid
from pathlib import Path

from core.sqlite_file_security import prepare_private_sqlite_path

try:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
except ImportError:
    InvalidSignature = Exception
    Ed25519PublicKey = None


_NAME_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,80}$")


def _now():
    return datetime.now(timezone.utc)


def _stamp(value):
    return value.astimezone(timezone.utc).isoformat()


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class PairingChallenge:
    code: str
    expires_at: str


@dataclass(frozen=True)
class PairedDevice:
    device_id: str
    owner_id: str
    name: str
    created_at: str
    last_seen_at: str | None


@dataclass(frozen=True)
class DeviceAuthChallenge:
    challenge_id: str
    message: bytes
    expires_at: str


@dataclass(frozen=True)
class DeviceCredential:
    token: str
    device: PairedDevice


class DevicePairingError(PermissionError):
    """Generic invalid/expired/reused pairing or device credential."""


class DevicePairingRateLimitError(DevicePairingError):
    """An owner or device exceeded a bounded challenge-issuance rate."""


class DevicePairingService:
    """Issue one-time pairing codes and authenticate legacy or signed devices."""

    def __init__(self, database_path: str | Path, *, pairing_ttl_seconds: int = 180):
        if isinstance(pairing_ttl_seconds, bool) or not isinstance(pairing_ttl_seconds, int) or not 30 <= pairing_ttl_seconds <= 600:
            raise ValueError("pairing_ttl_seconds must be between 30 and 600")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.pairing_ttl_seconds = pairing_ttl_seconds
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS device_pairing_challenges (
                    code_hash TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS paired_devices (
                    device_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    last_seen_at TEXT,
                    revoked_at TEXT
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_paired_devices_owner ON paired_devices(owner_id, created_at)")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(paired_devices)")}
            if "public_key" not in columns:
                db.execute("ALTER TABLE paired_devices ADD COLUMN public_key BLOB")
            db.execute("CREATE TABLE IF NOT EXISTS device_auth_challenges (challenge_id TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES paired_devices(device_id), challenge BLOB NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, consumed_at TEXT)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_device_auth_challenges_expiry ON device_auth_challenges(expires_at)")

    def _connect(self):
        return _Connection(sqlite3.connect(self.database_path, timeout=5.0))

    @staticmethod
    def _owner(owner_id):
        if not isinstance(owner_id, str) or not 1 <= len(owner_id) <= 128 or not owner_id.strip():
            raise ValueError("owner_id must be non-empty text of at most 128 characters")
        return owner_id

    @staticmethod
    def _name(name):
        if not isinstance(name, str) or not _NAME_RE.fullmatch(name.strip()):
            raise ValueError("device name must contain 1-80 printable characters")
        return name.strip()

    @staticmethod
    def _device(row):
        return PairedDevice(
            device_id=row["device_id"], owner_id=row["owner_id"], name=row["name"],
            created_at=row["created_at"], last_seen_at=row["last_seen_at"],
        )

    def create_pairing_challenge(self, owner_id: str) -> PairingChallenge:
        """Create a one-time code; caller must show it only to the authenticated owner."""
        owner_id = self._owner(owner_id)
        code = secrets.token_urlsafe(32)
        now = _now()
        expires = now + timedelta(seconds=self.pairing_ttl_seconds)
        with self._connect() as db:
            # Serialize issuance so concurrent owner requests cannot race the limit.
            db.execute("BEGIN IMMEDIATE")
            cutoff = _stamp(now - timedelta(seconds=60))
            recent = db.execute(
                "SELECT COUNT(*) FROM device_pairing_challenges WHERE owner_id=? AND created_at>?",
                (owner_id, cutoff),
            ).fetchone()[0]
            if recent >= 10:
                raise DevicePairingRateLimitError("Owner pairing challenge rate limit exceeded.")
            db.execute(
                "INSERT INTO device_pairing_challenges(code_hash,owner_id,created_at,expires_at) VALUES(?,?,?,?)",
                (_digest(code), owner_id, _stamp(now), _stamp(expires)),
            )
            # Bound abandoned challenges per owner; expired rows are not credentials.
            db.execute("""
                DELETE FROM device_pairing_challenges
                WHERE owner_id=? AND (expires_at<=? OR code_hash IN (
                    SELECT code_hash FROM device_pairing_challenges
                    WHERE owner_id=? ORDER BY created_at DESC LIMIT -1 OFFSET 10
                ))
            """, (owner_id, _stamp(now), owner_id))
        return PairingChallenge(code=code, expires_at=_stamp(expires))

    def pair_device(self, code: str, name: str, *, public_key: bytes | None = None) -> DeviceCredential:
        """Consume a challenge exactly once and return a bearer token only once."""
        if not isinstance(code, str) or not 20 <= len(code) <= 128:
            raise DevicePairingError("Invalid or expired pairing challenge.")
        try:
            code.encode("ascii")
        except UnicodeEncodeError as exc:
            raise DevicePairingError("Invalid or expired pairing challenge.") from exc
        name = self._name(name)
        if public_key is not None:
            if not isinstance(public_key, bytes) or len(public_key) != 32:
                raise ValueError("Ed25519 device public key must be exactly 32 raw bytes")
            if Ed25519PublicKey is None:
                raise RuntimeError("cryptography_extra_required_for_signed_device_identity")
        now = _now()
        code_hash = _digest(code)
        token = secrets.token_urlsafe(32)
        device_id = "dev_" + uuid.uuid4().hex
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT owner_id, expires_at, consumed_at
                FROM device_pairing_challenges WHERE code_hash=?
            """, (code_hash,)).fetchone()
            if row is None or row["consumed_at"] is not None or row["expires_at"] <= _stamp(now):
                raise DevicePairingError("Invalid or expired pairing challenge.")
            changed = db.execute("""
                UPDATE device_pairing_challenges SET consumed_at=?
                WHERE code_hash=? AND consumed_at IS NULL AND expires_at>?
            """, (_stamp(now), code_hash, _stamp(now))).rowcount
            if changed != 1:
                raise DevicePairingError("Invalid or expired pairing challenge.")
            db.execute("""
                INSERT INTO paired_devices(device_id,owner_id,name,token_hash,created_at,public_key)
                VALUES(?,?,?,?,?,?)
            """, (device_id, row["owner_id"], name, _digest(token), _stamp(now), public_key))
            device_row = db.execute(
                "SELECT * FROM paired_devices WHERE device_id=?", (device_id,)
            ).fetchone()
        return DeviceCredential(token=token if public_key is None else "", device=self._device(device_row))

    def authenticate_device_in_transaction(self, db, token: str) -> PairedDevice | None:
        """Resolve and touch a device using the caller's active SQLite transaction.

        Inference job claims/completions use this against the same database as
        revocation so credential validation and the state transition serialize.
        """
        if not isinstance(token, str) or not 20 <= len(token) <= 256:
            return None
        try:
            token.encode("ascii")
        except UnicodeEncodeError:
            return None
        row = db.execute("""
            SELECT * FROM paired_devices
            WHERE token_hash=? AND revoked_at IS NULL AND public_key IS NULL
        """, (_digest(token),)).fetchone()
        if row is None:
            return None
        now = _stamp(_now())
        db.execute("UPDATE paired_devices SET last_seen_at=? WHERE device_id=? AND revoked_at IS NULL",
                   (now, row["device_id"]))
        updated = db.execute("SELECT * FROM paired_devices WHERE device_id=? AND revoked_at IS NULL",
                             (row["device_id"],)).fetchone()
        return self._device(updated) if updated is not None else None

    def authenticate_device(self, token: str) -> PairedDevice | None:
        """Resolve a device token without returning its stored hash or owner secrets."""
        with self._connect() as db:
            return self.authenticate_device_in_transaction(db, token)

    def create_device_auth_challenge(self, device_id: str, *, ttl_seconds: int = 60) -> DeviceAuthChallenge:
        """Issue a fresh challenge for a device enrolled with an Ed25519 public key."""
        if Ed25519PublicKey is None:
            raise RuntimeError("cryptography_extra_required_for_signed_device_identity")
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            raise DevicePairingError("Invalid device identity.")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 15 <= ttl_seconds <= 180:
            raise ValueError("ttl_seconds must be between 15 and 180")
        now = _now()
        challenge_id = "dch_" + uuid.uuid4().hex
        nonce = secrets.token_bytes(32)
        expires = now + timedelta(seconds=ttl_seconds)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT 1 FROM paired_devices WHERE device_id=? AND revoked_at IS NULL AND public_key IS NOT NULL", (device_id,)).fetchone()
            if row is None:
                raise DevicePairingError("Invalid device identity.")
            cutoff = _stamp(now - timedelta(seconds=60))
            recent = db.execute("SELECT COUNT(*) FROM device_auth_challenges WHERE device_id=? AND created_at>?", (device_id, cutoff)).fetchone()[0]
            if recent >= 20:
                raise DevicePairingRateLimitError("Device challenge rate limit exceeded.")
            db.execute("DELETE FROM device_auth_challenges WHERE device_id=? AND expires_at<=?", (device_id, _stamp(now)))
            db.execute("DELETE FROM device_auth_challenges WHERE device_id=? AND challenge_id IN (SELECT challenge_id FROM device_auth_challenges WHERE device_id=? AND consumed_at IS NULL ORDER BY created_at DESC LIMIT -1 OFFSET 9)", (device_id, device_id))
            db.execute("INSERT INTO device_auth_challenges(challenge_id,device_id,challenge,created_at,expires_at) VALUES(?,?,?,?,?)", (challenge_id, device_id, nonce, _stamp(now), _stamp(expires)))
        message = b"YUKI-DEVICE-AUTH-ED25519\x00" + challenge_id.encode("ascii") + b"\x00" + device_id.encode("ascii") + b"\x00" + nonce
        return DeviceAuthChallenge(challenge_id, message, _stamp(expires))

    def authenticate_device_signature(self, device_id: str, challenge_id: str, signature: bytes, *, context: bytes = b"") -> PairedDevice:
        """Verify a device proof and atomically consume its challenge exactly once."""
        if Ed25519PublicKey is None:
            raise RuntimeError("cryptography_extra_required_for_signed_device_identity")
        if (
            not isinstance(device_id, str) or not re.fullmatch(r"dev_[0-9a-f]{32}", device_id)
            or not isinstance(challenge_id, str) or not re.fullmatch(r"dch_[0-9a-f]{32}", challenge_id)
            or not isinstance(signature, bytes) or len(signature) != 64
            or not isinstance(context, bytes) or len(context) > 4096
        ):
            raise DevicePairingError("Invalid device proof.")
        now = _now()
        with self._connect() as db:
            row = db.execute("SELECT c.challenge,c.expires_at,c.consumed_at,d.owner_id,d.name,d.created_at,d.public_key,d.revoked_at FROM device_auth_challenges c JOIN paired_devices d ON d.device_id=c.device_id WHERE c.challenge_id=? AND c.device_id=?", (challenge_id, device_id)).fetchone()
        if row is None or row["consumed_at"] is not None or row["revoked_at"] is not None or row["public_key"] is None or row["expires_at"] <= _stamp(now):
            raise DevicePairingError("Invalid device proof.")
        message = b"YUKI-DEVICE-AUTH-ED25519\x00" + challenge_id.encode("ascii") + b"\x00" + device_id.encode("ascii") + b"\x00" + bytes(row["challenge"]) + b"\x00HTTP\x00" + context
        try:
            Ed25519PublicKey.from_public_bytes(bytes(row["public_key"])).verify(signature, message)
        except (InvalidSignature, ValueError, TypeError, UnicodeEncodeError) as exc:
            raise DevicePairingError("Invalid device proof.") from exc
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT consumed_at,expires_at FROM device_auth_challenges WHERE challenge_id=? AND device_id=?", (challenge_id, device_id)).fetchone()
            active = db.execute("SELECT 1 FROM paired_devices WHERE device_id=? AND revoked_at IS NULL AND public_key=?", (device_id, row["public_key"])).fetchone()
            if current is None or current["consumed_at"] is not None or current["expires_at"] <= _stamp(_now()) or active is None:
                raise DevicePairingError("Invalid device proof.")
            changed = db.execute("UPDATE device_auth_challenges SET consumed_at=? WHERE challenge_id=? AND consumed_at IS NULL AND expires_at>?", (_stamp(_now()), challenge_id, _stamp(_now()))).rowcount
            if changed != 1:
                raise DevicePairingError("Invalid device proof.")
            last_seen = _stamp(_now())
            db.execute("UPDATE paired_devices SET last_seen_at=? WHERE device_id=? AND revoked_at IS NULL", (last_seen, device_id))
        return PairedDevice(device_id, row["owner_id"], row["name"], row["created_at"], last_seen)
    def authenticate_signed_device_in_transaction(self, db, device_id: str) -> PairedDevice | None:
        """Recheck a cryptographic device's active status inside a caller transaction."""
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            return None
        row = db.execute(
            "SELECT * FROM paired_devices WHERE device_id=? AND revoked_at IS NULL AND public_key IS NOT NULL",
            (device_id,),
        ).fetchone()
        if row is None:
            return None
        now = _stamp(_now())
        db.execute("UPDATE paired_devices SET last_seen_at=? WHERE device_id=? AND revoked_at IS NULL", (now, device_id))
        updated = db.execute("SELECT * FROM paired_devices WHERE device_id=? AND revoked_at IS NULL", (device_id,)).fetchone()
        return self._device(updated) if updated is not None else None

    def owns_active_device_in_transaction(self, db, owner_id: str, device_id: str) -> bool:
        owner_id = self._owner(owner_id)
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            return False
        row = db.execute(
            "SELECT 1 FROM paired_devices WHERE device_id=? AND owner_id=? AND revoked_at IS NULL",
            (device_id, owner_id),
        ).fetchone()
        return row is not None

    def owns_active_device(self, owner_id: str, device_id: str) -> bool:
        """Check active device ownership using the pairing service's own database."""
        owner_id = self._owner(owner_id)
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            return False
        with self._connect() as db:
            row = db.execute(
                "SELECT 1 FROM paired_devices WHERE device_id=? AND owner_id=? AND revoked_at IS NULL",
                (device_id, owner_id),
            ).fetchone()
            return row is not None

    def list_devices(self, owner_id: str) -> list[PairedDevice]:
        owner_id = self._owner(owner_id)
        with self._connect() as db:
            rows = db.execute("""
                SELECT * FROM paired_devices
                WHERE owner_id=? AND revoked_at IS NULL ORDER BY created_at DESC LIMIT 100
            """, (owner_id,)).fetchall()
            return [self._device(row) for row in rows]

    def revoke_device(self, owner_id: str, device_id: str) -> bool:
        owner_id = self._owner(owner_id)
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            return False
        with self._connect() as db:
            changed = db.execute("""
                UPDATE paired_devices SET revoked_at=?
                WHERE owner_id=? AND device_id=? AND revoked_at IS NULL
            """, (_stamp(_now()), owner_id, device_id)).rowcount
            if changed == 1 and "device_auth_challenges" in {
                row["name"] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }:
                db.execute("DELETE FROM device_auth_challenges WHERE device_id=?", (device_id,))
            return changed == 1


class _Connection:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA busy_timeout=5000")
        self.connection.execute("PRAGMA foreign_keys=ON")
        return self.connection

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.connection.commit()
            else:
                self.connection.rollback()
        finally:
            self.connection.close()
        return False
