import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.resource_profile import (
    _cgroup_memory_limit_paths,
    _detect_cgroup_memory_limit_bytes,
    build_resource_profile,
    detect_total_memory_bytes,
)


_GIB = 1024 ** 3


class ResourceProfileTests(unittest.TestCase):
    def test_512_mb_uses_model_free_micro_profile(self):
        profile = build_resource_profile(512 * 1024 ** 2)
        self.assertEqual(profile.name, "micro")
        self.assertFalse(profile.model_loading_allowed)
        self.assertEqual(profile.recommended_model_memory_bytes, 0)
        self.assertEqual(profile.max_concurrent_tasks, 1)
        self.assertFalse(profile.voice_recommended)

    def test_lite_profile_only_recommends_tiny_model_budget(self):
        profile = build_resource_profile(2 * _GIB)
        self.assertEqual(profile.name, "lite")
        self.assertTrue(profile.model_loading_allowed)
        self.assertLess(profile.recommended_model_memory_bytes, _GIB)
        self.assertEqual(profile.max_context_tokens, 1024)

    def test_standard_and_workstation_profiles_are_bounded(self):
        standard = build_resource_profile(8 * _GIB)
        workstation = build_resource_profile(32 * _GIB)
        self.assertEqual(standard.name, "standard")
        self.assertEqual(standard.max_concurrent_tasks, 2)
        self.assertEqual(workstation.name, "workstation")
        self.assertEqual(workstation.max_concurrent_tasks, 4)

    def test_unknown_memory_fails_closed_for_model_loading(self):
        with patch("core.resource_profile.detect_total_memory_bytes", return_value=None):
            profile = build_resource_profile()
        self.assertEqual(profile.name, "unknown")
        self.assertFalse(profile.model_loading_allowed)
        self.assertIsNone(profile.total_memory_bytes)

    def test_invalid_memory_values_are_rejected(self):
        for value in (0, -1, True, 1.5, "512MB"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                build_resource_profile(value)

    def test_profile_serializes_for_doctor_output(self):
        payload = build_resource_profile(512 * 1024 ** 2).to_dict()
        self.assertEqual(payload["name"], "micro")
        self.assertIn("total_memory_bytes", payload)
        self.assertIn("detection", payload)

    def test_cgroup_memory_limit_uses_smallest_finite_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            v2 = Path(directory) / "memory.max"
            v1 = Path(directory) / "memory.limit_in_bytes"
            v2.write_text(str(768 * 1024 ** 2), encoding="ascii")
            v1.write_text(str(512 * 1024 ** 2), encoding="ascii")
            self.assertEqual(
                _detect_cgroup_memory_limit_bytes((v2, v1)),
                512 * 1024 ** 2,
            )

    def test_unlimited_or_malformed_cgroup_limits_are_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            unlimited = Path(directory) / "memory.max"
            sentinel = Path(directory) / "memory.limit_in_bytes"
            unlimited.write_text("max", encoding="ascii")
            sentinel.write_text(str(1 << 62), encoding="ascii")
            self.assertIsNone(
                _detect_cgroup_memory_limit_bytes((unlimited, sentinel))
            )

    def test_memory_detection_returns_positive_value_or_none(self):
        value = detect_total_memory_bytes()
        self.assertTrue(value is None or (type(value) is int and value > 0))

    def test_nested_cgroup_v2_mount_is_resolved(self):
        cgroup = "0::/user.slice/user-1000.slice/session-4.scope\\n"
        mountinfo = (
            "29 23 0:26 / /sys/fs/cgroup rw,nosuid,nodev,noexec,relatime "
            "- cgroup2 cgroup rw,memory\\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            mount = Path(directory) / "cgroup"
            limit = mount / "user.slice/user-1000.slice/session-4.scope/memory.max"
            limit.parent.mkdir(parents=True)
            limit.write_text(str(640 * 1024 ** 2), encoding="ascii")
            mapped = _cgroup_memory_limit_paths(
                cgroup,
                mountinfo.replace("/sys/fs/cgroup", str(mount)),
            )
            self.assertIn(limit, mapped)
            self.assertEqual(_detect_cgroup_memory_limit_bytes(mapped), 640 * 1024 ** 2)

    def test_nested_cgroup_v1_memory_mount_is_resolved(self):
        cgroup = "5:cpu,memory:/docker/container-123\\n"
        mountinfo = (
            "30 23 0:27 / /sys/fs/cgroup/memory rw,nosuid,nodev "
            "- cgroup cgroup rw,cpu,memory\\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            mount = Path(directory) / "memory"
            limit = mount / "docker/container-123/memory.limit_in_bytes"
            limit.parent.mkdir(parents=True)
            limit.write_text(str(384 * 1024 ** 2), encoding="ascii")
            mapped = _cgroup_memory_limit_paths(
                cgroup,
                mountinfo.replace("/sys/fs/cgroup/memory", str(mount)),
            )
            self.assertIn(limit, mapped)
            self.assertEqual(_detect_cgroup_memory_limit_bytes(mapped), 384 * 1024 ** 2)

    def test_cgroup_namespace_root_maps_to_mount_root(self):
        cgroup = "0::/\n"
        mountinfo = (
            "29 23 0:26 /docker/container-123 /sys/fs/cgroup "
            "rw - cgroup2 cgroup rw,memory\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            mount = Path(directory) / "cgroup"
            mount.mkdir()
            limit = mount / "memory.max"
            limit.write_text(str(320 * 1024 ** 2), encoding="ascii")
            mapped = _cgroup_memory_limit_paths(
                cgroup,
                mountinfo.replace("/sys/fs/cgroup", str(mount)),
            )
            self.assertIn(limit, mapped)
            self.assertEqual(_detect_cgroup_memory_limit_bytes(mapped), 320 * 1024 ** 2)

    def test_cgroup_path_traversal_is_ignored(self):
        cgroup = "0::/../../outside\\n"
        mountinfo = (
            "29 23 0:26 / /sys/fs/cgroup rw - cgroup2 cgroup rw,memory\\n"
        )
        self.assertEqual(_cgroup_memory_limit_paths(cgroup, mountinfo), ())


if __name__ == "__main__":
    unittest.main()
