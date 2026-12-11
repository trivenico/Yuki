"""Dedicated HTTPS/mTLS server adapter for Docker evidence ingress.

Deploy behind a network policy. Client identity is derived exclusively from
the verified TLS peer certificate; HTTP headers cannot override it.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import ssl
import time
from threading import BoundedSemaphore
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID, ExtensionOID

from core.sandbox_docker_evidence_transport import (
    AuthenticatedDockerEvidenceIngress,
    AuthenticatedObserverPeer,
)

_MAX_BODY_BYTES = 96 * 1024
_ENDPOINT = "/v1/sandbox/docker-observations"


@dataclass(frozen=True, slots=True)
class ObserverMTLSConfig:
    bind_host: str
    bind_port: int
    server_certificate_file: str
    server_private_key_file: str
    client_ca_file: str
    client_crl_file: str
    request_timeout_seconds: float = 5.0

    def __post_init__(self) -> None:
        if (type(self.bind_host) is not str or not self.bind_host
                or self.bind_host in {"0.0.0.0", "::", ""}):
            raise ValueError("observer_mtls_bind_host_must_be_explicit")
        if type(self.bind_port) is not int or not 1 <= self.bind_port <= 65535:
            raise ValueError("observer_mtls_bind_port_invalid")
        for name in ("server_certificate_file", "server_private_key_file", "client_ca_file", "client_crl_file"):
            value = getattr(self, name)
            if type(value) is not str or not value or not Path(value).is_file():
                raise ValueError("observer_mtls_file_missing:" + name)
        if (type(self.request_timeout_seconds) not in (int, float)
                or isinstance(self.request_timeout_seconds, bool)
                or not 0.1 <= self.request_timeout_seconds <= 30):
            raise ValueError("observer_mtls_request_timeout_invalid")


def build_observer_tls_context(config: ObserverMTLSConfig) -> ssl.SSLContext:
    """Build TLS server context requiring CA-validated, non-revoked client certs."""
    if not isinstance(config, ObserverMTLSConfig):
        raise TypeError("observer_mtls_config_required")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(
        certfile=config.server_certificate_file,
        keyfile=config.server_private_key_file,
    )
    context.load_verify_locations(cafile=config.client_ca_file)
    if not hasattr(ssl, "VERIFY_CRL_CHECK_LEAF"):
        raise RuntimeError("observer_mtls_crl_check_unavailable")
    context.load_verify_locations(cafile=config.client_crl_file)
    context.verify_flags |= ssl.VERIFY_CRL_CHECK_LEAF
    context.set_alpn_protocols(["http/1.1"])
    return context


def _peer_identity(der_certificate: bytes) -> AuthenticatedObserverPeer:
    """Validate client-auth EKU and a single SPIFFE URI SAN after TLS validation."""
    if type(der_certificate) is not bytes or not der_certificate:
        raise PermissionError("observer_mtls_peer_certificate_missing")
    try:
        cert = x509.load_der_x509_certificate(der_certificate)
        eku = cert.extensions.get_extension_for_oid(ExtensionOID.EXTENDED_KEY_USAGE).value
        if ExtendedKeyUsageOID.CLIENT_AUTH not in eku:
            raise ValueError("client_auth_eku_missing")
        san = cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME).value
        uris = san.get_values_for_type(x509.UniformResourceIdentifier)
        if len(uris) != 1:
            raise ValueError("single_spiffe_uri_required")
        return AuthenticatedObserverPeer(
            certificate_sha256=hashlib.sha256(der_certificate).hexdigest(),
            spiffe_id=uris[0],
        )
    except (ValueError, x509.ExtensionNotFound):
        raise PermissionError("observer_mtls_peer_certificate_identity_invalid") from None


class _ObserverHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    request_queue_size = 16

    def __init__(self, server_address, handler, *, tls_context, ingress, timeout):
        self._ingress = ingress
        self._request_timeout = timeout
        self._request_slots = BoundedSemaphore(16)
        super().__init__(server_address, handler, bind_and_activate=True)
        try:
            self.socket = tls_context.wrap_socket(self.socket, server_side=True)
        except Exception:
            self.server_close()
            raise

    def process_request(self, request, client_address):
        if not self._request_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_slots.release()

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(self._request_timeout)
        return request, address


class _EvidenceHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "YukiObserver"
    sys_version = ""

    def log_message(self, format, *args):
        # Do not log request bodies, certificate data, or caller-controlled paths.
        return

    def _reply(self, status: int, value: dict) -> None:
        body = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_POST(self):
        if urlsplit(self.path).path != _ENDPOINT or self.path != _ENDPOINT:
            self._reply(404, {"error": "not_found"})
            return
        if self.headers.get("Transfer-Encoding") is not None:
            self._reply(400, {"error": "transfer_encoding_not_supported"})
            return
        if self.headers.get("Content-Encoding") is not None:
            self._reply(415, {"error": "content_encoding_not_supported"})
            return
        if self.headers.get("Expect") is not None:
            self._reply(417, {"error": "expectation_not_supported"})
            return
        content_types = self.headers.get_all("Content-Type", [])
        if (len(content_types) != 1
                or content_types[0].split(";", 1)[0].strip().lower() != "application/json"):
            self._reply(415, {"error": "application_json_required"})
            return
        lengths = self.headers.get_all("Content-Length", [])
        raw_length = lengths[0] if len(lengths) == 1 else None
        if raw_length is None or not raw_length.isascii() or not raw_length.isdigit():
            self._reply(411, {"error": "content_length_required"})
            return
        if len(raw_length) > 8:
            self._reply(413, {"error": "request_body_size_invalid"})
            return
        length = int(raw_length)
        if length < 1 or length > _MAX_BODY_BYTES:
            self._reply(413, {"error": "request_body_size_invalid"})
            return
        delivery_ids = self.headers.get_all("X-Yuki-Delivery-ID", [])
        if len(delivery_ids) != 1:
            self._reply(400, {"error": "delivery_id_required"})
            return
        cert_der = self.connection.getpeercert(binary_form=True)
        try:
            peer = _peer_identity(cert_der)
            deadline = time.monotonic() + self.server._request_timeout
            remaining = length
            chunks = []
            while remaining:
                timeout = deadline - time.monotonic()
                if timeout <= 0:
                    raise TimeoutError("request_deadline_exceeded")
                self.connection.settimeout(timeout)
                chunk = self.rfile.read1(min(remaining, 8192))
                if not chunk:
                    raise ValueError("request_body_truncated")
                chunks.append(chunk)
                remaining -= len(chunk)
            envelope = b"".join(chunks)
            result = self.server._ingress.receive(
                authenticated_peer=peer, envelope=envelope,
                delivery_id=delivery_ids[0],
            )
        except TimeoutError:
            self._reply(408, {"error": "request_deadline_exceeded"})
            return
        except PermissionError:
            self._reply(403, {"error": "observer_not_authorized"})
            return
        except (ValueError, OSError, ssl.SSLError):
            self._reply(400, {"error": "evidence_request_invalid"})
            return
        except Exception:
            self._reply(503, {"error": "evidence_verification_unavailable"})
            return
        self._reply(200, {
            "accepted": True,
            "lifecycle_attempt_id": result["lifecycle_attempt_id"],
            "lifecycle_version": result["lifecycle_version"],
            "payload_digest": result["payload_digest"],
            "consumed": True,
        })

    def do_GET(self):
        self._reply(405, {"error": "method_not_allowed"})

    def do_PUT(self):
        self._reply(405, {"error": "method_not_allowed"})

    def do_DELETE(self):
        self._reply(405, {"error": "method_not_allowed"})


def create_observer_mtls_server(
    *, config: ObserverMTLSConfig, ingress: AuthenticatedDockerEvidenceIngress,
) -> ThreadingHTTPServer:
    """Create (but do not start) the dedicated mTLS evidence ingress server."""
    if not isinstance(ingress, AuthenticatedDockerEvidenceIngress):
        raise TypeError("authenticated_docker_evidence_ingress_required")
    context = build_observer_tls_context(config)
    return _ObserverHTTPServer(
        (config.bind_host, config.bind_port), _EvidenceHandler,
        tls_context=context, ingress=ingress,
        timeout=config.request_timeout_seconds,
    )
