"""Trusted orchestration for durable, identity-gated bounded executions.

Only operator-configured handler IDs are accepted. Callers provide data and an
owner identity resolved by the host application; they never select import paths.
"""
from __future__ import annotations

import json

from automation.bounded_process_execution_ledger import (
    BoundedProcessExecutionLedger,
)
from automation.bounded_process_runner import (
    BoundedProcessResult,
    BoundedProcessRunner,
    BoundedProcessTimedOut,
    BoundedProcessCancelled,
)


class BoundedProcessExecutionService:
    """Reserve, register OS identity, execute, and persist bounded outcomes."""

    def __init__(self, *, runner: BoundedProcessRunner,
                 ledger: BoundedProcessExecutionLedger,
                 host_id: str, handler_registry: dict[str, str]) -> None:
        if not isinstance(runner, BoundedProcessRunner):
            raise TypeError("runner must be a BoundedProcessRunner")
        if not isinstance(ledger, BoundedProcessExecutionLedger):
            raise TypeError("ledger must be a BoundedProcessExecutionLedger")
        if (not isinstance(host_id, str) or not host_id
                or host_id != host_id.strip() or len(host_id) > 200
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in host_id)):
            raise ValueError("host_id must be canonical operator-owned text")
        if type(handler_registry) is not dict or not handler_registry:
            raise TypeError("operator handler_registry must be a non-empty dict")
        for handler_id, handler_path in handler_registry.items():
            if (not isinstance(handler_id, str) or not handler_id
                    or handler_id != handler_id.strip() or len(handler_id) > 128
                    or any(ord(ch) < 32 or ord(ch) == 127 for ch in handler_id)):
                raise ValueError("handler IDs must be canonical bounded text")
            if not isinstance(handler_path, str) or handler_path not in runner.allowed_handlers:
                raise ValueError("every handler path must be in the runner allowlist")
        self.runner = runner
        self.ledger = ledger
        self.host_id = host_id
        self.handler_registry = dict(handler_registry)

    def execute(self, *, owner_id: str, execution_id: str,
                handler_id: str, payload: dict, should_cancel=None) -> BoundedProcessResult:
        """Execute one registered handler, with durable identity before start."""
        if handler_id not in self.handler_registry:
            raise ValueError("handler_id is not in the trusted operator registry")
        if type(payload) is not dict:
            raise TypeError("payload must be a JSON object")
        input_bytes = json.dumps(
            payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        # Enforce the runner's byte limit before hashing/reserving the attempt.
        # This prevents oversized requests from creating durable reservations
        # that can never be executed by the configured runner.
        if len(input_bytes) > self.runner.max_payload_bytes:
            raise ValueError("handler payload exceeds configured size limit")
        self.ledger.reserve(
            owner_id=owner_id,
            execution_id=execution_id,
            handler_id=handler_id,
            input_bytes=input_bytes,
        )

        execution_started = False

        def register_before_start(identity) -> None:
            nonlocal execution_started
            self.ledger.register_process_identity(
                owner_id=owner_id, execution_id=execution_id, identity=identity
            )
            self.ledger.mark_running(
                owner_id=owner_id, execution_id=execution_id
            )
            execution_started = True

        try:
            result = self.runner.run(
                handler_path=self.handler_registry[handler_id],
                payload=payload,
                should_cancel=should_cancel,
                host_id=self.host_id,
                on_process_started=register_before_start,
            )
        except BoundedProcessTimedOut:
            if execution_started:
                self.ledger.finish(
                    owner_id=owner_id, execution_id=execution_id,
                    status="timed_out", failure_category="deadline_exceeded",
                )
            # Before identity registration, retain the reservation for
            # conservative host-side reconciliation; never claim a terminal
            # outcome without a durable running transition.
            raise
        except BoundedProcessCancelled:
            if execution_started:
                self.ledger.finish(
                    owner_id=owner_id, execution_id=execution_id,
                    status="cancelled", failure_category="cancelled",
                )
            raise
        except Exception:
            # A startup/registration failure can leave the reservation in
            # 'reserved'. Do not invent a terminal outcome without a durable
            # running transition; stale reconciliation requires host proof.
            if execution_started:
                self.ledger.finish(
                    owner_id=owner_id, execution_id=execution_id,
                    status="failed", failure_category="handler_failed",
                )
            raise

        result_bytes = json.dumps(
            result.value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        self.ledger.finish(
            owner_id=owner_id, execution_id=execution_id,
            status="succeeded", result_bytes=result_bytes,
        )
        return result
