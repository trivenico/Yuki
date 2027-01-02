import os
import tempfile
import unittest
from pathlib import Path

from core.cgroup_evidence import inspect_cgroup_v2_limits
from core.sandbox_runtime import SandboxRuntimeError


def make_cgroup(root: Path, membership: str = "/yuki/task-1"):
    (root / "cgroup.controllers").write_text("cpu memory pids\n", encoding="ascii")
    leaf = root / membership.lstrip("/")
    leaf.mkdir(parents=True)
    (leaf / "cgroup.controllers").write_text("cpu memory pids\n", encoding="ascii")
    (leaf / "cpu.max").write_text("50000 100000\n", encoding="ascii")
    (leaf / "memory.max").write_text("536870912\n", encoding="ascii")
    (leaf / "memory.current").write_text("104857600\n", encoding="ascii")
    (leaf / "memory.swap.max").write_text("0\n", encoding="ascii")
    (leaf / "pids.max").write_text("64\n", encoding="ascii")
    return leaf


@unittest.skipUnless(os.name == "posix", "Linux diagnostic fixture requires POSIX filesystem semantics")
class CgroupV2EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_cgroup(self.root)

    def test_reads_effective_leaf_limits_without_attesting(self):
        result = inspect_cgroup_v2_limits("/yuki/task-1", cgroup_root=str(self.root))
        self.assertEqual(result.available_controllers, ("cpu", "memory", "pids"))
        self.assertEqual(result.cpu_quota, 50000)
        self.assertEqual(result.cpu_period, 100000)
        self.assertEqual(result.memory_max_bytes, 536870912)
        self.assertEqual(result.memory_current_bytes, 104857600)
        self.assertEqual(result.memory_swap_max_bytes, 0)
        self.assertEqual(result.pids_max, 64)
        self.assertFalse(result.attested)
        self.assertTrue(result.unknown_controls)

    def test_reads_controllers_from_target_leaf_not_mount_root(self):
        (self.root / "cgroup.controllers").write_text("cpu\n", encoding="ascii")
        result = inspect_cgroup_v2_limits("/yuki/task-1", cgroup_root=str(self.root))
        self.assertEqual(result.available_controllers, ("cpu", "memory", "pids"))

    def test_preserves_unlimited_values_as_unknown(self):
        leaf = self.root / "yuki" / "task-1"
        (leaf / "cpu.max").write_text("max 100000\n", encoding="ascii")
        (leaf / "memory.max").write_text("max\n", encoding="ascii")
        (leaf / "memory.current").write_text("104857600\n", encoding="ascii")
        (leaf / "memory.swap.max").write_text("max\n", encoding="ascii")
        (leaf / "pids.max").write_text("max\n", encoding="ascii")
        result = inspect_cgroup_v2_limits("/yuki/task-1", cgroup_root=str(self.root))
        self.assertIsNone(result.cpu_quota)
        self.assertIsNone(result.memory_max_bytes)
        self.assertEqual(result.memory_current_bytes, 104857600)
        self.assertIsNone(result.memory_swap_max_bytes)
        self.assertIsNone(result.pids_max)

    def test_rejects_relative_or_noncanonical_membership(self):
        for membership in ("relative", "/yuki/../host", "/yuki//task-1"):
            with self.subTest(membership=membership):
                with self.assertRaises(SandboxRuntimeError):
                    inspect_cgroup_v2_limits(membership, cgroup_root=str(self.root))

    def test_rejects_symlinked_cgroup_directory(self):
        alias = self.root / "yuki" / "alias"
        alias.symlink_to(self.root / "yuki" / "task-1", target_is_directory=True)
        with self.assertRaises(SandboxRuntimeError):
            inspect_cgroup_v2_limits("/yuki/alias", cgroup_root=str(self.root))

    def test_rejects_symlinked_control_file(self):
        leaf = self.root / "yuki" / "task-1"
        original = leaf / "memory.max"
        original.unlink()
        target = self.root / "memory-limit"
        target.write_text("1234\n", encoding="ascii")
        original.symlink_to(target)
        with self.assertRaises(SandboxRuntimeError):
            inspect_cgroup_v2_limits("/yuki/task-1", cgroup_root=str(self.root))

    def test_rejects_malformed_cpu_and_limit_values(self):
        leaf = self.root / "yuki" / "task-1"
        (leaf / "cpu.max").write_text("50000 0\n", encoding="ascii")
        with self.assertRaises(SandboxRuntimeError):
            inspect_cgroup_v2_limits("/yuki/task-1", cgroup_root=str(self.root))
        (leaf / "cpu.max").write_text("50000 100000\n", encoding="ascii")
        (leaf / "pids.max").write_text("-1\n", encoding="ascii")
        with self.assertRaises(SandboxRuntimeError):
            inspect_cgroup_v2_limits("/yuki/task-1", cgroup_root=str(self.root))

    def test_rejects_zero_or_negative_cpu_quota(self):
        leaf = self.root / "yuki" / "task-1"
        for quota in ("0", "-1"):
            with self.subTest(quota=quota):
                (leaf / "cpu.max").write_text(f"{quota} 100000\n", encoding="ascii")
                with self.assertRaisesRegex(SandboxRuntimeError, "CPU quota"):
                    inspect_cgroup_v2_limits(
                        "/yuki/task-1", cgroup_root=str(self.root)
                    )

    def test_rejects_malformed_controller_list(self):
        (self.root / "yuki" / "task-1" / "cgroup.controllers").write_text("cpu cpu memory\n", encoding="ascii")
        with self.assertRaises(SandboxRuntimeError):
            inspect_cgroup_v2_limits("/yuki/task-1", cgroup_root=str(self.root))

    def test_resolves_nested_cgroup_mount_root_from_process_mountinfo(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proc = base / "proc"
            process = proc / "123"
            process.mkdir(parents=True)
            mountpoint = base / "cgroup-mount"
            leaf = mountpoint / "yuki" / "task-1"
            leaf.mkdir(parents=True)
            (leaf / "cgroup.controllers").write_text("cpu memory pids\n", encoding="ascii")
            (leaf / "cpu.max").write_text("50000 100000\n", encoding="ascii")
            (leaf / "memory.max").write_text("536870912\n", encoding="ascii")
            (leaf / "memory.current").write_text("104857600\n", encoding="ascii")
            (leaf / "memory.swap.max").write_text("0\n", encoding="ascii")
            (leaf / "pids.max").write_text("64\n", encoding="ascii")
            (process / "mountinfo").write_text(
                f"36 25 0:32 /slice {mountpoint} rw - cgroup2 cgroup rw\n",
                encoding="ascii",
            )

            result = inspect_cgroup_v2_limits(
                "/slice/yuki/task-1", pid=123, proc_root=str(proc)
            )

            self.assertEqual(result.cgroup_path, "/slice/yuki/task-1")
            self.assertEqual(result.cpu_quota, 50000)
            self.assertIn("procfs:mountinfo", result.observed_sources)
            self.assertFalse(result.attested)

    def test_prefers_most_specific_matching_cgroup_mount_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proc = base / "proc"
            process = proc / "123"
            process.mkdir(parents=True)
            broad = base / "broad"
            narrow = base / "narrow"
            broad_leaf = broad / "yuki" / "task-1"
            narrow_leaf = narrow / "task-1"
            broad_leaf.mkdir(parents=True)
            narrow_leaf.mkdir(parents=True)
            (broad_leaf / "cgroup.controllers").write_text("cpu memory pids\n", encoding="ascii")
            (narrow_leaf / "cgroup.controllers").write_text("cpu memory pids\n", encoding="ascii")
            for leaf, quota in ((broad_leaf, "90000"), (narrow_leaf, "25000")):
                (leaf / "cpu.max").write_text(f"{quota} 100000\n", encoding="ascii")
                (leaf / "memory.max").write_text("536870912\n", encoding="ascii")
                (leaf / "memory.current").write_text("104857600\n", encoding="ascii")
                (leaf / "memory.swap.max").write_text("0\n", encoding="ascii")
                (leaf / "pids.max").write_text("64\n", encoding="ascii")
            (process / "mountinfo").write_text(
                f"36 25 0:32 /slice {broad} rw - cgroup2 cgroup rw\n"
                f"37 36 0:33 /slice/yuki {narrow} rw - cgroup2 cgroup rw\n",
                encoding="ascii",
            )

            result = inspect_cgroup_v2_limits(
                "/slice/yuki/task-1", pid=123, proc_root=str(proc)
            )

            self.assertEqual(result.cpu_quota, 25000)

    def test_rejects_ambiguous_cgroup_mount_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proc = base / "proc"
            process = proc / "123"
            process.mkdir(parents=True)
            one = base / "one"
            two = base / "two"
            one.mkdir()
            two.mkdir()
            (process / "mountinfo").write_text(
                f"36 25 0:32 /slice {one} rw - cgroup2 cgroup rw\n"
                f"37 25 0:33 /slice {two} rw - cgroup2 cgroup rw\n",
                encoding="ascii",
            )
            with self.assertRaisesRegex(SandboxRuntimeError, "ambiguous"):
                inspect_cgroup_v2_limits(
                    "/slice/yuki/task-1", pid=123, proc_root=str(proc)
                )

    def test_rejects_symlinked_root(self):
        alias = self.root.parent / (self.root.name + "-cgroup-link")
        alias.symlink_to(self.root, target_is_directory=True)
        self.addCleanup(alias.unlink)
        with self.assertRaises(SandboxRuntimeError):
            inspect_cgroup_v2_limits("/yuki/task-1", cgroup_root=str(alias))


if __name__ == "__main__":
    unittest.main()
