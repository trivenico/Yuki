"""Shared exception contracts for trusted task execution handlers."""
from __future__ import annotations


class RetryableTaskError(Exception):
    """Signal that a handler guarantees replay safety using stable idempotency keys.

    This is a trusted application-handler contract, not a signal that arbitrary
    failures or uncertain external effects may be replayed.
    """
