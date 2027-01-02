import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from core.device_agent_client import (
    _clamp_cpu_quota,
    _effective_cpu_cores,
    _effective_cpu_millicores,
    _effective_linux_memory,
    _linux_cgroup_paths,
    _read_cgroup_int,
    _read_cgroup_limit,
    _read_bounded_lines,
    _unescape_mountinfo_path,
)


class EffectiveContainerResourceTests(unittest.TestCase):
    def test_proc_metadata_reader_rejects_oversized_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cgroup"
            path.write_bytes(b"0::/tenant\n" * 4096)
            with self.assertRaises(ValueError):
                _read_bounded_lines(
                    path, max_bytes=32_768, max_lines=32, encoding="ascii"
                )
            self.assertEqual(
                _linux_cgroup_paths(
                    proc_cgroup=path,
                    cgroup_root=Path(tmp) / "unified",
                    mountinfo=Path(tmp) / "missing-mountinfo",
                ),
                {},
            )

    def test_proc_metadata_reader_rejects_line_count_overflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc_cgroup = root / "cgroup"
            proc_cgroup.write_text("0::/tenant\n" * 33)
            self.assertEqual(
                _linux_cgroup_paths(
                    proc_cgroup=proc_cgroup,
                    cgroup_root=root / "unified",
                    mountinfo=root / "missing-mountinfo",
                ),
                {},
            )

    def test_mountinfo_line_count_overflow_does_not_guess_cgroup_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            unified = root / "unified"
            unified.mkdir()
            (unified / "memory.max").write_text("1024")
            proc_cgroup = root / "cgroup"
            proc_cgroup.write_text("0::/tenant\n")
            mountinfo = root / "mountinfo"
            mountinfo.write_text("irrelevant mount entry\n" * 257)
            self.assertEqual(
                _linux_cgroup_paths(
                    proc_cgroup=proc_cgroup,
                    cgroup_root=unified,
                    mountinfo=mountinfo,
                ),
                {},
            )

    def test_mountinfo_byte_limit_overflow_does_not_guess_cgroup_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            unified = root / "unified"
            unified.mkdir()
            (unified / "memory.max").write_text("1024")
            proc_cgroup = root / "cgroup"
            proc_cgroup.write_text("0::/tenant\\n")
            mountinfo = root / "mountinfo"
            mountinfo.write_bytes(b"x" * (1_048_576 + 1))
            self.assertEqual(
                _linux_cgroup_paths(
                    proc_cgroup=proc_cgroup,
                    cgroup_root=unified,
                    mountinfo=mountinfo,
                ),
                {},
            )

    def test_cgroup_v2_memory_clamps_host_total_and_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "memory.max").write_text(str(2 * 1024**3))
            (root / "memory.current").write_text(str(512 * 1024**2))
            total, available = _effective_linux_memory(
                16 * 1024**3, 12 * 1024**3, paths={"v2": root}
            )
        self.assertEqual(total, 2 * 1024**3)
        self.assertEqual(available, 2 * 1024**3 - 512 * 1024**2)

    def test_zero_cgroup_usage_is_valid_and_preserves_full_available_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "memory.max").write_text(str(2 * 1024**3))
            (root / "memory.current").write_text("0")
            total, available = _effective_linux_memory(
                16 * 1024**3, 12 * 1024**3, paths={"v2": root}
            )
        self.assertEqual(total, 2 * 1024**3)
        self.assertEqual(available, 2 * 1024**3)

    def test_oversized_cgroup_scalars_are_rejected_without_unbounded_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current = root / "memory.current"
            current.write_text("1" * 129, encoding="ascii")
            limit = root / "memory.max"
            limit.write_text("2" * 129, encoding="ascii")
            self.assertIsNone(_read_cgroup_int(current))
            self.assertEqual(_read_cgroup_limit(limit, unlimited_token="max"), (False, None))

    def test_oversized_current_usage_fails_closed_for_finite_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "memory.max").write_text(str(2 * 1024**3), encoding="ascii")
            (root / "memory.current").write_text("1" * 129, encoding="ascii")
            total, available = _effective_linux_memory(
                16 * 1024**3, 12 * 1024**3, paths={"v2": root}
            )
        self.assertEqual(total, 2 * 1024**3)
        self.assertEqual(available, 0)

    def test_unknown_cgroup_usage_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "memory.max").write_text(str(2 * 1024**3))
            total, available = _effective_linux_memory(
                16 * 1024**3, 12 * 1024**3, paths={"v2": root}
            )
        self.assertEqual(total, 2 * 1024**3)
        self.assertEqual(available, 0)

    def test_non_ascii_cgroup_usage_fails_closed(self):
        for filename in ("memory.current", "memory.usage_in_bytes"):
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                if filename == "memory.current":
                    (root / "memory.max").write_text(str(2 * 1024**3))
                    paths = {"v2": root}
                else:
                    (root / "memory.limit_in_bytes").write_text(str(2 * 1024**3))
                    paths = {"memory": root}
                (root / filename).write_bytes(b"\\xff")
                total, available = _effective_linux_memory(
                    16 * 1024**3, 12 * 1024**3, paths=paths
                )
                self.assertEqual(total, 2 * 1024**3)
                self.assertEqual(available, 0)

    def test_missing_or_malformed_v2_memory_limit_fails_closed(self):
        for raw in (None, "not-a-limit", "-1"):
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                if raw is not None:
                    (root / "memory.max").write_text(raw)
                total, available = _effective_linux_memory(
                    16 * 1024**3, 12 * 1024**3, paths={"v2": root}
                )
                self.assertEqual(total, 16 * 1024**3)
                self.assertEqual(available, 0)

    def test_unlimited_v2_memory_limit_preserves_host_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "memory.max").write_text("max")
            total, available = _effective_linux_memory(
                8 * 1024**3, 3 * 1024**3, paths={"v2": root}
            )
        self.assertEqual((total, available), (8 * 1024**3, 3 * 1024**3))

    def test_missing_or_malformed_v1_memory_limit_fails_closed(self):
        for raw in (None, "not-a-limit", "-1"):
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                if raw is not None:
                    (root / "memory.limit_in_bytes").write_text(raw)
                total, available = _effective_linux_memory(
                    8 * 1024**3, 6 * 1024**3, paths={"memory": root}
                )
                self.assertEqual(total, 8 * 1024**3)
                self.assertEqual(available, 0)

    def test_unlimited_or_missing_cgroup_limits_preserve_host_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "memory.max").write_text("max")
            total, available = _effective_linux_memory(
                8 * 1024**3, 3 * 1024**3, paths={"v2": root}
            )
        self.assertEqual((total, available), (8 * 1024**3, 3 * 1024**3))

    def test_v1_memory_controller_is_supported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "memory.limit_in_bytes").write_text(str(1024**3))
            (root / "memory.usage_in_bytes").write_text(str(256 * 1024**2))
            total, available = _effective_linux_memory(
                8 * 1024**3, 6 * 1024**3, paths={"memory": root}
            )
        self.assertEqual(total, 1024**3)
        self.assertEqual(available, 1024**3 - 256 * 1024**2)

    def test_unknown_or_invalid_cpu_count_fallback_fails_closed(self):
        for detected in (None, 0, True, -1):
            with self.subTest(detected=detected):
                with patch(
                    "core.device_agent_client.os.sched_getaffinity",
                    side_effect=OSError("affinity unavailable"),
                    create=True,
                ), patch(
                    "core.device_agent_client.os.cpu_count",
                    return_value=detected,
                ):
                    self.assertEqual(_effective_cpu_millicores(paths={}), 0)

    def test_zero_cpu_affinity_fails_closed(self):
        self.assertEqual(_effective_cpu_millicores(affinity=0, paths={}), 0)

    def test_negative_cpu_affinity_fails_closed(self):
        self.assertEqual(_effective_cpu_millicores(affinity=-1, paths={}), 0)

    def test_boolean_cpu_affinity_is_rejected(self):
        self.assertEqual(_effective_cpu_millicores(affinity=True, paths={}), 0)

    def test_v2_cpu_quota_caps_affinity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cpu.max").write_text("150000 100000")
            self.assertEqual(_clamp_cpu_quota(8, paths={"v2": root}), 1)

    def test_v1_cpu_quota_preserves_fractional_capacity_in_millicores(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cpu.cfs_quota_us").write_text("50000")
            (root / "cpu.cfs_period_us").write_text("100000")
            self.assertEqual(
                _effective_cpu_millicores(affinity=8, paths={"cpu": root}),
                500,
            )

    def test_v1_cpu_quota_rejects_non_sentinel_negative_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cpu.cfs_quota_us").write_text("-2")
            (root / "cpu.cfs_period_us").write_text("100000")
            self.assertEqual(
                _effective_cpu_millicores(affinity=8, paths={"cpu": root}),
                0,
            )

    def test_legacy_cpu_quota_does_not_round_fractional_capacity_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cpu.max").write_text("25000 100000")
            self.assertEqual(_clamp_cpu_quota(8, paths={"v2": root}), 0)

    def test_legacy_cpu_quota_fails_closed_on_malformed_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for raw in ("-50000 100000", "0 100000", "50000 0", "50000 100000 extra"):
                with self.subTest(raw=raw):
                    (root / "cpu.max").write_text(raw)
                    self.assertEqual(_clamp_cpu_quota(8, paths={"v2": root}), 0)

    def test_unlimited_cpu_quota_preserves_affinity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cpu.max").write_text("max 100000")
            self.assertEqual(_clamp_cpu_quota(6, paths={"v2": root}), 6)

    def test_cgroup_path_resolution_reads_unified_membership(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            membership = root / "cgroup"
            membership.write_text("0::/user.slice/yuki.scope\n")
            paths = _linux_cgroup_paths(
                proc_cgroup=membership, cgroup_root=root / "unified",
                mountinfo=root / "missing-mountinfo",
            )
        self.assertEqual(paths["v2"], root / "unified/user.slice/yuki.scope")

    def test_fractional_cpu_quota_is_reported_in_millicores(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cpu.max").write_text("50000 100000")
            self.assertEqual(_effective_cpu_millicores(affinity=8, paths={"v2": root}), 500)

    def test_cpu_quota_preserves_quarter_core_capacity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cpu.max").write_text("25000 100000")
            self.assertEqual(_effective_cpu_millicores(affinity=8, paths={"v2": root}), 250)

    def test_cpu_quota_preserves_one_and_a_half_cores(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cpu.max").write_text("150000 100000")
            self.assertEqual(_effective_cpu_millicores(affinity=8, paths={"v2": root}), 1500)

    def test_malformed_v2_cpu_quota_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for raw in ("-50000 100000", "0 100000", "50000 0", "50000 100000 extra"):
                with self.subTest(raw=raw):
                    (root / "cpu.max").write_text(raw)
                    self.assertEqual(
                        _effective_cpu_millicores(affinity=8, paths={"v2": root}),
                        0,
                    )

    def test_unreadable_v2_cpu_quota_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(
                _effective_cpu_millicores(affinity=8, paths={"v2": root}),
                0,
            )

    def test_oversized_v2_cpu_quota_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cpu.max").write_text("1" * 129, encoding="ascii")
            self.assertEqual(_effective_cpu_millicores(affinity=8, paths={"v2": root}), 0)

    def test_oversized_v1_cpu_quota_and_period_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cpu.cfs_quota_us").write_text("1" * 129, encoding="ascii")
            (root / "cpu.cfs_period_us").write_text("100000", encoding="ascii")
            self.assertEqual(_effective_cpu_millicores(affinity=8, paths={"cpu": root}), 0)
            (root / "cpu.cfs_quota_us").write_text("50000", encoding="ascii")
            (root / "cpu.cfs_period_us").write_text("1" * 129, encoding="ascii")
            self.assertEqual(_effective_cpu_millicores(affinity=8, paths={"cpu": root}), 0)

    def test_v1_unlimited_cpu_quota_preserves_affinity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cpu.cfs_quota_us").write_text("-1")
            (root / "cpu.cfs_period_us").write_text("100000")
            self.assertEqual(_effective_cpu_millicores(affinity=3, paths={"cpu": root}), 3000)

    def test_malformed_v1_cpu_quota_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cpu.cfs_period_us").write_text("100000")
            for quota in ("-2", "0", "not-a-number"):
                with self.subTest(quota=quota):
                    (root / "cpu.cfs_quota_us").write_text(quota)
                    self.assertEqual(
                        _effective_cpu_millicores(affinity=8, paths={"cpu": root}),
                        0,
                    )

    def test_mountinfo_path_uses_posix_hierarchy_on_macos(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mount = root / "cgroup2"
            mount.mkdir()
            membership = root / "cgroup"
            membership.write_text("0::/tenant/user.slice/yuki.scope\n")
            mountinfo = root / "mountinfo"
            mountinfo.write_text(
                f"36 25 0:32 /tenant {mount} rw,nosuid - cgroup2 cgroup rw\n"
            )
            paths = _linux_cgroup_paths(
                proc_cgroup=membership, cgroup_root=mount, mountinfo=mountinfo
            )
        self.assertEqual(paths["v2"], mount.resolve() / "user.slice/yuki.scope")

    def test_mountinfo_resolves_non_root_cgroup2_mount(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mount = root / "cgroup2"
            mount.mkdir()
            membership = root / "cgroup"
            membership.write_text("0::/tenant/user.slice/yuki.scope\n")
            mountinfo = root / "mountinfo"
            mountinfo.write_text(f"36 25 0:32 /tenant {mount} rw,nosuid - cgroup2 cgroup rw\n")
            paths = _linux_cgroup_paths(
                proc_cgroup=membership, cgroup_root=mount, mountinfo=mountinfo
            )
        self.assertEqual(paths["v2"], mount.resolve() / "user.slice/yuki.scope")

    def test_mountinfo_resolves_v1_controller_mount(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mount = root / "memory"
            mount.mkdir()
            membership = root / "cgroup"
            membership.write_text("5:memory:/docker/container123\n")
            mountinfo = root / "mountinfo"
            mountinfo.write_text(f"37 25 0:33 / {mount} rw - cgroup cgroup rw,memory\n")
            paths = _linux_cgroup_paths(
                proc_cgroup=membership, cgroup_root=root, mountinfo=mountinfo
            )
        self.assertEqual(paths["memory"], mount.resolve() / "docker/container123")

    def test_mountinfo_rejects_membership_outside_hierarchy_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mount = root / "cgroup2"
            mount.mkdir()
            membership = root / "cgroup"
            membership.write_text("0::/outside/escape\n")
            mountinfo = root / "mountinfo"
            mountinfo.write_text(f"36 25 0:32 /tenant {mount} rw - cgroup2 cgroup rw\n")
            paths = _linux_cgroup_paths(
                proc_cgroup=membership, cgroup_root=mount, mountinfo=mountinfo
            )
        self.assertNotIn("v2", paths)


    def test_mountinfo_decodes_escaped_hierarchy_root_and_mountpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mount = root / "cgroup mount"
            mount.mkdir()
            membership = root / "cgroup"
            membership.write_text("0::/tenant space/service\n")
            mountinfo = root / "mountinfo"
            escaped = chr(92) + "040"
            escaped_mount = str(mount).replace(" ", escaped)
            mountinfo.write_text(
                f"36 25 0:32 /tenant{escaped}space {escaped_mount} rw - cgroup2 cgroup rw\n"
            )
            paths = _linux_cgroup_paths(
                proc_cgroup=membership, cgroup_root=mount, mountinfo=mountinfo
            )
        self.assertEqual(paths["v2"], mount.resolve() / "service")

    @unittest.skipUnless(os.name == "posix", "POSIX symlink semantics required")
    def test_mountinfo_rejects_symlink_escape_from_mount(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mount = root / "cgroup2"
            mount.mkdir()
            outside = root / "outside"
            outside.mkdir()
            (mount / "tenant").mkdir()
            (mount / "tenant" / "escape").symlink_to(outside, target_is_directory=True)
            membership = root / "cgroup"
            membership.write_text("0::/tenant/escape\n")
            mountinfo = root / "mountinfo"
            mountinfo.write_text(f"36 25 0:32 / {mount} rw - cgroup2 cgroup rw\n")
            paths = _linux_cgroup_paths(
                proc_cgroup=membership, cgroup_root=mount, mountinfo=mountinfo
            )
        self.assertNotIn("v2", paths)


    def test_malformed_mountinfo_is_ignored_without_escaping_mount(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mount = root / "cgroup2"
            mount.mkdir()
            membership = root / "cgroup"
            membership.write_text("0::/tenant/service\n")
            mountinfo = root / "mountinfo"
            mountinfo.write_text(
                "malformed mount record\n"
                f"36 25 0:32 /outside {mount} rw - cgroup2 cgroup rw\n"
            )
            paths = _linux_cgroup_paths(
                proc_cgroup=membership, cgroup_root=mount, mountinfo=mountinfo
            )
        self.assertNotIn("v2", paths)

    def test_v1_mountinfo_maps_membership_beneath_non_root_hierarchy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mount = root / "memory"
            mount.mkdir()
            membership = root / "cgroup"
            membership.write_text("5:memory:/tenant/container123\n")
            mountinfo = root / "mountinfo"
            mountinfo.write_text(
                f"37 25 0:33 /tenant {mount} rw - cgroup cgroup rw,memory\n"
            )
            paths = _linux_cgroup_paths(
                proc_cgroup=membership, cgroup_root=root, mountinfo=mountinfo
            )
        self.assertEqual(paths["memory"], mount.resolve() / "container123")


    def test_mountinfo_decodes_tab_newline_and_literal_backslash_paths(self):
        slash = chr(92)
        encoded = "/tenant" + slash + "011space" + slash + "012mount" + slash + "134literal"
        self.assertEqual(
            _unescape_mountinfo_path(encoded),
            "/tenant\tspace\nmount" + slash + "literal",
        )

if __name__ == "__main__":
    unittest.main()
