from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from core.sandbox_runtime import SandboxRuntimeError
from evaluation.execution_receipt_store import ExecutionReceiptStoreUnavailable
from api.research_runner_receipt_server import (
    ResearchRunnerMTLSConfig,
    _peer_identity,
    _receipt_error_response,
)


def _certificate(*, client_auth=True, uri="spiffe://yuki.internal/yuki/research-runner/runner-1"):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "runner-test")])
    now = datetime.now(timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(uri)]), critical=False)
    )
    if client_auth:
        builder = builder.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
    cert = builder.sign(key, hashes.SHA256())
    return key, cert


def test_peer_identity_requires_client_auth_and_runner_spiffe_uri():
    _, cert = _certificate()
    peer = _peer_identity(cert.public_bytes(serialization.Encoding.DER))
    assert peer.spiffe_id == "spiffe://yuki.internal/yuki/research-runner/runner-1"
    assert len(peer.certificate_sha256) == 64


def test_peer_identity_rejects_missing_client_auth_eku():
    _, cert = _certificate(client_auth=False)
    with pytest.raises(PermissionError, match="identity_invalid"):
        _peer_identity(cert.public_bytes(serialization.Encoding.DER))


def test_peer_identity_rejects_observer_spiffe_identity():
    _, cert = _certificate(uri="spiffe://yuki.internal/yuki/observer/host-1")
    with pytest.raises(PermissionError, match="identity_invalid"):
        _peer_identity(cert.public_bytes(serialization.Encoding.DER))


def test_mtls_config_rejects_wildcard_bind_and_invalid_limits(tmp_path):
    for name in ("server.pem", "server-key.pem", "ca.pem", "crl.pem"):
        (tmp_path / name).write_text("placeholder")
    kwargs = dict(
        bind_port=9443,
        server_certificate_file=str(tmp_path / "server.pem"),
        server_private_key_file=str(tmp_path / "server-key.pem"),
        client_ca_file=str(tmp_path / "ca.pem"),
        client_crl_file=str(tmp_path / "crl.pem"),
    )
    with pytest.raises(ValueError, match="bind_host"):
        ResearchRunnerMTLSConfig(bind_host="0.0.0.0", **kwargs)
    with pytest.raises(ValueError, match="concurrency"):
        ResearchRunnerMTLSConfig(bind_host="127.0.0.1", max_concurrent_requests=129, **kwargs)
    with pytest.raises(ValueError, match="port"):
        ResearchRunnerMTLSConfig(bind_host="127.0.0.1", bind_port=0, **{k:v for k,v in kwargs.items() if k != "bind_port"})



def test_http_error_mapping_is_stable_and_does_not_expose_internal_errors():
    assert _receipt_error_response(PermissionError("private detail")) == (403, "runner_not_authorized")
    assert _receipt_error_response(SandboxRuntimeError("signature detail")) == (400, "receipt_rejected")
    assert _receipt_error_response(ValueError("parser detail")) == (400, "receipt_request_invalid")
    assert _receipt_error_response(ExecutionReceiptStoreUnavailable("database detail")) == (
        503, "receipt_verification_unavailable",
    )
    assert _receipt_error_response(RuntimeError("unexpected internal detail")) == (
        503, "receipt_verification_unavailable",
    )
