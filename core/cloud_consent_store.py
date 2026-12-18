"""Single-use, request-bound cloud export consent storage.

The host must issue grants only after an authenticated owner explicitly approves
an export. This store persists only digests of grant and binding identifiers.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import math
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Callable, Protocol, runtime_checkable
from urllib.parse import parse_qs, urlsplit

from core.authorization import AuthorizationDecision, AuthorizationRequest, AuthorizationPolicy, evaluate_authorization
from core.sqlite_file_security import prepare_private_sqlite_path

_HEX = re.compile(r"^[0-9a-f]{64}$")


@runtime_checkable
class CloudConsentStore(Protocol):
    """Durable store contract shared by local and future distributed backends."""

    def issue(self, *, owner_id: str, task_id: str, classification: str,
              prompt_digest: str, destination_digest: str, ttl_seconds: int = 300) -> str: ...

    def consume(self, *, token: str, owner_id: str, task_id: str,
                classification: str, prompt_digest: str, destination_digest: str) -> bool: ...

    def revoke(self, *, token: str, owner_id: str) -> bool: ...


class SQLiteCloudConsentStore:
    """Cross-process single-use consent grants with atomic consumption."""

    def __init__(self, database_path: str | Path, *, clock: Callable[[], float] = time.time):
        if not callable(clock):
            raise TypeError("clock_must_be_callable")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._clock = clock
        with closing(self._connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS cloud_consent_grants (
                grant_hash TEXT PRIMARY KEY,
                owner_hash TEXT NOT NULL,
                task_hash TEXT NOT NULL,
                classification TEXT NOT NULL,
                prompt_digest TEXT NOT NULL,
                destination_digest TEXT NOT NULL,
                expires_at REAL NOT NULL,
                state TEXT NOT NULL CHECK (state IN ('active','consumed','revoked')),
                created_at REAL NOT NULL,
                consumed_at REAL
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS cloud_consent_owner_idx
                ON cloud_consent_grants(owner_hash, state, expires_at)""")

    @staticmethod
    def _text(value: str, label: str, maximum: int = 256) -> str:
        if not isinstance(value, str) or not value or value != value.strip() or len(value) > maximum:
            raise ValueError(label + "_invalid")
        return value

    @staticmethod
    def _digest(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _binding(owner_id: str, task_id: str, classification: str,
                 prompt_digest: str, destination_digest: str) -> tuple[str, ...]:
        owner_id = SQLiteCloudConsentStore._text(owner_id, "owner_id")
        task_id = SQLiteCloudConsentStore._text(task_id, "task_id", 128)
        if classification != "public":
            raise ValueError("cloud_consent_requires_public_classification")
        for value, label in ((prompt_digest, "prompt_digest"),
                             (destination_digest, "destination_digest")):
            if not isinstance(value, str) or not _HEX.fullmatch(value):
                raise ValueError(label + "_invalid")
        return (SQLiteCloudConsentStore._digest(owner_id),
                SQLiteCloudConsentStore._digest(task_id), classification,
                prompt_digest, destination_digest)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10.0, isolation_level=None)
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def _now(self) -> float:
        now = float(self._clock())
        if not math.isfinite(now) or now <= 0:
            raise ValueError("consent_clock_invalid")
        return now

    def issue(self, *, owner_id: str, task_id: str, classification: str,
              prompt_digest: str, destination_digest: str, ttl_seconds: int = 300) -> str:
        binding = self._binding(owner_id, task_id, classification, prompt_digest, destination_digest)
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 900:
            raise ValueError("consent_ttl_out_of_range")
        now = self._now()
        token = secrets.token_urlsafe(32)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("""INSERT INTO cloud_consent_grants
                    (grant_hash, owner_hash, task_hash, classification, prompt_digest,
                     destination_digest, expires_at, state, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?)""",
                    (self._digest(token), *binding, now + ttl_seconds, now))
                db.commit()
            except Exception:
                db.rollback()
                raise
        return token

    def consume(self, *, token: str, owner_id: str, task_id: str,
                classification: str, prompt_digest: str, destination_digest: str) -> bool:
        if not isinstance(token, str) or not token or len(token) > 256:
            return False
        binding = self._binding(owner_id, task_id, classification, prompt_digest, destination_digest)
        now = self._now()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                cursor = db.execute("""UPDATE cloud_consent_grants
                    SET state='consumed', consumed_at=?
                    WHERE grant_hash=? AND owner_hash=? AND task_hash=?
                      AND classification=? AND prompt_digest=? AND destination_digest=?
                      AND state='active' AND expires_at>?""",
                    (now, self._digest(token), *binding, now))
                accepted = cursor.rowcount == 1
                db.commit()
                return accepted
            except Exception:
                db.rollback()
                raise

    def revoke(self, *, token: str, owner_id: str) -> bool:
        self._text(owner_id, "owner_id")
        if not isinstance(token, str) or not token or len(token) > 256:
            return False
        now = self._now()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                cursor = db.execute("""UPDATE cloud_consent_grants
                    SET state='revoked'
                    WHERE grant_hash=? AND owner_hash=? AND state='active' AND expires_at>?""",
                    (self._digest(token), self._digest(owner_id), now))
                changed = cursor.rowcount == 1
                db.commit()
                return changed
            except Exception:
                db.rollback()
                raise


class PostgresCloudConsentStore:
    """Strongly consistent multi-worker consent grants backed by PostgreSQL.

    Every consume/revoke is a conditional state transition in PostgreSQL.
    The database clock is authoritative so worker clock skew cannot extend a
    grant's lifetime. This adapter requires the optional production-storage
    dependencies and a shared PostgreSQL service; it is not enabled by default.
    """

    @staticmethod
    def _validate_database_url(database_url: str, *, require_tls: bool = True) -> str:
        if (
            not isinstance(database_url, str)
            or not database_url
            or database_url != database_url.strip()
            or len(database_url) > 4096
            or any(ord(char) < 32 for char in database_url)
        ):
            raise ValueError("database_url_must_be_non_empty_postgresql_connection_text")
        try:
            parsed_database_url = urlsplit(database_url)
        except ValueError as exc:
            raise ValueError("database_url_must_be_a_valid_postgresql_uri") from exc
        if parsed_database_url.scheme not in {"postgres", "postgresql"}:
            raise ValueError("database_url_must_use_postgresql_scheme")
        if type(require_tls) is not bool:
            raise ValueError("require_tls_must_be_boolean")
        if require_tls:
            query = parse_qs(parsed_database_url.query, keep_blank_values=True)
            ssl_modes = query.get("sslmode", [])
            if ssl_modes != ["verify-full"]:
                raise ValueError("postgresql_tls_requires_sslmode_verify_full")
        return database_url

    def __init__(
        self,
        database_url: str,
        *,
        min_pool_size: int = 1,
        max_pool_size: int = 10,
        pool_timeout: float = 10.0,
        require_tls: bool = True,
        initialize_schema: bool = False,
    ) -> None:
        database_url = self._validate_database_url(database_url, require_tls=require_tls)
        if type(initialize_schema) is not bool:
            raise ValueError("initialize_schema_must_be_boolean")
        if type(min_pool_size) is not int or type(max_pool_size) is not int:
            raise ValueError("pool_sizes_must_be_integers")
        if not 1 <= min_pool_size <= max_pool_size <= 50:
            raise ValueError("pool_sizes_out_of_range")
        if (
            isinstance(pool_timeout, bool)
            or not isinstance(pool_timeout, (int, float))
            or not math.isfinite(pool_timeout)
            or not 1 <= pool_timeout <= 120
        ):
            raise ValueError("pool_timeout_out_of_range")
        try:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
        except ImportError as exc:
            raise RuntimeError("PostgreSQL consent storage requires the production-storage extra") from exc

        self._pool = ConnectionPool(
            conninfo=database_url,
            min_size=min_pool_size,
            max_size=max_pool_size,
            timeout=float(pool_timeout),
            kwargs={"row_factory": dict_row, "autocommit": False},
            open=True,
        )
        try:
            self._pool.wait(timeout=float(pool_timeout))
            if initialize_schema:
                self.initialize_schema()
        except Exception:
            self._pool.close()
            raise

    def initialize_schema(self) -> None:
        """Apply the idempotent bootstrap DDL; use migrations for production."""
        with self._pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_cloud_consent_grants (
                        grant_hash TEXT PRIMARY KEY,
                        owner_hash TEXT NOT NULL,
                        task_hash TEXT NOT NULL,
                        classification TEXT NOT NULL CHECK (classification = 'public'),
                        prompt_digest TEXT NOT NULL,
                        destination_digest TEXT NOT NULL,
                        expires_at TIMESTAMPTZ NOT NULL,
                        state TEXT NOT NULL CHECK (state IN ('active', 'consumed', 'revoked')),
                        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                        consumed_at TIMESTAMPTZ
                    )"""
                )
                conn.execute(
                    """CREATE INDEX IF NOT EXISTS yuki_cloud_consent_owner_idx
                    ON yuki_cloud_consent_grants(owner_hash, state, expires_at)"""
                )

    @staticmethod
    def _digest(value: str) -> str:
        return SQLiteCloudConsentStore._digest(value)

    @staticmethod
    def _binding(owner_id: str, task_id: str, classification: str,
                 prompt_digest: str, destination_digest: str) -> tuple[str, ...]:
        return SQLiteCloudConsentStore._binding(
            owner_id, task_id, classification, prompt_digest,
            destination_digest,
        )

    def issue(self, *, owner_id: str, task_id: str, classification: str,
              prompt_digest: str, destination_digest: str, ttl_seconds: int = 300) -> str:
        binding = self._binding(owner_id, task_id, classification, prompt_digest, destination_digest)
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 900:
            raise ValueError("consent_ttl_out_of_range")
        token = secrets.token_urlsafe(32)
        with self._pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """INSERT INTO yuki_cloud_consent_grants
                    (grant_hash, owner_hash, task_hash, classification, prompt_digest,
                     destination_digest, expires_at, state)
                    VALUES (%s, %s, %s, %s, %s, %s,
                        clock_timestamp() + (%s * interval '1 second'), 'active')""",
                    (self._digest(token), *binding, ttl_seconds),
                )
        return token

    def consume(self, *, token: str, owner_id: str, task_id: str,
                classification: str, prompt_digest: str, destination_digest: str) -> bool:
        if not isinstance(token, str) or not token or len(token) > 256:
            return False
        binding = self._binding(owner_id, task_id, classification, prompt_digest, destination_digest)
        with self._pool.connection() as conn:
            with conn.transaction():
                result = conn.execute(
                    """UPDATE yuki_cloud_consent_grants
                    SET state='consumed', consumed_at=clock_timestamp()
                    WHERE grant_hash=%s AND owner_hash=%s AND task_hash=%s
                      AND classification=%s AND prompt_digest=%s AND destination_digest=%s
                      AND state='active' AND expires_at > clock_timestamp()""",
                    (self._digest(token), *binding),
                )
                return result.rowcount == 1

    def revoke(self, *, token: str, owner_id: str) -> bool:
        SQLiteCloudConsentStore._text(owner_id, "owner_id")
        if not isinstance(token, str) or not token or len(token) > 256:
            return False
        with self._pool.connection() as conn:
            with conn.transaction():
                result = conn.execute(
                    """UPDATE yuki_cloud_consent_grants SET state='revoked'
                    WHERE grant_hash=%s AND owner_hash=%s AND state='active'
                      AND expires_at > clock_timestamp()""",
                    (self._digest(token), self._digest(owner_id)),
                )
                return result.rowcount == 1

    def check_health(self) -> bool:
        """Verify the pool can execute a minimal database round trip.

        Call explicitly from readiness probes; this method never exposes the
        connection string or turns a failed probe into a successful result.
        Database exceptions intentionally propagate to the health boundary.
        """
        with self._pool.connection() as conn:
            row = conn.execute("SELECT 1 AS healthy").fetchone()
            if isinstance(row, dict):
                return row.get("healthy") == 1
            return bool(row and row[0] == 1)

    def close(self) -> None:
        self._pool.close()

    def __enter__(self) -> "PostgresCloudConsentStore":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()


class CloudConsentAuthorizationPolicy:
    """Consume an exact one-shot grant after base policy approval, before audit."""

    def __init__(self, policy: AuthorizationPolicy, store: CloudConsentStore):
        if not isinstance(policy, AuthorizationPolicy):
            raise TypeError("base_policy_must_implement_authorization_policy")
        if not isinstance(store, CloudConsentStore):
            raise TypeError("consent_store_must_implement_cloud_consent_store")
        self._policy = policy
        self._store = store

    def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        decision = evaluate_authorization(self._policy, request)
        if decision.allowed is not True:
            return decision
        if (request.action != "provider:cloud_generate" or request.risk != "high"
                or request.principal.kind != "human" or not request.task_id or not request.approval_id):
            return AuthorizationDecision(False, "cloud-consent-request-invalid",
                decision.policy_revision, "cloud_consent_request_invalid")
        match = re.fullmatch(
            r"cloud:class:public:provider-sha256:([0-9a-f]{64}):prompt-sha256:([0-9a-f]{64})",
            request.resource)
        if match is None:
            return AuthorizationDecision(False, "cloud-consent-binding-invalid",
                decision.policy_revision, "cloud_consent_binding_invalid")
        try:
            consumed = self._store.consume(
                token=request.approval_id, owner_id=request.principal.principal_id,
                task_id=request.task_id, classification="public",
                prompt_digest=match.group(2), destination_digest=match.group(1))
        except Exception:
            consumed = False
        if not consumed:
            return AuthorizationDecision(False, "cloud-consent-not-consumable",
                decision.policy_revision, "cloud_consent_invalid_replayed_or_expired")
        return decision


class CloudConsentGrantService:
    """Trusted host boundary for issuing and revoking owner-approved grants.

    The approval verifier must consult authenticated UI/session state and prove
    an explicit owner action bound to the exact export request. A caller-supplied
    boolean is deliberately not accepted as approval evidence.
    """

    def __init__(self, store: CloudConsentStore, *,
                 verify_owner_approval: Callable[..., bool],
                 audit: Callable[[dict], object]):
        if not isinstance(store, CloudConsentStore):
            raise TypeError("consent_store_must_implement_cloud_consent_store")
        if not callable(verify_owner_approval) or not callable(audit):
            raise TypeError("trusted_approval_verifier_and_audit_required")
        self._store = store
        self._verify = verify_owner_approval
        self._audit = audit

    @staticmethod
    def _owner(principal) -> str:
        from core.authorization import Principal
        if not isinstance(principal, Principal) or principal.kind != "human":
            raise PermissionError("authenticated_human_owner_required")
        return principal.principal_id

    def issue(self, *, principal, task_id: str, classification: str,
              prompt_digest: str, destination_digest: str,
              approval_reference: str, ttl_seconds: int = 300) -> str:
        owner_id = self._owner(principal)
        approval_reference = SQLiteCloudConsentStore._text(
            approval_reference, "approval_reference", 256)
        binding = SQLiteCloudConsentStore._binding(
            owner_id, task_id, classification, prompt_digest, destination_digest)
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 900:
            raise ValueError("consent_ttl_out_of_range")
        try:
            verified = self._verify(
                principal=principal, approval_reference=approval_reference,
                task_id=task_id, classification=classification,
                prompt_digest=prompt_digest, destination_digest=destination_digest)
        except Exception as exc:
            raise PermissionError("owner_approval_verification_failed") from exc
        if verified is not True:
            raise PermissionError("explicit_owner_approval_required")
        # Persist an intent record before creating a usable bearer grant.
        # Then record successful issuance. If that second audit write fails,
        # revoke the still-unreturned token so an unaudited grant cannot be used.
        event = {
            "event": "cloud_consent_grant_issue_requested",
            "owner_hash": binding[0],
            "task_hash": binding[1],
            "classification": classification,
            "prompt_digest": prompt_digest,
            "destination_digest": destination_digest,
            "approval_reference_hash": hashlib.sha256(
                approval_reference.encode("utf-8")).hexdigest(),
        }
        try:
            result = self._audit(event)
            if result is False:
                raise RuntimeError("audit_writer_rejected_event")
        except Exception as exc:
            raise PermissionError("cloud_consent_audit_unavailable") from exc
        token = self._store.issue(
            owner_id=owner_id, task_id=task_id, classification=classification,
            prompt_digest=prompt_digest, destination_digest=destination_digest,
            ttl_seconds=ttl_seconds)
        issued_event = {
            "event": "cloud_consent_grant_issued",
            "owner_hash": binding[0],
            "task_hash": binding[1],
            "grant_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            "expires_in_seconds": ttl_seconds,
        }
        try:
            result = self._audit(issued_event)
            if result is False:
                raise RuntimeError("audit_writer_rejected_event")
        except Exception as exc:
            try:
                self._store.revoke(token=token, owner_id=owner_id)
            except Exception:
                # The token has not been returned to the caller; its random
                # value is not present in durable storage, only its digest.
                pass
            raise PermissionError("cloud_consent_audit_unavailable") from exc
        return token

    def revoke(self, *, principal, token: str) -> bool:
        owner_id = self._owner(principal)
        if not isinstance(token, str) or not token or len(token) > 256:
            return False
        event = {
            "event": "cloud_consent_grant_revoke_requested",
            "owner_hash": hashlib.sha256(owner_id.encode("utf-8")).hexdigest(),
            "grant_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        }
        try:
            result = self._audit(event)
            if result is False:
                return False
        except Exception:
            return False
        try:
            revoked = self._store.revoke(token=token, owner_id=owner_id)
        except Exception:
            revoked = False
        outcome = {
            "event": "cloud_consent_grant_revoked" if revoked
                else "cloud_consent_grant_revoke_not_applied",
            "owner_hash": hashlib.sha256(owner_id.encode("utf-8")).hexdigest(),
            "grant_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        }
        try:
            result = self._audit(outcome)
            if result is False:
                return False
        except Exception:
            return False
        return revoked
),
                        destination_digest TEXT NOT NULL CHECK (destination_digest ~ '^[0-9a-f]{64}                    )"""
                )
                conn.execute(
                    """CREATE INDEX IF NOT EXISTS yuki_cloud_consent_owner_idx
                    ON yuki_cloud_consent_grants(owner_hash, state, expires_at)"""
                )

    @staticmethod
    def _digest(value: str) -> str:
        return SQLiteCloudConsentStore._digest(value)

    @staticmethod
    def _binding(owner_id: str, task_id: str, classification: str,
                 prompt_digest: str, destination_digest: str) -> tuple[str, ...]:
        return SQLiteCloudConsentStore._binding(
            owner_id, task_id, classification, prompt_digest,
            destination_digest,
        )

    def issue(self, *, owner_id: str, task_id: str, classification: str,
              prompt_digest: str, destination_digest: str, ttl_seconds: int = 300) -> str:
        binding = self._binding(owner_id, task_id, classification, prompt_digest, destination_digest)
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 900:
            raise ValueError("consent_ttl_out_of_range")
        token = secrets.token_urlsafe(32)
        with self._pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """INSERT INTO yuki_cloud_consent_grants
                    (grant_hash, owner_hash, task_hash, classification, prompt_digest,
                     destination_digest, expires_at, state)
                    VALUES (%s, %s, %s, %s, %s, %s,
                        clock_timestamp() + (%s * interval '1 second'), 'active')""",
                    (self._digest(token), *binding, ttl_seconds),
                )
        return token

    def consume(self, *, token: str, owner_id: str, task_id: str,
                classification: str, prompt_digest: str, destination_digest: str) -> bool:
        if not isinstance(token, str) or not token or len(token) > 256:
            return False
        binding = self._binding(owner_id, task_id, classification, prompt_digest, destination_digest)
        with self._pool.connection() as conn:
            with conn.transaction():
                result = conn.execute(
                    """UPDATE yuki_cloud_consent_grants
                    SET state='consumed', consumed_at=clock_timestamp()
                    WHERE grant_hash=%s AND owner_hash=%s AND task_hash=%s
                      AND classification=%s AND prompt_digest=%s AND destination_digest=%s
                      AND state='active' AND expires_at > clock_timestamp()""",
                    (self._digest(token), *binding),
                )
                return result.rowcount == 1

    def revoke(self, *, token: str, owner_id: str) -> bool:
        SQLiteCloudConsentStore._text(owner_id, "owner_id")
        if not isinstance(token, str) or not token or len(token) > 256:
            return False
        with self._pool.connection() as conn:
            with conn.transaction():
                result = conn.execute(
                    """UPDATE yuki_cloud_consent_grants SET state='revoked'
                    WHERE grant_hash=%s AND owner_hash=%s AND state='active'
                      AND expires_at > clock_timestamp()""",
                    (self._digest(token), self._digest(owner_id)),
                )
                return result.rowcount == 1

    def close(self) -> None:
        self._pool.close()


class CloudConsentAuthorizationPolicy:
    """Consume an exact one-shot grant after base policy approval, before audit."""

    def __init__(self, policy: AuthorizationPolicy, store: CloudConsentStore):
        if not isinstance(policy, AuthorizationPolicy):
            raise TypeError("base_policy_must_implement_authorization_policy")
        if not isinstance(store, CloudConsentStore):
            raise TypeError("consent_store_must_implement_cloud_consent_store")
        self._policy = policy
        self._store = store

    def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        decision = evaluate_authorization(self._policy, request)
        if decision.allowed is not True:
            return decision
        if (request.action != "provider:cloud_generate" or request.risk != "high"
                or request.principal.kind != "human" or not request.task_id or not request.approval_id):
            return AuthorizationDecision(False, "cloud-consent-request-invalid",
                decision.policy_revision, "cloud_consent_request_invalid")
        match = re.fullmatch(
            r"cloud:class:public:provider-sha256:([0-9a-f]{64}):prompt-sha256:([0-9a-f]{64})",
            request.resource)
        if match is None:
            return AuthorizationDecision(False, "cloud-consent-binding-invalid",
                decision.policy_revision, "cloud_consent_binding_invalid")
        try:
            consumed = self._store.consume(
                token=request.approval_id, owner_id=request.principal.principal_id,
                task_id=request.task_id, classification="public",
                prompt_digest=match.group(2), destination_digest=match.group(1))
        except Exception:
            consumed = False
        if not consumed:
            return AuthorizationDecision(False, "cloud-consent-not-consumable",
                decision.policy_revision, "cloud_consent_invalid_replayed_or_expired")
        return decision


class CloudConsentGrantService:
    """Trusted host boundary for issuing and revoking owner-approved grants.

    The approval verifier must consult authenticated UI/session state and prove
    an explicit owner action bound to the exact export request. A caller-supplied
    boolean is deliberately not accepted as approval evidence.
    """

    def __init__(self, store: CloudConsentStore, *,
                 verify_owner_approval: Callable[..., bool],
                 audit: Callable[[dict], object]):
        if not isinstance(store, CloudConsentStore):
            raise TypeError("consent_store_must_implement_cloud_consent_store")
        if not callable(verify_owner_approval) or not callable(audit):
            raise TypeError("trusted_approval_verifier_and_audit_required")
        self._store = store
        self._verify = verify_owner_approval
        self._audit = audit

    @staticmethod
    def _owner(principal) -> str:
        from core.authorization import Principal
        if not isinstance(principal, Principal) or principal.kind != "human":
            raise PermissionError("authenticated_human_owner_required")
        return principal.principal_id

    def issue(self, *, principal, task_id: str, classification: str,
              prompt_digest: str, destination_digest: str,
              approval_reference: str, ttl_seconds: int = 300) -> str:
        owner_id = self._owner(principal)
        approval_reference = SQLiteCloudConsentStore._text(
            approval_reference, "approval_reference", 256)
        binding = SQLiteCloudConsentStore._binding(
            owner_id, task_id, classification, prompt_digest, destination_digest)
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 900:
            raise ValueError("consent_ttl_out_of_range")
        try:
            verified = self._verify(
                principal=principal, approval_reference=approval_reference,
                task_id=task_id, classification=classification,
                prompt_digest=prompt_digest, destination_digest=destination_digest)
        except Exception as exc:
            raise PermissionError("owner_approval_verification_failed") from exc
        if verified is not True:
            raise PermissionError("explicit_owner_approval_required")
        # Persist an intent record before creating a usable bearer grant.
        # Then record successful issuance. If that second audit write fails,
        # revoke the still-unreturned token so an unaudited grant cannot be used.
        event = {
            "event": "cloud_consent_grant_issue_requested",
            "owner_hash": binding[0],
            "task_hash": binding[1],
            "classification": classification,
            "prompt_digest": prompt_digest,
            "destination_digest": destination_digest,
            "approval_reference_hash": hashlib.sha256(
                approval_reference.encode("utf-8")).hexdigest(),
        }
        try:
            result = self._audit(event)
            if result is False:
                raise RuntimeError("audit_writer_rejected_event")
        except Exception as exc:
            raise PermissionError("cloud_consent_audit_unavailable") from exc
        token = self._store.issue(
            owner_id=owner_id, task_id=task_id, classification=classification,
            prompt_digest=prompt_digest, destination_digest=destination_digest,
            ttl_seconds=ttl_seconds)
        issued_event = {
            "event": "cloud_consent_grant_issued",
            "owner_hash": binding[0],
            "task_hash": binding[1],
            "grant_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            "expires_in_seconds": ttl_seconds,
        }
        try:
            result = self._audit(issued_event)
            if result is False:
                raise RuntimeError("audit_writer_rejected_event")
        except Exception as exc:
            try:
                self._store.revoke(token=token, owner_id=owner_id)
            except Exception:
                # The token has not been returned to the caller; its random
                # value is not present in durable storage, only its digest.
                pass
            raise PermissionError("cloud_consent_audit_unavailable") from exc
        return token

    def revoke(self, *, principal, token: str) -> bool:
        owner_id = self._owner(principal)
        if not isinstance(token, str) or not token or len(token) > 256:
            return False
        event = {
            "event": "cloud_consent_grant_revoke_requested",
            "owner_hash": hashlib.sha256(owner_id.encode("utf-8")).hexdigest(),
            "grant_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        }
        try:
            result = self._audit(event)
            if result is False:
                return False
        except Exception:
            return False
        try:
            revoked = self._store.revoke(token=token, owner_id=owner_id)
        except Exception:
            revoked = False
        outcome = {
            "event": "cloud_consent_grant_revoked" if revoked
                else "cloud_consent_grant_revoke_not_applied",
            "owner_hash": hashlib.sha256(owner_id.encode("utf-8")).hexdigest(),
            "grant_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        }
        try:
            result = self._audit(outcome)
            if result is False:
                return False
        except Exception:
            return False
        return revoked
),
                        expires_at TIMESTAMPTZ NOT NULL,
                        state TEXT NOT NULL CHECK (state IN ('active','consumed','revoked')),
                        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                        consumed_at TIMESTAMPTZ,
                        CHECK ((state = 'consumed') = (consumed_at IS NOT NULL))
                    )"""
                )
                conn.execute(
                    """CREATE INDEX IF NOT EXISTS yuki_cloud_consent_owner_idx
                    ON yuki_cloud_consent_grants(owner_hash, state, expires_at)"""
                )

    @staticmethod
    def _digest(value: str) -> str:
        return SQLiteCloudConsentStore._digest(value)

    @staticmethod
    def _binding(owner_id: str, task_id: str, classification: str,
                 prompt_digest: str, destination_digest: str) -> tuple[str, ...]:
        return SQLiteCloudConsentStore._binding(
            owner_id, task_id, classification, prompt_digest,
            destination_digest,
        )

    def issue(self, *, owner_id: str, task_id: str, classification: str,
              prompt_digest: str, destination_digest: str, ttl_seconds: int = 300) -> str:
        binding = self._binding(owner_id, task_id, classification, prompt_digest, destination_digest)
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 900:
            raise ValueError("consent_ttl_out_of_range")
        token = secrets.token_urlsafe(32)
        with self._pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """INSERT INTO yuki_cloud_consent_grants
                    (grant_hash, owner_hash, task_hash, classification, prompt_digest,
                     destination_digest, expires_at, state)
                    VALUES (%s, %s, %s, %s, %s, %s,
                        clock_timestamp() + (%s * interval '1 second'), 'active')""",
                    (self._digest(token), *binding, ttl_seconds),
                )
        return token

    def consume(self, *, token: str, owner_id: str, task_id: str,
                classification: str, prompt_digest: str, destination_digest: str) -> bool:
        if not isinstance(token, str) or not token or len(token) > 256:
            return False
        binding = self._binding(owner_id, task_id, classification, prompt_digest, destination_digest)
        with self._pool.connection() as conn:
            with conn.transaction():
                result = conn.execute(
                    """UPDATE yuki_cloud_consent_grants
                    SET state='consumed', consumed_at=clock_timestamp()
                    WHERE grant_hash=%s AND owner_hash=%s AND task_hash=%s
                      AND classification=%s AND prompt_digest=%s AND destination_digest=%s
                      AND state='active' AND expires_at > clock_timestamp()""",
                    (self._digest(token), *binding),
                )
                return result.rowcount == 1

    def revoke(self, *, token: str, owner_id: str) -> bool:
        SQLiteCloudConsentStore._text(owner_id, "owner_id")
        if not isinstance(token, str) or not token or len(token) > 256:
            return False
        with self._pool.connection() as conn:
            with conn.transaction():
                result = conn.execute(
                    """UPDATE yuki_cloud_consent_grants SET state='revoked'
                    WHERE grant_hash=%s AND owner_hash=%s AND state='active'
                      AND expires_at > clock_timestamp()""",
                    (self._digest(token), self._digest(owner_id)),
                )
                return result.rowcount == 1

    def close(self) -> None:
        self._pool.close()


class CloudConsentAuthorizationPolicy:
    """Consume an exact one-shot grant after base policy approval, before audit."""

    def __init__(self, policy: AuthorizationPolicy, store: CloudConsentStore):
        if not isinstance(policy, AuthorizationPolicy):
            raise TypeError("base_policy_must_implement_authorization_policy")
        if not isinstance(store, CloudConsentStore):
            raise TypeError("consent_store_must_implement_cloud_consent_store")
        self._policy = policy
        self._store = store

    def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        decision = evaluate_authorization(self._policy, request)
        if decision.allowed is not True:
            return decision
        if (request.action != "provider:cloud_generate" or request.risk != "high"
                or request.principal.kind != "human" or not request.task_id or not request.approval_id):
            return AuthorizationDecision(False, "cloud-consent-request-invalid",
                decision.policy_revision, "cloud_consent_request_invalid")
        match = re.fullmatch(
            r"cloud:class:public:provider-sha256:([0-9a-f]{64}):prompt-sha256:([0-9a-f]{64})",
            request.resource)
        if match is None:
            return AuthorizationDecision(False, "cloud-consent-binding-invalid",
                decision.policy_revision, "cloud_consent_binding_invalid")
        try:
            consumed = self._store.consume(
                token=request.approval_id, owner_id=request.principal.principal_id,
                task_id=request.task_id, classification="public",
                prompt_digest=match.group(2), destination_digest=match.group(1))
        except Exception:
            consumed = False
        if not consumed:
            return AuthorizationDecision(False, "cloud-consent-not-consumable",
                decision.policy_revision, "cloud_consent_invalid_replayed_or_expired")
        return decision


class CloudConsentGrantService:
    """Trusted host boundary for issuing and revoking owner-approved grants.

    The approval verifier must consult authenticated UI/session state and prove
    an explicit owner action bound to the exact export request. A caller-supplied
    boolean is deliberately not accepted as approval evidence.
    """

    def __init__(self, store: CloudConsentStore, *,
                 verify_owner_approval: Callable[..., bool],
                 audit: Callable[[dict], object]):
        if not isinstance(store, CloudConsentStore):
            raise TypeError("consent_store_must_implement_cloud_consent_store")
        if not callable(verify_owner_approval) or not callable(audit):
            raise TypeError("trusted_approval_verifier_and_audit_required")
        self._store = store
        self._verify = verify_owner_approval
        self._audit = audit

    @staticmethod
    def _owner(principal) -> str:
        from core.authorization import Principal
        if not isinstance(principal, Principal) or principal.kind != "human":
            raise PermissionError("authenticated_human_owner_required")
        return principal.principal_id

    def issue(self, *, principal, task_id: str, classification: str,
              prompt_digest: str, destination_digest: str,
              approval_reference: str, ttl_seconds: int = 300) -> str:
        owner_id = self._owner(principal)
        approval_reference = SQLiteCloudConsentStore._text(
            approval_reference, "approval_reference", 256)
        binding = SQLiteCloudConsentStore._binding(
            owner_id, task_id, classification, prompt_digest, destination_digest)
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 900:
            raise ValueError("consent_ttl_out_of_range")
        try:
            verified = self._verify(
                principal=principal, approval_reference=approval_reference,
                task_id=task_id, classification=classification,
                prompt_digest=prompt_digest, destination_digest=destination_digest)
        except Exception as exc:
            raise PermissionError("owner_approval_verification_failed") from exc
        if verified is not True:
            raise PermissionError("explicit_owner_approval_required")
        # Persist an intent record before creating a usable bearer grant.
        # Then record successful issuance. If that second audit write fails,
        # revoke the still-unreturned token so an unaudited grant cannot be used.
        event = {
            "event": "cloud_consent_grant_issue_requested",
            "owner_hash": binding[0],
            "task_hash": binding[1],
            "classification": classification,
            "prompt_digest": prompt_digest,
            "destination_digest": destination_digest,
            "approval_reference_hash": hashlib.sha256(
                approval_reference.encode("utf-8")).hexdigest(),
        }
        try:
            result = self._audit(event)
            if result is False:
                raise RuntimeError("audit_writer_rejected_event")
        except Exception as exc:
            raise PermissionError("cloud_consent_audit_unavailable") from exc
        token = self._store.issue(
            owner_id=owner_id, task_id=task_id, classification=classification,
            prompt_digest=prompt_digest, destination_digest=destination_digest,
            ttl_seconds=ttl_seconds)
        issued_event = {
            "event": "cloud_consent_grant_issued",
            "owner_hash": binding[0],
            "task_hash": binding[1],
            "grant_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            "expires_in_seconds": ttl_seconds,
        }
        try:
            result = self._audit(issued_event)
            if result is False:
                raise RuntimeError("audit_writer_rejected_event")
        except Exception as exc:
            try:
                self._store.revoke(token=token, owner_id=owner_id)
            except Exception:
                # The token has not been returned to the caller; its random
                # value is not present in durable storage, only its digest.
                pass
            raise PermissionError("cloud_consent_audit_unavailable") from exc
        return token

    def revoke(self, *, principal, token: str) -> bool:
        owner_id = self._owner(principal)
        if not isinstance(token, str) or not token or len(token) > 256:
            return False
        event = {
            "event": "cloud_consent_grant_revoke_requested",
            "owner_hash": hashlib.sha256(owner_id.encode("utf-8")).hexdigest(),
            "grant_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        }
        try:
            result = self._audit(event)
            if result is False:
                return False
        except Exception:
            return False
        try:
            revoked = self._store.revoke(token=token, owner_id=owner_id)
        except Exception:
            revoked = False
        outcome = {
            "event": "cloud_consent_grant_revoked" if revoked
                else "cloud_consent_grant_revoke_not_applied",
            "owner_hash": hashlib.sha256(owner_id.encode("utf-8")).hexdigest(),
            "grant_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        }
        try:
            result = self._audit(outcome)
            if result is False:
                return False
        except Exception:
            return False
        return revoked
