"""Dedicated authenticated ingress for research-runner execution receipts.

This trust domain is deliberately separate from Docker observer evidence.
The HTTPS adapter must construct AuthenticatedResearchRunnerPeer only after
mTLS chain, client-auth EKU, SPIFFE SAN, and revocation validation.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Protocol

from core.sqlite_file_security import prepare_private_sqlite_path
from core.sandbox_runtime import SandboxRuntimeError

from evaluation.execution_receipt_store import ExecutionReceiptStore, StoredExecutionReceipt

_MAX_ENVELOPE_BYTES = 96 * 1024
_MAX_SIGNED_PAYLOAD_BYTES = 64 * 1024
_HEX64 = re.compile(r"^[a-f0-9]{64}$")
_RUNNER_SPIFFE = re.compile(r"^spiffe://[A-Za-z0-9._-]{1,128}/yuki/research-runner/[A-Za-z0-9_.:-]{1,128}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")


@dataclass(frozen=True, slots=True)
class AuthenticatedResearchRunnerPeer:
    """Certificate-derived runner identity; never deserialize from HTTP input."""
    certificate_sha256: str
    spiffe_id: str

    def __post_init__(self) -> None:
        if type(self.certificate_sha256) is not str or not _HEX64.fullmatch(self.certificate_sha256):
            raise ValueError("research_runner_certificate_fingerprint_invalid")
        if type(self.spiffe_id) is not str or not _RUNNER_SPIFFE.fullmatch(self.spiffe_id):
            raise ValueError("research_runner_spiffe_identity_invalid")


@dataclass(frozen=True, slots=True)
class AuthorizedResearchRunner:
    owner_id: str
    runner_id: str
    key_id: str


class ResearchRunnerIdentityRegistry(Protocol):
    def authorize(self, *, certificate_sha256: str, spiffe_id: str) -> AuthorizedResearchRunner:
        """Return an active operator-provisioned mapping or raise PermissionError."""


class SQLiteResearchRunnerIdentityRegistry:
    """Private operator-managed certificate allowlist with explicit revocation."""

    def __init__(self, database_path: str | Path):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("research_runner_registry_path_required")
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS research_runner_identities (
                    certificate_sha256 TEXT PRIMARY KEY,
                    spiffe_id TEXT NOT NULL UNIQUE,
                    owner_id TEXT NOT NULL,
                    runner_id TEXT NOT NULL,
                    key_id TEXT NOT NULL,
                    active INTEGER NOT NULL CHECK(active IN (0,1)),
                    created_at_unix INTEGER NOT NULL,
                    revoked_at_unix INTEGER
                );
                CREATE TABLE IF NOT EXISTS research_runner_identity_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    certificate_sha256 TEXT NOT NULL,
                    spiffe_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    runner_id TEXT NOT NULL,
                    key_id TEXT NOT NULL,
                    action TEXT NOT NULL CHECK(action IN ('registered','revoked')),
                    occurred_at_unix INTEGER NOT NULL,
                    previous_event_digest TEXT NOT NULL,
                    event_digest TEXT NOT NULL UNIQUE
                );
                CREATE INDEX IF NOT EXISTS idx_research_runner_identity_events_fingerprint
                    ON research_runner_identity_events(certificate_sha256,event_id);
                CREATE TRIGGER IF NOT EXISTS research_runner_identity_events_no_update
                    BEFORE UPDATE ON research_runner_identity_events
                    BEGIN SELECT RAISE(ABORT, 'research_runner_identity_event_immutable'); END;
                CREATE TRIGGER IF NOT EXISTS research_runner_identity_events_no_delete
                    BEFORE DELETE ON research_runner_identity_events
                    BEGIN SELECT RAISE(ABORT, 'research_runner_identity_event_immutable'); END;
            """)
            event_columns = {
                row["name"] for row in db.execute(
                    "PRAGMA table_info(research_runner_identity_events)"
                ).fetchall()
            }
            # Additive migration for databases created by the initial
            # append-only event implementation. Legacy events are marked
            # unverifiable rather than assigned invented historical hashes.
            if "previous_event_digest" not in event_columns:
                db.execute(
                    "ALTER TABLE research_runner_identity_events "
                    "ADD COLUMN previous_event_digest TEXT"
                )
            if "event_digest" not in event_columns:
                db.execute(
                    "ALTER TABLE research_runner_identity_events "
                    "ADD COLUMN event_digest TEXT"
                )
            if "event_digest" not in event_columns or "previous_event_digest" not in event_columns:
                # The prior release had append-only rows but no hashes. Preserve
                # their order and contents while anchoring a new local chain.
                db.execute("DROP TRIGGER IF EXISTS research_runner_identity_events_no_update")
                previous_digest = "0" * 64
                legacy_rows = db.execute(
                    "SELECT * FROM research_runner_identity_events ORDER BY event_id"
                ).fetchall()
                for legacy in legacy_rows:
                    event = {
                        "certificate_sha256": legacy["certificate_sha256"],
                        "spiffe_id": legacy["spiffe_id"], "owner_id": legacy["owner_id"],
                        "runner_id": legacy["runner_id"], "key_id": legacy["key_id"],
                        "action": legacy["action"], "occurred_at_unix": legacy["occurred_at_unix"],
                        "previous_event_digest": previous_digest,
                    }
                    canonical = json.dumps(
                        event, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                    ).encode("ascii")
                    digest = hashlib.sha256(canonical).hexdigest()
                    db.execute(
                        "UPDATE research_runner_identity_events "
                        "SET previous_event_digest=?,event_digest=? WHERE event_id=?",
                        (previous_digest, digest, legacy["event_id"]),
                    )
                    previous_digest = digest
                db.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_research_runner_identity_event_digest "
                    "ON research_runner_identity_events(event_digest)"
                )
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS research_runner_identity_events_no_update
                    BEFORE UPDATE ON research_runner_identity_events
                    BEGIN SELECT RAISE(ABORT, 'research_runner_identity_event_immutable'); END
                """)

    def _connect(self):
        self.database_path = prepare_private_sqlite_path(self.database_path)
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @staticmethod
    def _append_identity_event(
        db: sqlite3.Connection, *, certificate_sha256: str, spiffe_id: str,
        owner_id: str, runner_id: str, key_id: str, action: str, occurred_at_unix: int,
    ) -> None:
        previous = db.execute(
            "SELECT event_digest FROM research_runner_identity_events "
            "ORDER BY event_id DESC LIMIT 1"
        ).fetchone()
        previous_digest = previous["event_digest"] if previous and previous["event_digest"] else "0" * 64
        if previous and not previous["event_digest"]:
            raise RuntimeError("research_runner_identity_audit_chain_has_legacy_gap")
        event = {
            "certificate_sha256": certificate_sha256, "spiffe_id": spiffe_id,
            "owner_id": owner_id, "runner_id": runner_id, "key_id": key_id,
            "action": action, "occurred_at_unix": occurred_at_unix,
            "previous_event_digest": previous_digest,
        }
        canonical = json.dumps(
            event, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        ).encode("ascii")
        event_digest = hashlib.sha256(canonical).hexdigest()
        db.execute(
            """INSERT INTO research_runner_identity_events
            (certificate_sha256,spiffe_id,owner_id,runner_id,key_id,action,
             occurred_at_unix,previous_event_digest,event_digest)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            (certificate_sha256, spiffe_id, owner_id, runner_id, key_id,
             action, occurred_at_unix, previous_digest, event_digest),
        )

    def verify_identity_audit_chain(self) -> dict[str, int | bool]:
        """Verify the local event hash chain; this is not an external checkpoint."""
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM research_runner_identity_events ORDER BY event_id"
            ).fetchall()
        previous_digest = "0" * 64
        for row in rows:
            if not row["event_digest"] or not row["previous_event_digest"]:
                raise RuntimeError("research_runner_identity_audit_chain_has_legacy_gap")
            if row["previous_event_digest"] != previous_digest:
                raise RuntimeError("research_runner_identity_audit_chain_link_invalid")
            event = {
                "certificate_sha256": row["certificate_sha256"],
                "spiffe_id": row["spiffe_id"], "owner_id": row["owner_id"],
                "runner_id": row["runner_id"], "key_id": row["key_id"],
                "action": row["action"], "occurred_at_unix": row["occurred_at_unix"],
                "previous_event_digest": row["previous_event_digest"],
            }
            canonical = json.dumps(
                event, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
            ).encode("ascii")
            if not hmac.compare_digest(hashlib.sha256(canonical).hexdigest(), row["event_digest"]):
                raise RuntimeError("research_runner_identity_audit_event_digest_invalid")
            previous_digest = row["event_digest"]
        return {"valid": True, "event_count": len(rows)}

    def register(
        self, *, certificate_sha256: str, spiffe_id: str,
        owner_id: str, runner_id: str, key_id: str, now_unix: int,
    ) -> None:
        peer = AuthenticatedResearchRunnerPeer(certificate_sha256, spiffe_id)
        values = (owner_id, runner_id, key_id)
        if any(type(value) is not str or not _ID.fullmatch(value) for value in values):
            raise ValueError("research_runner_registry_identity_invalid")
        if type(now_unix) is not int or now_unix < 0:
            raise ValueError("research_runner_registry_timestamp_invalid")
        with closing(self._connect()) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    """INSERT INTO research_runner_identities
                    (certificate_sha256,spiffe_id,owner_id,runner_id,key_id,active,created_at_unix)
                    VALUES (?,?,?,?,?,1,?)""",
                    (peer.certificate_sha256, peer.spiffe_id, owner_id, runner_id, key_id, now_unix),
                )
                self._append_identity_event(
                    db, certificate_sha256=peer.certificate_sha256,
                    spiffe_id=peer.spiffe_id, owner_id=owner_id, runner_id=runner_id,
                    key_id=key_id, action="registered", occurred_at_unix=now_unix,
                )
                db.commit()
            except sqlite3.IntegrityError as exc:
                db.rollback()
                raise ValueError("research_runner_identity_already_registered") from exc
            except Exception:
                db.rollback()
                raise

    def revoke(self, *, certificate_sha256: str, now_unix: int) -> None:
        if type(certificate_sha256) is not str or not _HEX64.fullmatch(certificate_sha256):
            raise ValueError("research_runner_certificate_fingerprint_invalid")
        if type(now_unix) is not int or now_unix < 0:
            raise ValueError("research_runner_registry_timestamp_invalid")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT certificate_sha256,spiffe_id,owner_id,runner_id,key_id,created_at_unix
                FROM research_runner_identities WHERE certificate_sha256=? AND active=1""",
                (certificate_sha256,),
            ).fetchone()
            if row is None:
                db.rollback()
                raise KeyError("active_research_runner_identity_not_found")
            if now_unix < row["created_at_unix"]:
                db.rollback()
                raise ValueError("research_runner_revocation_precedes_registration")
            changed = db.execute(
                """UPDATE research_runner_identities SET active=0,revoked_at_unix=?
                WHERE certificate_sha256=? AND active=1""",
                (now_unix, certificate_sha256),
            ).rowcount
            if changed != 1:
                db.rollback()
                raise KeyError("active_research_runner_identity_not_found")
            self._append_identity_event(
                db, certificate_sha256=row["certificate_sha256"],
                spiffe_id=row["spiffe_id"], owner_id=row["owner_id"],
                runner_id=row["runner_id"], key_id=row["key_id"],
                action="revoked", occurred_at_unix=now_unix,
            )
            db.commit()

    def authorize(self, *, certificate_sha256: str, spiffe_id: str) -> AuthorizedResearchRunner:
        with closing(self._connect()) as db:
            row = db.execute(
                """SELECT owner_id,runner_id,key_id FROM research_runner_identities
                WHERE certificate_sha256=? AND spiffe_id=? AND active=1""",
                (certificate_sha256, spiffe_id),
            ).fetchone()
        if row is None:
            raise PermissionError("research_runner_identity_not_active")
        return AuthorizedResearchRunner(row["owner_id"], row["runner_id"], row["key_id"])


class AuthenticatedResearchReceiptIngress:
    """Authenticate a runner peer, resolve its one-time challenge, and verify bytes."""

    def __init__(self, *, identities: ResearchRunnerIdentityRegistry, receipts: ExecutionReceiptStore):
        if not callable(getattr(identities, "authorize", None)):
            raise TypeError("research_runner_identity_registry_required")
        if not isinstance(receipts, ExecutionReceiptStore):
            raise TypeError("execution_receipt_store_required")
        self._identities = identities
        self._receipts = receipts
        if isinstance(identities, SQLiteResearchRunnerIdentityRegistry):
            # SQLite can serialize revocation and receipt acceptance only when
            # both ledgers participate in the same database transaction.
            identity_path = Path(identities.database_path).resolve()
            receipt_path = Path(receipts.database_path).resolve()
            if identity_path != receipt_path:
                raise ValueError("research_runner_identity_and_receipt_ledgers_must_share_database")

    @staticmethod
    def _decode(raw: bytes) -> tuple[str, bytes, bytes]:
        if type(raw) is not bytes or not 1 <= len(raw) <= _MAX_ENVELOPE_BYTES:
            raise ValueError("research_receipt_envelope_size_invalid")
        try:
            value = json.loads(raw.decode("ascii"), object_pairs_hook=AuthenticatedResearchReceiptIngress._unique)
            canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")
        except (UnicodeError, ValueError, TypeError, RecursionError):
            raise ValueError("research_receipt_envelope_invalid") from None
        if (type(value) is not dict or canonical != raw
                or set(value) != {"schema_version", "nonce", "payload", "signature"}
                or type(value["schema_version"]) is not int or value["schema_version"] != 1):
            raise ValueError("research_receipt_envelope_schema_invalid")
        nonce = value["nonce"]
        if type(nonce) is not str or not _HEX64.fullmatch(nonce):
            raise ValueError("research_receipt_nonce_invalid")
        try:
            payload = base64.b64decode(value["payload"], validate=True)
            signature = base64.b64decode(value["signature"], validate=True)
        except (TypeError, ValueError):
            raise ValueError("research_receipt_encoding_invalid") from None
        if not 1 <= len(payload) <= _MAX_SIGNED_PAYLOAD_BYTES or len(signature) != 64:
            raise ValueError("research_receipt_payload_or_signature_size_invalid")
        return nonce, payload, signature

    @staticmethod
    def _unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate_json_key")
            result[key] = value
        return result

    def receive(
        self, *, authenticated_peer: AuthenticatedResearchRunnerPeer, envelope: bytes,
    ) -> StoredExecutionReceipt:
        if not isinstance(authenticated_peer, AuthenticatedResearchRunnerPeer):
            raise PermissionError("research_runner_mtls_identity_required")
        authorized = self._identities.authorize(
            certificate_sha256=authenticated_peer.certificate_sha256,
            spiffe_id=authenticated_peer.spiffe_id,
        )
        if not isinstance(authorized, AuthorizedResearchRunner):
            raise PermissionError("research_runner_identity_mapping_invalid")
        for value, field in ((authorized.owner_id, "owner_id"), (authorized.runner_id, "runner_id"), (authorized.key_id, "key_id")):
            if type(value) is not str or not _ID.fullmatch(value):
                raise PermissionError("research_runner_" + field + "_mapping_invalid")
        nonce, payload, signature = self._decode(envelope)
        challenge = self._receipts.get_challenge(nonce=nonce)
        if (challenge.owner_id, challenge.runner_id, challenge.key_id) != (
            authorized.owner_id, authorized.runner_id, authorized.key_id,
        ):
            raise PermissionError("research_runner_challenge_scope_mismatch")
        bindings = dict(
            expected_key_id=challenge.key_id, expected_nonce=challenge.nonce,
            expected_owner_id=challenge.owner_id, expected_experiment_id=challenge.experiment_id,
            expected_evaluation_run_id=challenge.evaluation_run_id,
            expected_candidate_id=challenge.candidate_id,
            expected_candidate_digest=challenge.candidate_digest,
            expected_benchmark_id=challenge.benchmark_id,
            expected_benchmark_version=challenge.benchmark_version,
            expected_benchmark_digest=challenge.benchmark_digest,
            expected_runner_id=challenge.runner_id,
            expected_runner_config_digest=challenge.runner_config_digest,
            expected_manifest_digest=challenge.manifest_digest,
        )
        # Re-check the operator registry after parsing and challenge lookup,
        # immediately before the durable nonce-consumption operation. This
        # narrows the revocation race without pretending the two SQLite
        # ledgers share an atomic transaction.
        current_authorization = self._identities.authorize(
            certificate_sha256=authenticated_peer.certificate_sha256,
            spiffe_id=authenticated_peer.spiffe_id,
        )
        if current_authorization != authorized:
            raise PermissionError("research_runner_identity_mapping_changed")
        try:
            atomic_identity = (
                isinstance(self._identities, SQLiteResearchRunnerIdentityRegistry)
            )
            return self._receipts.verify_and_record(
                payload=payload, signature=signature,
                **({
                    "expected_certificate_sha256": authenticated_peer.certificate_sha256,
                    "expected_spiffe_id": authenticated_peer.spiffe_id,
                } if atomic_identity else {}),
                **bindings,
            )
        except SandboxRuntimeError as first_error:
            # A concurrent or previously accepted identical submission may
            # have consumed the nonce while the caller lost its HTTP response.
            # Only the store's exact-digest + Ed25519 retry verifier may turn
            # that condition into an idempotent success.
            try:
                return self._receipts.verify_existing_retry(
                    payload=payload, signature=signature, **bindings,
                )
            except KeyError:
                raise first_error

