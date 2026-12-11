"""Dedicated HTTPS/mTLS adapter for research-runner receipt ingress.

This listener is intentionally separate from Docker observer evidence. Creation
binds the socket but does not start serve_forever; the host owns its lifecycle.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import ssl
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Event
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID, ExtensionOID

from core.sandbox_runtime import SandboxRuntimeError
from evaluation.execution_receipt_store import ExecutionReceiptStoreUnavailable
from evaluation.research_runner_receipt_ingress import (
    AuthenticatedResearchReceiptIngress,
    AuthenticatedResearchRunnerPeer,
)

_MAX_BODY_BYTES = 96 * 1024
_ENDPOINT = "/v1/research/runner-receipts"


@dataclass(frozen=True, slots=True)
class ResearchRunnerMTLSConfig:
    bind_host: str
    bind_port: int
    server_certificate_file: str
    server_private_key_file: str
    client_ca_file: str
    client_crl_file: str
    request_timeout_seconds: float = 5.0
    max_concurrent_requests: int = 16

    def __post_init__(self) -> None:
        if (type(self.bind_host) is not str or not self.bind_host
                or self.bind_host in {"0.0.0.0", "::", "*"}):
            raise ValueError("research_runner_mtls_bind_host_must_be_explicit")
        if type(self.bind_port) is not int or not 1 <= self.bind_port <= 65535:
            raise ValueError("research_runner_mtls_bind_port_invalid")
        for name in ("server_certificate_file", "server_private_key_file", "client_ca_file", "client_crl_file"):
            value = getattr(self, name)
            if type(value) is not str or not value or not Path(value).is_file():
                raise ValueError("research_runner_mtls_file_missing:" + name)
        if (type(self.request_timeout_seconds) not in (int, float)
                or isinstance(self.request_timeout_seconds, bool)
                or not 0.1 <= self.request_timeout_seconds <= 30):
            raise ValueError("research_runner_mtls_timeout_invalid")
        if type(self.max_concurrent_requests) is not int or not 1 <= self.max_concurrent_requests <= 128:
            raise ValueError("research_runner_mtls_concurrency_invalid")


def build_research_runner_tls_context(config: ResearchRunnerMTLSConfig) -> ssl.SSLContext:
    if not isinstance(config, ResearchRunnerMTLSConfig):
        raise TypeError("research_runner_mtls_config_required")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(config.server_certificate_file, config.server_private_key_file)
    context.load_verify_locations(cafile=config.client_ca_file)
    if not hasattr(ssl, "VERIFY_CRL_CHECK_LEAF"):
        raise RuntimeError("research_runner_crl_check_unavailable")
    context.load_verify_locations(cafile=config.client_crl_file)
    context.verify_flags |= ssl.VERIFY_CRL_CHECK_LEAF
    context.set_alpn_protocols(["http/1.1"])
    return context


def _peer_identity(der_certificate: bytes) -> AuthenticatedResearchRunnerPeer:
    if type(der_certificate) is not bytes or not der_certificate:
        raise PermissionError("research_runner_peer_certificate_missing")
    try:
        cert = x509.load_der_x509_certificate(der_certificate)
        eku = cert.extensions.get_extension_for_oid(ExtensionOID.EXTENDED_KEY_USAGE).value
        if ExtendedKeyUsageOID.CLIENT_AUTH not in eku:
            raise ValueError("client_auth_eku_missing")
        san = cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME).value
        uris = san.get_values_for_type(x509.UniformResourceIdentifier)
        if len(uris) != 1:
            raise ValueError("single_runner_spiffe_uri_required")
        return AuthenticatedResearchRunnerPeer(
            certificate_sha256=hashlib.sha256(der_certificate).hexdigest(),
            spiffe_id=uris[0],
        )
    except (ValueError, x509.ExtensionNotFound):
        raise PermissionError("research_runner_peer_certificate_identity_invalid") from None


class _ResearchRunnerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    request_queue_size = 16

    def __init__(self, address, handler, *, tls_context, ingress, config):
        self._ingress = ingress
        self._request_timeout = config.request_timeout_seconds
        self._request_slots = BoundedSemaphore(config.max_concurrent_requests)
        self._serving_event = Event()
        super().__init__(address, handler, bind_and_activate=True)
        try:
            self.socket = tls_context.wrap_socket(self.socket, server_side=True)
        except Exception:
            self.server_close()
            raise

    def service_actions(self):
        # Called from inside BaseServer.serve_forever's poll loop, so a
        # successful wait proves shutdown() can safely be called.
        self._serving_event.set()

    def wait_until_serving(self, timeout):
        return self._serving_event.wait(timeout)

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


def _receipt_error_response(exc: Exception) -> tuple[int, str]:
    """Map internal failures to stable, non-sensitive HTTP outcomes."""
    if isinstance(exc, PermissionError):
        return 403, "runner_not_authorized"
    if isinstance(exc, SandboxRuntimeError):
        return 400, "receipt_rejected"
    if isinstance(exc, ExecutionReceiptStoreUnavailable):
        return 503, "receipt_verification_unavailable"
    if isinstance(exc, (ValueError, OSError, ssl.SSLError)):
        return 400, "receipt_request_invalid"
    return 503, "receipt_verification_unavailable"


class _ResearchRunnerHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "YukiResearchRunner"
    sys_version = ""

    def log_message(self, format, *args):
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
        if self.path != _ENDPOINT or urlsplit(self.path).path != _ENDPOINT:
            self._reply(404, {"error": "not_found"})
            return
        if (self.headers.get("Transfer-Encoding") is not None
                or self.headers.get("Content-Encoding") is not None
                or self.headers.get("Expect") is not None):
            self._reply(400, {"error": "unsupported_request_framing"})
            return
        types = self.headers.get_all("Content-Type", [])
        if len(types) != 1 or types[0].split(";", 1)[0].strip().lower() != "application/json":
            self._reply(415, {"error": "application_json_required"})
            return
        lengths = self.headers.get_all("Content-Length", [])
        raw_length = lengths[0] if len(lengths) == 1 else None
        if raw_length is None or not raw_length.isascii() or not raw_length.isdigit() or len(raw_length) > 8:
            self._reply(411, {"error": "valid_content_length_required"})
            return
        length = int(raw_length)
        if not 1 <= length <= _MAX_BODY_BYTES:
            self._reply(413, {"error": "request_body_size_invalid"})
            return
        cert_der = self.connection.getpeercert(binary_form=True)
        try:
            peer = _peer_identity(cert_der)
            deadline = time.monotonic() + self.server._request_timeout
            remaining, chunks = length, []
            while remaining:
                timeout = deadline - time.monotonic()
                if timeout <= 0:
                    raise TimeoutError
                self.connection.settimeout(timeout)
                chunk = self.rfile.read1(min(remaining, 8192))
                if not chunk:
                    raise ValueError("truncated_body")
                chunks.append(chunk)
                remaining -= len(chunk)
            receipt = self.server._ingress.receive(
                authenticated_peer=peer, envelope=b"".join(chunks),
            )
        except TimeoutError:
            self._reply(408, {"error": "request_deadline_exceeded"})
            return
        except Exception as exc:
            status, error = _receipt_error_response(exc)
            self._reply(status, {"error": error})
            return
        self._reply(200, {
            "accepted": True,
            "receipt_id": receipt.receipt_id,
            "evaluation_run_id": receipt.evaluation_run_id,
            "payload_digest": receipt.payload_digest,
        })

    def do_GET(self):
        self._reply(405, {"error": "method_not_allowed"})

    def do_PUT(self):
        self._reply(405, {"error": "method_not_allowed"})

    def do_DELETE(self):
        self._reply(405, {"error": "method_not_allowed"})


def create_research_runner_mtls_server(
    *, config: ResearchRunnerMTLSConfig,
    ingress: AuthenticatedResearchReceiptIngress,
) -> ThreadingHTTPServer:
    """Bind a listener without starting it; serve_forever is host-controlled."""
    if not isinstance(ingress, AuthenticatedResearchReceiptIngress):
        raise TypeError("authenticated_research_receipt_ingress_required")
    context = build_research_runner_tls_context(config)
    return _ResearchRunnerHTTPServer(
        (config.bind_host, config.bind_port), _ResearchRunnerHandler,
        tls_context=context, ingress=ingress, config=config,
    )
