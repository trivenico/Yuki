"""Authenticated sandbox authorization with append-only approval evidence."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from automation.workflow_approval import AuthenticatedPrincipal
from core.coding_task_runner import SandboxExecutionRequest


@dataclass(frozen=True)
class SandboxApprovalRecord:
    approval_id: str
    request_digest: str
    actor_id: str
    session_sha256: str
    request_json: str
    created_at: str
    integrity_hmac: str | None


class SandboxApprovalStore:
    """Append-only audit of explicitly confirmed, exact sandbox requests."""

    def __init__(self, database_path: str, *, integrity_key: bytes) -> None:
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path")
        if type(integrity_key) is not bytes or len(integrity_key) < 32:
            raise ValueError("integrity_key must be at least 32 bytes of host-protected key material")
        self._integrity_key = integrity_key
        self.database_path = str(Path(database_path).expanduser())
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.execute("PRAGMA busy_timeout=5000")
            # Serialize schema inspection and additive migration. Without this
            # transaction, concurrent processes can both observe a missing
            # column and race to ALTER TABLE.
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS sandbox_approvals (
                    approval_id TEXT PRIMARY KEY,
                    request_digest TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    session_sha256 TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    integrity_sha256 TEXT,
                    integrity_hmac TEXT
                )
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(sandbox_approvals)")}
            if "integrity_sha256" not in columns:
                # Preserve the legacy column for schema compatibility only.
                # Do not retroactively label old rows as authenticated.
                db.execute("ALTER TABLE sandbox_approvals ADD COLUMN integrity_sha256 TEXT")
            if "integrity_hmac" not in columns:
                db.execute("ALTER TABLE sandbox_approvals ADD COLUMN integrity_hmac TEXT")
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS sandbox_approvals_no_update
                BEFORE UPDATE ON sandbox_approvals
                BEGIN SELECT RAISE(ABORT, 'sandbox approvals are append-only'); END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS sandbox_approvals_no_delete
                BEFORE DELETE ON sandbox_approvals
                BEGIN SELECT RAISE(ABORT, 'sandbox approvals are append-only'); END
            """)
            db.commit()

    def _record_digest(
        self, approval_id: str, request_digest: str, actor_id: str,
        session_sha256: str, request_json: str, created_at: str,
    ) -> str:
        payload = {
            "approval_id": approval_id,
            "request_digest": request_digest,
            "actor_id": actor_id,
            "session_sha256": session_sha256,
            "request_json": request_json,
            "created_at": created_at,
        }
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8", errors="strict")
        return hmac.new(self._integrity_key, encoded, hashlib.sha256).hexdigest()

    @staticmethod
    def canonical_request(request: SandboxExecutionRequest) -> str:
        if not isinstance(request, SandboxExecutionRequest):
            raise ValueError("request must be a SandboxExecutionRequest")
        if (
            type(request.image) is not str or not request.image or len(request.image) > 4096 or "\x00" in request.image
            or type(request.workspace) is not str or not request.workspace or len(request.workspace) > 4096 or "\x00" in request.workspace
            or type(request.command) is not tuple or not request.command or len(request.command) > 64
            or any(type(arg) is not str or not arg or "\x00" in arg or len(arg) > 2048 for arg in request.command)
            or sum(len(arg) for arg in request.command) > 8192
        ):
            raise ValueError("request image, workspace, or command is malformed")
        limits = {
            "timeout_seconds": (1, 3600),
            "memory_mb": (64, 65_536),
            "cpu_millis": (100, 64_000),
            "max_output_bytes": (1, 16_777_216),
        }
        for name, (minimum, maximum) in limits.items():
            value = getattr(request, name)
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"request {name} is outside the permitted range")
        allowed_capabilities = {"read_workspace", "write_workspace", "network_allowlist"}
        if (
            type(request.capabilities) is not frozenset
            or not request.capabilities
            or any(type(item) is not str or not item or "\x00" in item for item in request.capabilities)
            or not request.capabilities <= allowed_capabilities
            or not ({"read_workspace", "write_workspace"} & request.capabilities)
            or len(request.capabilities) > 3
        ):
            raise ValueError("request capabilities are invalid for sandbox execution")
        payload = {
            "image": request.image,
            "workspace": request.workspace,
            "command": list(request.command),
            "timeout_seconds": request.timeout_seconds,
            "memory_mb": request.memory_mb,
            "cpu_millis": request.cpu_millis,
            "max_output_bytes": request.max_output_bytes,
            "capabilities": sorted(request.capabilities),
        }
        try:
            encoded = json.dumps(
                payload, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            )
            # Validate the canonical representation at this boundary rather
            # than deferring malformed Unicode rejection to database writes.
            encoded.encode("utf-8", errors="strict")
            return encoded
        except (TypeError, ValueError, UnicodeEncodeError) as exc:
            raise ValueError("sandbox request cannot be canonically encoded") from exc

    def record_approval(
        self, *, request: SandboxExecutionRequest, actor_id: str, session_id: str,
    ) -> SandboxApprovalRecord:
        request_json = self.canonical_request(request)
        if (
            type(actor_id) is not str or not actor_id
            or actor_id != actor_id.strip() or len(actor_id) > 200 or chr(0) in actor_id
            or type(session_id) is not str or not session_id
            or session_id != session_id.strip() or len(session_id) > 512 or chr(0) in session_id
        ):
            raise ValueError("approval actor and session must be canonical bounded text")
        try:
            actor_id.encode("utf-8", errors="strict")
            session_bytes = session_id.encode("utf-8", errors="strict")
            request_bytes = request_json.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("approval fields must contain valid UTF-8") from exc
        if len(request_bytes) > 16 * 1024:
            raise ValueError("sandbox approval request exceeds the audit size limit")
        approval_id = secrets.token_hex(16)
        request_digest = hashlib.sha256(request_bytes).hexdigest()
        session_sha256 = hashlib.sha256(session_bytes).hexdigest()
        created_at = datetime.now(timezone.utc).isoformat()
        integrity_hmac = self._record_digest(
            approval_id, request_digest, actor_id, session_sha256, request_json, created_at,
        )
        record = SandboxApprovalRecord(
            approval_id=approval_id, request_digest=request_digest, actor_id=actor_id,
            session_sha256=session_sha256, request_json=request_json,
            created_at=created_at, integrity_hmac=integrity_hmac,
        )
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO sandbox_approvals "
                "(approval_id, request_digest, actor_id, session_sha256, request_json, created_at, integrity_hmac) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (record.approval_id, record.request_digest, record.actor_id,
                 record.session_sha256, record.request_json, record.created_at, record.integrity_hmac),
            )
            db.commit()
        return record

    def get(self, approval_id: str) -> SandboxApprovalRecord:
        if not isinstance(approval_id, str) or re.fullmatch(r"[0-9a-f]{32}", approval_id) is None:
            raise ValueError("approval_id must be a canonical 128-bit lowercase hex identifier")
        with closing(sqlite3.connect(self.database_path, timeout=5.0)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            row = db.execute(
                "SELECT * FROM sandbox_approvals WHERE approval_id=?", (approval_id,)
            ).fetchone()
        if row is None:
            raise KeyError("sandbox approval not found")
        record = SandboxApprovalRecord(
            row["approval_id"], row["request_digest"], row["actor_id"],
            row["session_sha256"], row["request_json"], row["created_at"],
            row["integrity_hmac"],
        )
        try:
            raw = record.request_json.encode("utf-8", errors="strict")
            if hashlib.sha256(raw).hexdigest() != record.request_digest:
                raise ValueError("request digest mismatch")
            expected_integrity = self._record_digest(
                record.approval_id, record.request_digest, record.actor_id,
                record.session_sha256, record.request_json, record.created_at,
            )
            if not isinstance(record.integrity_hmac, str) or not secrets.compare_digest(
                expected_integrity, record.integrity_hmac,
            ):
                raise ValueError("approval record integrity mismatch")
            payload = json.loads(record.request_json)
            if not isinstance(payload, dict) or set(payload) != {
                "image", "workspace", "command", "timeout_seconds", "memory_mb",
                "cpu_millis", "max_output_bytes", "capabilities",
            }:
                raise ValueError("request schema mismatch")
            if (
                not isinstance(record.actor_id, str) or not record.actor_id.strip()
                or re.fullmatch(r"[0-9a-f]{64}", record.session_sha256) is None
                or not isinstance(record.created_at, str)
            ):
                raise ValueError("approval metadata malformed")
            created = datetime.fromisoformat(record.created_at)
            if created.tzinfo is None or created.utcoffset() is None:
                raise ValueError("approval timestamp is not timezone-aware")
        except (TypeError, ValueError, UnicodeEncodeError) as exc:
            raise RuntimeError("stored sandbox approval record is corrupt or lacks host-key verification") from exc
        return record


class AuthenticatedSandboxApproval:
    """Resolve trusted identity, authorize, confirm, and durably record each approval."""

    EXECUTE_PERMISSION = "sandbox:execute"

    def __init__(
        self,
        *,
        request_context: Any,
        principal_resolver: Callable[[Any], AuthenticatedPrincipal],
        authorize: Callable[[AuthenticatedPrincipal, SandboxExecutionRequest], bool],
        confirm: Callable[[AuthenticatedPrincipal, SandboxExecutionRequest], bool],
        store: SandboxApprovalStore,
    ) -> None:
        if (
            not callable(principal_resolver) or not callable(authorize)
            or not callable(confirm) or not isinstance(store, SandboxApprovalStore)
        ):
            raise ValueError("sandbox approval requires trusted resolver, authorizer, confirmer, and durable store")
        self._request_context = request_context
        self._principal_resolver = principal_resolver
        self._authorize = authorize
        self._confirm = confirm
        self._store = store

    @staticmethod
    def _valid_principal_text(value: Any, *, limit: int, canonical: bool = False) -> bool:
        if (
            type(value) is not str or not value or len(value) > limit
            or chr(0) in value or (canonical and value != value.strip())
        ):
            return False
        try:
            value.encode("utf-8", errors="strict")
        except UnicodeEncodeError:
            return False
        return True

    def __call__(self, request: SandboxExecutionRequest) -> bool:
        if not isinstance(request, SandboxExecutionRequest):
            raise PermissionError("sandbox approval request is invalid")
        try:
            principal = self._principal_resolver(self._request_context)
            if not isinstance(principal, AuthenticatedPrincipal):
                raise PermissionError("no trusted sandbox principal was resolved")
            if (
                not self._valid_principal_text(principal.actor_id, limit=200, canonical=True)
                or not self._valid_principal_text(principal.session_id, limit=512, canonical=True)
                or type(principal.permissions) is not frozenset
                or any(
                    not self._valid_principal_text(permission, limit=128, canonical=True)
                    for permission in principal.permissions
                )
            ):
                raise PermissionError("authenticated sandbox principal is incomplete")
            if self.EXECUTE_PERMISSION not in principal.permissions:
                raise PermissionError("missing sandbox execution permission")
            if self._authorize(principal, request) is not True:
                raise PermissionError("principal is not authorized for this sandbox request")
            if self._confirm(principal, request) is not True:
                raise PermissionError("sandbox operation was not explicitly confirmed")
            self._store.record_approval(
                request=request, actor_id=principal.actor_id.strip(),
                session_id=principal.session_id,
            )
            return True
        except PermissionError:
            raise
        except Exception as exc:
            raise PermissionError("sandbox approval failed closed") from exc
