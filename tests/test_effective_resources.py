import tempfile
import unittest
from pathlib import Path

from automation.effective_resources import discover_effective_resources


class EffectiveResourceDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    @staticmethod
    def sysconf(name):
        return {
            "SC_PHYS_PAGES": 1024 * 1024,
            "SC_AVPHYS_PAGES": 512 * 1024,
            "SC_PAGE_SIZE": 4096,
        }[name]

    def write(self, relative, value):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="ascii")

    def test_v2_memory_limit_and_usage_reduce_effective_available_memory(self):
        self.write("memory.max", str(256 * 1024 * 1024))
        self.write("memory.current", str(96 * 1024 * 1024))
        result = discover_effective_resources(
            cgroup_root=self.root, sysconf=self.sysconf, cpu_count=lambda: 8,
            cpu_affinity=lambda: {0, 1, 2, 3},
        )
        self.assertEqual(result.cgroup_version, 2)
        self.assertEqual(result.memory_limit_bytes, 256 * 1024 * 1024)
        self.assertEqual(result.memory_current_bytes, 96 * 1024 * 1024)
        self.assertEqual(result.effective_memory_available_bytes, 160 * 1024 * 1024)

    def test_v1_memory_limit_is_supported(self):
        self.write("memory/memory.limit_in_bytes", str(128 * 1024 * 1024))
        self.write("memory/memory.usage_in_bytes", str(32 * 1024 * 1024))
        result = discover_effective_resources(
            cgroup_root=self.root, sysconf=self.sysconf, cpu_count=lambda: 4,
            cpu_affinity=lambda: {0, 1, 2, 3},
        )
        self.assertEqual(result.cgroup_version, 1)
        self.assertEqual(result.memory_limit_bytes, 128 * 1024 * 1024)
        self.assertEqual(result.effective_memory_available_bytes, 96 * 1024 * 1024)

    def test_v2_cpu_quota_and_affinity_both_bound_effective_cpu(self):
        self.write("cpu.max", "150000 100000")
        result = discover_effective_resources(
            cgroup_root=self.root, sysconf=self.sysconf, cpu_count=lambda: 16,
            cpu_affinity=lambda: {0, 1, 2, 3},
        )
        self.assertEqual(result.affinity_cpu_count, 4)
        self.assertEqual(result.cpu_quota_millicores, 1500)
        self.assertEqual(result.effective_cpu_millicores, 1500)

    def test_v1_cpu_quota_is_supported(self):
        self.write("cpu/cpu.cfs_quota_us", "50000")
        self.write("cpu/cpu.cfs_period_us", "100000")
        result = discover_effective_resources(
            cgroup_root=self.root, sysconf=self.sysconf, cpu_count=lambda: 8,
            cpu_affinity=lambda: {0, 1, 2, 3},
        )
        self.assertEqual(result.cpu_quota_millicores, 500)
        self.assertEqual(result.effective_cpu_millicores, 500)

    def test_unlimited_missing_and_inaccessible_values_fall_back(self):
        self.write("memory.max", "max")
        self.write("cpu.max", "max 100000")
        result = discover_effective_resources(
            cgroup_root=self.root, sysconf=self.sysconf, cpu_count=lambda: 8,
            cpu_affinity=lambda: {0, 1},
        )
        self.assertIsNone(result.memory_limit_bytes)
        self.assertEqual(result.effective_memory_available_bytes, 512 * 1024 * 4096)
        self.assertEqual(result.effective_cpu_millicores, 2000)

    def test_malformed_negative_and_implausible_limits_are_ignored(self):
        self.write("memory.max", "-1")
        self.write("memory.current", "not-a-number")
        self.write("cpu.max", "999999999999999999999999 1")
        result = discover_effective_resources(
            cgroup_root=self.root, sysconf=self.sysconf, cpu_count=lambda: 4,
            cpu_affinity=lambda: {0, 1, 2, 3},
        )
        self.assertIsNone(result.memory_limit_bytes)
        self.assertIsNone(result.memory_current_bytes)
        self.assertIsNone(result.cpu_quota_millicores)
        self.assertEqual(result.effective_cpu_millicores, 4000)

    def test_host_bounds_reject_unreasonably_large_cgroup_limits(self):
        self.write("memory.max", str(10**15))
        result = discover_effective_resources(
            cgroup_root=self.root, sysconf=self.sysconf, cpu_count=lambda: 2,
            cpu_affinity=lambda: {0, 1},
        )
        self.assertIsNone(result.memory_limit_bytes)

    def test_discovery_is_read_only_and_payload_is_bounded(self):
        self.write("memory.max", str(128 * 1024 * 1024))
        result = discover_effective_resources(
            cgroup_root=self.root, sysconf=self.sysconf, cpu_count=lambda: 2,
            cpu_affinity=lambda: {0, 1},
        )
        payload = result.as_dict()
        self.assertEqual(set(payload), {
            "host_memory_bytes", "host_memory_available_bytes",
            "memory_limit_bytes", "memory_current_bytes",
            "effective_memory_available_bytes", "host_cpu_count",
            "affinity_cpu_count", "cpu_quota_millicores",
            "effective_cpu_millicores", "cgroup_version",
        })
        self.assertLessEqual(len(payload), 10)
        self.assertTrue((self.root / "memory.max").exists())


if __name__ == "__main__":
    unittest.main()
