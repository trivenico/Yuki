"""Dedicated observer mTLS adapter tests; authored, not run."""
from datetime import datetime, timedelta, timezone
import unittest

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from cryptography.hazmat.primitives.serialization import Encoding

from api.sandbox_docker_evidence_server import _peer_identity


def _certificate_der(*, client_auth=True, uri_sans=None):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "observer-test")])
    now = datetime.now(timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([
                x509.UniformResourceIdentifier(uri)
                for uri in (uri_sans or ["spiffe://yuki.example/yuki/observer/host-1"])
            ]), critical=False,
        )
    )
    if client_auth:
        builder = builder.add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]),
            critical=False,
        )
    return builder.sign(key, hashes.SHA256()).public_bytes(Encoding.DER)


class ObserverMTLSPeerIdentityTests(unittest.TestCase):
    def test_extracts_fingerprint_and_single_spiffe_san(self):
        der = _certificate_der()
        peer = _peer_identity(der)
        import hashlib
        self.assertEqual(peer.certificate_sha256, hashlib.sha256(der).hexdigest())
        self.assertEqual(peer.spiffe_id, "spiffe://yuki.example/yuki/observer/host-1")

    def test_rejects_certificate_without_client_auth_eku(self):
        with self.assertRaisesRegex(PermissionError, "identity_invalid"):
            _peer_identity(_certificate_der(client_auth=False))

    def test_rejects_multiple_uri_sans(self):
        with self.assertRaisesRegex(PermissionError, "identity_invalid"):
            _peer_identity(_certificate_der(uri_sans=[
                "spiffe://yuki.example/yuki/observer/host-1",
                "spiffe://yuki.example/yuki/observer/host-2",
            ]))

    def test_rejects_non_spiffe_uri_san(self):
        with self.assertRaisesRegex(PermissionError, "identity_invalid"):
            _peer_identity(_certificate_der(uri_sans=["https://example.invalid/observer"]))
