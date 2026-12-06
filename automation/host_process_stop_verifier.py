"""Trusted Linux host verifier for abandoned process execution reconciliation.

The configured host identity is operator-owned. Tenant identifiers select only
an owner-scoped ledger record; they never select a host, PID, or process group.
"""
from __future__ import annotations

from automation.process_identity import process_group_is_stopped


class HostProcessStopVerifier:
    """Resolve persisted identity and prove its process group is absent."""

    def __init__(self, *, ledger, host_id: str) -> None:
        if not callable(getattr(ledger, "get_process_identity_for_reconciliation", None)):
            raise TypeError("a trusted process execution ledger is required")
        if (not isinstance(host_id, str) or not host_id
                or host_id != host_id.strip() or len(host_id) > 200
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in host_id)):
            raise ValueError("host_id must be canonical bounded text")
        self._ledger = ledger
        self._host_id = host_id

    def __call__(self, owner_id: str, execution_id: str) -> bool:
        """Return true only when the exact recorded process group is absent."""
        try:
            identity = self._ledger.get_process_identity_for_reconciliation(
                actor_id=owner_id, execution_id=execution_id
            )
            if identity is None:
                return False
            return process_group_is_stopped(identity, host_id=self._host_id) is True
        except Exception:
            # Reconciliation is conservative: uncertainty retains the lock.
            return False
