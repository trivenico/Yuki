import unittest
from importlib import metadata
from unittest.mock import patch
from quantum.capabilities import probe_quantum_capabilities

class QuantumCapabilityTests(unittest.TestCase):
    @patch("quantum.capabilities.util.find_spec", return_value=None)
    @patch("quantum.capabilities.metadata.version", side_effect=metadata.PackageNotFoundError)
    def test_missing_optional_sdk_is_safe(self, _version, _spec):
        result = probe_quantum_capabilities()
        self.assertFalse(result.sdk_installed)
        self.assertFalse(result.sdk_importable)
        self.assertFalse(result.local_simulation_candidate)
        self.assertFalse(result.cloud_execution_configured)
        self.assertFalse(result.hardware_execution_verified)

    @patch("quantum.capabilities.sys.version_info", (3, 11, 0))
    @patch("quantum.capabilities.util.find_spec", return_value=object())
    @patch("quantum.capabilities.metadata.version", return_value="0.5.1")
    def test_installed_sdk_is_only_local_candidate(self, _version, _spec):
        result = probe_quantum_capabilities()
        self.assertTrue(result.sdk_installed)
        self.assertTrue(result.sdk_importable)
        self.assertTrue(result.local_simulation_candidate)
        self.assertFalse(result.cloud_execution_configured)
        self.assertFalse(result.hardware_execution_verified)

    @patch("quantum.capabilities.sys.version_info", (3, 9, 0))
    @patch("quantum.capabilities.util.find_spec", return_value=object())
    @patch("quantum.capabilities.metadata.version", return_value="0.5.1")
    def test_unsupported_python_is_not_candidate(self, _version, _spec):
        result = probe_quantum_capabilities()
        self.assertFalse(result.python_supported)
        self.assertFalse(result.local_simulation_candidate)

if __name__ == "__main__":
    unittest.main()
