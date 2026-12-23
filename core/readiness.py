"""Read-only runtime capability inventory for operator diagnostics.

This module detects capabilities without installing packages, starting services,
or changing machine configuration. Detection is not a guarantee that a feature
works; the report intentionally distinguishes availability from verification.
"""
from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import sys
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from dataclasses import asdict, dataclass
from typing import Callable


@dataclass(frozen=True)
class Capability:
    status: str
    detail: str


@dataclass(frozen=True)
class ReadinessReport:
    python: str
    implementation: str
    operating_system: str
    architecture: str
    capabilities: dict[str, Capability]

    def to_dict(self) -> dict:
        data = asdict(self)
        data["capabilities"] = {
            name: asdict(capability)
            for name, capability in self.capabilities.items()
        }
        return data


def _module_available(name: str, finder: Callable = importlib.util.find_spec) -> bool:
    try:
        return finder(name) is not None
    except (ImportError, ValueError, ModuleNotFoundError):
        return False


class _RejectRedirectHandler(HTTPRedirectHandler):
    """Prevent loopback readiness probes from following redirects elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _probe_ollama(base_url: str, timeout: float = 1.0, opener: Callable | None = None) -> Capability:
    """Probe Ollama's local tags endpoint with bounded input, response and timeout."""
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not 0 < timeout <= 3
    ):
        return Capability("unavailable", "Probe timeout must be a finite number greater than 0 and at most 3 seconds.")
    if not isinstance(base_url, str) or not base_url or len(base_url) > 2048:
        return Capability("unavailable", "Ollama endpoint must be a bounded URL string.")
    try:
        parsed = urlsplit(base_url)
        # Force validation of malformed ports before constructing a request.
        _ = parsed.port
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return Capability("unavailable", "Ollama endpoint must be an HTTP(S) URL with a hostname.")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            return Capability("unavailable", "Ollama endpoint must not contain credentials, query, or fragment.")
        # This diagnostic is explicitly for a local model server. Do not let an
        # environment variable turn a readiness check into a remote network probe.
        if parsed.hostname.lower() not in {"localhost", "127.0.0.1", "::1"}:
            return Capability("unavailable", "Only loopback Ollama endpoints are allowed for local readiness checks.")
        endpoint = base_url.rstrip("/") + "/api/tags"
        request = Request(endpoint, headers={"Accept": "application/json"}, method="GET")
        open_url = (build_opener(_RejectRedirectHandler()).open if opener is None else opener)
        with open_url(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                return Capability("unavailable", f"Ollama endpoint returned HTTP {status}.")
            raw_payload = response.read(1_000_001)
        if len(raw_payload) > 1_000_000:
            return Capability("unavailable", "Ollama model-list response exceeded the 1 MB limit.")
        payload = json.loads(raw_payload)
        if not isinstance(payload, dict) or not isinstance(payload.get("models", []), list):
            return Capability("unavailable", "Ollama endpoint returned an invalid model-list response.")
        return Capability("verified", "Ollama tags endpoint responded successfully; inference was not tested.")
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
        # Do not expose endpoint paths, response bodies, or credentials in diagnostics.
        return Capability("unavailable", f"Ollama endpoint probe failed ({type(exc).__name__}).")



def _module_capability(module_name: str, label: str, finder: Callable) -> Capability:
    """Report import discoverability without importing or initializing a backend."""
    if _module_available(module_name, finder):
        return Capability("detected", f"{label} is import-discoverable; runtime execution not verified.")
    return Capability("unavailable", f"{label} is not import-discoverable.")


def _executable_capability(name: str, label: str, finder: Callable) -> Capability:
    """Report PATH discoverability without launching an external process."""
    if finder(name):
        return Capability("detected", f"{label} executable is on PATH; compilation/execution not verified.")
    return Capability("unavailable", f"{label} executable was not found on PATH.")


def _first_executable_capability(
    names: tuple[str, ...], label: str, finder: Callable,
) -> Capability:
    """Detect one of a bounded set of equivalent compiler command names."""
    for name in names:
        if finder(name):
            return Capability("detected", f"{label} executable '{name}' is on PATH; compilation not verified.")
    return Capability("unavailable", f"No supported {label} executable was found on PATH.")


def build_readiness_report(
    *,
    environ: dict[str, str] | None = None,
    executable_finder: Callable[[str], str | None] = shutil.which,
    module_finder: Callable[[str], object] = importlib.util.find_spec,
    ollama_probe: Callable[[str, float], Capability] = _probe_ollama,
) -> ReadinessReport:
    """Build a deterministic, side-effect-free report of locally detectable features."""
    env = os.environ if environ is None else environ
    capabilities: dict[str, Capability] = {
        "python_runtime": Capability("detected", sys.version.split()[0]),
        "ollama_cli": (
            Capability("detected", "Ollama executable is on PATH; server/model not verified.")
            if executable_finder("ollama")
            else Capability("unavailable", "Ollama executable not found on PATH.")
        ),
        "ollama_server": (
            ollama_probe(str(env.get("YUKI_OLLAMA_BASE_URL", "http://127.0.0.1:11434")).strip(), 1.0)
            if executable_finder("ollama")
            else Capability("unavailable", "Ollama CLI is unavailable; server connectivity was not checked.")
        ),
        "ollama_model_config": (
            Capability("configured", "A local model name is configured; model availability not verified.")
            if str(env.get("YUKI_OLLAMA_MODEL", "")).strip()
            else Capability("unconfigured", "Set YUKI_OLLAMA_MODEL to select a local model.")
        ),
        "pytorch": (
            Capability("detected", "PyTorch is import-discoverable; accelerator availability not verified.")
            if _module_available("torch", module_finder)
            else Capability("unavailable", "PyTorch is not import-discoverable.")
        ),
        "onnxruntime": (
            Capability("detected", "ONNX Runtime is import-discoverable; execution providers not verified.")
            if _module_available("onnxruntime", module_finder)
            else Capability("unavailable", "ONNX Runtime is not import-discoverable.")
        ),
        "jax": _module_capability("jax", "JAX", module_finder),
        "triton": _module_capability("triton", "Triton", module_finder),
        "cuda_toolkit": _executable_capability("nvcc", "CUDA compiler", executable_finder),
        "cuda_driver_tools": _executable_capability("nvidia-smi", "NVIDIA driver utility", executable_finder),
        "rust_compiler": _executable_capability("rustc", "Rust compiler", executable_finder),
        "rust_package_manager": _executable_capability("cargo", "Cargo package manager", executable_finder),
        "cpp_compiler": _first_executable_capability(
            ("c++", "clang++", "g++"), "C++ compiler", executable_finder,
        ),
        "mojo_compiler": _executable_capability("mojo", "Mojo compiler", executable_finder),
        "max_runtime": _executable_capability("max", "MAX runtime CLI", executable_finder),
    }
    return ReadinessReport(
        python=platform.python_version(),
        implementation=platform.python_implementation(),
        operating_system=platform.system(),
        architecture=platform.machine(),
        capabilities=capabilities,
    )
