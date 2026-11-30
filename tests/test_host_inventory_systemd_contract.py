import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy" / "systemd"


class HostInventorySystemdContractTests(unittest.TestCase):
    def test_signing_agent_requires_reader_and_has_no_capabilities(self):
        unit = (DEPLOY / "yuki-host-runtime-inventory.service.example").read_text()
        self.assertIn("Requires=yuki-host-inventory-reader.service", unit)
        self.assertIn("After=local-fs.target yuki-host-inventory-reader.service", unit)
        self.assertIn("CapabilityBoundingSet=\n", unit)
        self.assertIn("AmbientCapabilities=\n", unit)
        self.assertNotIn("AmbientCapabilities=CAP_SYS_PTRACE", unit)
        self.assertNotIn("CapabilityBoundingSet=CAP_SYS_PTRACE", unit)

    def test_reader_defaults_to_no_host_inspection_capability(self):
        unit = (DEPLOY / "yuki-host-inventory-reader.service.example").read_text()
        self.assertIn("KillMode=control-group", unit)
        self.assertIn("CapabilityBoundingSet=\n", unit)
        self.assertIn("AmbientCapabilities=\n", unit)
        self.assertIn("ReadOnlyPaths=/etc/yuki/sbom /etc/yuki/sbom-publisher-reader.key", unit)

    def test_reader_and_signing_agent_use_separate_environment_identities(self):
        reader = (DEPLOY / "host-inventory-reader.env.example").read_text()
        agent = (DEPLOY / "host-runtime-inventory.env.example").read_text()
        self.assertIn("YUKI_INVENTORY_READER_SERVICE_UID=993", reader)
        self.assertIn("YUKI_HOST_INVENTORY_SERVICE_UID=991", agent)
        self.assertIn("YUKI_HOST_INVENTORY_WORKER_UID=993", agent)
        self.assertNotIn("YUKI_HOST_INVENTORY_SBOM_PUBLISHER_KEY_FILE", agent)


if __name__ == "__main__":
    unittest.main()
