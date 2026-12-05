"""Signed, bounded delegation envelopes for specialist-agent task provenance.

Ed25519 private keys are injected by a trusted host key provider and are never
persisted here. A valid signature proves who signed the envelope; it does not
grant permissions, approve a task, or replace TaskRuntime authorization.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import base64
import hashlib
import json
import re
import secrets
import sqlite3
from typing import Callable, Protocol

from core.sqlite_file_security import prepare_private_sqlite_path

_DOMAIN = b"YUKI-DELEGATION-ENVELOPE-ED25519\x00"
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,127}$")
_KEY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_HEX = re.compile(r"^[a-f0-9]{64}$")
_MAX_TTL = timedelta(minutes=30)
_MAX_CLOCK_SKEW = timedelta(seconds=30)


class DelegationEnvelopeError(ValueError):
    """A delegation envelope is malformed, unauthentic, expired, or replayed."""


class PublicKeyResolver(Protocol):
    def __call__(self, owner_id: str, issuer_id: str, key_id: str): ...


@dataclass(frozen=True)
class DelegationEnvelope:
    schema_version: int
    issuer_id: str
    recipient_id: str
    owner_id: str
    task_id: str
    action_id: str
    permission_scope: tuple[str, ...]
    payload_sha256: str
    idempotency_key: str
    audience: str
    issued_at: str
    expires_at: str
    nonce: str
    key_id: str
    signature: str

    def unsigned_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "issuer_id": self.issuer_id,
            "recipient_id": self.recipient_id,
            "owner_id": self.owner_id,
            "task_id": self.task_id,
            "action_id": self.action_id,
            "permission_scope": list(self.permission_scope),
            "payload_sha256": self.payload_sha256,
            "idempotency_key": self.idempotency_key,
            "audience": self.audience,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "nonce": self.nonce,
            "key_id": self.key_id,
        }

    def to_dict(self) -> dict:
        result = self.unsigned_dict()
        result["signature"] = self.signature
        return result


def _canonical(value: dict) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise DelegationEnvelopeError("invalid_envelope_encoding") from None


def _identifier(value: str, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise DelegationEnvelopeError("invalid_" + field)
    return value


def _aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DelegationEnvelopeError(field + "_must_be_timezone_aware")
    return value.astimezone(timezone.utc)


def _timestamp(value: str, field: str) -> datetime:
    if not isinstance(value, str) or len(value) > 64:
        raise DelegationEnvelopeError("invalid_" + field)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise DelegationEnvelopeError("invalid_" + field) from None
    return _aware(parsed, field)


def _payload_digest(payload: bytes) -> str:
    if not isinstance(payload, bytes) or len(payload) > 32 * 1024:
        raise DelegationEnvelopeError("invalid_task_payload")
    return hashlib.sha256(payload).hexdigest()


class Ed25519DelegationSigner:
    """Issue signed envelopes using an injected cryptography Ed25519 private key."""

    def __init__(self, *, issuer_id: str, key_id: str, private_key):
        self.issuer_id = _identifier(issuer_id, "issuer_id")
        if not isinstance(key_id, str) or not _KEY_ID.fullmatch(key_id):
            raise DelegationEnvelopeError("invalid_key_id")
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        except ImportError:
            raise RuntimeError("cryptography_dependency_required") from None
        if not isinstance(private_key, Ed25519PrivateKey):
            raise TypeError("ed25519_private_key_required")
        self.key_id, self._private_key = key_id, private_key

    def issue(
        self, *, recipient_id: str, owner_id: str, task_id: str,
        action_id: str, permission_scope: tuple[str, ...], payload: bytes,
        idempotency_key: str, audience: str,
        ttl: timedelta = timedelta(minutes=5),
        now: datetime | None = None,
    ) -> DelegationEnvelope:
        recipient_id = _identifier(recipient_id, "recipient_id")
        owner_id = _identifier(owner_id, "owner_id")
        task_id = _identifier(task_id, "task_id")
        action_id = _identifier(action_id, "action_id")
        audience = _identifier(audience, "audience")
        idempotency_key = _identifier(idempotency_key, "idempotency_key")
        if (not isinstance(permission_scope, tuple) or not permission_scope
                or len(permission_scope) > 32
                or any(not isinstance(item, str) or not _ID.fullmatch(item)
                       for item in permission_scope)
                or len(set(permission_scope)) != len(permission_scope)):
            raise DelegationEnvelopeError("invalid_permission_scope")
        if not isinstance(ttl, timedelta) or ttl <= timedelta(0) or ttl > _MAX_TTL:
            raise DelegationEnvelopeError("invalid_envelope_ttl")
        issued = _aware(now or datetime.now(timezone.utc), "issued_at")
        expires = issued + ttl
        unsigned = DelegationEnvelope(
            schema_version=1, issuer_id=self.issuer_id, recipient_id=recipient_id,
            owner_id=owner_id, task_id=task_id, action_id=action_id,
            permission_scope=tuple(sorted(permission_scope)),
            payload_sha256=_payload_digest(payload),
            idempotency_key=idempotency_key, audience=audience,
            issued_at=issued.isoformat(), expires_at=expires.isoformat(),
            nonce=secrets.token_urlsafe(24), key_id=self.key_id, signature="",
        )
        signature = self._private_key.sign(_DOMAIN + _canonical(unsigned.unsigned_dict()))
        return DelegationEnvelope(**{
            **unsigned.__dict__,
            "signature": base64.urlsafe_b64encode(signature).decode("ascii").rstrip("="),
        })


class DelegationReplayStore:
    """Durable one-time nonce consumption; uniqueness is enforced by SQLite."""

    def __init__(self, database_path: str):
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("""
                CREATE TABLE IF NOT EXISTS delegation_nonces (
                    issuer_id TEXT NOT NULL,
                    audience TEXT NOT NULL,
                    nonce TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    consumed_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    PRIMARY KEY (issuer_id, audience, nonce)
                )
            """)

    def consume(self, envelope: DelegationEnvelope, *, now: datetime) -> None:
        consumed = _aware(now, "consumed_at").isoformat()
        try:
            with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
                db.execute("PRAGMA busy_timeout=5000")
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "DELETE FROM delegation_nonces WHERE expires_at < ?",
                    (consumed,),
                )
                db.execute(
                    "INSERT INTO delegation_nonces "
                    "(issuer_id,audience,nonce,task_id,consumed_at,expires_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (envelope.issuer_id, envelope.audience, envelope.nonce,
                     envelope.task_id, consumed, envelope.expires_at),
                )
                db.commit()
        except sqlite3.IntegrityError:
            raise DelegationEnvelopeError("delegation_replay_detected") from None


class Ed25519DelegationVerifier:
    """Verify provenance, scope, recipient, time and payload before task execution."""

    def __init__(
        self, *, resolve_public_key: PublicKeyResolver,
        replay_store: DelegationReplayStore,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ):
        if not callable(resolve_public_key) or not isinstance(replay_store, DelegationReplayStore):
            raise TypeError("trusted_key_resolver_and_replay_store_required")
        if not callable(clock):
            raise TypeError("clock_must_be_callable")
        self._resolve, self._replays, self._clock = resolve_public_key, replay_store, clock

    def verify_and_consume(
        self, envelope: DelegationEnvelope, *, recipient_id: str,
        owner_id: str, task_id: str, action_id: str, audience: str,
        required_permission: str, payload: bytes, consume: bool = True,
        expected_permission_scope: tuple[str, ...] | None = None,
    ) -> None:
        if (not isinstance(envelope, DelegationEnvelope)
                or type(envelope.schema_version) is not int
                or envelope.schema_version != 1):
            raise DelegationEnvelopeError("unsupported_delegation_envelope")
        if envelope.recipient_id != _identifier(recipient_id, "recipient_id"):
            raise DelegationEnvelopeError("delegation_recipient_mismatch")
        if envelope.owner_id != _identifier(owner_id, "owner_id"):
            raise DelegationEnvelopeError("delegation_owner_mismatch")
        if envelope.task_id != _identifier(task_id, "task_id"):
            raise DelegationEnvelopeError("delegation_task_mismatch")
        if envelope.action_id != _identifier(action_id, "action_id"):
            raise DelegationEnvelopeError("delegation_action_mismatch")
        if envelope.audience != _identifier(audience, "audience"):
            raise DelegationEnvelopeError("delegation_audience_mismatch")
        if (not isinstance(envelope.permission_scope, tuple)
                or not envelope.permission_scope or len(envelope.permission_scope) > 32
                or tuple(sorted(set(envelope.permission_scope))) != envelope.permission_scope
                or any(not isinstance(item, str) or not _ID.fullmatch(item)
                       for item in envelope.permission_scope)):
            raise DelegationEnvelopeError("invalid_permission_scope")
        if required_permission not in envelope.permission_scope:
            raise DelegationEnvelopeError("delegation_scope_mismatch")
        if expected_permission_scope is not None:
            if (not isinstance(expected_permission_scope, tuple)
                    or not expected_permission_scope
                    or tuple(sorted(set(expected_permission_scope))) != expected_permission_scope
                    or envelope.permission_scope != expected_permission_scope):
                raise DelegationEnvelopeError("delegation_scope_mismatch")
        if not _HEX.fullmatch(envelope.payload_sha256) or not secrets.compare_digest(
            envelope.payload_sha256, _payload_digest(payload)
        ):
            raise DelegationEnvelopeError("delegation_payload_mismatch")
        if not isinstance(envelope.nonce, str) or not 20 <= len(envelope.nonce) <= 128:
            raise DelegationEnvelopeError("invalid_delegation_nonce")
        if not isinstance(envelope.signature, str) or not 80 <= len(envelope.signature) <= 128:
            raise DelegationEnvelopeError("invalid_delegation_signature")
        issued = _timestamp(envelope.issued_at, "issued_at")
        expires = _timestamp(envelope.expires_at, "expires_at")
        now = _aware(self._clock(), "verification_clock")
        if issued > now + _MAX_CLOCK_SKEW or expires <= now:
            raise DelegationEnvelopeError("delegation_expired_or_not_yet_valid")
        if expires <= issued or expires - issued > _MAX_TTL:
            raise DelegationEnvelopeError("invalid_delegation_lifetime")
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            if not _ID.fullmatch(envelope.issuer_id) or not _KEY_ID.fullmatch(envelope.key_id):
                raise ValueError("invalid_signing_identity")
            public_key = self._resolve(
                envelope.owner_id, envelope.issuer_id, envelope.key_id,
            )
            if not isinstance(public_key, Ed25519PublicKey):
                raise ValueError("ed25519_public_key_required")
            signature = base64.urlsafe_b64decode(
                envelope.signature + "=" * (-len(envelope.signature) % 4)
            )
            if len(signature) != 64:
                raise ValueError("invalid_signature_length")
            public_key.verify(
                signature, _DOMAIN + _canonical(envelope.unsigned_dict())
            )
        except Exception:
            raise DelegationEnvelopeError("delegation_signature_invalid") from None
        if consume:
            self._replays.consume(envelope, now=now)


class SignedDelegationStore:
    """Owner/task-scoped immutable envelope registry for trusted worker lookup."""

    def __init__(self, database_path: str):
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA busy_timeout=5000")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS signed_delegations (
                    owner_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    envelope_json TEXT NOT NULL,
                    envelope_sha256 TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(owner_id,task_id)
                );
                CREATE TRIGGER IF NOT EXISTS trg_signed_delegation_no_update
                BEFORE UPDATE ON signed_delegations
                BEGIN SELECT RAISE(ABORT,'signed_delegation_immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_signed_delegation_no_delete
                BEFORE DELETE ON signed_delegations
                BEGIN SELECT RAISE(ABORT,'signed_delegation_delete_forbidden'); END;
            """)

    def put(self, envelope: DelegationEnvelope, *, created_at: datetime) -> None:
        if not isinstance(envelope, DelegationEnvelope):
            raise DelegationEnvelopeError("invalid_delegation_envelope")
        created = _aware(created_at, "created_at").isoformat()
        encoded = _canonical(envelope.to_dict()).decode("utf-8")
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        try:
            with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
                db.execute("PRAGMA busy_timeout=5000")
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute(
                    "SELECT envelope_sha256 FROM signed_delegations "
                    "WHERE owner_id=? AND task_id=?",
                    (envelope.owner_id, envelope.task_id),
                ).fetchone()
                if existing is not None:
                    if secrets.compare_digest(existing[0], digest):
                        db.commit()
                        return
                    raise DelegationEnvelopeError("delegation_task_already_signed")
                db.execute(
                    "INSERT INTO signed_delegations "
                    "(owner_id,task_id,envelope_json,envelope_sha256,created_at) "
                    "VALUES (?,?,?,?,?)",
                    (envelope.owner_id, envelope.task_id, encoded, digest, created),
                )
                db.commit()
        except sqlite3.IntegrityError:
            raise DelegationEnvelopeError("delegation_task_already_signed") from None

    def get(self, *, owner_id: str, task_id: str) -> DelegationEnvelope:
        owner_id = _identifier(owner_id, "owner_id")
        task_id = _identifier(task_id, "task_id")
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
            row = db.execute(
                "SELECT envelope_json,envelope_sha256 FROM signed_delegations "
                "WHERE owner_id=? AND task_id=?",
                (owner_id, task_id),
            ).fetchone()
        if row is None:
            raise DelegationEnvelopeError("signed_delegation_not_found")
        try:
            encoded = row[0]
            if not secrets.compare_digest(
                hashlib.sha256(encoded.encode("utf-8")).hexdigest(), row[1]
            ):
                raise ValueError("stored_envelope_digest_mismatch")
            data = json.loads(encoded)
            if not isinstance(data, dict) or set(data) != {
                "schema_version","issuer_id","recipient_id","owner_id","task_id",
                "action_id","permission_scope","payload_sha256","idempotency_key",
                "audience","issued_at","expires_at","nonce","key_id","signature",
            }:
                raise ValueError("stored_envelope_schema_invalid")
            data["permission_scope"] = tuple(data["permission_scope"])
            envelope = DelegationEnvelope(**data)
            if envelope.owner_id != owner_id or envelope.task_id != task_id:
                raise ValueError("stored_envelope_scope_mismatch")
            return envelope
        except Exception:
            raise DelegationEnvelopeError("stored_delegation_invalid") from None


def build_worker_delegation_verifier(
    *, envelope_store: SignedDelegationStore,
    identity_registry,
    replay_store: DelegationReplayStore,
    owner_for_task: Callable[[str], str],
    permission_scope_for_task: Callable[[str], tuple[str, ...]],
    audience: str = "yuki-specialist-worker",
    execution_receipts: "DelegationExecutionReceiptStore | None" = None,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> Callable[[object, str], tuple[str, str]]:
    """Build the trusted SpecialistTaskWorker callback from authoritative resolvers.

    The owner and required permission must come from coordinator/task policy
    state, never from the envelope, task description, or model output.
    """
    if not isinstance(envelope_store, SignedDelegationStore):
        raise TypeError("signed_delegation_store_required")
    if not callable(getattr(identity_registry, "resolve_active_public_key", None)):
        raise TypeError("trusted_active_agent_identity_registry_required")
    if not isinstance(replay_store, DelegationReplayStore):
        raise TypeError("delegation_replay_store_required")
    if not isinstance(execution_receipts, DelegationExecutionReceiptStore):
        raise TypeError("delegation_execution_receipt_store_required")
    if (Path(replay_store.database_path).resolve()
            != Path(execution_receipts.database_path).resolve()):
        raise ValueError("delegation_replay_and_receipt_stores_must_share_database")
    if not callable(owner_for_task) or not callable(permission_scope_for_task):
        raise TypeError("trusted_task_policy_resolvers_required")
    audience = _identifier(audience, "audience")
    verifier = Ed25519DelegationVerifier(
        resolve_public_key=identity_registry.resolve_active_public_key,
        replay_store=replay_store, clock=clock,
    )

    def verify(task, agent_id: str) -> tuple[str, str]:
        task_id = _identifier(
            getattr(task, "task_id", None) or getattr(task, "run_id", None),
            "task_id",
        )
        owner_id = _identifier(owner_for_task(task_id), "owner_id")
        permission_scope = permission_scope_for_task(task_id)
        if (not isinstance(permission_scope, tuple) or not permission_scope
                or len(permission_scope) > 32
                or any(not isinstance(item, str) or not _ID.fullmatch(item)
                       for item in permission_scope)
                or tuple(sorted(set(permission_scope))) != permission_scope):
            raise DelegationEnvelopeError("invalid_authoritative_permission_scope")
        permission = permission_scope[0]
        steps = getattr(task, "steps", None)
        if steps is None:
            steps = getattr(task, "definition", None)
        if not isinstance(steps, list) or len(steps) != 1 or not isinstance(steps[0], dict):
            raise DelegationEnvelopeError("invalid_authoritative_task_definition")
        action_id = _identifier(steps[0].get("action"), "action_id")
        recipient_id = _identifier(agent_id, "recipient_id")
        payload = json.dumps(
            steps, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
        envelope = envelope_store.get(owner_id=owner_id, task_id=task_id)
        # Reserve the task execution before consuming its signed nonce. If the
        # process crashes at any point afterward, the durable receipt prevents
        # an automatic second handler invocation.
        # Verify all signature and scope fields without consuming the nonce.
        # The receipt store then commits nonce consumption and execution
        # reservation atomically in the same SQLite database.
        verifier.verify_and_consume(
            envelope, recipient_id=recipient_id, owner_id=owner_id,
            task_id=task_id, action_id=action_id, audience=audience,
            required_permission=permission, payload=payload,
            consume=False, expected_permission_scope=permission_scope,
        )
        receipt_digest = execution_receipts.begin(
            envelope, worker_id=_identifier(
                getattr(task, "lease_owner", None) or "worker",
                "worker_id",
            ), started_at=clock(),
        )
        return owner_id, receipt_digest

    return verify


class DelegationExecutionReceiptStore:
    """Durable at-most-once execution gate for a verified delegation.

    A started receipt is intentionally not reclaimable after a crash. Recovery
    requires an explicit trusted reconciliation decision; automatic nonce reuse
    would permit duplicate side effects.
    """

    def __init__(self, database_path: str):
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA busy_timeout=5000")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS delegation_nonces (
                    issuer_id TEXT NOT NULL,
                    audience TEXT NOT NULL,
                    nonce TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    consumed_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    PRIMARY KEY (issuer_id, audience, nonce)
                );
                CREATE TABLE IF NOT EXISTS delegation_execution_receipts (
                    owner_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    issuer_id TEXT NOT NULL,
                    audience TEXT NOT NULL,
                    nonce TEXT NOT NULL,
                    envelope_sha256 TEXT NOT NULL,
                    worker_id TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('started','completed','failed','interrupted')),
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    result_sha256 TEXT,
                    error_code TEXT,
                    PRIMARY KEY(owner_id,task_id),
                    UNIQUE(issuer_id,audience,nonce)
                );
                CREATE TRIGGER IF NOT EXISTS trg_delegation_receipt_identity_immutable
                BEFORE UPDATE OF owner_id,task_id,issuer_id,audience,nonce,envelope_sha256,worker_id,started_at
                ON delegation_execution_receipts
                BEGIN SELECT RAISE(ABORT,'delegation_receipt_identity_immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_delegation_receipt_no_delete
                BEFORE DELETE ON delegation_execution_receipts
                BEGIN SELECT RAISE(ABORT,'delegation_receipt_delete_forbidden'); END;
                CREATE TRIGGER IF NOT EXISTS trg_delegation_receipt_state_transition
                BEFORE UPDATE OF state ON delegation_execution_receipts
                WHEN NOT (
                    (OLD.state='started' AND NEW.state IN ('completed','failed','interrupted'))
                )
                BEGIN SELECT RAISE(ABORT,'delegation_receipt_invalid_transition'); END;
                CREATE TRIGGER IF NOT EXISTS trg_delegation_receipt_terminal_immutable
                BEFORE UPDATE ON delegation_execution_receipts
                WHEN OLD.state IN ('completed','failed','interrupted')
                BEGIN SELECT RAISE(ABORT,'delegation_receipt_terminal'); END;
            """)

    def begin(
        self, envelope: DelegationEnvelope, *, worker_id: str,
        started_at: datetime,
    ) -> str:
        if not isinstance(envelope, DelegationEnvelope):
            raise DelegationEnvelopeError("invalid_delegation_envelope")
        worker_id = _identifier(worker_id, "worker_id")
        timestamp = _aware(started_at, "started_at").isoformat()
        encoded = _canonical(envelope.to_dict())
        digest = hashlib.sha256(encoded).hexdigest()
        try:
            with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
                db.execute("PRAGMA busy_timeout=5000")
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
                # Reserve the execution and consume the nonce in this same
                # SQLite transaction. The replay and receipt tables share this DB.
                db.execute(
                    "DELETE FROM delegation_nonces WHERE expires_at < ?",
                    (timestamp,),
                )
                db.execute(
                    "INSERT INTO delegation_nonces "
                    "(issuer_id,audience,nonce,task_id,consumed_at,expires_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (envelope.issuer_id,envelope.audience,envelope.nonce,
                     envelope.task_id,timestamp,envelope.expires_at),
                )
                db.execute(
                    "INSERT INTO delegation_execution_receipts "
                    "(owner_id,task_id,issuer_id,audience,nonce,envelope_sha256,"
                    "worker_id,state,started_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (envelope.owner_id,envelope.task_id,envelope.issuer_id,
                     envelope.audience,envelope.nonce,digest,worker_id,"started",timestamp),
                )
                db.commit()
            return digest
        except sqlite3.IntegrityError:
            raise DelegationEnvelopeError("delegation_replay_or_execution_already_started") from None

    def finish(
        self, *, owner_id: str, task_id: str, envelope_sha256: str,
        state: str, finished_at: datetime, result_sha256: str | None = None,
        error_code: str | None = None,
    ) -> None:
        owner_id = _identifier(owner_id, "owner_id")
        task_id = _identifier(task_id, "task_id")
        if state not in {"completed","failed","interrupted"}:
            raise DelegationEnvelopeError("invalid_execution_receipt_state")
        if not isinstance(envelope_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", envelope_sha256):
            raise DelegationEnvelopeError("invalid_execution_receipt_digest")
        if result_sha256 is not None and (
            not isinstance(result_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", result_sha256)
        ):
            raise DelegationEnvelopeError("invalid_execution_result_digest")
        if error_code is not None:
            error_code = _identifier(error_code, "error_code")
        timestamp = _aware(finished_at, "finished_at").isoformat()
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "UPDATE delegation_execution_receipts SET state=?,finished_at=?,"
                "result_sha256=?,error_code=? WHERE owner_id=? AND task_id=? "
                "AND envelope_sha256=? AND state='started'",
                (state,timestamp,result_sha256,error_code,owner_id,task_id,envelope_sha256),
            )
            if cursor.rowcount != 1:
                db.rollback()
                raise DelegationEnvelopeError("execution_receipt_not_started_or_already_terminal")
            db.commit()

    def get(self, *, owner_id: str, task_id: str) -> dict[str, object] | None:
        owner_id = _identifier(owner_id, "owner_id")
        task_id = _identifier(task_id, "task_id")
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db, db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT owner_id,task_id,issuer_id,audience,nonce,envelope_sha256,"
                "worker_id,state,started_at,finished_at,result_sha256,error_code "
                "FROM delegation_execution_receipts WHERE owner_id=? AND task_id=?",
                (owner_id,task_id),
            ).fetchone()
        return dict(row) if row is not None else None
