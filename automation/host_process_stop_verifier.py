"""Trusted Linux host verifier and composition for process reconciliation.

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
            return False


def build_host_verified_process_ledger(
    database_path: str, *, authorize, host_id: str
):
    """Construct a ledger with its host verifier wired without caller callbacks.

    The private holder resolves the ledger/verifier construction dependency.
    The returned ledger is the only public object; its verifier is fixed to the
    operator-provided host ID and the same owner-scoped ledger instance.
    """
    from automation.bounded_process_execution_ledger import BoundedProcessExecutionLedger

    holder = {}

    def confirm_stopped(owner_id: str, execution_id: str) -> bool:
        verifier = holder.get("verifier")
        if verifier is None:
            return False
        return verifier(owner_id, execution_id)

    ledger = BoundedProcessExecutionLedger(
        database_path,
        authorize=authorize,
        confirm_process_stopped=confirm_stopped,
    )
    holder["verifier"] = HostProcessStopVerifier(ledger=ledger, host_id=host_id)
    return ledger


def build_host_verified_process_execution_service(
    database_path: str, *, authorize, runner, host_id: str, handler_registry: dict
):
    """Compose runner and host-verified ledger under one operator host identity."""
    from automation.bounded_process_execution_service import (
        BoundedProcessExecutionService,
    )
    from automation.bounded_process_runner import BoundedProcessRunner

    if not isinstance(runner, BoundedProcessRunner):
        raise TypeError("runner must be a BoundedProcessRunner")
    ledger = build_host_verified_process_ledger(
        database_path, authorize=authorize, host_id=host_id
    )
    return BoundedProcessExecutionService(
        runner=runner,
        ledger=ledger,
        host_id=host_id,
        handler_registry=handler_registry,
    )
