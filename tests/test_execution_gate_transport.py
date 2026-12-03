from __future__ import annotations

import pytest

from core.execution_gate_transport import ExecutionGateAuthorizationListener


def _listener():
    # These validation cases must fail before any socket operation. Construct
    # the minimum listener state directly so the tests also run on platforms
    # without Linux SO_PEERCRED support.
    listener = object.__new__(ExecutionGateAuthorizationListener)
    listener._listener = object()
    listener._consumed = False
    listener.expected_gate_pid = 1
    listener.expected_gate_uid = 0
    return listener


def test_delivery_rejects_non_ascii_token_before_accept():
    listener = _listener()
    marker = listener._listener

    with pytest.raises(ValueError, match="token must contain only ASCII"):
        listener.deliver(token="valid-\u00e9", key=b"k" * 32)

    assert listener._listener is marker
    assert listener._consumed is False


def test_delivery_rejects_oversized_ascii_token_before_accept():
    listener = _listener()
    marker = listener._listener

    with pytest.raises(ValueError, match="token is missing or oversized"):
        listener.deliver(token="a" * 32_769, key=b"k" * 32)

    assert listener._listener is marker
    assert listener._consumed is False
