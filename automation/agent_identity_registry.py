"""Owner-scoped Ed25519 public-key registry for Yuki agent identities.

Only raw public keys and lifecycle metadata are stored. Private keys remain in
an OS credential store or hardware-backed signer. Every mutation requires a
trusted owner authorization callback and explicit confirmation.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import secrets
import sqlite3
from typing import Callable

from core.sqlite_file_security import prepare_private_sqlite_path
from automation.signed_delegation import _ID, _KEY_ID


class AgentIdentityError(ValueError):
    """Agent identity or signing-key lifecycle operation was rejected."""


class AgentIdentityRegistry:
    def __init__(
        self, database_path: str, *,
        authorize: Callable[[str, str, str], bool],
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ):
        if not callable(authorize) or not callable(clock):
            raise TypeError("trusted_authorizer_and_clock_required")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._authorize, self._clock = authorize, clock
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA busy_timeout=5000")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS agent_signing_keys (
                    owner_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    key_id TEXT NOT NULL,
                    public_key BLOB NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('active','retired','revoked')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(owner_id,agent_id,key_id)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_one_active_key
                ON agent_signing_keys(owner_id,agent_id) WHERE state='active';
                CREATE TABLE IF NOT EXISTS agent_key_rotations (
                    challenge_hash TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    old_key_id TEXT NOT NULL,
                    new_key_id TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_agent_key_rotations_identity
                ON agent_key_rotations(owner_id,agent_id);
                CREATE TABLE IF NOT EXISTS agent_key_rotation_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    old_key_id TEXT NOT NULL,
                    new_key_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    occurred_at TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS trg_agent_rotation_event_no_update
                BEFORE UPDATE ON agent_key_rotation_events
                BEGIN SELECT RAISE(ABORT,'agent_rotation_event_immutable'); END;
                CREATE TABLE IF NOT EXISTS agent_key_revocation_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    key_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    occurred_at TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS trg_agent_revocation_event_no_update
                BEFORE UPDATE ON agent_key_revocation_events
                BEGIN SELECT RAISE(ABORT,'agent_revocation_event_immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_agent_revocation_event_no_delete
                BEFORE DELETE ON agent_key_revocation_events
                BEGIN SELECT RAISE(ABORT,'agent_revocation_event_immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_agent_rotation_event_no_delete
                BEFORE DELETE ON agent_key_rotation_events
                BEGIN SELECT RAISE(ABORT,'agent_rotation_event_immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_agent_key_identity_immutable
                BEFORE UPDATE OF owner_id,agent_id,key_id,public_key,created_at
                ON agent_signing_keys
                BEGIN SELECT RAISE(ABORT,'agent_key_identity_immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_agent_key_no_delete
                BEFORE DELETE ON agent_signing_keys
                BEGIN SELECT RAISE(ABORT,'agent_key_delete_forbidden'); END;
                CREATE TRIGGER IF NOT EXISTS trg_agent_key_state_transition
                BEFORE UPDATE OF state ON agent_signing_keys
                WHEN NOT (
                    (OLD.state='retired' AND NEW.state IN ('active','revoked'))
                    OR (OLD.state='active' AND NEW.state IN ('retired','revoked'))
                )
                BEGIN SELECT RAISE(ABORT,'agent_key_state_transition_invalid'); END;
            """)

    def _now(self) -> str:
        value = self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise AgentIdentityError("identity_clock_must_be_timezone_aware")
        return value.astimezone(timezone.utc).isoformat()

    @staticmethod
    def _ids(owner_id: str, agent_id: str, key_id: str) -> None:
        if not isinstance(owner_id, str) or not _ID.fullmatch(owner_id):
            raise AgentIdentityError("invalid_owner_id")
        if not isinstance(agent_id, str) or not _ID.fullmatch(agent_id):
            raise AgentIdentityError("invalid_agent_id")
        if not isinstance(key_id, str) or not _KEY_ID.fullmatch(key_id):
            raise AgentIdentityError("invalid_key_id")

    def register(
        self, *, owner_id: str, agent_id: str, key_id: str,
        public_key, actor_id: str, confirm: bool = False,
    ) -> None:
        self._ids(owner_id, agent_id, key_id)
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            raise AgentIdentityError("invalid_actor_id")
        if confirm is not True:
            raise AgentIdentityError("explicit_confirmation_required")
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            if not isinstance(public_key, Ed25519PublicKey):
                raise TypeError
            raw = public_key.public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
        except Exception:
            raise AgentIdentityError("ed25519_public_key_required") from None
        if len(raw) != 32:
            raise AgentIdentityError("invalid_public_key_length")
        if self._authorize(actor_id, owner_id, "agent:identity:register") is not True:
            raise AgentIdentityError("identity_registration_not_authorized")
        now = self._now()
        try:
            with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
                db.execute("PRAGMA busy_timeout=5000")
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute(
                    "SELECT public_key,state FROM agent_signing_keys "
                    "WHERE owner_id=? AND agent_id=? AND key_id=?",
                    (owner_id, agent_id, key_id),
                ).fetchone()
                if existing is not None:
                    if existing[0] == raw and existing[1] != "revoked":
                        db.commit()
                        return
                    raise AgentIdentityError("key_id_already_registered")
                db.execute(
                    "INSERT INTO agent_signing_keys "
                    "(owner_id,agent_id,key_id,public_key,state,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (owner_id, agent_id, key_id, raw, "retired", now, now),
                )
                db.commit()
        except sqlite3.IntegrityError:
            raise AgentIdentityError("identity_registration_conflict") from None

    def activate(
        self, *, owner_id: str, agent_id: str, key_id: str,
        actor_id: str, confirm: bool = False,
    ) -> None:
        self._ids(owner_id, agent_id, key_id)
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            raise AgentIdentityError("invalid_actor_id")
        if confirm is not True:
            raise AgentIdentityError("explicit_confirmation_required")
        if self._authorize(actor_id, owner_id, "agent:identity:activate") is not True:
            raise AgentIdentityError("identity_activation_not_authorized")
        now = self._now()
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            target = db.execute(
                "SELECT state FROM agent_signing_keys WHERE owner_id=? AND agent_id=? AND key_id=?",
                (owner_id, agent_id, key_id),
            ).fetchone()
            if target is None or target[0] == "revoked":
                raise AgentIdentityError("signing_key_not_activatable")
            active = db.execute(
                "SELECT key_id FROM agent_signing_keys "
                "WHERE owner_id=? AND agent_id=? AND state='active'",
                (owner_id, agent_id),
            ).fetchone()
            if active is not None and active[0] != key_id:
                # Never let owner confirmation alone replace a live signing
                # identity. Rotation requires old-key and new-key possession
                # proofs in a dedicated, replay-protected protocol.
                raise AgentIdentityError("key_rotation_proof_required")
            db.execute(
                "UPDATE agent_signing_keys SET state='retired',updated_at=? "
                "WHERE owner_id=? AND agent_id=? AND state='active'",
                (now, owner_id, agent_id),
            )
            db.execute(
                "UPDATE agent_signing_keys SET state='active',updated_at=? "
                "WHERE owner_id=? AND agent_id=? AND key_id=?",
                (now, owner_id, agent_id, key_id),
            )
            db.commit()

    @staticmethod
    def rotation_proof_bytes(
        *, owner_id: str, agent_id: str, old_key_id: str,
        new_key_id: str, challenge: str,
    ) -> bytes:
        """Canonical domain-separated bytes both keys must sign."""
        AgentIdentityRegistry._ids(owner_id, agent_id, old_key_id)
        AgentIdentityRegistry._ids(owner_id, agent_id, new_key_id)
        if not isinstance(challenge, str) or not 32 <= len(challenge) <= 128:
            raise AgentIdentityError("invalid_rotation_challenge")
        payload = {
            "version": 1,
            "domain": "YUKI-AGENT-KEY-ROTATION-ED25519",
            "owner_id": owner_id,
            "agent_id": agent_id,
            "old_key_id": old_key_id,
            "new_key_id": new_key_id,
            "challenge": challenge,
        }
        return b"YUKI-AGENT-KEY-ROTATION-ED25519\x00" + json.dumps(
            payload, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")

    def begin_rotation(
        self, *, owner_id: str, agent_id: str, old_key_id: str,
        new_key_id: str, actor_id: str, confirm: bool = False,
        ttl_seconds: int = 300,
    ) -> tuple[str, str]:
        self._ids(owner_id, agent_id, old_key_id)
        self._ids(owner_id, agent_id, new_key_id)
        if old_key_id == new_key_id:
            raise AgentIdentityError("rotation_keys_must_differ")
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            raise AgentIdentityError("invalid_actor_id")
        if confirm is not True:
            raise AgentIdentityError("explicit_confirmation_required")
        if type(ttl_seconds) is not int or not 30 <= ttl_seconds <= 600:
            raise AgentIdentityError("invalid_rotation_ttl")
        if self._authorize(actor_id, owner_id, "agent:identity:rotate") is not True:
            raise AgentIdentityError("identity_rotation_not_authorized")
        now_dt = self._clock()
        now = self._now()
        expires_at = (now_dt.astimezone(timezone.utc) + timedelta(seconds=ttl_seconds)).isoformat()
        challenge = secrets.token_urlsafe(32)
        digest = hashlib.sha256(challenge.encode("ascii")).hexdigest()
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            active = db.execute(
                "SELECT key_id FROM agent_signing_keys WHERE owner_id=? AND agent_id=? AND state='active'",
                (owner_id, agent_id),
            ).fetchone()
            target = db.execute(
                "SELECT state FROM agent_signing_keys WHERE owner_id=? AND agent_id=? AND key_id=?",
                (owner_id, agent_id, new_key_id),
            ).fetchone()
            if active is None or active[0] != old_key_id:
                raise AgentIdentityError("active_rotation_source_mismatch")
            if target is None or target[0] != "retired":
                raise AgentIdentityError("rotation_target_not_registered_or_retired")
            db.execute(
                "DELETE FROM agent_key_rotations WHERE expires_at<=?",
                (now,),
            )
            existing = db.execute(
                "SELECT 1 FROM agent_key_rotations WHERE owner_id=? AND agent_id=?",
                (owner_id, agent_id),
            ).fetchone()
            if existing:
                raise AgentIdentityError("rotation_already_pending")
            db.execute(
                "INSERT INTO agent_key_rotations "
                "(challenge_hash,owner_id,agent_id,old_key_id,new_key_id,expires_at,created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (digest, owner_id, agent_id, old_key_id, new_key_id, expires_at, now),
            )
            db.commit()
        return challenge, expires_at

    def complete_rotation(
        self, *, owner_id: str, agent_id: str, old_key_id: str,
        new_key_id: str, challenge: str, old_signature: bytes,
        new_signature: bytes, actor_id: str, confirm: bool = False,
    ) -> None:
        self._ids(owner_id, agent_id, old_key_id)
        self._ids(owner_id, agent_id, new_key_id)
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            raise AgentIdentityError("invalid_actor_id")
        if confirm is not True:
            raise AgentIdentityError("explicit_confirmation_required")
        if self._authorize(actor_id, owner_id, "agent:identity:rotate") is not True:
            raise AgentIdentityError("identity_rotation_not_authorized")
        if not isinstance(challenge, str) or not 32 <= len(challenge) <= 128:
            raise AgentIdentityError("invalid_rotation_challenge")
        if not isinstance(old_signature, bytes) or len(old_signature) != 64:
            raise AgentIdentityError("invalid_old_key_proof")
        if not isinstance(new_signature, bytes) or len(new_signature) != 64:
            raise AgentIdentityError("invalid_new_key_proof")
        proof = self.rotation_proof_bytes(
            owner_id=owner_id, agent_id=agent_id, old_key_id=old_key_id,
            new_key_id=new_key_id, challenge=challenge,
        )
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        now = self._now()
        digest = hashlib.sha256(challenge.encode("ascii")).hexdigest()
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            pending = db.execute(
                "SELECT expires_at FROM agent_key_rotations WHERE challenge_hash=? "
                "AND owner_id=? AND agent_id=? AND old_key_id=? AND new_key_id=?",
                (digest, owner_id, agent_id, old_key_id, new_key_id),
            ).fetchone()
            if pending is None or pending[0] <= now:
                raise AgentIdentityError("rotation_challenge_unavailable")
            rows = db.execute(
                "SELECT key_id,public_key,state FROM agent_signing_keys "
                "WHERE owner_id=? AND agent_id=? AND key_id IN (?,?)",
                (owner_id, agent_id, old_key_id, new_key_id),
            ).fetchall()
            keys = {row[0]: row for row in rows}
            if (old_key_id not in keys or new_key_id not in keys
                    or keys[old_key_id][2] != "active"
                    or keys[new_key_id][2] != "retired"):
                raise AgentIdentityError("rotation_key_state_changed")
            try:
                Ed25519PublicKey.from_public_bytes(keys[old_key_id][1]).verify(old_signature, proof)
                Ed25519PublicKey.from_public_bytes(keys[new_key_id][1]).verify(new_signature, proof)
            except (InvalidSignature, ValueError):
                raise AgentIdentityError("rotation_proof_invalid") from None
            # The challenge, key transition, and audit event commit atomically.
            db.execute(
                "UPDATE agent_signing_keys SET state='retired',updated_at=? "
                "WHERE owner_id=? AND agent_id=? AND key_id=? AND state='active'",
                (now, owner_id, agent_id, old_key_id),
            )
            db.execute(
                "UPDATE agent_signing_keys SET state='active',updated_at=? "
                "WHERE owner_id=? AND agent_id=? AND key_id=? AND state='retired'",
                (now, owner_id, agent_id, new_key_id),
            )
            db.execute("DELETE FROM agent_key_rotations WHERE challenge_hash=?", (digest,))
            db.execute(
                "INSERT INTO agent_key_rotation_events "
                "(owner_id,agent_id,old_key_id,new_key_id,actor_id,occurred_at) "
                "VALUES (?,?,?,?,?,?)",
                (owner_id, agent_id, old_key_id, new_key_id, actor_id, now),
            )
            db.commit()

    def revoke(
        self, *, owner_id: str, agent_id: str, key_id: str,
        actor_id: str, confirm: bool = False,
    ) -> None:
        self._ids(owner_id, agent_id, key_id)
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            raise AgentIdentityError("invalid_actor_id")
        if confirm is not True:
            raise AgentIdentityError("explicit_confirmation_required")
        if self._authorize(actor_id, owner_id, "agent:identity:revoke") is not True:
            raise AgentIdentityError("identity_revocation_not_authorized")
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "UPDATE agent_signing_keys SET state='revoked',updated_at=? "
                "WHERE owner_id=? AND agent_id=? AND key_id=? AND state!='revoked'",
                (self._now(), owner_id, agent_id, key_id),
            )
            if cursor.rowcount != 1:
                raise AgentIdentityError("signing_key_not_found_or_already_revoked")
            db.execute(
                "INSERT INTO agent_key_revocation_events "
                "(owner_id,agent_id,key_id,actor_id,occurred_at) VALUES (?,?,?,?,?)",
                (owner_id, agent_id, key_id, actor_id, self._now()),
            )
            # A revoked source or target invalidates any in-flight rotation.
            db.execute(
                "DELETE FROM agent_key_rotations WHERE owner_id=? AND agent_id=? "
                "AND (old_key_id=? OR new_key_id=?)",
                (owner_id, agent_id, key_id, key_id),
            )
            db.commit()

    def resolve_public_key(self, owner_id: str, agent_id: str, key_id: str):
        """Return active/retired public keys; revoked keys are never trusted."""
        self._ids(owner_id, agent_id, key_id)
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
            row = db.execute(
                "SELECT public_key,state FROM agent_signing_keys "
                "WHERE owner_id=? AND agent_id=? AND key_id=?",
                (owner_id, agent_id, key_id),
            ).fetchone()
        if row is None or row[1] == "revoked":
            raise AgentIdentityError("trusted_signing_key_unavailable")
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            return Ed25519PublicKey.from_public_bytes(row[0])
        except Exception:
            raise AgentIdentityError("trusted_signing_key_invalid") from None

    def resolve_active_public_key(self, owner_id: str, agent_id: str, key_id: str):
        """Resolve only the current signing key for new delegated work."""
        self._ids(owner_id, agent_id, key_id)
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
            row = db.execute(
                "SELECT public_key FROM agent_signing_keys "
                "WHERE owner_id=? AND agent_id=? AND key_id=? AND state='active'",
                (owner_id, agent_id, key_id),
            ).fetchone()
        if row is None:
            raise AgentIdentityError("active_signing_key_unavailable")
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            return Ed25519PublicKey.from_public_bytes(row[0])
        except Exception:
            raise AgentIdentityError("trusted_signing_key_invalid") from None

    def inventory(self, *, owner_id: str, agent_id: str) -> tuple[dict, ...]:
        if not isinstance(owner_id, str) or not _ID.fullmatch(owner_id):
            raise AgentIdentityError("invalid_owner_id")
        if not isinstance(agent_id, str) or not _ID.fullmatch(agent_id):
            raise AgentIdentityError("invalid_agent_id")
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
            rows = db.execute(
                "SELECT key_id,state,created_at,updated_at FROM agent_signing_keys "
                "WHERE owner_id=? AND agent_id=? ORDER BY created_at,key_id",
                (owner_id, agent_id),
            ).fetchall()
        return tuple(
            {"key_id": row[0], "state": row[1], "created_at": row[2], "updated_at": row[3]}
            for row in rows
        )
