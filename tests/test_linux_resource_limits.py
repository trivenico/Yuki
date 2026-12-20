from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.linux_resource_limits import discover_linux_limits


class LinuxResourceLimitTests(unittest.TestCase):
    def fixture(self, *, cgroup_text, mount_text, files):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        proc = root / "proc"
        proc.mkdir()
        (proc / "cgroup").write_text(cgroup_text, encoding="ascii")
        (proc / "mountinfo").write_text(mount_text.format(mount=root / "mount"), encoding="ascii")
        for relative, value in files.items():
            target = root / "mount" / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(value, encoding="ascii")
        return discover_linux_limits(
            cgroup_file=proc / "cgroup", mountinfo_file=proc / "mountinfo",
        )

    def test_v2_nested_non_root_mount_and_fractional_cpu(self):
        limits = self.fixture(
            cgroup_text="0::/tenant/workload\n",
            mount_text="36 25 0:32 /tenant {mount} rw - cgroup2 cgroup rw\n",
            files={
                "workload/memory.max": "1073741824\n",
                "workload/memory.current": "268435456\n",
                "workload/cpu.max": "50000 100000\n",
            },
        )
        self.assertEqual(limits["memory_limit_bytes"], 1073741824)
        self.assertEqual(limits["memory_current_bytes"], 268435456)
        self.assertEqual(limits["cpu_millicores"], 500)

    def test_v2_cpu_quota_preserves_quarter_and_one_and_half_cores(self):
        for quota, expected in (("25000 100000", 250), ("150000 100000", 1500)):
            with self.subTest(quota=quota):
                limits = self.fixture(
                    cgroup_text="0::/group\n",
                    mount_text="36 25 0:32 / {mount} rw - cgroup2 cgroup rw\n",
                    files={"group/cpu.max": quota, "group/memory.max": "max"},
                )
                self.assertEqual(limits["cpu_millicores"], expected)
                self.assertNotIn("memory_limit_bytes", limits)

    def test_v2_unlimited_cpu_is_not_reported_as_a_quota(self):
        limits = self.fixture(
            cgroup_text="0::/group\n",
            mount_text="36 25 0:32 / {mount} rw - cgroup2 cgroup rw\n",
            files={"group/cpu.max": "max 100000", "group/memory.max": "max"},
        )
        self.assertNotIn("cpu_millicores", limits)

    def test_v1_nested_controller_mounts_and_fractional_cpu(self):
        limits = self.fixture(
            cgroup_text="2:cpu,cpuacct:/slice/app\n3:memory:/slice/app\n",
            mount_text=(
                "36 25 0:32 /slice {mount}/cpu rw - cgroup cgroup rw,cpu,cpuacct\n"
                "37 25 0:33 /slice {mount}/memory rw - cgroup cgroup rw,memory\n"
            ),
            files={
                "cpu/app/cpu.cfs_quota_us": "150000",
                "cpu/app/cpu.cfs_period_us": "100000",
                "memory/app/memory.limit_in_bytes": "2147483648",
                "memory/app/memory.usage_in_bytes": "536870912",
            },
        )
        self.assertEqual(limits["cpu_millicores"], 1500)
        self.assertEqual(limits["memory_limit_bytes"], 2147483648)
        self.assertEqual(limits["memory_current_bytes"], 536870912)

    def test_malformed_or_inaccessible_proc_data_degrades_to_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(
                discover_linux_limits(cgroup_file=root / "missing", mountinfo_file=root / "missing2"),
                {},
            )


if __name__ == "__main__":
    unittest.main()
