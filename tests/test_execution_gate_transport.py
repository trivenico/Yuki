from __future__ import annotations

import os

import pytest

from core.execution_gate_transport import ExecutionGateAuthorizationListener


def _listener(tmp_path):
    tmp_path.chmod(0o700)
    return ExecutionGateAuthorizationListener(
        socket_path=str(tmp_path / "authorization.sock"),
        expected_gate_pid=1,
        expected_gate_uid=os.getuid(),
        timeout_seconds=0.1,
    )


def test_delivery_rejects_non_ascii_token_before_accept(tmp_path):
    listener = _listener(tmp_path)
    listener.open()
    try:
        with pytest.raises(ValueError, match="token must contain only ASCII"):
            listener.deliver(token="valid-\u00e9", key=b"k" * 32)
        assert os.path.exists(listener.socket_path)
    finally:
        listener.close()


def test_delivery_rejects_oversized_ascii_token_before_accept(tmp_path):
    listener = _listener(tmp_path)
    listener.open()
    try:
        with pytest.raises(ValueError, match="token is missing or oversized"):
            listener.deliver(token="a" * 32_769, key=b"k" * 32)
        assert os.path.exists(listener.socket_path)
    finally:
        listener.close()
