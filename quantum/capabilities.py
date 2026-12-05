"""Dependency-light capability discovery for optional QPanda3 integration."""
from __future__ import annotations
from dataclasses import dataclass
from importlib import metadata, util
import sys

@dataclass(frozen=True)
class QuantumCapabilities:
    python_supported: bool
    sdk_installed: bool
    sdk_version: str | None
    sdk_importable: bool
    local_simulation_candidate: bool
    cloud_execution_configured: bool = False
    hardware_execution_verified: bool = False

def probe_quantum_capabilities() -> QuantumCapabilities:
    """Check metadata only; do not import SDK, initialize hardware, or use network."""
    python_supported = (3, 10) <= sys.version_info[:2] < (3, 15)
    try:
        version = metadata.version("pyqpanda3")
    except metadata.PackageNotFoundError:
        version = None
    try:
        importable = util.find_spec("pyqpanda3") is not None
    except (ImportError, ValueError, ModuleNotFoundError):
        importable = False
    installed = version is not None
    return QuantumCapabilities(
        python_supported=python_supported, sdk_installed=installed,
        sdk_version=version, sdk_importable=importable,
        local_simulation_candidate=python_supported and installed and importable,
    )
