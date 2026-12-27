"""Regression tests for conservative Linux cgroup resource discovery."""
import tempfile
import unittest
from pathlib import Path

from core.device_agent_client import (
    _effective_cpu_millicores,
    _effective_linux_memory,
)


class EffectiveLinuxResourceLimitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write(self, relative, value):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="ascii")
        return path

    def test_cgroup_v2_memory_clamps_total_and_available_to_limit_and_usage(self):
        self.write("memory.max", str(2 * 1024**3))
        self.write("memory.current", str(1536 * 1024**2))

        total, available = _effective_linux_memory(
            16 * 1024**3, 8 * 1024**3, paths={"v2": self.root},
        )

        self.assertEqual(total, 2 * 1024**3)
        self.assertEqual(available, 512 * 1024**2)

    def test_cgroup_v1_memory_clamps_total_and_available(self):
        self.write("memory.limit_in_bytes", str(3 * 1024**3))
        self.write("memory.usage_in_bytes", str(2 * 1024**3))

        total, available = _effective_linux_memory(
            16 * 1024**3, 8 * 1024**3, paths={"memory": self.root},
        )

        self.assertEqual(total, 3 * 1024**3)
        self.assertEqual(available, 1 * 1024**3)

    def test_malformed_discovered_memory_limit_fails_closed(self):
        self.write("memory.max", "not-a-limit")
        self.write("memory.current", "0")

        total, available = _effective_linux_memory(
            16 * 1024**3, 8 * 1024**3, paths={"v2": self.root},
        )

        self.assertEqual(total, 16 * 1024**3)
        self.assertEqual(available, 0)

    def test_cgroup_v2_fractional_cpu_quota_is_reported_in_millicores(self):
        self.write("cpu.max", "150000 100000")

        self.assertEqual(
            _effective_cpu_millicores(affinity=8, paths={"v2": self.root}),
            1500,
        )

    def test_cgroup_v2_unlimited_quota_respects_affinity(self):
        self.write("cpu.max", "max 100000")

        self.assertEqual(
            _effective_cpu_millicores(affinity=3, paths={"v2": self.root}),
            3000,
        )

    def test_malformed_cgroup_v2_cpu_quota_fails_closed(self):
        self.write("cpu.max", "150000 invalid")

        self.assertEqual(
            _effective_cpu_millicores(affinity=8, paths={"v2": self.root}),
            0,
        )

    def test_cgroup_v1_fractional_cpu_quota_is_reported_in_millicores(self):
        self.write("cpu.cfs_quota_us", "250000")
        self.write("cpu.cfs_period_us", "100000")

        self.assertEqual(
            _effective_cpu_millicores(affinity=8, paths={"cpu": self.root}),
            2500,
        )

    def test_cgroup_v1_unlimited_sentinel_respects_affinity(self):
        self.write("cpu.cfs_quota_us", "-1")
        self.write("cpu.cfs_period_us", "100000")

        self.assertEqual(
            _effective_cpu_millicores(affinity=3, paths={"cpu": self.root}),
            3000,
        )


if __name__ == "__main__":
    unittest.main()
