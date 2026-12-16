"""Account-bound encrypted backup/restore with durable erasure tombstone checks.

This service is the trusted account boundary for desktop backup operations.
Callers must supply the authenticated account owner ID; it is never read from
backup metadata or accepted from an untrusted UI payload.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from core.account_erasure_ledger import AccountErasureLedger
from ui.desktop.backup import create_encrypted_backup, restore_encrypted_backup


class AccountBackupError(RuntimeError):
    """Account backup operation is unavailable or blocked by privacy policy."""


class AccountBackupService:
    def __init__(self, ledger: AccountErasureLedger) -> None:
        if not isinstance(ledger, AccountErasureLedger):
            raise TypeError("ledger_must_be_account_erasure_ledger")
        self.ledger = ledger

    @staticmethod
    def _owner(owner_id: str) -> str:
        if (
            not isinstance(owner_id, str) or not owner_id.strip()
            or len(owner_id) > 200
            or any(ord(char) < 32 for char in owner_id)
        ):
            raise ValueError("authenticated_owner_id_required")
        return owner_id.strip()

    def create_backup(
        self, source: Path, destination: Path, passphrase: str, *,
        owner_id: str, **options: Any,
    ) -> dict:
        """Create an encrypted account backup only for a non-erased owner."""
        owner = self._owner(owner_id)
        if "owner_id" in options:
            raise ValueError("owner_id_is_bound_by_authenticated_service")
        try:
            with self.ledger.owner_data_access_guard(owner_id=owner):
                return create_encrypted_backup(
                    source, destination, passphrase, owner_id=owner, **options,
                )
        except Exception as exc:
            from core.account_erasure_ledger import ErasureConflict
            if isinstance(exc, ErasureConflict):
                raise AccountBackupError("account_erasure_tombstone_blocks_new_backup") from exc
            raise

    def restore_backup(
        self, backup: Path, destination: Path, passphrase: str, *,
        owner_id: str, **options: Any,
    ) -> dict:
        """Restore only a backup whose embedded owner matches the authenticated owner."""
        owner = self._owner(owner_id)
        if "owner_erasure_check" in options:
            raise ValueError("owner_erasure_check_is_bound_by_authenticated_service")
        def tombstoned(backup_owner: str) -> bool:
            if backup_owner != owner:
                # A backup for a different account must never be imported into
                # the currently authenticated account's restore destination.
                return True
            return self.ledger.is_owner_erasure_tombstoned(owner_id=owner)
        try:
            with self.ledger.owner_data_access_guard(owner_id=owner):
                return restore_encrypted_backup(
                    backup, destination, passphrase,
                    owner_erasure_check=tombstoned, **options,
                )
        except Exception as exc:
            from core.account_erasure_ledger import ErasureConflict
            if isinstance(exc, ErasureConflict):
                from ui.desktop.backup import BackupError
                raise BackupError("Restore is blocked because the account is erased or its erasure status is unverified.") from exc
            raise
